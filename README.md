# Campaign Budget Agent

An LLM agent that decides where a marketing agency should spend its clients' remaining ad budgets.
Built for the [HackerRank Orchestrate hackathon, December 2026](https://github.com/interviewstreet/hackerrank-orchestrate-december26).

For each request, the agent gathers the evidence available at the decision date, looks at the ad images and videos when they matter, and returns a plan: which ads to fund, where, how much to spend, and why. A separate evaluator then reviews every plan.

## Results

| | |
|---|---|
| Requests processed | 500, across 30 client campaigns |
| Worked samples | Allocations match all 37 of the organisers' examples |
| Own evaluator, 500 requests | 498 pass, 2 need review, 0 fail |
| Agreement with an independent public solution | 492 of 500 identical allocations |
| Cost | $7.51 in total, about $0.015 and 18k tokens per request |
| Run time | 37 minutes with 8 parallel workers |

The pass/review/fail figures come from the evaluator in this repository. They are not an official hackathon score.
Full reports: [evaluation](code/evaluation/evaluation.md) · [tokens and cost](code/evaluation/usage_report.md) · [worked samples](code/evaluation/sample_evaluation.md). Example agent trace: [case_642](examples/trace_case_642_worst_case.json).

## How it works

```
request ─► evidence tools (only data reported by the decision date)
        ─► evidence pack + rule-based baseline plan
        ─► LLM agent loop (inspect and zoom creatives, look up records, recompute,
                   check worst case, calculate, submit)
        ─► guardrails (eligibility, caps, budget, confirmed outcomes, client's limit)
        ─► rationale number check
        ─► plan + trace ─► evaluator
```

- **Rules do the arithmetic, the LLM handles the exceptions.** A deterministic allocator builds the baseline. The agent changes its rules only when the client's question calls for it, such as a minimum number of outcomes or a shared cap.
- **No looking ahead.** Reports published after the decision date are never used as evidence. Pending results stay pending and are not counted as zero.
- **Guardrails have the last word.** Allocations that break eligibility, caps, budget or the client's secondary limit are trimmed or dropped, whatever the LLM submits. Metrics are always recomputed from the records.
- **Creative inspection.** A vision model reviews images and video frames, with an audio transcript, and cites timestamps or exact copy.
- **Careful with A/B tests.** A creative element gets the credit only if everything else in the test was held fixed.
- **The evaluator checks evidence, reasoning and decision.** It recomputes metrics from the records and uses an LLM judge for the written rationale.

## What changed after the hackathon

The submitted version is the first commit. Three things were tightened afterwards, the first one in response to the AI interviewer's feedback.

- **The worst-case rule is computed in code** ([`secondary_rules.py`](code/agent/secondary_rules.py)). Some clients may fund an option whose guardrail audit hasn't settled, if its worst case stays within the limit. The LLM used to supply that rate. Now it only extracts the audit numbers with verbatim quotes from the question; code checks them against the pending record, computes best case, worst case and headroom, and the guardrails decide from that. Testing it exposed a real hole: in "assume **no** new reports", the word *no* was read as the number 0, which would have let a model understate failures.
- **Every number in the rationale is checked** ([`numbers.py`](code/agent/numbers.py)). Each `$` and `%` in the model's text must match a value the data supports, including derived figures such as cost per outcome, projections at the booked amount or pooled results. Unsupported figures go back to the model for a rewrite; the plan never changes. Calibrated to 0 false flags on 537 rationales (500 scored, 37 written by the organisers) while catching 96% of planted one-cent errors.
- **Sharper creative inspection** ([`creative.py`](code/agent/creative.py)). Images and native-resolution frames are sent in high detail, and a `zoom_creative` tool crops a region, enlarges it 3× and has the vision model read it blind, without being told what text is expected.

## How the evaluator shaped the agent

Most fixes came from the evaluator's findings, not from the worked samples:

| Run | Pass / 500 | Fix |
|---|---:|---|
| First full run | 455 | |
| Second | 479 | An empty placement cap was read as $0, so 51 cases funded nothing; a dashboard export beat the signed reconciliation; citations after the decision date |
| Submitted | 497 | A contradiction in the system prompt about empty caps; the worst-case guardrail rule |
| Current | 498 | Worst case in code, rationale number checks, zoom |

One finding is worth noting. On the 8 requests where this solution differs from an independent one, the gap isn't what the model can see. It's how literally placement-approval rules are read: with better vision the agent read a tiny template address on a real storefront ad and became *stricter*. Better perception didn't mean better judgment.

## Known limitations

- An empty placement cap is read as "no placement-level cap" (ad caps and budget still apply). No worked sample covers it; the independent solution made the same call.
- Creative approval rules are applied literally, as described above.
- The worst-case check verifies that each number is quoted from the question, not which role it plays in the sentence.

## Run it

You need Python 3.10+, an OpenAI API key, and ffmpeg for the videos. The dataset belongs to the organisers and is not included here.

```bash
git clone https://github.com/tatia-sl/campaign-budget-agent.git
cd campaign-budget-agent

# Get the dataset from the organisers' repository
git clone --depth 1 https://github.com/interviewstreet/hackerrank-orchestrate-december26.git ../orchestrate
cp -r ../orchestrate/dataset .

python3 -m venv .venv && source .venv/bin/activate
pip install -r code/requirements.txt
cp code/.env.example code/.env            # add your OPENAI_API_KEY
python3 code/scripts/extract_media.py     # video frames and audio
python3 -m unittest discover -s code/tests   # 16 tests, no API key needed

python3 code/main.py                      # 500 requests -> output.csv (paid API calls)
python3 code/evaluation/main.py --output output.csv --requests dataset/marketing_requests.csv \
        --report code/evaluation/evaluation.md
```

To try it without an API key, run the rule-based baseline on the 37 samples:

```bash
python3 code/main.py --llm none --requests dataset/sample_marketing_requests.csv \
        --out code/sample_run.csv --trace-dir code/traces_samples --usage-report /tmp/usage.md
```

A fresh LLM run can differ slightly from the reported one because of model sampling. Responses are cached by request hash, so re-running the same configuration replays them.

## Code

| File | What it does |
|---|---|
| `code/main.py` | Runs the agent, writes the plans and the cost report |
| `code/agent/tools.py` | Retrieves evidence as of the decision date |
| `code/agent/planner.py` | Baseline allocator, metrics, guardrails |
| `code/agent/agent.py` | LLM tool loop and traces |
| `code/agent/creative.py` | Image, video and audio inspection, blind zoom |
| `code/agent/llm.py` | OpenAI wrapper: retries, cache, usage |
| `code/agent/prompts.py` | System prompt and tool schemas |
| `code/agent/secondary_rules.py` | Worst-case guardrail rule, computed in code |
| `code/agent/numbers.py` | Checks every $ and % in the rationale against the data |
| `code/evaluation/main.py` | Evaluator |
| `code/tests/` | Unit tests on real requests, no API calls |
| `docs/development-log.txt` | Development log kept during the hackathon |

Developed with Claude as a coding assistant.
