"""Evidence-retrieval tools for the campaign agent.

Every tool reads only the supplied dataset and only evidence that was
reported on or before the request's ``as_of`` cutoff. Tools return plain
dicts so they can be exposed to the LLM through function calling and
logged verbatim in the agent trace.
"""
from __future__ import annotations

import csv
import json
import os
import sqlite3
from functools import lru_cache
from pathlib import Path

DATASET = Path(os.environ.get("CAMPAIGN_DATASET", Path(__file__).resolve().parents[2] / "dataset"))


def _q(db: str, sql: str, args=()):
    con = sqlite3.connect(DATASET / db)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(sql, args)]
    finally:
        con.close()


def _num(x):
    if x is None or x == "":
        return None
    try:
        f = float(x)
    except ValueError:
        return x
    return int(f) if f.is_integer() else f


def r2(x):
    return None if x is None else round(float(x), 2)


# --------------------------------------------------------------------------- requests / briefs

@lru_cache(maxsize=None)
def load_requests(path: str) -> dict:
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    out = {}
    for r in rows:
        r = dict(r)
        for k in ("budget_usd", "outcome_value_usd", "incentive_cost_usd", "secondary_limit_pct"):
            r[k] = _num(r.get(k))
        out[r["case_id"]] = r
    return out


def campaign_brand_slug(campaign_id: str) -> str | None:
    rows = _q("ads.sqlite", "select media_path, brand from ads where campaign_id=? and ad_source='campaign' and media_path!=''", (campaign_id,))
    for r in rows:
        parts = r["media_path"].split("/")
        if len(parts) >= 2:
            return parts[1]
    return None


def get_campaign_brief(campaign_id: str) -> dict:
    """Return the markdown brief for the campaign (goal, audience, outcome, budget, deadline)."""
    briefs = DATASET / "campaign_briefs"
    slug = campaign_brand_slug(campaign_id)
    candidates = [briefs / f"{slug}.md"] if slug else []
    candidates += sorted(briefs.glob("*.md"))
    for p in candidates:
        if p.exists():
            text = p.read_text(encoding="utf-8")
            if p.stem == slug or campaign_id in text:
                return {"campaign_id": campaign_id, "brief_file": f"campaign_briefs/{p.name}", "text": text}
    return {"campaign_id": campaign_id, "brief_file": None, "text": ""}


# --------------------------------------------------------------------------- scopes, ads, limits

def get_case_scopes(case_id: str) -> list[dict]:
    """Client scopes for this case with eligibility and the scope spend cap."""
    rows = _q("case_scopes.sqlite", "select * from case_scopes where case_id=? order by scope_id", (case_id,))
    return [{k: v for k, v in r.items() if v is not None} | {"max_spend_usd": r["max_spend_usd"]} for r in rows]


def get_ads(campaign_id: str) -> list[dict]:
    return _q("ads.sqlite", "select * from ads where campaign_id=? order by ad_source, ad_id", (campaign_id,))


@lru_cache(maxsize=None)
def _ads_by_id():
    return {r["ad_id"]: r for r in _q("ads.sqlite", "select * from ads")}


def get_ad(ad_id: str) -> dict | None:
    return _ads_by_id().get(ad_id)


def get_ad_limits(scope_id: str, as_of: str) -> list[dict]:
    """Ad-specific caps visible at the cutoff. The latest effective record per ad wins."""
    rows = _q(
        "ad_limits.sqlite",
        "select * from ad_limits where scope_id=? and reported_on<=? and effective_on<=? order by effective_on, reported_on, limit_id",
        (scope_id, as_of, as_of),
    )
    latest = {}
    for r in rows:
        latest[r["ad_id"]] = r
    future = _q(
        "ad_limits.sqlite",
        "select limit_id, ad_id, effective_on, reported_on, max_spend_usd from ad_limits where scope_id=? and (reported_on>? or effective_on>?)",
        (scope_id, as_of, as_of),
    )
    out = list(latest.values())
    for f in future:
        f["note"] = "not visible or not effective at cutoff; ignored"
    return out + [dict(f, ignored=True) for f in future]


