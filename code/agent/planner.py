"""Deterministic evidence pack + baseline plan + guardrails.

The LLM agent receives the evidence pack (gathered with the tools in
``tools.py``) and a baseline allocation. It may change the plan when the
question adds a rule (minimum outcomes, contribution terms, explicit
exclusions, etc.). ``enforce_guardrails`` then re-checks every
allocation against eligibility, caps and budget so the final CSV can't
breach hard constraints.
"""
from __future__ import annotations

from collections import defaultdict

from . import tools as T


def build_evidence(req: dict) -> dict:
    """Collect everything the agent may need for one case (all cutoff-aware)."""
    as_of = req["as_of"]
    scopes = T.get_case_scopes(req["case_id"])
    ads = {a["ad_id"]: a for a in T.get_ads(req["campaign_id"])}
    scope_rows = []
    all_dids = []
    for s in scopes:
        perf = T.get_scope_performance(s["scope_id"], req)
        lims = T.get_ad_limits(s["scope_id"], as_of)
        all_dids += [p["delivery_id"] for p in perf]
        by_ad = defaultdict(list)
        for p in perf:
            if not p["delivered_after_cutoff"]:
                by_ad[p["ad_id"]].append(p)
        pooled = {ad: T.pool(ps) for ad, ps in by_ad.items()}
        scope_rows.append({"scope": s, "deliveries": perf, "pooled_by_ad": pooled,
                           "ad_limits": [l for l in lims if not l.get("ignored")],
                           "ad_limits_not_visible": [l for l in lims if l.get("ignored")]})
    ab = T.get_ab_tests_for_deliveries(all_dids, as_of)
    videos = {}
    for sr in scope_rows:
        for p in sr["deliveries"]:
            segs = T.get_video_segments(p["delivery_id"], as_of)
            if segs:
                videos[p["delivery_id"]] = segs
    used_ads = {p["ad_id"] for sr in scope_rows for p in sr["deliveries"]}
    return {
        "request": req,
        "brief": T.get_campaign_brief(req["campaign_id"]),
        "scopes": scope_rows,
        "ads": {k: v for k, v in ads.items() if k in used_ads or v["ad_source"] == "peer"},
        "ab_tests": ab,
        "video_segments": videos,
    }


def scope_cap(scope: dict, budget: float) -> float:
    """NULL max_spend_usd on an eligible client scope = no scope-level cap (ad limits and budget still apply)."""
    v = scope.get("max_spend_usd")
    return float(budget) if v is None else float(v)


def _ad_limit(scope_row: dict, ad_id: str):
    for l in scope_row["ad_limits"]:
        if l["ad_id"] == ad_id:
            return l
    return None


def unit_value(req: dict, ad_id: str) -> float | None:
    """Per-outcome value for net_value objectives. Question text may override per ad (handled by the LLM)."""
    v = req.get("outcome_value_usd")
    inc = req.get("incentive_cost_usd") or 0
    if isinstance(v, (int, float)):
        return float(v) - float(inc)
    return None


def score(req: dict, pooled: dict, ad_id: str, values: dict | None = None):
    """Lower is better. Returns None when the candidate isn't fundable on evidence."""
    if pooled.get("outcome_status") != "confirmed" or not pooled.get("outcomes"):
        return None
    if pooled.get("meets_limit") is not True:
        return None
    obj = req["objective"]
    spend, n = pooled["spend_usd"], pooled["outcomes"]
    if obj == "net_value":
        v = (values or {}).get(ad_id, unit_value(req, ad_id))
        if v is None:
            return spend / n
        net_per_dollar = (v * n - spend) / spend
        if net_per_dollar <= 0:
            return None
        return -net_per_dollar
    if obj == "max_confirmed_outcomes":
        return -(n / spend)
    return spend / n


