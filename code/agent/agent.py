"""Campaign-plan agent: evidence pack -> LLM with tools -> guardrails -> output row."""
from __future__ import annotations

import ast
import json
import math
import operator
import re
import time
import traceback
from pathlib import Path

from . import creative, numbers as NUM, planner as P, secondary_rules as SR, tools as T
from .prompts import SYSTEM_PROMPT, TOOLS

MAX_TURNS = 12
import os
TRACE_DIR = Path(os.environ.get("AGENT_TRACE_DIR", Path(__file__).resolve().parents[1] / "traces"))
ID_RE = re.compile(r"^(case|scope|delivery|outcome-report|secondary-report|ad-limit|ab-test|video-segment|ad|limit|campaign)_\d+$")


# --------------------------------------------------------------------------- evidence rendering

def compact_evidence(ev: dict) -> dict:
    req = ev["request"]
    scopes = []
    for sr in ev["scopes"]:
        s = sr["scope"]
        dels = []
        for d in sr["deliveries"]:
            o, sc = d["outcome"], d["secondary"]
            dels.append({k: v for k, v in {
                "delivery_id": d["delivery_id"], "ad_id": d["ad_id"], "date": d["delivery_date"],
                "impr": d["impressions"], "clicks": d["clicks"], "ctr_pct": d["ctr_pct"], "interactions": d["interactions"],
                "video_starts": d["video_starts"], "spend": d["spend_usd"],
                "outcome": {k: v for k, v in o.items() if v not in (None, [], "")},
                "cost_per_outcome": d["cost_per_outcome_usd"],
                "secondary": {k: v for k, v in sc.items() if v not in (None, [], "") and k not in ("metric", "operator", "limit_pct")},
                "funnel": d["funnel_reports"] or None,
                "other_outcome_events": d["other_outcome_reports"] or None,
                "other_secondary_metrics": d["other_secondary_reports"] or None,
                "delivered_after_cutoff": d["delivered_after_cutoff"] or None,
            }.items() if v is not None})
        scopes.append({
            "scope": {k: v for k, v in s.items() if k != "case_id"} | ({"max_spend_note": "NULL = no scope-level cap; ad-specific limits and the budget still apply"} if s.get("eligible") and s.get("max_spend_usd") is None else {}),
            "deliveries": dels,
            "pooled_by_ad": sr["pooled_by_ad"],
            "ad_limits_visible": sr["ad_limits"],
            "ad_limits_not_visible_at_cutoff": sr["ad_limits_not_visible"] or None,
        })
    ab = []
    for t in ev["ab_tests"]:
        ab.append({"comparison_id": t["comparison_id"], "visible_at_cutoff": t["visible_at_cutoff"], "reported_on": t["reported_on"],
                   "arms": [{k: a[k] for k in ("arm_id", "delivery_id", "assignment_method", "changed_element", "held_fixed", "reported_on")} for a in t["arms"]]})
    ads = {}
    for a in ev["ads"].values():
        mf = creative.media_files(a)
        ads[a["ad_id"]] = {"source": a["ad_source"], "brand": a["brand"], "copy": a["ad_copy"], "cta": a["cta"],
                           "media": a["media_path"] or None, "media_kind": mf["kind"],
                           "video_length_s": len(mf["frames"]) or None, "images": len(mf["images"]) or None}
    brief = ev["brief"]["text"]
    return {
        "request": req,
        "brief": {"file": ev["brief"]["brief_file"], "text": brief[:3500]},
        "scopes": scopes,
        "ab_tests": ab,
        "video_segments": {d: [{k: s[k] for k in ("segment_report_id", "window", "segment_start_ms", "segment_end_ms", "playbacks_at_start", "playbacks_at_end", "retention_pct", "cta_clicks", "reported_on")} for s in segs] for d, segs in ev["video_segments"].items()},
        "ads": ads,
    }


# --------------------------------------------------------------------------- tools

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos}
_FUN = {"round": round, "min": min, "max": max, "floor": math.floor, "ceil": math.ceil, "abs": abs, "sum": lambda *a: sum(a)}


def safe_calc(expr: str):
    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.operand))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FUN:
            return _FUN[n.func.id](*[ev(a) for a in n.args])
        if isinstance(n, (ast.Tuple, ast.List)):
            return [ev(e) for e in n.elts]
        raise ValueError("unsupported expression")
    return ev(ast.parse(expr, mode="eval"))


