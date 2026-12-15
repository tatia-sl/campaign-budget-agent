"""Deterministic check that the numbers written in a rationale are supported by the data.

The rationale is model-written, so it can drift from the computed plan ($5.98 in text vs
$5.97 in the metrics). This module collects every dollar amount and percentage that the
evidence pack and the final row support, adds the values derived from them that a reader
would expect (cost per outcome, rates, sums and differences of money, relative gaps), and
reports any $ or % figure in the text that matches none of them.
"""
from __future__ import annotations

import itertools
import re

from . import tools as T

MONEY_RE = re.compile(r"(?<![\w.])\$\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?")
PCT_RE = re.compile(r"(?<![\w.$])(\d+(?:\.\d+)?)\s?%")


def _walk_numbers(x, out: list):
    if isinstance(x, bool) or x is None:
        return
    if isinstance(x, (int, float)):
        out.append(float(x))
    elif isinstance(x, dict):
        for k, v in x.items():
            if k in ("delivery_id", "ad_id", "scope_id", "report_id", "limit_id", "comparison_id"):
                continue
            _walk_numbers(v, out)
    elif isinstance(x, (list, tuple)):
        for v in x:
            _walk_numbers(v, out)
    elif isinstance(x, str):
        if re.fullmatch(r"-?\d+(\.\d+)?", x.strip()):
            out.append(float(x))
            return
        for m in MONEY_RE.finditer(x):
            out.append(_money(m))
        for m in PCT_RE.finditer(x):
            out.append(float(m.group(1)))


def _money(m) -> float:
    return float(m.group(1).replace(",", "") + ("." + m.group(2) if m.group(2) else ""))


