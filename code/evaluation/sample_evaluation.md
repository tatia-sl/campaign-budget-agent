# Evaluation report

Output: `sample_run.csv` · requests: `sample_marketing_requests.csv` · LLM judge: on

## Contract checks

- Header matches contract: **True**
- Rows: 37 for 37 requests; missing: 0; unexpected: 0
- Verdicts: PASS **37**, REVIEW **0**, FAIL **0**
- Allocation + unallocated exact match with worked samples: **37/37**

## How cases are reviewed

- **Evidence**: the trace shows the brief, case scopes, delivery/outcome/secondary reports and limits were retrieved; every cited id exists, was reported by `as_of`, and each funded scope is cited.
- **Reasoning**: every decision-metric row is recomputed from the delivery's own reports at the cutoff (value, status, meets_limit); analyzed comparisons must be recorded tests for this case, visible at cutoff, with all arms and a finding; proposed tests need varied/held-fixed, a decision rule tied to the secondary limit, and cost fields when the question prices the test; optional LLM judge checks the narrative against the question.
- **Decision**: allocations only to eligible case scopes with evidence, confirmed outcomes and a met secondary limit; scope caps, ad caps and budget respected; allocations + unallocated reconcile to the budget. Deviations from the default-rule baseline are listed for review (they are expected when the question adds a rule).
- Verdict: **FAIL** = a decision-level violation; **REVIEW** = evidence/reasoning issue; **PASS** = all checks passed.

## Verdicts by case