def baseline_plan(ev: dict, values: dict | None = None, min_outcomes: int | None = None, exclude=(),
                  cap_overrides: dict | None = None, shared_caps: list | None = None, only_ads=None,
                  budget_override: float | None = None) -> dict:
    """Greedy fill: every qualified (scope, ad) pair ranked by the objective,
    each funded up to min(ad cap, room left in scope, shared cap, budget left).

    cap_overrides: {"scope_id|ad_id": cap} or {"scope_id": cap} -- can only lower caps.
    shared_caps:   [{"ads": [...], "cap": X}] -- one cap shared by several ads.
    """
    req = ev["request"]
    budget = float(budget_override if budget_override is not None else req["budget_usd"])
    cap_overrides = cap_overrides or {}
    excl = set()
    for e in exclude or ():
        excl.add(tuple(e) if isinstance(e, (list, tuple)) else e)
    cands, room, why = [], {}, []
    for sr in ev["scopes"]:
        s = sr["scope"]
        sid = s["scope_id"]
        if not s.get("eligible"):
            continue
        if s.get("max_spend_usd") is not None and float(s["max_spend_usd"]) <= 0:
            why.append(f"{sid}: scope cap is 0")
            continue
        room[sid] = scope_cap(s, budget)
        if sid in cap_overrides:
            room[sid] = min(room[sid], float(cap_overrides[sid]))
        for ad_id, pooled in sr["pooled_by_ad"].items():
            if ad_id in excl or (sid, ad_id) in excl or (only_ads and ad_id not in only_ads):
                continue
            if min_outcomes and (pooled.get("outcomes") or 0) < min_outcomes:
                why.append(f"{ad_id}@{sid}: fewer than {min_outcomes} confirmed outcomes")
                continue
            sc = score(req, pooled, ad_id, values)
            if sc is None:
                why.append(f"{ad_id}@{sid}: not fundable (outcome {pooled.get('outcome_status')}, secondary {pooled.get('secondary_status')}, meets_limit={pooled.get('meets_limit')})")
                continue
            lim = _ad_limit(sr, ad_id)
            cap = room[sid]
            if lim is not None and lim.get("max_spend_usd") is not None:
                cap = min(cap, float(lim["max_spend_usd"]))
            if lim is not None and lim.get("remaining_capacity") == 0:
                cap = 0
            k = f"{sid}|{ad_id}"
            if k in cap_overrides:
                cap = min(cap, float(cap_overrides[k]))
            if cap > 0:
                cands.append({"score": sc, "ad_variant_id": ad_id, "scope_id": sid, "cap": cap})
            else:
                why.append(f"{ad_id}@{sid}: ad-level cap is 0")
    cands.sort(key=lambda c: (c["score"], c["scope_id"], c["ad_variant_id"]))
    shared = [{"ads": set(x.get("ads") or []), "left": float(x["cap"])} for x in (shared_caps or [])]
    left = budget
    allocs = []
    for c in cands:
        amt = min(c["cap"], room[c["scope_id"]], left)
        for sh in shared:
            if c["ad_variant_id"] in sh["ads"]:
                amt = min(amt, sh["left"])
        amt = float(int(amt + 1e-9))
        if amt <= 0:
            continue
        allocs.append({"ad_variant_id": c["ad_variant_id"], "scope": {"scope_id": c["scope_id"]}, "allocation_usd": _n(amt)})
        room[c["scope_id"]] -= amt
        left -= amt
        for sh in shared:
            if c["ad_variant_id"] in sh["ads"]:
                sh["left"] -= amt
    return {"allocations": allocs,
            "unallocated_budget_usd": _n(round(budget - sum(a["allocation_usd"] for a in allocs), 2)),
            "ranked_candidates": [{k: (round(v, 4) if isinstance(v, float) else v) for k, v in c.items()} for c in cands],
            "excluded": why}


def _n(x):
    x = round(float(x), 2)
    return int(x) if x.is_integer() else x