def supported_values(ev: dict, row: dict) -> tuple[set, set]:
    """Return (money, percent) sets of supported values, rounded to cents / 0.01 pp."""
    req = ev["request"]
    base: list[float] = []
    _walk_numbers({k: v for k, v in req.items() if k != "question"}, base)
    _walk_numbers(req.get("question", ""), base)
    _walk_numbers(ev["brief"].get("text", ""), base)
    for sr in ev["scopes"]:
        _walk_numbers(sr["scope"], base)
        _walk_numbers(sr["ad_limits"], base)
        for d in sr["deliveries"]:
            _walk_numbers({k: d[k] for k in ("impressions", "clicks", "ctr_pct", "interactions", "video_starts", "spend_usd", "cost_per_outcome_usd")}, base)
            _walk_numbers(d["outcome"], base)
            _walk_numbers(d["secondary"], base)
            _walk_numbers(d["funnel_reports"], base)
            _walk_numbers(d["other_outcome_reports"], base)
            _walk_numbers(d["other_secondary_reports"], base)
        _walk_numbers(sr["pooled_by_ad"], base)
    for segs in ev["video_segments"].values():
        _walk_numbers(segs, base)
    for k in ("allocations_json", "unallocated_budget_usd", "decision_metrics_json", "comparisons_json"):
        _walk_numbers(row.get(k), base)

    money = {round(v, 2) for v in base}
    pct = {round(v, 2) for v in base}
    # derived money: per-unit costs, sums/differences of the money that is actually decided
    decided = [float(a["allocation_usd"]) for a in row.get("allocations_json") or []]
    decided += [float(row.get("unallocated_budget_usd") or 0), float(req["budget_usd"])]
    for sr in ev["scopes"]:
        lim_caps = [l.get("max_spend_usd") for l in sr["ad_limits"] if l.get("max_spend_usd") is not None]
        decided += [float(c) for c in lim_caps]
        if sr["scope"].get("max_spend_usd") is not None:
            decided.append(float(sr["scope"]["max_spend_usd"]))
    for c in row.get("comparisons_json") or []:
        for k in ("estimated_cost_usd", "available_for_test_usd"):
            if isinstance(c.get(k), (int, float)):
                decided.append(float(c[k]))
    money |= {round(v, 2) for v in decided} | {0.0}
    for a, b in itertools.combinations(set(decided), 2):
        money.add(round(a + b, 2))
        money.add(round(abs(a - b), 2))
    money.add(round(sum(float(a["allocation_usd"]) for a in row.get("allocations_json") or []), 2))

    # candidate per-unit values stated in the request (contribution terms, incentives, fees)
    qnums = []
    _walk_numbers(req.get("question", ""), qnums)
    unit_vals = {v for v in qnums if 0 < v <= 500}
    for k in ("outcome_value_usd", "incentive_cost_usd"):
        if isinstance(req.get(k), (int, float)):
            unit_vals.add(float(req[k]))
    if isinstance(req.get("outcome_value_usd"), (int, float)):
        unit_vals.add(float(req["outcome_value_usd"]) - float(req.get("incentive_cost_usd") or 0))
    for a, b in itertools.combinations(sorted(unit_vals), 2):
        unit_vals.add(round(b - a, 2))
    spend_amounts = set(decided)

    costs = []
    for sr in ev["scopes"]:
        for d in sr["deliveries"]:
            o, s_ = d["outcome"].get("count"), d["secondary"]
            counts = [d["impressions"], d["clicks"], d["interactions"], d["video_starts"], o,
                      s_.get("numerator"), s_.get("denominator")]
            counts += [f.get("count") for f in d["funnel_reports"] + d["other_outcome_reports"]]
            counts += [x.get("numerator") for x in d["other_secondary_reports"]] + [x.get("denominator") for x in d["other_secondary_reports"]]
            counts = [c for c in counts if isinstance(c, (int, float))]
            for a, b in itertools.permutations(counts, 2):
                if b:
                    pct.add(round(100 * a / b, 2))
            for c in counts:
                if c:
                    money.add(round(d["spend_usd"] / c, 2))
            if o:
                costs.append((d["spend_usd"], o))
        for p_ in sr["pooled_by_ad"].values():
            if p_.get("outcomes") and p_.get("spend_usd"):
                costs.append((p_["spend_usd"], p_["outcomes"]))
            if p_.get("secondary_num") is not None and p_.get("secondary_den"):
                pct.add(round(100 * p_["secondary_num"] / p_["secondary_den"], 2))
    unit_costs = set()
    for spend, n in costs:
        c = spend / n
        unit_costs.add(c)
        money.add(round(c, 2))
        money.add(round(c, 3))
        for v in unit_vals:  # historical net value and margins
            money.add(round(v * n - spend, 2))
            money.add(round(v * n, 2))
            money.add(round(v - c, 2))
        for B in spend_amounts:  # projections at the booked amount
            if B > 0:
                units = B / c
                money.add(round(units, 2))
                pct.add(round(units, 2))
                for v in unit_vals:
                    money.add(round(units * v - B, 2))
                    money.add(round(units * v, 2))
    # projections summed over the plan's allocations
    by_pair = {(ad, sr["scope"]["scope_id"]): p_ for sr in ev["scopes"] for ad, p_ in sr["pooled_by_ad"].items()}
    tot_units, tot_net = 0.0, {v: 0.0 for v in unit_vals}
    for a in row.get("allocations_json") or []:
        p_ = by_pair.get((a["ad_variant_id"], a["scope"]["scope_id"]))
        if p_ and p_.get("outcomes") and p_.get("spend_usd"):
            u = float(a["allocation_usd"]) * p_["outcomes"] / p_["spend_usd"]
            tot_units += u
            for v in unit_vals:
                tot_net[v] += u * v - float(a["allocation_usd"])
    money.add(round(tot_units, 2))
    pct.add(round(tot_units, 2))
    money |= {round(x, 2) for x in tot_net.values()}

    # net contribution per dollar
    for spend, n in costs:
        for v in unit_vals:
            if spend:
                money.add(round((v * n - spend) / spend, 2))
                money.add(round(v * n / spend, 2))
    # ratios between numbers stated in the question and in limit notes (projected rates)
    plain = re.compile(r"(?<![\w.-])(\d+(?:\.\d+)?)(?![\w-])")
    texts = [req.get("question", "")] + [l.get("reason", "") or "" for sr in ev["scopes"] for l in sr["ad_limits"] + (sr.get("ad_limits_not_visible") or [])]
    stated = [float(m.group(1).replace(",", "")) for t in texts for m in plain.finditer(t)]
    stated = [v for v in stated if 0 < v < 100000]
    for a, b in itertools.combinations(set(stated), 2):
        money.add(round(a + b, 2))
    for a, b in itertools.permutations(set(stated), 2):
        if b and a <= b:
            pct.add(round(100 * a / b, 2))
    # peer benchmarks and reference deliveries the agent may quote (counts, rates, unit costs)
    others = []
    try:
        for p_ in T.get_peer_benchmarks(req["campaign_id"], req):
            for d in p_["deliveries"]:
                others.append(d)
    except Exception:
        pass
    ref_ids = set(re.findall(r"delivery_\d+", req.get("question", "") + " " + str(row.get("evidence_refs_json", ""))))
    for did in ref_ids:
        r_ = T._q("delivery_report.sqlite", "select * from delivery_report where delivery_id=?", (did,))
        if r_:
            d = r_[0]
            d["reports"] = T._q("outcome_reports.sqlite", "select count from outcome_reports where delivery_id=? and reported_on<=?", (did, req["as_of"]))
            d["secondary_reports"] = T._q("secondary_reports.sqlite", "select numerator, denominator from secondary_reports where delivery_id=? and reported_on<=?", (did, req["as_of"]))
            others.append(d)
    for d in others:
        counts = [d.get("impressions"), d.get("clicks"), d.get("interactions"), d.get("video_starts")]
        counts += [r.get("count") for r in d.get("reports", [])]
        counts += [r.get("numerator") for r in d.get("secondary_reports", [])] + [r.get("denominator") for r in d.get("secondary_reports", [])]
        counts = [c for c in counts if isinstance(c, (int, float))]
        _walk_numbers(counts, base)
        pct |= {round(c, 2) for c in counts}
        money.add(round(float(d.get("spend_usd") or 0), 2))
        for a, b in itertools.permutations(counts, 2):
            if b:
                pct.add(round(100 * a / b, 2))
        for c in counts:
            if c and d.get("spend_usd"):
                money.add(round(d["spend_usd"] / c, 2))
    # pooled across deliveries (naive sums a reader may quote)
    tot_spend = sum(d["spend_usd"] for sr in ev["scopes"] for d in sr["deliveries"])
    ds_all = [d for sr in ev["scopes"] for d in sr["deliveries"] if d["outcome"].get("count")]
    for ds in ([ds_all] if len(ds_all) <= 10 else [[d for d in sr["deliveries"] if d["outcome"].get("count")] for sr in ev["scopes"]]):
        for k in range(2, len(ds) + 1):
            for combo in itertools.combinations(ds, k):
                sp, n = sum(x["spend_usd"] for x in combo), sum(x["outcome"]["count"] for x in combo)
                money.add(round(sp / n, 2))
                money.add(round(sp, 2))
    money.add(round(tot_spend, 2))
    # one ad pooled across scopes (same ad, several markets)
    by_ad = {}
    for sr in ev["scopes"]:
        for d in sr["deliveries"]:
            by_ad.setdefault(d["ad_id"], {}).setdefault(sr["scope"].get("eligible"), []).append(d)
    for groups in by_ad.values():
        for ds in list(groups.values()) + [sum(groups.values(), [])]:
            sp = sum(x["spend_usd"] for x in ds)
            n = sum(x["outcome"].get("count") or 0 for x in ds)
            money.add(round(sp, 2))
            if n:
                money.add(round(sp / n, 2))
                pct.add(round(float(n), 2))
    # what-if headroom: k more failures (or successes) on the same denominator
    for sr in ev["scopes"]:
        for d in sr["deliveries"]:
            num, den = d["secondary"].get("numerator"), d["secondary"].get("denominator")
            if den:
                for k in range(1, 4):
                    if num is not None:
                        pct.add(round(100 * (num + k) / den, 2))
                        pct.add(round(100 * max(num - k, 0) / den, 2))
                    pct.add(round(100 * k / den, 2))
    for a, b in itertools.permutations(unit_costs, 2):
        pct.add(round(100 * (b - a) / a, 2))
        money.add(round(abs(a - b), 2))
    return money, pct


def _close(v: float, pool: set, decimals: int) -> bool:
    # A figure written with fewer decimals may be a rounding of a supported value.
    tol = 0.5 * 10 ** (-decimals) + 1e-9
    return any(abs(v - p) <= tol for p in pool)


def check_rationale(text: str, ev: dict, row: dict) -> list[str]:
    """Return the $ and % figures in ``text`` that no supported value explains."""
    money, pct = supported_values(ev, row)
    bad = []
    for m in MONEY_RE.finditer(text or ""):
        v = _money(m)
        dec = len(m.group(2)) if m.group(2) else 0
        if not _close(v, money, dec):
            bad.append(m.group(0).strip())
    for m in PCT_RE.finditer(text or ""):
        v = float(m.group(1))
        dec = len(m.group(1).split(".")[1]) if "." in m.group(1) else 0
        if not _close(v, pct, dec):
            bad.append(m.group(0).strip())
    return bad
