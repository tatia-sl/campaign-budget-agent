"""Tests for the deterministic worst-case rule (python3 -m unittest discover -s code/tests).

Uses the real Stripe requests case_642 (0 misroutes among 98 adjudicated -> worst 2%, fund)
and case_643 (1 misroute -> worst 3%, drop). No API calls.
"""
import sys
import unittest
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))

from agent import secondary_rules as SR, tools as T  # noqa: E402
from agent.agent import CaseRunner  # noqa: E402

REQS = T.load_requests(str(CODE.parent / "dataset" / "marketing_requests.csv"))
SPANISH = {"case_642": ("ad_191", "scope_1462"), "case_643": None}


def spanish_pair(case_id):
    """Find the Spanish-arm pair whose secondary metric is pending."""
    r = CaseRunner(REQS[case_id], None)
    for sr in r.ev["scopes"]:
        for d in sr["deliveries"]:
            if d["secondary"]["status"] == "pending":
                return r, d["ad_id"], sr["scope"]["scope_id"]
    raise AssertionError("no pending pair")


def quotes_for(case_id):
    """The question sentences a careful reader would quote for the audit numbers."""
    q = REQS[case_id]["question"]
    sents = [x.strip() for x in q.split(". ")]
    return [x for x in sents if any(k in x for k in ("100-checkout", "adjudicated", "at most one", "denominator"))]


def inputs(ad, sid, adj, unres=2, per=1, case_id="case_642", **kw):
    d = {"ad_variant_id": ad, "scope_id": sid, "adjudicated_failures": adj, "unresolved": unres,
         "max_add_per_unresolved": per, "quotes": quotes_for(case_id)}
    d.update(kw)
    return d


def run_plan(r, ad, sid, wc_inputs, amount=100):
    plan = {"allocations": [{"ad_variant_id": ad, "scope_id": sid, "allocation_usd": amount}],
            "worst_case_inputs": wc_inputs, "creative_recommendations": [], "comparisons": [],
            "evidence_refs": [], "rationale": "test"}
    return r.finalize(plan)


class WorstCase(unittest.TestCase):
    def test_case_642_worst_case_meets_limit_is_funded(self):
        r, ad, sid = spanish_pair("case_642")
        res = r.worst_case(inputs(ad, sid, 0))
        self.assertTrue(res["ok"], res)
        self.assertEqual((res["best_case_pct"], res["worst_case_pct"]), (0.0, 2.0))
        self.assertEqual(res["max_additional_failures_tolerated"], 2)
        self.assertTrue(res["worst_case_meets_limit"])
        row = run_plan(r, ad, sid, [inputs(ad, sid, 0)])
        self.assertEqual(len(row["allocations_json"]), 1)
        sec = next(d["secondary"] for d in row["decision_metrics_json"] if d["ad_variant_id"] == ad)
        self.assertEqual(sec["worst_case_value"], 2.0)
        self.assertEqual(sec["worst_case_source"], "code (agent/secondary_rules.py)")

    def test_case_643_worst_case_breaks_limit_is_dropped(self):
        r, ad, sid = spanish_pair("case_643")
        res = r.worst_case(inputs(ad, sid, 1, case_id="case_643"))
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["worst_case_pct"], 3.0)
        self.assertFalse(res["worst_case_meets_limit"])
        self.assertEqual(res["max_additional_failures_tolerated"], 1)
        row = run_plan(r, ad, sid, [inputs(ad, sid, 1, case_id="case_643")])
        self.assertEqual(row["allocations_json"], [])
        self.assertEqual(row["unallocated_budget_usd"], REQS["case_643"]["budget_usd"])

    def test_model_cannot_understate_failures(self):
        # case_643's audit records 1 misroute; a model claiming 0 must be rejected, not funded
        r, ad, sid = spanish_pair("case_643")
        res = r.worst_case(inputs(ad, sid, 0, case_id="case_643"))
        self.assertFalse(res["ok"], res)
        self.assertEqual(run_plan(r, ad, sid, [inputs(ad, sid, 0, case_id="case_643")])["allocations_json"], [])

    def test_quote_must_be_verbatim(self):
        r, ad, sid = spanish_pair("case_643")
        fake = ["The audit handoff records 0 misroutes among the 98 adjudicated checkouts", "It covers a fixed 100-checkout cohort: 98 have been adjudicated and two are unresolved"]
        res = r.worst_case(inputs(ad, sid, 0, case_id="case_643", quotes=fake))
        self.assertFalse(res["ok"], res)
        self.assertIn("not found verbatim", res["reason"])

    def test_missing_quotes_rejected(self):
        r, ad, sid = spanish_pair("case_642")
        self.assertFalse(r.worst_case(inputs(ad, sid, 0, quotes=[]))["ok"])

    def test_invented_inputs_rejected(self):
        r, ad, sid = spanish_pair("case_642")
        res = r.worst_case(inputs(ad, sid, 0, unres=7))  # 7 unresolved is not in the question
        self.assertFalse(res["ok"])
        self.assertEqual(run_plan(r, ad, sid, [inputs(ad, sid, 0, unres=7)])["allocations_json"], [])

    def test_wrong_report_rejected(self):
        r, ad, sid = spanish_pair("case_642")
        res = r.worst_case(inputs(ad, sid, 0, report_id="secondary-report_2493"))
        self.assertFalse(res["ok"])

    def test_no_inputs_pending_pair_dropped(self):
        r, ad, sid = spanish_pair("case_642")
        self.assertEqual(run_plan(r, ad, sid, [])["allocations_json"], [])

    def test_rule_only_when_question_defines_it(self):
        req = dict(REQS["case_642"], question="Commit today's budget.")
        d = {"delivery_id": "x", "secondary": {"status": "pending", "report_id": "r", "denominator": 100, "metric": "m"}}
        self.assertFalse(SR.evaluate(inputs("a", "s", 0), d, req)["ok"])


if __name__ == "__main__":
    unittest.main()