# --------------------------------------------------------------------------- performance

def _latest_visible(reports: list[dict], as_of: str) -> tuple[dict | None, list[dict]]:
    vis = [r for r in reports if r["reported_on"] <= as_of]
    vis.sort(key=lambda r: (r["reported_on"], r["report_id"]))
    hidden = [r for r in reports if r["reported_on"] > as_of]
    return (vis[-1] if vis else None), hidden


def _is_operational(rep: dict) -> bool:
    d = (rep.get("measurement_definition") or "").lower()
    return any(w in d for w in ("operational dashboard", "dashboard export", "dashboard placeholder", "planning attribution"))


def _status_of(rep: dict | None, as_of: str, value_key: str):
    if rep is None:
        return "unavailable"
    if rep.get(value_key) is None:
        return "pending" if rep.get("settles_on") else "unavailable"
    return "confirmed"


def delivery_performance(delivery: dict, req: dict) -> dict:
    """Metrics for one delivery record at the cutoff."""
    as_of = req["as_of"]
    did = delivery["delivery_id"]
    outs = _q("outcome_reports.sqlite", "select * from outcome_reports where delivery_id=? order by reported_on, report_id", (did,))
    secs = _q("secondary_reports.sqlite", "select * from secondary_reports where delivery_id=? order by reported_on, report_id", (did,))

    succ = [o for o in outs if o["event"] == req["success_event"]]
    # An operational/dashboard export never replaces a signed or final count.
    signed = [o for o in succ if not _is_operational(o)]
    out_rep, out_hidden = _latest_visible(signed if signed else succ, as_of)
    _, out_hidden = _latest_visible(succ, as_of)
    out_status = _status_of(out_rep, as_of, "count")
    outcomes = out_rep["count"] if out_status == "confirmed" else None

    sec = [s for s in secs if s["metric"] == req["secondary_metric"]]
    sec_rep, sec_hidden = _latest_visible(sec, as_of)
    sec_status = _status_of(sec_rep, as_of, "numerator")
    sec_val = None
    if sec_status == "confirmed":
        if sec_rep["denominator"]:
            sec_val = r2(100.0 * sec_rep["numerator"] / sec_rep["denominator"])
        else:
            sec_status = "unavailable"

    spend = delivery["spend_usd"]
    cpo = None
    if outcomes:
        cpo = r2(spend / outcomes)

    op, lim = req.get("secondary_operator") or "<=", req.get("secondary_limit_pct")
    meets = None
    if sec_val is not None and lim is not None:
        meets = sec_val <= lim if op == "<=" else sec_val >= lim

    funnel = []
    other_outcome_like = []
    for o in outs:
        if o["reported_on"] > as_of:
            continue
        if o["event"] == req["success_event"]:
            continue
        item = {"report_id": o["report_id"], "event": o["event"], "count": o["count"], "reported_on": o["reported_on"]}
        if o.get("measurement_definition"):
            item["definition"] = o["measurement_definition"]
        (funnel if o["stage"] == "funnel" else other_outcome_like).append(item)

    return {
        "delivery_id": did,
        "ad_id": delivery["ad_id"],
        "scope_id": delivery["scope_id"],
        "delivery_date": delivery["delivery_date"],
        "impressions": delivery["impressions"],
        "clicks": delivery["clicks"],
        "ctr_pct": r2(100.0 * delivery["clicks"] / delivery["impressions"]) if delivery["impressions"] else None,
        "interactions": delivery["interactions"],
        "video_starts": delivery["video_starts"],
        "spend_usd": spend,
        "outcome": {
            "event": req["success_event"],
            "count": outcomes,
            "status": out_status,
            "report_id": out_rep["report_id"] if out_rep else None,
            "reported_on": out_rep["reported_on"] if out_rep else None,
            "settles_on": out_rep.get("settles_on") if out_rep else None,
            "definition": out_rep.get("measurement_definition") if out_rep else None,
            "superseded_reports": [o["report_id"] for o in succ if o["reported_on"] <= as_of and out_rep and o["report_id"] != out_rep["report_id"] and not _is_operational(o)],
            "operational_reports_not_counted": [{"report_id": o["report_id"], "count": o["count"], "reported_on": o["reported_on"], "definition": o.get("measurement_definition")} for o in succ if o["reported_on"] <= as_of and _is_operational(o)],
            "after_cutoff_reports": [{"report_id": o["report_id"], "reported_on": o["reported_on"]} for o in out_hidden],
        },
        "cost_per_outcome_usd": cpo,
        "secondary": {
            "metric": req["secondary_metric"],
            "numerator": sec_rep["numerator"] if sec_rep and sec_status == "confirmed" else None,
            "denominator": sec_rep["denominator"] if sec_rep else None,
            "value_pct": sec_val,
            "status": sec_status,
            "window_days": sec_rep["window_days"] if sec_rep else None,
            "report_id": sec_rep["report_id"] if sec_rep else None,
            "reported_on": sec_rep["reported_on"] if sec_rep else None,
            "settles_on": sec_rep.get("settles_on") if sec_rep else None,
            "operator": op,
            "limit_pct": lim,
            "meets_limit": meets,
            "after_cutoff_reports": [{"report_id": s["report_id"], "reported_on": s["reported_on"]} for s in sec_hidden],
        },
        "funnel_reports": funnel,
        "other_secondary_reports": [{k: x[k] for k in ("report_id", "metric", "numerator", "denominator", "window_days", "reported_on", "settles_on")}
                                    | {"value_pct": r2(100.0 * x["numerator"] / x["denominator"]) if x["numerator"] is not None and x["denominator"] else None}
                                    for x in secs if x["metric"] != req["secondary_metric"] and x["reported_on"] <= as_of],
        "other_outcome_reports": other_outcome_like,
        "delivered_after_cutoff": delivery["delivery_date"] > as_of,
    }