def lookup_record(rid: str, req: dict) -> dict:
    as_of = req["as_of"]
    table = {
        "delivery_": ("delivery_report.sqlite", "delivery_report", "delivery_id"),
        "outcome-report_": ("outcome_reports.sqlite", "outcome_reports", "report_id"),
        "secondary-report_": ("secondary_reports.sqlite", "secondary_reports", "report_id"),
        "ad-limit_": ("ad_limits.sqlite", "ad_limits", "limit_id"),
        "scope_": ("case_scopes.sqlite", "case_scopes", "scope_id"),
        "ab-test_": ("ab_tests.sqlite", "ab_tests", "comparison_id"),
        "video-segment_": ("video_segment_metrics.sqlite", "video_segment_metrics", "segment_report_id"),
        "ad_": ("ads.sqlite", "ads", "ad_id"),
    }
    for pre, (db, tab, col) in table.items():
        if rid.startswith(pre):
            rows = T._q(db, f"select * from {tab} where {col}=?", (rid,))
            if not rows:
                return {"error": f"{rid} not found"}
            if pre == "delivery_":
                d = rows[0]
                perf = T.delivery_performance(d, req)
                sc = T._q("case_scopes.sqlite", "select * from case_scopes where scope_id=?", (d["scope_id"],))
                outs = T._q("outcome_reports.sqlite", "select * from outcome_reports where delivery_id=? order by reported_on", (rid,))
                secs = T._q("secondary_reports.sqlite", "select * from secondary_reports where delivery_id=? order by reported_on", (rid,))
                ad = T.get_ad(d["ad_id"]) or {}
                return {"delivery": d, "scope": sc[0] if sc else None, "ad": {k: ad.get(k) for k in ("ad_id", "brand", "ad_source", "ad_copy", "cta", "media_path")},
                        "metrics_at_cutoff": perf,
                        "outcome_reports": [dict(o, visible_at_cutoff=o["reported_on"] <= as_of) for o in outs],
                        "secondary_reports": [dict(s, visible_at_cutoff=s["reported_on"] <= as_of) for s in secs],
                        "video_segments": T.get_video_segments(rid, as_of)}
            if pre == "ad-limit_" or pre.endswith("report_"):
                return {"record": rows[0], "visible_at_cutoff": rows[0].get("reported_on", "") <= as_of}
            return {"records": rows}
    return {"error": f"unknown id prefix for {rid}"}


def _reported_on(sid: str, req: dict):
    if sid.startswith(("outcome-report_", "secondary-report_", "ad-limit_")):
        r = lookup_record(sid, req)
        return (r.get("record") or {}).get("reported_on")
    if sid.startswith(("ab-test_", "video-segment_")):
        r = lookup_record(sid, req)
        recs = r.get("records") or []
        return max((x["reported_on"] for x in recs), default=None)
    return None


