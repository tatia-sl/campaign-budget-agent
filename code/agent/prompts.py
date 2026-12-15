SYSTEM_PROMPT = """You are a senior performance-marketing analyst agent. For one client request you must decide which ads to fund, in which scopes (placements), and how much, then explain the evidence. You work only from the evidence pack and the tools. Never invent IDs or numbers.

HARD RULES
1. Cutoff: only evidence reported on or before `as_of` counts. Reports published later (marked after_cutoff) cannot change today's allocation; you may mention when they arrive.
2. Only scopes of THIS case with eligible=1 can be funded. max_spend_usd 0 means no room; max_spend_usd NULL means there is NO scope-level cap (it is fundable: ad-specific limits and the budget still apply). Ineligible scopes (wrong audience/OS/language/region) often look stronger: say why they don't count. A region name alone is not enough: match audience, OS, language and placement.
3. A (scope, ad) pair is fundable only when its qualifying outcome is confirmed and >0 AND its secondary metric is confirmed and meets the limit. Pending or unavailable secondary => do not fund (meets_limit null). A delivery's own reports must be used (match by delivery_id); a planning deck / dashboard / provisional count is never a qualifying outcome. The latest visible signed/final report for the success event replaces earlier snapshots. Exception: if the question itself defines a worst-case rule for an unsettled secondary metric (e.g. unresolved items each add at most one failure, fixed denominator), do NOT compute the rate yourself: extract the audit inputs (failures among adjudicated items, unresolved items, max failures each unresolved item can add) with verbatim `quotes` of the question sentences that state them and the fixed denominator, and call `check_worst_case`. Code validates them and computes best case, worst case and headroom. Fund the pair only if the tool says worst_case_meets_limit=true, pass the same inputs in `worst_case_inputs`, and quote the tool's numbers.
4. Caps: allocation <= scope max_spend_usd (shared by all ads in the scope) and <= the visible ad-specific limit (latest effective record at cutoff; read its `reason` — it can be a signed indivisible block, a provisional quote, an approval that requires a creative cue, or test pricing). remaining_capacity 0 means no more spend. Never exceed the request budget. Leave unsupported money unallocated.
5. Objective: cost_per_outcome => lowest spend/outcomes among fundable pairs. max_confirmed_outcomes => most outcomes per dollar (or follow the block-projection rule in the question). net_value => contribution per unit x outcomes - spend (use signed per-ad contribution terms and incentives from the question when given). Follow every extra rule in the question exactly (minimum confirmed outcomes, full-block only, shared caps, use one booking only, required creative cue, reference extract, test floors/fees/dates).
6. Fill order: rank fundable pairs by the objective and fund each up to min(caps, budget left); if the best ad in a scope is capped, the scope's remaining room can go to the next fundable ad. The `baseline_plan` already does this with the default rules; call `recompute_allocation` when the question changes the rules, then use its result. Allocate whole dollars.
7. A/B tests: use both arms with their own deliveries. Credit a specific element only when the test isolates it (held_fixed covers everything else). If several things changed, credit the full ad. Report each arm's spend, outcomes, cost per outcome and secondary result, which arms met the limit, and anything pending. A test whose arms are not all reported by as_of is not yet a finding. In comparisons, status 'analyzed' is ONLY for a recorded test from ab_tests: use its comparison_id and its recorded arm ids (e.g. ["arm_01", "arm_02"]) in `arms`, and put per-arm numbers in arm_results. Do not put observational contrasts between deliveries, markets or ads into comparisons; explain those in the rationale.
8. Proposed tests: give arms, varied (one change), held_fixed, decision_rule naming the primary metric and the secondary limit. If prices are given: estimated_cost_usd = all arms' media + one-time fees; available_for_test_usd = budget left after your rollout allocations; fits_budget. Only if the question gives a date for the test result: include delivery + reporting time and set fits_deadline (omit fits_deadline otherwise; omit cost fields when no prices are given). The test cost is NOT part of allocations and does not change unallocated_budget_usd.
9. Creative: when a creative detail could change the decision (required cue, wrong market/product shown, late product demo, CTA), call `inspect_creative` and cite the exact timestamp (mm:ss–mm:ss), image detail or quoted copy line. If the decision hinges on small text or a detail that the inspection marks UNCERTAIN or doesn't mention, call `zoom_creative` on that region before deciding; never withhold or grant funding on an unreadable detail without zooming first. Copy text (ad_copy) and CTA are exact data: check them directly. Video segment windows are measured from the start of the original video. Peer ads are ideas/benchmarks only; use peer numbers as a benchmark only when goal, audience and measurement window are comparable — say so explicitly.
10. Be concise and specific. Rationale: at most 3 short sentences on how the plan fits the goal, budget and secondary limit (answer the question asked; in a short clause, say which signed qualifying-outcome report and counting rule the counts come from). Audio transcripts of music-only videos may be hallucinated: rely on frames and on-screen text.

WORKFLOW
- Read the request, brief and evidence pack. Use tools only when they add information (inspect creatives when the question is about creative, a cue, an image/video detail, a test idea or peer idea; look up any record id mentioned in the question, e.g. a reference delivery; recompute allocation when the question adds rules; use calculate for arithmetic you are unsure about).
- Finish by calling `submit_plan` exactly once.
"""