def get_scope_performance(scope_id: str, req: dict) -> list[dict]:
    """All delivery records of a scope with their cutoff-aware metrics."""
    dels = _q("delivery_report.sqlite", "select * from delivery_report where scope_id=? order by delivery_date, delivery_id", (scope_id,))
    return [delivery_performance(d, req) for d in dels]


def pool(deliveries: list[dict]) -> dict:
    """Combine several deliveries of the same ad and scope when all are settled."""
    if not deliveries:
        return {}
    if len(deliveries) == 1:
        d = deliveries[0]
        return {
            "spend_usd": d["spend_usd"],
            "outcomes": d["outcome"]["count"],
            "outcome_status": d["outcome"]["status"],
            "cost_per_outcome_usd": d["cost_per_outcome_usd"],
            "secondary_pct": d["secondary"]["value_pct"],
            "secondary_status": d["secondary"]["status"],
            "secondary_num": d["secondary"]["numerator"],
            "secondary_den": d["secondary"]["denominator"],
            "meets_limit": d["secondary"]["meets_limit"],
            "delivery_ids": [d["delivery_id"]],
        }
    spend = sum(d["spend_usd"] for d in deliveries)
    ost = {d["outcome"]["status"] for d in deliveries}
    sst = {d["secondary"]["status"] for d in deliveries}
    outcomes = sum(d["outcome"]["count"] for d in deliveries) if ost == {"confirmed"} else None
    num = sum(d["secondary"]["numerator"] for d in deliveries) if sst == {"confirmed"} else None
    den = sum((d["secondary"]["denominator"] or 0) for d in deliveries) if sst == {"confirmed"} else None
    sec = r2(100.0 * num / den) if den else None
    d0 = deliveries[0]["secondary"]
    meets = None
    if sec is not None and d0["limit_pct"] is not None:
        meets = sec <= d0["limit_pct"] if d0["operator"] == "<=" else sec >= d0["limit_pct"]
    return {
        "spend_usd": r2(spend),
        "outcomes": outcomes,
        "outcome_status": "confirmed" if outcomes is not None else ("pending" if "pending" in ost else "unavailable"),
        "cost_per_outcome_usd": r2(spend / outcomes) if outcomes else None,
        "secondary_pct": sec,
        "secondary_status": "confirmed" if sec is not None else ("pending" if "pending" in sst else "unavailable"),
        "secondary_num": num,
        "secondary_den": den,
        "meets_limit": meets,
        "delivery_ids": [d["delivery_id"] for d in deliveries],
    }


