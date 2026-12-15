"""Deterministic worst-case check for an unsettled secondary metric.

Some requests define a worst-case rule for an audit that hasn't settled, e.g.
"98 of 100 checkouts are adjudicated with 0 misroutes; each of the 2 unresolved
checkouts can add at most one misroute; the denominator stays 100; require the
worst-case rate to be at or below 2%".

The LLM only *extracts* the audit inputs from the question. This module:
  1. checks the inputs against the pending secondary record (same delivery,
     same metric, same denominator) and against the question text;
  2. computes best case, worst case and headroom itself;
  3. returns the verdict that the guardrails use.
The model's own arithmetic is never used for the funding decision.
"""
from __future__ import annotations

import math
import re

_WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
          "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}


def question_defines_worst_case(question: str) -> bool:
    q = (question or "").lower()
    return "worst-case" in q or "worst case" in q


def _numbers_in(text: str) -> set[int]:
    t = (text or "").lower()
    nums = {int(n) for n in re.findall(r"(?<![\d.])\d+(?![\d.])", t)}
    nums |= {v for w, v in _WORDS.items() if re.search(rf"\b{w}\b", t)}
    return nums


def evaluate(inputs: dict, delivery_perf: dict, req: dict) -> dict:
    """Validate extracted audit inputs and compute the worst case in code.

    inputs: {adjudicated_failures, unresolved, max_add_per_unresolved, quotes: [verbatim question
             sentences that state these numbers and the fixed denominator], report_id?}
    delivery_perf: tools.delivery_performance(...) for the pair's delivery.
    Returns a dict with ok (bool), reason, best/worst/headroom and meets_limit.
    """
    out = {"ok": False, "source": "code", "inputs": dict(inputs)}
    if not question_defines_worst_case(req.get("question", "")):
        return out | {"reason": "the question does not define a worst-case rule"}
    sec = delivery_perf["secondary"]
    if sec["status"] != "pending":
        return out | {"reason": f"secondary metric is {sec['status']}, not pending; worst-case rule not needed"}
    rid = inputs.get("report_id")
    if rid and rid != sec["report_id"]:
        return out | {"reason": f"report {rid} is not the pending {sec['metric']} record {sec['report_id']} of {delivery_perf['delivery_id']}"}
    den = sec.get("denominator")
    if not den:
        return out | {"reason": "pending record has no fixed denominator"}
    try:
        adj = int(inputs["adjudicated_failures"])
        unres = int(inputs["unresolved"])
        per = int(inputs.get("max_add_per_unresolved", 1))
    except (KeyError, TypeError, ValueError):
        return out | {"reason": "missing or non-integer audit inputs"}
    if min(adj, unres, per) < 0:
        return out | {"reason": "negative audit inputs"}
    if adj + unres > den:
        return out | {"reason": f"failures plus unresolved ({adj}+{unres}) exceed the record denominator {den}"}
    # Provenance: every input must appear in a verbatim quote from the question.
    question = req.get("question", "")
    quotes = inputs.get("quotes") or []
    if isinstance(quotes, str):
        quotes = [quotes]
    norm = lambda t: re.sub(r"\s+", " ", (t or "").strip().lower())
    nq = norm(question)
    quotes = [q for q in quotes if isinstance(q, str) and len(q.strip()) >= 8]
    if not quotes:
        return out | {"reason": "no verbatim quotes from the question were given for the audit inputs"}
    bad = [q for q in quotes if norm(q) not in nq]
    if bad:
        return out | {"reason": f"quote not found verbatim in the question: {bad[0][:80]!r}"}
    quoted = set()
    for q in quotes:
        quoted |= _numbers_in(q)
    missing = [n for n, v in (("adjudicated_failures", adj), ("unresolved", unres), ("max_add_per_unresolved", per), ("denominator", den)) if v not in quoted]
    if missing:
        return out | {"reason": f"inputs not supported by the quoted question text: {missing}"}

    lim, op = req.get("secondary_limit_pct"), req.get("secondary_operator") or "<="
    best = round(100.0 * adj / den, 2)
    worst = round(100.0 * (adj + unres * per) / den, 2)
    if op == "<=":
        meets = worst <= lim + 1e-9
        allowed_total = math.floor(lim * den / 100.0 + 1e-9)
        headroom = allowed_total - adj  # extra failures the option can still absorb
    else:  # ">=" success-rate style: worst case is the lowest success rate
        best, worst = round(100.0 * (den - adj) / den, 2), round(100.0 * (den - adj - unres * per) / den, 2)
        meets = worst >= lim - 1e-9
        allowed_total = math.floor(den - lim * den / 100.0 + 1e-9)
        headroom = allowed_total - adj
    return out | {
        "ok": True, "reason": "computed in code from the pending record and the question's audit terms",
        "report_id": sec["report_id"], "delivery_id": delivery_perf["delivery_id"], "denominator": den,
        "best_case_pct": best, "worst_case_pct": worst, "limit_pct": lim, "operator": op,
        "max_additional_failures_tolerated": headroom, "worst_case_meets_limit": meets,
    }
