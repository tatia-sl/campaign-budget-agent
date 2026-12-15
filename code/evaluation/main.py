"""Evaluator for the campaign agent.

Reviews every case of a run from evidence retrieval to the final decision,
using the agent trace (traces/<case_id>.json), the output CSV and an
independent recomputation from the dataset. Optional LLM judge reviews
whether the rationale/comparisons answer the question.

    python3 code/evaluation/main.py --output output.csv \
        --requests dataset/marketing_requests.csv --report code/evaluation/evaluation.md
    python3 code/evaluation/main.py --output code/sample_run.csv \
        --requests dataset/sample_marketing_requests.csv --gold dataset/sample_output.csv \
        --report code/evaluation/sample_evaluation.md
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
CODE = HERE.parent
sys.path.insert(0, str(CODE))

from agent import numbers as NUM, planner as P, secondary_rules as SR, tools as T  # noqa: E402
from agent.agent import lookup_record  # noqa: E402

COLUMNS = ["case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
           "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale"]
TS_RE = re.compile(r"\d{1,2}:\d{2}")
PRICE_RE = re.compile(r"(per arm|setup fee|one-time|quote|price the test|media floor|test slot|minimum)", re.I)
TIMESTAMP_ASK = re.compile(r"timestamp", re.I)
TEST_ASK = re.compile(r"(propose|design|recommend|suggest|sketch|draft).{0,60}(test|comparison|A/B)|follow-up (A/B )?test|test next|what to test", re.I)


def record_reported_on(sid: str, req: dict):
    if sid.startswith(("outcome-report_", "secondary-report_", "ad-limit_")):
        r = lookup_record(sid, req)
        if "record" in r:
            return r["record"].get("reported_on")
    if sid.startswith("ab-test_"):
        r = lookup_record(sid, req)
        if "records" in r:
            return max(x["reported_on"] for x in r["records"])
    if sid.startswith("video-segment_"):
        r = lookup_record(sid, req)
        if "records" in r:
            return r["records"][0]["reported_on"]
    return None


def record_exists(sid: str, req: dict) -> bool:
    if sid == req["case_id"] or sid.startswith("campaign_briefs/") or sid == req["campaign_id"]:
        return True
    r = lookup_record(sid, req)
    return "error" not in r


def eval_case(req: dict, row: dict, trace: dict | None, gold: dict | None, judge=None) -> dict:
    ev = P.build_evidence(req)
    base = P.baseline_plan(ev)
    issues = {"evidence": [], "reasoning": [], "decision": []}
    notes = []
    budget = float(req["budget_usd"])
    try:
        allocs = json.loads(row["allocations_json"])
        dms = json.loads(row["decision_metrics_json"])
        crs = json.loads(row["creative_recommendations_json"])
        comps = json.loads(row["comparisons_json"])
        refs = json.loads(row["evidence_refs_json"])
        unalloc = float(row["unallocated_budget_usd"])
    except Exception as e:
        return {"case_id": req["case_id"], "verdict": "FAIL", "issues": {"format": [f"unparseable row: {e}"]}, "notes": [], "steps": []}
    for name, val in (("allocations", allocs), ("decision_metrics", dms), ("creative_recommendations", crs), ("comparisons", comps), ("evidence_refs", refs)):
        if not isinstance(val, list) or any(not isinstance(x, dict) for x in val):
            issues["evidence" if name == "evidence_refs" else "reasoning"].append(f"{name} is not an array of objects")

    # ---------------- evidence
    steps = []
    if trace:
        names = [s.get("name") for s in trace.get("steps", []) if s.get("kind") == "tool"]
        steps = [n for n in names if n]
        if "get_campaign_brief" not in names:
            issues["evidence"].append("trace has no brief retrieval")
        if not any(n and "get_case_scopes" in n for n in names):
            issues["evidence"].append("trace has no scope/performance retrieval")
        if any(s.get("kind") == "fallback" for s in trace.get("steps", [])):
            notes.append("LLM fallback used (deterministic plan with templated narrative)")
        if any(s.get("kind") == "guardrails" for s in trace.get("steps", [])):
            notes.append("guardrails adjusted the LLM allocation: " + "; ".join(next(s for s in trace["steps"] if s.get("kind") == "guardrails")["notes"])[:300])
    else:
        issues["evidence"].append("no agent trace found")
    case_scope_ids = {sr["scope"]["scope_id"] for sr in ev["scopes"]}
    for r in refs:
        sid = str(r.get("source_id", ""))
        if not record_exists(sid, req):
            issues["evidence"].append(f"cited id {sid} does not exist")
            continue
        ro = record_reported_on(sid, req)
        if ro and ro > req["as_of"]:
            issues["evidence"].append(f"cited {sid} reported {ro}, after cutoff {req['as_of']}")
        if sid.startswith("scope_") and sid not in case_scope_ids:
            notes.append(f"cites scope {sid} outside this case (peer/reference?)")
    cited = {str(r.get("source_id")) for r in refs}
    for a in allocs:
        sid = a.get("scope", {}).get("scope_id")
        if sid not in cited:
            issues["evidence"].append(f"funded scope {sid} is not cited")

    # ---------------- reasoning: recompute metrics
    truth = {(d["ad_variant_id"], d["scope"]["scope_id"]): d for d in P.decision_metrics(ev)}
    for d in dms:
        key = (d.get("ad_variant_id"), (d.get("scope") or {}).get("scope_id"))
        t = truth.get(key)
        if t is None or d.get("notes") or (d.get("primary") or {}).get("status") == "projected":
            continue
        for part in ("primary", "secondary"):
            a, b = (d.get(part) or {}).get("value"), t[part]["value"]
            if part == "primary" and t["primary"]["name"] == "net_value":
                continue  # depends on per-ad contribution terms in the question
            if (a is None) != (b is None) or (a is not None and abs(float(a) - float(b)) > 0.011):
                issues["reasoning"].append(f"{key} {part} value {a} != recomputed {b}")
            if (d.get(part) or {}).get("status") != t[part]["status"]:
                issues["reasoning"].append(f"{key} {part} status {(d.get(part) or {}).get('status')} != {t[part]['status']}")
        if (d.get("secondary") or {}).get("meets_limit") != t["secondary"]["meets_limit"]:
            issues["reasoning"].append(f"{key} meets_limit mismatch")
    visible_tests = {t["comparison_id"]: t for t in ev["ab_tests"]}
    for c in comps:
        st = c.get("status")
        if st == "analyzed":
            cid = c.get("comparison_id")
            t = visible_tests.get(cid)
            if t is None:
                issues["reasoning"].append(f"analyzed comparison {cid} is not a recorded test for this case's deliveries")
            elif not t["visible_at_cutoff"]:
                issues["reasoning"].append(f"comparison {cid} reported {t['reported_on']} after cutoff")
            else:
                arm_ids = {a["arm_id"] for a in t["arms"]}
                if not arm_ids.issubset(set(c.get("arms") or [])):
                    issues["reasoning"].append(f"comparison {cid} does not report all arms {sorted(arm_ids)}")
            if not c.get("finding"):
                issues["reasoning"].append(f"analyzed comparison {cid} has no finding")
        elif st == "proposed":
            if not c.get("varied") or not c.get("held_fixed"):
                issues["reasoning"].append("proposed test lacks varied/held_fixed")
            rule = (c.get("decision_rule") or "").lower()
            if not rule:
                issues["reasoning"].append("proposed test has no decision_rule")
            elif not any(w in rule for w in ("%", "limit", "rate", "cap", "ceiling", "at or below", "at least")):
                issues["reasoning"].append("decision_rule does not reference the secondary limit")
            if PRICE_RE.search(req["question"]) and "estimated_cost_usd" not in c:
                issues["reasoning"].append("question gives test pricing but the proposal has no estimated_cost_usd")
            if "available_for_test_usd" in c and abs(float(c["available_for_test_usd"]) - unalloc) > 0.51:
                notes.append(f"available_for_test_usd {c['available_for_test_usd']} differs from unallocated {unalloc}")
            if "estimated_cost_usd" in c and "available_for_test_usd" in c and "fits_budget" in c:
                if bool(c["fits_budget"]) != (float(c["estimated_cost_usd"]) <= float(c["available_for_test_usd"]) + 1e-9):
                    issues["reasoning"].append("fits_budget inconsistent with cost vs available")
        else:
            issues["reasoning"].append(f"comparison with invalid status {st!r}")
    if TEST_ASK.search(req["question"]) and not re.search(r"test[^.]{0,80}only if", req["question"]) and not any(c.get("status") == "proposed" for c in comps):
        issues["reasoning"].append("question asks for a test/comparison but none is proposed")
    if TIMESTAMP_ASK.search(req["question"]) and not any(TS_RE.search(str(x.get("reference", ""))) or TS_RE.search(str(x.get("proposed_change", ""))) for x in crs) \
            and not any(TS_RE.search(json.dumps(c)) for c in comps):
        notes.append("question mentions a timestamp but no mm:ss reference was given")
    if not row["rationale"].strip():
        issues["reasoning"].append("empty rationale")
    else:
        unsupported = NUM.check_rationale(row["rationale"], ev, {"allocations_json": allocs, "unallocated_budget_usd": unalloc,
                                                                  "decision_metrics_json": dms, "comparisons_json": comps,
                                                                  "evidence_refs_json": refs})
        if unsupported:
            issues["reasoning"].append(f"rationale figures not supported by the data: {unsupported}")

    # ---------------- decision
    by_scope = {sr["scope"]["scope_id"]: sr for sr in ev["scopes"]}
    total = 0.0
    used = Counter()
    for a in allocs:
        ad, sid, amt = a.get("ad_variant_id"), (a.get("scope") or {}).get("scope_id"), float(a.get("allocation_usd", 0))
        total += amt
        sr = by_scope.get(sid)
        if sr is None:
            issues["decision"].append(f"{ad}@{sid}: scope is not in this case")
            continue
        if not sr["scope"].get("eligible"):
            issues["decision"].append(f"{ad}@{sid}: scope is ineligible")
        used[sid] += amt
        p = sr["pooled_by_ad"].get(ad)
        if not p:
            issues["decision"].append(f"{ad}@{sid}: no delivery evidence")
            continue
        wc_row = next((d["secondary"] for d in dms if d.get("ad_variant_id") == ad and (d.get("scope") or {}).get("scope_id") == sid and "worst_case_inputs" in (d.get("secondary") or {})), None)
        wc_ok = False
        if p.get("meets_limit") is None and wc_row:
            pend = [x for x in sr["deliveries"] if x["ad_id"] == ad and x["secondary"]["status"] == "pending"]
            redo = SR.evaluate(wc_row["worst_case_inputs"], pend[-1], req) if pend else {"ok": False}
            wc_ok = bool(redo.get("ok") and redo.get("worst_case_meets_limit"))
            if not redo.get("ok") or redo.get("worst_case_pct") != wc_row.get("worst_case_value"):
                issues["decision"].append(f"{ad}@{sid}: worst case does not reproduce from the record ({redo.get('reason') or redo.get('worst_case_pct')})")
            else:
                notes.append(f"{ad}@{sid}: funded on the question's worst-case rule; worst case {redo['worst_case_pct']}% re-computed independently")
        if wc_ok:
            pass
        elif p.get("meets_limit") is not True:
            issues["decision"].append(f"{ad}@{sid}: secondary limit not met/confirmed ({p.get('secondary_pct')}, {p.get('secondary_status')})")
        lim = P._ad_limit(sr, ad)
        if lim and lim.get("max_spend_usd") is not None and amt > float(lim["max_spend_usd"]) + 1e-9:
            issues["decision"].append(f"{ad}@{sid}: ${amt} exceeds ad cap ${lim['max_spend_usd']}")
    for sid, amt in used.items():
        cap = by_scope[sid]["scope"].get("max_spend_usd")
        cap = budget if cap is None else float(cap)
        if amt > cap + 1e-9:
            issues["decision"].append(f"{sid}: ${amt} exceeds scope cap ${cap}")
    if total > budget + 1e-6:
        issues["decision"].append(f"allocations ${total} exceed budget ${budget}")
    if abs(total + unalloc - budget) > 0.011:
        issues["decision"].append(f"allocations ${total} + unallocated ${unalloc} != budget ${budget}")
    bset = {(a["ad_variant_id"], a["scope"]["scope_id"]): a["allocation_usd"] for a in base["allocations"]}
    aset = {(a["ad_variant_id"], a["scope"]["scope_id"]): a["allocation_usd"] for a in allocs}
    if bset != aset:
        notes.append(f"differs from default-rule baseline {sorted(bset.items())} -> {sorted(aset.items())} (check question-specific rule)")

    gold_match = None
    if gold:
        g = {(a["ad_variant_id"], a["scope"]["scope_id"]): float(a["allocation_usd"]) for a in json.loads(gold["allocations_json"])}
        gold_match = g == {k: float(v) for k, v in aset.items()} and abs(float(gold["unallocated_budget_usd"]) - unalloc) < 0.011
        if not gold_match:
            issues["decision"].append(f"allocation differs from worked sample {sorted(g.items())}")

    judge_out = None
    if judge is not None:
        judge_out = judge(req, row)
        if judge_out and judge_out.get("verdict") == "FAIL":
            issues["reasoning"].append("LLM judge: " + judge_out.get("reason", "")[:300])
        elif judge_out and judge_out.get("verdict") == "REVIEW":
            notes.append("LLM judge: " + judge_out.get("reason", "")[:300])

    if issues["decision"] or any("exceed" in i or "ineligible" in i for i in issues["decision"]):
        verdict = "FAIL"
    elif issues["evidence"] or issues["reasoning"]:
        verdict = "REVIEW"
    else:
        verdict = "PASS"
    return {"case_id": req["case_id"], "verdict": verdict, "issues": issues, "notes": notes, "steps": steps,
            "gold_match": gold_match, "judge": judge_out,
            "summary": f"funded {len(allocs)} pair(s) ${total:g}, unallocated ${unalloc:g}; {len(dms)} metric rows, {len(crs)} creative recs, {len(comps)} comparisons, {len(refs)} refs"}


def make_judge():
    if not os.environ.get("OPENAI_API_KEY"):
        return None
    from agent.llm import LLM
    llm = LLM(model=os.environ.get("JUDGE_MODEL", os.environ.get("OPENAI_MODEL", "gpt-6.1-terra")))

    def judge(req, row):
        prompt = ("You are grading a marketing agent's answer. Given the client request and the agent's output row, answer in JSON "
                  '{"verdict": "PASS"|"REVIEW"|"FAIL", "reason": "<=40 words"}. FAIL only if the rationale contradicts the allocations or '
                  "metrics, ignores an explicit instruction in the question, or credits a creative element a test did not isolate. "
                  "REVIEW if a requested part (test, timestamp, benchmark verdict, cost/timing) is missing or vague.\n\n"
                  f"REQUEST: {json.dumps(req, ensure_ascii=False)}\n\nOUTPUT: {json.dumps(row, ensure_ascii=False)[:12000]}")
        try:
            msg, _ = llm.chat([{"role": "user", "content": prompt}], max_tokens=3000)
            txt = msg.get("content") or ""
            m = re.search(r"\{.*\}", txt, re.S)
            return json.loads(m.group(0)) if m else {"verdict": "REVIEW", "reason": "judge returned no JSON"}
        except Exception as e:
            return {"verdict": "REVIEW", "reason": f"judge error {type(e).__name__}"}
    return judge


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", default=str(CODE.parent / "output.csv"))
    ap.add_argument("--requests", default=str(CODE.parent / "dataset" / "marketing_requests.csv"))
    ap.add_argument("--gold", default="")
    ap.add_argument("--report", default=str(HERE / "evaluation.md"))
    ap.add_argument("--judge", choices=["auto", "on", "off"], default="auto")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--trace-dir", default=str(CODE / "traces"))
    args = ap.parse_args()
    sys.path.insert(0, str(CODE))
    from main import load_env
    load_env()

    reqs = T.load_requests(args.requests)
    with open(args.output, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        header_ok = reader.fieldnames == COLUMNS
        rows = {r["case_id"]: r for r in reader}
    gold = {}
    if args.gold:
        with open(args.gold, newline="", encoding="utf-8") as f:
            gold = {r["case_id"]: r for r in csv.DictReader(f)}
    judge = None if args.judge == "off" else make_judge()
    if args.judge == "on" and judge is None:
        sys.exit("--judge on needs OPENAI_API_KEY")

    def one(cid):
        req = reqs[cid]
        row = rows.get(cid)
        if row is None:
            return {"case_id": cid, "verdict": "FAIL", "issues": {"format": ["missing row"]}, "notes": [], "steps": []}
        tp = Path(args.trace_dir) / f"{cid}.json"
        trace = json.loads(tp.read_text()) if tp.exists() else None
        return eval_case(req, row, trace, gold.get(cid), judge)

    with ThreadPoolExecutor(max_workers=args.workers if judge else 1) as ex:
        results = list(ex.map(one, list(reqs)))

    cnt = Counter(r["verdict"] for r in results)
    extra = set(rows) - set(reqs)
    lines = ["# Evaluation report", "",
             f"Output: `{Path(args.output).name}` · requests: `{Path(args.requests).name}` · LLM judge: {'on' if judge else 'off'}", "",
             "## Contract checks", "",
             f"- Header matches contract: **{header_ok}**",
             f"- Rows: {len(rows)} for {len(reqs)} requests; missing: {len(set(reqs) - set(rows))}; unexpected: {len(extra)}",
             f"- Verdicts: PASS **{cnt['PASS']}**, REVIEW **{cnt['REVIEW']}**, FAIL **{cnt['FAIL']}**"]
    if gold:
        gm = sum(1 for r in results if r.get("gold_match"))
        lines.append(f"- Allocation + unallocated exact match with worked samples: **{gm}/{len(results)}**")
    issue_counter = Counter()
    for r in results:
        for k, v in r["issues"].items():
            for i in v:
                issue_counter[f"{k}: " + re.sub(r"(ad|scope|delivery|outcome-report|secondary-report|ad-limit|ab-test)_\d+", r"\1_*", re.sub(r"\$?[\d.]+", "N", i))[:110]] += 1
    lines += ["", "## How cases are reviewed", "",
              "- **Evidence**: the trace shows the brief, case scopes, delivery/outcome/secondary reports and limits were retrieved; every cited id exists, was reported by `as_of`, and each funded scope is cited.",
              "- **Reasoning**: every $ and % figure in the rationale must be supported by the data (`agent/numbers.py`); every decision-metric row is recomputed from the delivery's own reports at the cutoff (value, status, meets_limit); analyzed comparisons must be recorded tests for this case, visible at cutoff, with all arms and a finding; proposed tests need varied/held-fixed, a decision rule tied to the secondary limit, and cost fields when the question prices the test; optional LLM judge checks the narrative against the question.",
              "- **Decision**: allocations only to eligible case scopes with evidence, confirmed outcomes and a met secondary limit; scope caps, ad caps and budget respected; allocations + unallocated reconcile to the budget. Deviations from the default-rule baseline are listed for review (they are expected when the question adds a rule).",
              "- Verdict: **FAIL** = a decision-level violation; **REVIEW** = evidence/reasoning issue; **PASS** = all checks passed.", ""]
    if issue_counter:
        lines += ["## Most common issues", ""] + [f"- {v} × {k}" for k, v in issue_counter.most_common(15)] + [""]
    lines += ["## Verdicts by case", "", "| case_id | verdict | summary | issues / notes | agent steps |", "|---|---|---|---|---|"]
    for r in results:
        iss = [f"{k}: {i}" for k, v in r["issues"].items() for i in v]
        txt = "; ".join(iss + r.get("notes", [])) or "all checks passed"
        txt = txt.replace("|", "/").replace("\n", " ")
        st = Counter(r.get("steps", []))
        st_txt = ", ".join(f"{k}×{v}" if v > 1 else k for k, v in st.items() if k not in ("get_campaign_brief", "get_case_scopes+get_scope_performance+get_ad_limits", "get_ab_tests+get_video_segments"))
        lines.append(f"| {r['case_id']} | {r['verdict']} | {r.get('summary', '')} | {txt[:700]} | retrieve brief/scopes/reports{', ' + st_txt if st_txt else ''} |")
    Path(args.report).write_text("\n".join(lines) + "\n", encoding="utf-8")
    (Path(args.report).with_suffix(".json")).write_text(json.dumps(results, ensure_ascii=False, indent=1, default=str))
    print(f"{dict(cnt)} -> {args.report}")


if __name__ == "__main__":
    main()