| case_id | verdict | summary | issues / notes | agent steps |
|---|---|---|---|---|
| case_01 | PASS | funded 2 pair(s) $165, unallocated $15; 4 metric rows, 1 creative recs, 2 comparisons, 16 refs | all checks passed | retrieve brief/scopes/reports, inspect_creative |
| case_02 | PASS | funded 2 pair(s) $154, unallocated $17; 10 metric rows, 0 creative recs, 0 comparisons, 15 refs | all checks passed | retrieve brief/scopes/reports |
| case_03 | PASS | funded 1 pair(s) $73, unallocated $112; 11 metric rows, 0 creative recs, 0 comparisons, 10 refs | all checks passed | retrieve brief/scopes/reports |
| case_04 | PASS | funded 1 pair(s) $81, unallocated $84; 11 metric rows, 0 creative recs, 0 comparisons, 10 refs | all checks passed | retrieve brief/scopes/reports |
| case_05 | PASS | funded 2 pair(s) $161, unallocated $21; 12 metric rows, 0 creative recs, 0 comparisons, 13 refs | all checks passed | retrieve brief/scopes/reports |
| case_06 | PASS | funded 2 pair(s) $160, unallocated $0; 9 metric rows, 0 creative recs, 0 comparisons, 19 refs | all checks passed | retrieve brief/scopes/reports, calculate |
| case_07 | PASS | funded 2 pair(s) $143, unallocated $57; 8 metric rows, 0 creative recs, 0 comparisons, 13 refs | LLM judge: The combined count and failure rate are correct, but the output does not confirm that qualifying activity occurred within seven days of the ad click. | retrieve brief/scopes/reports |
| case_08 | PASS | funded 1 pair(s) $82, unallocated $49; 11 metric rows, 0 creative recs, 0 comparisons, 11 refs | all checks passed | retrieve brief/scopes/reports |
| case_09 | PASS | funded 2 pair(s) $164, unallocated $36; 8 metric rows, 2 creative recs, 0 comparisons, 16 refs | all checks passed | retrieve brief/scopes/reports, inspect_creative×2, recompute_allocation |
| case_10 | PASS | funded 2 pair(s) $177, unallocated $0; 8 metric rows, 1 creative recs, 0 comparisons, 11 refs | all checks passed | retrieve brief/scopes/reports, inspect_creative |
| case_11 | PASS | funded 2 pair(s) $144, unallocated $56; 8 metric rows, 0 creative recs, 0 comparisons, 17 refs | LLM judge: The output does not establish that credited downloads were the first confirmed delivery of the assigned guide after an eligible ad click. | retrieve brief/scopes/reports |
| case_12 | PASS | funded 2 pair(s) $125, unallocated $0; 10 metric rows, 0 creative recs, 0 comparisons, 15 refs | LLM judge: The reservation order and net contribution calculations are provided, but the answer does not state when to reserve before the shipping cutoff or address the December 18 decision deadline. | retrieve brief/scopes/reports |
| case_13 | PASS | funded 0 pair(s) $0, unallocated $200; 8 metric rows, 0 creative recs, 0 comparisons, 9 refs | all checks passed | retrieve brief/scopes/reports |
| case_14 | PASS | funded 2 pair(s) $157, unallocated $3; 10 metric rows, 0 creative recs, 0 comparisons, 14 refs | all checks passed | retrieve brief/scopes/reports |
| case_15 | PASS | funded 1 pair(s) $70, unallocated $101; 8 metric rows, 0 creative recs, 0 comparisons, 12 refs | all checks passed | retrieve brief/scopes/reports |
| case_16 | PASS | funded 3 pair(s) $164, unallocated $36; 8 metric rows, 0 creative recs, 0 comparisons, 19 refs | all checks passed | retrieve brief/scopes/reports |
| case_17 | PASS | funded 2 pair(s) $128, unallocated $0; 8 metric rows, 4 creative recs, 0 comparisons, 21 refs | LLM judge: The purchase counts are described as receipt-verified, but the output does not establish that they include only paid purchases or count at most one purchase per campaign code. | retrieve brief/scopes/reports, inspect_creative×4, lookup_record×3 |
| case_18 | PASS | funded 2 pair(s) $146, unallocated $54; 10 metric rows, 0 creative recs, 0 comparisons, 14 refs | LLM judge: The attendance rates and qualifying-drive counts are provided, but the output does not explicitly confirm one eligible business per attended appointment or that the drives were in the featured trim. | retrieve brief/scopes/reports |
| case_19 | PASS | funded 1 pair(s) $81, unallocated $101; 9 metric rows, 0 creative recs, 0 comparisons, 10 refs | all checks passed | retrieve brief/scopes/reports |
| case_20 | PASS | funded 2 pair(s) $168, unallocated $23; 12 metric rows, 0 creative recs, 0 comparisons, 17 refs | LLM judge: The delivered-order shares and bookings are supported, but the output does not establish that credited orders occurred after an ad click. | retrieve brief/scopes/reports |
| case_21 | PASS | funded 2 pair(s) $154, unallocated $0; 8 metric rows, 0 creative recs, 0 comparisons, 15 refs | all checks passed | retrieve brief/scopes/reports |
| case_22 | PASS | funded 2 pair(s) $156, unallocated $44; 10 metric rows, 0 creative recs, 0 comparisons, 13 refs | all checks passed | retrieve brief/scopes/reports |
| case_23 | PASS | funded 1 pair(s) $77, unallocated $60; 10 metric rows, 0 creative recs, 0 comparisons, 10 refs | all checks passed | retrieve brief/scopes/reports |
| case_24 | PASS | funded 2 pair(s) $177, unallocated $0; 8 metric rows, 0 creative recs, 0 comparisons, 14 refs | all checks passed | retrieve brief/scopes/reports |
| case_25 | PASS | funded 1 pair(s) $65, unallocated $106; 9 metric rows, 0 creative recs, 0 comparisons, 9 refs | all checks passed | retrieve brief/scopes/reports |
| case_26 | PASS | funded 3 pair(s) $162, unallocated $0; 8 metric rows, 0 creative recs, 0 comparisons, 20 refs | all checks passed | retrieve brief/scopes/reports |
| case_27 | PASS | funded 2 pair(s) $170, unallocated $27; 10 metric rows, 0 creative recs, 0 comparisons, 17 refs | LLM judge: The funded variants, net contributions, and reversal impacts are consistent. However, the output does not establish that the credited orders were paid and fulfilled for a featured Coastal Collection product. | retrieve brief/scopes/reports |
| case_28 | PASS | funded 2 pair(s) $154, unallocated $23; 10 metric rows, 0 creative recs, 0 comparisons, 13 refs | all checks passed | retrieve brief/scopes/reports |
| case_29 | PASS | funded 1 pair(s) $96, unallocated $49; 8 metric rows, 0 creative recs, 0 comparisons, 12 refs | LLM judge: The answer reports verified first-publish counts but does not clarify whether each eligible organization was counted only once. | retrieve brief/scopes/reports |
| case_30 | PASS | funded 2 pair(s) $152, unallocated $36; 8 metric rows, 2 creative recs, 2 comparisons, 18 refs | LLM judge: The market allocations and test rules are clear, but the output does not specify when to book before the October 24 deadline or whether the three-day tests and separately priced capacity fit that window. | retrieve brief/scopes/reports, inspect_creative×3 |
| case_31 | PASS | funded 2 pair(s) $151, unallocated $0; 8 metric rows, 0 creative recs, 0 comparisons, 13 refs | all checks passed | retrieve brief/scopes/reports |
| case_32 | PASS | funded 1 pair(s) $40, unallocated $0; 2 metric rows, 2 creative recs, 2 comparisons, 10 refs | all checks passed | retrieve brief/scopes/reports, inspect_creative×2 |
| case_33 | PASS | funded 1 pair(s) $50, unallocated $0; 1 metric rows, 1 creative recs, 1 comparisons, 9 refs | LLM judge: The allocation, peer comparison and proposed test are coherent, but the test has no stated timing or additional funding amount, making it unclear how it would run alongside the booking. | retrieve brief/scopes/reports, inspect_creative×2, get_peer_benchmarks, lookup_record×4 |
| case_34 | PASS | funded 0 pair(s) $0, unallocated $0; 1 metric rows, 1 creative recs, 1 comparisons, 6 refs | all checks passed | retrieve brief/scopes/reports, inspect_creative, calculate, lookup_record |
| case_35 | PASS | funded 1 pair(s) $50, unallocated $20; 2 metric rows, 0 creative recs, 0 comparisons, 8 refs | all checks passed | retrieve brief/scopes/reports |
| case_636 | PASS | funded 1 pair(s) $90, unallocated $60; 2 metric rows, 1 creative recs, 1 comparisons, 8 refs | LLM judge: The proposed test has no timing or booking schedule relative to the November 25 decision deadline. | retrieve brief/scopes/reports, inspect_creative |
| case_637 | PASS | funded 1 pair(s) $120, unallocated $30; 2 metric rows, 1 creative recs, 1 comparisons, 8 refs | all checks passed | retrieve brief/scopes/reports, inspect_creative×2 |