def decision_metrics(ev: dict, values: dict | None = None) -> list[dict]:
    req = ev["request"]
    obj = req["objective"]
    out = []
    for sr in ev["scopes"]:
        s = sr["scope"]
        if not s.get("eligible"):
            continue
        for ad_id, p in sr["pooled_by_ad"].items():
            if obj == "max_confirmed_outcomes":
                prim = {"name": "max_confirmed_outcomes", "value": p["outcomes"], "unit": "count"}
            elif obj == "net_value":
                v = (values or {}).get(ad_id, unit_value(req, ad_id))
                val = _n(v * p["outcomes"] - p["spend_usd"]) if (v is not None and p["outcomes"] is not None) else None
                prim = {"name": "net_value", "value": val, "unit": "USD"}
            else:
                prim = {"name": "cost_per_outcome", "value": p["cost_per_outcome_usd"], "unit": "USD"}
            if p["outcome_status"] == "confirmed" and prim["value"] is None:
                prim["status"] = "unavailable"
            else:
                prim["status"] = p["outcome_status"]
            out.append({
                "ad_variant_id": ad_id,
                "scope": {"scope_id": s["scope_id"]},
                "spend_usd": p["spend_usd"],
                "qualifying_outcomes": p["outcomes"],
                "primary": prim,
                "secondary": {
                    "name": req["secondary_metric"], "value": p["secondary_pct"], "unit": "percent",
                    "status": p["secondary_status"], "numerator": p["secondary_num"], "denominator": p["secondary_den"],
                    "operator": req["secondary_operator"],
                    "limit": req["secondary_limit_pct"], "meets_limit": p["meets_limit"],
                },
            })
    return out


def enforce_guardrails(plan_allocs: list[dict], ev: dict, worst_case: dict | None = None) -> tuple[list[dict], float, list[str]]:
    """Drop/trim any allocation that breaks eligibility, caps or the budget.

    worst_case: {(ad_id, scope_id): result of secondary_rules.evaluate}. A pair whose
    secondary metric is still pending is kept only when that code-computed result is
    valid and its worst case meets the limit; otherwise it is dropped.
    """
    req = ev["request"]
    worst_case = worst_case or {}
    budget = float(req["budget_usd"])
    by_scope = {sr["scope"]["scope_id"]: sr for sr in ev["scopes"]}
    notes, clean, scope_used = [], [], defaultdict(float)
    left = budget
    for a in plan_allocs or []:
        try:
            ad, sid, amt = a["ad_variant_id"], a["scope"]["scope_id"], float(a["allocation_usd"])
        except (KeyError, TypeError, ValueError):
            notes.append(f"dropped malformed allocation {a}")
            continue
        sr = by_scope.get(sid)
        if sr is None or not sr["scope"].get("eligible"):
            notes.append(f"dropped {ad}@{sid}: scope not eligible for this case")
            continue
        if ad not in sr["pooled_by_ad"]:
            notes.append(f"dropped {ad}@{sid}: no delivery evidence for this ad in scope")
            continue
        pooled = sr["pooled_by_ad"][ad]
        if pooled.get("outcome_status") != "confirmed" or not pooled.get("outcomes"):
            notes.append(f"dropped {ad}@{sid}: qualifying outcome not confirmed (>0) at cutoff")
            continue
        if pooled.get("meets_limit") is not True:
            wc = worst_case.get((ad, sid))
            if pooled.get("meets_limit") is None and wc and wc.get("ok") and wc.get("worst_case_meets_limit"):
                notes.append(f"kept {ad}@{sid}: code-computed worst case {wc['worst_case_pct']}% meets the {wc['operator']} {wc['limit_pct']}% limit")
            elif wc and wc.get("ok"):
                notes.append(f"dropped {ad}@{sid}: code-computed worst case {wc['worst_case_pct']}% breaks the {wc['operator']} {wc['limit_pct']}% limit")
                continue
            elif wc:
                notes.append(f"dropped {ad}@{sid}: worst-case inputs rejected ({wc.get('reason')})")
                continue
            else:
                notes.append(f"dropped {ad}@{sid}: secondary limit not confirmed as met (meets_limit={pooled.get('meets_limit')})")
                continue
        cap = scope_cap(sr["scope"], budget) - scope_used[sid]
        lim = _ad_limit(sr, ad)
        if lim is not None and lim.get("max_spend_usd") is not None:
            cap = min(cap, float(lim["max_spend_usd"]))
        if lim is not None and lim.get("remaining_capacity") == 0:
            cap = 0
        new = max(0.0, min(amt, cap, left))
        if new < amt:
            notes.append(f"trimmed {ad}@{sid} from {amt} to {new} (caps/budget)")
        if new <= 0:
            continue
        new = _n(new)
        clean.append({"ad_variant_id": ad, "scope": {"scope_id": sid}, "allocation_usd": new})
        scope_used[sid] += new
        left -= new
    return clean, _n(round(budget - sum(c["allocation_usd"] for c in clean), 2)), notes