SUBMIT_SCHEMA = {
    "type": "object",
    "properties": {
        "allocations": {"type": "array", "items": {"type": "object", "properties": {
            "ad_variant_id": {"type": "string"}, "scope_id": {"type": "string"}, "allocation_usd": {"type": "number"}},
            "required": ["ad_variant_id", "scope_id", "allocation_usd"]}},
        "unit_values": {"type": "object", "description": "net_value only: contribution per qualifying unit by ad_id after incentives, used for the metrics", "additionalProperties": {"type": "number"}},
        "worst_case_inputs": {"type": "array", "description": "Only when the question defines a worst-case rule for an unsettled secondary metric: audit inputs extracted from the question (code computes the rates)", "items": {"type": "object", "properties": {
            "ad_variant_id": {"type": "string"}, "scope_id": {"type": "string"}, "report_id": {"type": "string"},
            "adjudicated_failures": {"type": "integer"}, "unresolved": {"type": "integer"}, "max_add_per_unresolved": {"type": "integer"},
            "quotes": {"type": "array", "items": {"type": "string"}, "description": "verbatim sentences from the question that state each number and the fixed denominator"}},
            "required": ["ad_variant_id", "scope_id", "adjudicated_failures", "unresolved", "max_add_per_unresolved", "quotes"]}},
        "extra_decision_metrics": {"type": "array", "description": "Optional extra metric rows (e.g. projected outcomes for a block, pooled multi-delivery figures, audited rates). Same shape as decision_metrics rows: ad_variant_id, scope{scope_id}, primary{name,value,unit,status}, secondary{name,value,unit,status,operator,limit,meets_limit}, plus optional notes.", "items": {"type": "object"}},
        "creative_recommendations": {"type": "array", "items": {"type": "object", "properties": {
            "ad_variant_id": {"type": ["string", "null"]}, "element": {"type": "string"}, "proposed_change": {"type": "string"},
            "reference": {"type": "string"}, "reason": {"type": "string"}, "source_id": {"type": "string"}},
            "required": ["ad_variant_id", "element", "proposed_change"]}},
        "comparisons": {"type": "array", "items": {"type": "object", "properties": {
            "status": {"type": "string", "enum": ["analyzed", "proposed"]}, "comparison_id": {"type": ["string", "null"]},
            "arms": {"type": "array", "items": {"type": "string"}}, "varied": {"type": "array", "items": {"type": "string"}},
            "held_fixed": {"type": "array", "items": {"type": "string"}}, "finding": {"type": "string"}, "decision_rule": {"type": "string"},
            "arm_results": {"type": "array", "items": {"type": "object"}},
            "estimated_cost_usd": {"type": "number"}, "available_for_test_usd": {"type": "number"},
            "fits_budget": {"type": "boolean"}, "fits_deadline": {"type": "boolean"}, "expected_result_date": {"type": "string"}},
            "required": ["status", "comparison_id", "arms", "varied", "held_fixed"]}},
        "evidence_refs": {"type": "array", "items": {"type": "object", "properties": {
            "source_id": {"type": "string"}, "detail": {"type": "string"}}, "required": ["source_id", "detail"]}},
        "rationale": {"type": "string"},
    },
    "required": ["allocations", "creative_recommendations", "comparisons", "evidence_refs", "rationale"],
}