# --------------------------------------------------------------------------- comparisons & video

def get_ab_tests_for_deliveries(delivery_ids: list[str], as_of: str) -> list[dict]:
    if not delivery_ids:
        return []
    marks = ",".join("?" * len(delivery_ids))
    cids = {r["comparison_id"] for r in _q("ab_tests.sqlite", f"select comparison_id from ab_tests where delivery_id in ({marks})", tuple(delivery_ids))}
    out = []
    for cid in sorted(cids):
        rows = _q("ab_tests.sqlite", "select * from ab_tests where comparison_id=? order by arm_id, delivery_id", (cid,))
        out.append({
            "comparison_id": cid,
            "visible_at_cutoff": all(r["reported_on"] <= as_of for r in rows),
            "reported_on": max(r["reported_on"] for r in rows),
            "arms": rows,
        })
    return out


def get_video_segments(delivery_id: str, as_of: str) -> list[dict]:
    rows = _q(
        "video_segment_metrics.sqlite",
        "select * from video_segment_metrics where delivery_id=? and reported_on<=? order by segment_start_ms",
        (delivery_id, as_of),
    )
    for r in rows:
        r["window"] = f"{_ms(r['segment_start_ms'])}–{_ms(r['segment_end_ms'])}"
        r["retention_pct"] = r2(100.0 * r["playbacks_at_end"] / r["playbacks_at_start"]) if r["playbacks_at_start"] else None
    return rows


def _ms(ms: int) -> str:
    s = ms // 1000
    return f"{s // 60:02d}:{s % 60:02d}" + (f".{ms % 1000:03d}" if ms % 1000 else "")


# --------------------------------------------------------------------------- peers

def get_peer_benchmarks(campaign_id: str, req: dict) -> list[dict]:
    """Peer ads linked to this campaign and their delivery results (benchmark only)."""
    peers = [a for a in get_ads(campaign_id) if a["ad_source"] == "peer"]
    out = []
    for a in peers:
        dels = _q("delivery_report.sqlite", "select * from delivery_report where ad_id=? and delivery_date<=?", (a["ad_id"], req["as_of"]))
        perf = []
        for d in dels:
            sc = _q("case_scopes.sqlite", "select * from case_scopes where scope_id=?", (d["scope_id"],))
            p = delivery_performance(d, req)
            outs = _q("outcome_reports.sqlite", "select report_id, event, stage, count, reported_on, measurement_definition from outcome_reports where delivery_id=? and reported_on<=?", (d["delivery_id"], req["as_of"]))
            secs = _q("secondary_reports.sqlite", "select report_id, metric, numerator, denominator, window_days, reported_on from secondary_reports where delivery_id=? and reported_on<=?", (d["delivery_id"], req["as_of"]))
            perf.append({"delivery_id": d["delivery_id"], "scope": {k: v for k, v in (sc[0] if sc else {}).items() if v is not None},
                         "spend_usd": d["spend_usd"], "impressions": d["impressions"], "clicks": d["clicks"],
                         "reports": outs, "secondary_reports": secs})
        out.append({"ad": a, "deliveries": perf})
    return out


def media_abspath(media_path: str) -> Path | None:
    if not media_path:
        return None
    p = DATASET / media_path
    return p if p.exists() else None


def to_json(x) -> str:
    return json.dumps(x, ensure_ascii=False, default=str)