class CaseRunner:
    def __init__(self, req: dict, llm=None):
        self.req = req
        self.llm = llm
        self.ev = P.build_evidence(req)
        self.base = P.baseline_plan(self.ev)
        self.trace = {"case_id": req["case_id"], "steps": [], "started": time.strftime("%Y-%m-%dT%H:%M:%S")}
        self.last_recompute = None

    def log(self, kind, **kw):
        self.trace["steps"].append({"kind": kind, **kw})

    def run_tool(self, name, args):
        if name == "inspect_creative":
            return creative.inspect_creative(self.llm, args.get("ad_id", ""), args.get("focus", ""), args.get("start_s"), args.get("end_s"))
        if name == "zoom_creative":
            return creative.zoom_creative(self.llm, args.get("ad_id", ""), args.get("region") or {}, args.get("at_s"), args.get("image_index") or 1)
        if name == "lookup_record":
            return lookup_record(args.get("record_id", ""), self.req)
        if name == "get_peer_benchmarks":
            return T.get_peer_benchmarks(self.req["campaign_id"], self.req)
        if name == "recompute_allocation":
            excl = []
            for e in args.get("exclude") or []:
                excl.append(tuple(e.split("|")) if "|" in e else e)
            res = P.baseline_plan(self.ev, values=args.get("unit_values"), min_outcomes=args.get("min_outcomes"), exclude=excl,
                                  cap_overrides=args.get("cap_overrides"), shared_caps=args.get("shared_caps"),
                                  only_ads=args.get("only_ads"), budget_override=args.get("budget_override"))
            self.last_recompute = (args, res)
            return res
        if name == "check_worst_case":
            return self.worst_case(args)
        if name == "calculate":
            try:
                return {"result": safe_calc(args.get("expression", ""))}
            except Exception as e:
                return {"error": str(e)}
        return {"error": f"unknown tool {name}"}

    def worst_case(self, inputs: dict) -> dict:
        """Run the deterministic worst-case check for one (ad, scope) pair."""
        ad, sid = inputs.get("ad_variant_id"), inputs.get("scope_id")
        sr = next((x for x in self.ev["scopes"] if x["scope"]["scope_id"] == sid), None)
        if sr is None or not sr["scope"].get("eligible"):
            return {"ok": False, "reason": f"{sid} is not an eligible scope of this case"}
        pend = [d for d in sr["deliveries"] if d["ad_id"] == ad and d["secondary"]["status"] == "pending" and not d["delivered_after_cutoff"]]
        if not pend:
            return {"ok": False, "reason": f"no pending secondary record for {ad} in {sid}"}
        return SR.evaluate(inputs, pend[-1], self.req)

    # ------------------------------------------------------------------ main loop
    def run(self) -> dict:
        req = self.req
        self.log("tool", name="get_campaign_brief", args={"campaign_id": req["campaign_id"]}, result_summary=self.ev["brief"]["brief_file"])
        self.log("tool", name="get_case_scopes+get_scope_performance+get_ad_limits", args={"case_id": req["case_id"]},
                 result_summary=[f'{sr["scope"]["scope_id"]} eligible={sr["scope"].get("eligible")} cap={sr["scope"].get("max_spend_usd")} deliveries={len(sr["deliveries"])}' for sr in self.ev["scopes"]])
        self.log("tool", name="get_ab_tests+get_video_segments", result_summary={"ab_tests": [t["comparison_id"] for t in self.ev["ab_tests"]], "video_deliveries": list(self.ev["video_segments"])})
        self.log("baseline_plan", result=self.base)
        submitted = None
        if self.llm is not None:
            try:
                submitted = self._llm_loop()
            except Exception as e:
                self.log("error", error=f"{type(e).__name__}: {e}", tb=traceback.format_exc()[-2000:])
        if submitted is None:
            self.log("fallback", note="LLM unavailable or no submit_plan; using deterministic baseline and templated narrative")
            submitted = self._fallback_plan()
        return self.finalize(submitted)

    def _llm_loop(self):
        pack = compact_evidence(self.ev)
        user = ("Client request and evidence pack (JSON). All metrics are already restricted to the as_of cutoff.\n"
                + json.dumps(pack, ensure_ascii=False, default=str)
                + "\n\nDeterministic baseline plan (default rules, before any question-specific rule):\n"
                + json.dumps(self.base, ensure_ascii=False)
                + "\n\nAnswer the question in the request. Use tools as needed, then call submit_plan.")
        msgs = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}]
        for turn in range(MAX_TURNS):
            force = turn == MAX_TURNS - 1
            msg, usage = self.llm.chat(msgs, tools=TOOLS, tool_choice={"type": "function", "function": {"name": "submit_plan"}} if force else "auto", max_tokens=12000)
            self.log("llm", turn=turn, usage=usage, content=msg.get("content"), tool_calls=[{"name": t["function"]["name"], "arguments": t["function"]["arguments"][:4000]} for t in msg.get("tool_calls") or []])
            msgs.append(msg)
            calls = msg.get("tool_calls") or []
            if not calls:
                msgs.append({"role": "user", "content": "Call submit_plan now with the final plan."})
                continue
            final = None
            for c in calls:
                name = c["function"]["name"]
                try:
                    args = json.loads(c["function"]["arguments"] or "{}")
                except json.JSONDecodeError:
                    args = {}
                if name == "submit_plan":
                    final = args
                    res = {"ok": True}
                else:
                    res = self.run_tool(name, args)
                    self.log("tool", name=name, args=args, result=res)
                msgs.append({"role": "tool", "tool_call_id": c["id"], "content": json.dumps(res, ensure_ascii=False, default=str)[:20000]})
            if final is not None:
                self.log("submit_plan", plan=final)
                return final
        return None

    # ------------------------------------------------------------------ fallback narrative
    def _fallback_plan(self):
        dm = P.decision_metrics(self.ev)
        allocs = [{"ad_variant_id": a["ad_variant_id"], "scope_id": a["scope"]["scope_id"], "allocation_usd": a["allocation_usd"]} for a in self.base["allocations"]]
        comps = []
        for t in self.ev["ab_tests"]:
            if not t["visible_at_cutoff"]:
                continue
            arms = [a["arm_id"] for a in t["arms"]]
            comps.append({"status": "analyzed", "comparison_id": t["comparison_id"], "arms": sorted(set(arms)),
                          "varied": [t["arms"][0]["changed_element"][:200]], "held_fixed": [t["arms"][0]["held_fixed"][:200]],
                          "finding": "See decision metrics for each arm's delivery."})
        funded = ", ".join(f'{a["ad_variant_id"]} in {a["scope_id"]} (${a["allocation_usd"]})' for a in allocs) or "nothing"
        rat = (f"Fund {funded}; each funded pair has confirmed qualifying outcomes and a settled {self.req['secondary_metric']} "
               f"within the {self.req['secondary_operator']} {self.req['secondary_limit_pct']}% limit at the {self.req['as_of']} cutoff. "
               f"${self.base['unallocated_budget_usd']} stays unallocated because no other eligible pair is supported within its caps.")
        return {"allocations": allocs, "creative_recommendations": [], "comparisons": comps, "evidence_refs": [], "rationale": rat, "_dm": dm}

    # ------------------------------------------------------------------ rationale numbers
    def _verify_rationale(self, row: dict, attempts: int = 2) -> str:
        """Every $ and % figure in the rationale must be supported by the data (agent/numbers.py).
        Unsupported figures go back to the model for a rewrite; the plan itself never changes."""
        text = row["rationale"]
        bad = NUM.check_rationale(text, self.ev, row)
        self.log("rationale_check", attempt=0, unsupported=bad)
        if not bad or self.llm is None:
            return text
        facts = {
            "allocations": row["allocations_json"], "unallocated_budget_usd": row["unallocated_budget_usd"],
            "budget_usd": self.req["budget_usd"],
            "decision_metrics": [{"ad": d["ad_variant_id"], "scope": d["scope"]["scope_id"], "spend_usd": d.get("spend_usd"),
                                  "outcomes": d.get("qualifying_outcomes"), "primary": d["primary"].get("value"),
                                  "secondary_pct": d["secondary"].get("value")} for d in row["decision_metrics_json"]],
        }
        for i in range(1, attempts + 1):
            prompt = ("Rewrite this campaign-plan rationale. These figures are not supported by the data: "
                      + ", ".join(bad) + ". Use only figures that appear in the verified facts below (copy them exactly, "
                      "same rounding) or drop the figure. Do not change the decision, the amounts or the meaning. "
                      "At most 3 short sentences. Reply with JSON {\"rationale\": \"...\"} only.\n\n"
                      f"RATIONALE: {text}\n\nVERIFIED FACTS: {json.dumps(facts, ensure_ascii=False, default=str)}")
            try:
                msg, usage = self.llm.chat([{"role": "user", "content": prompt}], max_tokens=4000)
                m = re.search(r"\{.*\}", msg.get("content") or "", re.S)
                new = json.loads(m.group(0))["rationale"].strip() if m else ""
            except Exception as e:
                self.log("rationale_check", attempt=i, error=f"{type(e).__name__}: {e}")
                break
            new_bad = NUM.check_rationale(new, self.ev, row) if new else ["(empty)"]
            self.log("rationale_check", attempt=i, unsupported=new_bad, text=new)
            if new and not new_bad:
                return new.replace("\n", " ")
            if new:
                text, bad = new.replace("\n", " "), new_bad
        self.log("rationale_check", note="unsupported figures remain after repair", unsupported=bad)
        return text

    # ------------------------------------------------------------------ finalize
    def finalize(self, plan: dict) -> dict:
        req = self.req
        raw_allocs = []
        for a in plan.get("allocations") or []:
            sid = a.get("scope_id") or (a.get("scope") or {}).get("scope_id")
            raw_allocs.append({"ad_variant_id": a.get("ad_variant_id"), "scope": {"scope_id": sid}, "allocation_usd": a.get("allocation_usd")})
        wc_results = {}
        for inp in plan.get("worst_case_inputs") or []:
            if isinstance(inp, dict):
                res = self.worst_case(inp)
                wc_results[(inp.get("ad_variant_id"), inp.get("scope_id"))] = res
                self.log("worst_case_check", inputs=inp, result=res)
        allocs, unalloc, notes = P.enforce_guardrails(raw_allocs, self.ev, wc_results)
        if notes:
            self.log("guardrails", notes=notes)
        values = plan.get("unit_values") or None
        dm = P.decision_metrics(self.ev, values=values)
        extra = [x for x in (plan.get("extra_decision_metrics") or []) if isinstance(x, dict) and x.get("primary")]
        for x in extra:
            if isinstance(x.get("scope"), str):
                x["scope"] = {"scope_id": x["scope"]}
        dm = dm + extra
        for (ad, sid), res in wc_results.items():
            for d in dm:
                if d["ad_variant_id"] == ad and d["scope"]["scope_id"] == sid and d["secondary"]["status"] == "pending":
                    if res.get("ok"):
                        d["secondary"].update({
                            "best_case_value": res["best_case_pct"], "worst_case_value": res["worst_case_pct"],
                            "worst_case_meets_limit": res["worst_case_meets_limit"],
                            "max_additional_failures_tolerated": res["max_additional_failures_tolerated"],
                            "worst_case_source": "code (agent/secondary_rules.py)", "worst_case_inputs": res["inputs"]})
                    else:
                        d["secondary"]["worst_case_rejected"] = res.get("reason")

        refs = []
        seen = set()

        def add(sid, detail):
            if sid and sid not in seen:
                seen.add(sid)
                refs.append({"source_id": sid, "detail": detail})

        add(req["case_id"], f"{req['objective']} for {req['success_event']}; budget ${req['budget_usd']}; {req['secondary_metric']} {req['secondary_operator']} {req['secondary_limit_pct']}%; cutoff {req['as_of']}")
        for r in plan.get("evidence_refs") or []:
            sid = str(r.get("source_id", "")).strip()
            if ID_RE.match(sid) or sid.startswith("campaign_briefs/"):
                ro = _reported_on(sid, req)
                if ro and ro > req["as_of"]:
                    self.log("ref_dropped", source_id=sid, reason=f"reported {ro}, after cutoff")
                    continue
                add(sid, str(r.get("detail", ""))[:300])
        by_scope = {sr["scope"]["scope_id"]: sr for sr in self.ev["scopes"]}
        for a in allocs:
            sr = by_scope[a["scope"]["scope_id"]]
            s = sr["scope"]
            add(s["scope_id"], f"Eligible {s.get('region')} {s.get('platform')} {s.get('os')} placement; scope cap ${s.get('max_spend_usd')}")
            for d in sr["deliveries"]:
                if d["ad_id"] != a["ad_variant_id"] or d["delivered_after_cutoff"]:
                    continue
                add(d["delivery_id"], f"{d['ad_id']} ran {d['delivery_date']}: ${d['spend_usd']} spend, {d['impressions']} impressions, {d['clicks']} clicks")
                if d["outcome"]["report_id"]:
                    add(d["outcome"]["report_id"], f"{d['outcome']['count']} {req['success_event']} reported {d['outcome']['reported_on']}")
                if d["secondary"]["report_id"]:
                    sc = d["secondary"]
                    add(sc["report_id"], f"{sc['numerator']} of {sc['denominator']} over {sc['window_days']} days = {sc['value_pct']}% ({sc['status']})")
            for l in sr["ad_limits"]:
                if l["ad_id"] == a["ad_variant_id"]:
                    add(l["limit_id"], f"Ad cap ${l['max_spend_usd']} effective {l['effective_on']}: {l['reason'][:160]}")

        def clean_list(xs):
            return [x for x in (xs or []) if isinstance(x, dict)]

        comps = clean_list(plan.get("comparisons"))
        recorded = {t["comparison_id"]: t for t in self.ev["ab_tests"] if t["visible_at_cutoff"]}
        fixed = []
        for c in comps:
            if c.get("status") == "analyzed":
                t = recorded.get(c.get("comparison_id"))
                if t is None:
                    self.log("comparison_dropped", reason="analyzed comparison is not a recorded test visible at cutoff", comparison=c)
                    continue
                arm_ids = sorted({a["arm_id"] for a in t["arms"]})
                arms = c.get("arms") if isinstance(c.get("arms"), list) else []
                if not set(arm_ids).issubset({str(a) for a in arms}):
                    if arms:
                        c["arm_labels"] = [str(a) for a in arms]
                    c["arms"] = arm_ids
            elif c.get("status") != "proposed":
                continue
            fixed.append(c)
        comps = fixed
        for c in comps:
            for k in ("arms", "varied", "held_fixed"):
                v = c.get(k)
                if isinstance(v, str):
                    c[k] = [v]
                elif v is None:
                    c[k] = []
                else:
                    c[k] = [str(i) for i in v]
            if c.get("status") == "proposed":
                c["comparison_id"] = None
        row = {
            "case_id": req["case_id"],
            "allocations_json": allocs,
            "unallocated_budget_usd": unalloc,
            "decision_metrics_json": dm,
            "creative_recommendations_json": clean_list(plan.get("creative_recommendations")),
            "comparisons_json": comps,
            "evidence_refs_json": refs,
            "rationale": (plan.get("rationale") or "").strip().replace("\r", " ").replace("\n", " "),
        }
        row["rationale"] = self._verify_rationale(row)
        self.trace["final"] = row
        self.trace["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        TRACE_DIR.mkdir(parents=True, exist_ok=True)
        (TRACE_DIR / f"{req['case_id']}.json").write_text(json.dumps(self.trace, ensure_ascii=False, indent=1, default=str))
        return row