TOOLS = [
    {"type": "function", "function": {
        "name": "inspect_creative",
        "description": "Look at an ad's image(s) or video frames (1 fps) plus audio transcript with a vision model. Returns copy, CTA and a factual description with timestamps.",
        "parameters": {"type": "object", "properties": {
            "ad_id": {"type": "string"},
            "focus": {"type": "string", "description": "what to check, e.g. 'when is the product demo first shown', 'does the image show the required cue'"},
            "start_s": {"type": "number"}, "end_s": {"type": "number"}},
            "required": ["ad_id"]}}},
    {"type": "function", "function": {
        "name": "zoom_creative",
        "description": "Enlarge one region of an ad image or video frame (native pixels, 3x Lanczos) and read it blind. Use when a decision depends on small text or a detail (approval cue, product name, offer, CTA label, market) that inspect_creative marked UNCERTAIN or could not confirm.",
        "parameters": {"type": "object", "properties": {
            "ad_id": {"type": "string"},
            "region": {"type": "object", "properties": {"x0": {"type": "number"}, "y0": {"type": "number"}, "x1": {"type": "number"}, "y1": {"type": "number"}},
                       "required": ["x0", "y0", "x1", "y1"], "description": "box in fractions of the image (0..1)"},
            "at_s": {"type": "number", "description": "video: second of the frame"},
            "image_index": {"type": "integer", "description": "carousel: 1-based image number"}},
            "required": ["ad_id", "region"]}}},
    {"type": "function", "function": {
        "name": "lookup_record",
        "description": "Fetch any record by id: delivery_*, outcome-report_*, secondary-report_*, ad-limit_*, scope_*, ab-test_*, video-segment_*, ad_*. Deliveries come with their cutoff-aware metrics and reports (use this for reference extracts or peer deliveries named in the question).",
        "parameters": {"type": "object", "properties": {"record_id": {"type": "string"}}, "required": ["record_id"]}}},
    {"type": "function", "function": {
        "name": "get_peer_benchmarks",
        "description": "Peer (competitor) ads linked to this campaign with their delivery scope and visible reports. Benchmarks only.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "recompute_allocation",
        "description": "Re-run the deterministic greedy allocator with modified rules. Returns allocations, unallocated budget, ranked candidates and excluded pairs with reasons.",
        "parameters": {"type": "object", "properties": {
            "min_outcomes": {"type": "integer", "description": "minimum confirmed outcomes for a pair to be fundable"},
            "unit_values": {"type": "object", "description": "net_value: contribution per qualifying unit by ad_id (after incentives)", "additionalProperties": {"type": "number"}},
            "exclude": {"type": "array", "items": {"type": "string"}, "description": "ad ids or 'scope_id|ad_id' pairs to exclude"},
            "cap_overrides": {"type": "object", "description": "lower caps: keys 'scope_id' or 'scope_id|ad_id'", "additionalProperties": {"type": "number"}},
            "shared_caps": {"type": "array", "items": {"type": "object", "properties": {"ads": {"type": "array", "items": {"type": "string"}}, "cap": {"type": "number"}}}},
            "only_ads": {"type": "array", "items": {"type": "string"}},
            "budget_override": {"type": "number"}}}}},
    {"type": "function", "function": {
        "name": "check_worst_case",
        "description": "Deterministic worst-case check for a pending secondary metric when the question defines a worst-case rule. You pass the audit inputs stated in the question; code validates them against the pending record and the question text and returns best case, worst case, headroom and whether the worst case meets the limit.",
        "parameters": {"type": "object", "properties": {
            "ad_variant_id": {"type": "string"}, "scope_id": {"type": "string"}, "report_id": {"type": "string"},
            "adjudicated_failures": {"type": "integer"}, "unresolved": {"type": "integer"}, "max_add_per_unresolved": {"type": "integer"},
            "quotes": {"type": "array", "items": {"type": "string"}, "description": "verbatim sentences from the question that state each number and the fixed denominator"}},
            "required": ["ad_variant_id", "scope_id", "adjudicated_failures", "unresolved", "max_add_per_unresolved", "quotes"]}}},
    {"type": "function", "function": {
        "name": "calculate",
        "description": "Evaluate an arithmetic expression (+ - * / // % ** round min max floor ceil).",
        "parameters": {"type": "object", "properties": {"expression": {"type": "string"}}, "required": ["expression"]}}},
    {"type": "function", "function": {
        "name": "submit_plan",
        "description": "Submit the final campaign plan. Call exactly once at the end.",
        "parameters": SUBMIT_SCHEMA}},
]
