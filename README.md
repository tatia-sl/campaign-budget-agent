# Campaign Budget Agent

An LLM agent that decides where a marketing agency should spend its clients' remaining ad budgets.
Built for the [HackerRank Orchestrate hackathon, December 2026](https://github.com/interviewstreet/hackerrank-orchestrate-december26).

For each request, the agent gathers the evidence available at the decision date, looks at the ad images and videos when they matter, and returns a plan: which ads to fund, where, how much to spend, and why. A separate evaluator then reviews every plan.

## Results

| | |
|---|---|
| Requests processed | 500, across 30 client campaigns |
| Worked samples | Allocations match all 37 of the organisers' examples |
| Own evaluator, 500 requests | 497 pass, 3 need review, 0 fail |
| Cost | $6.65 in total, about $0.013 per request |
| Run time | 26 minutes |

The pass/review/fail figures come from the evaluator in this repository. They are not an official hackathon score.
Full reports: [evaluation](code/evaluation/evaluation.md) · [tokens and cost](code/evaluation/usage_report.md).

## How it works

```
request ─► evidence tools (only data reported by the decision date)
        ─► evidence pack + rule-based baseline plan
        ─► LLM agent loop (inspect creative, look up records, recompute, calculate, submit)
        ─► guardrails (eligibility, caps, budget, confirmed outcomes, client's limit)
        ─► plan + trace ─► evaluator
```

- **Rules do the arithmetic, the LLM handles the exceptions.** A deterministic allocator builds the baseline. The agent changes its rules only when the client's question calls for it, such as a minimum number of outcomes or a shared cap.
- **No looking ahead.** Reports published after the decision date are never used as evidence. Pending results stay pending and are not counted as zero.
- **Guardrails have the last word.** Allocations that break eligibility, caps, budget or the client's secondary limit are trimmed or dropped, whatever the LLM submits. Metrics are always recomputed from the records.
- **Creative inspection.** A vision model reviews images and video frames, with an audio transcript, and cites timestamps or exact copy.
- **Careful with A/B tests.** A creative element gets the credit only if everything else in the test was held fixed.
- **The evaluator checks evidence, reasoning and decision.** It recomputes metrics from the records and uses an LLM judge for the written rationale.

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

python3 code/main.py                      # 500 requests -> output.csv (paid API calls)
python3 code/evaluation/main.py --output output.csv --requests dataset/marketing_requests.csv \
        --report code/evaluation/evaluation.md
```

To try it without an API key, run the rule-based baseline on the 37 samples:

```bash
python3 code/main.py --llm none --requests dataset/sample_marketing_requests.csv \
        --out code/sample_run.csv --trace-dir code/traces_samples --usage-report /tmp/usage.md
```

A fresh LLM run can differ slightly from the reported one because of model sampling.

## Code

| File | What it does |
|---|---|
| `code/main.py` | Runs the agent, writes the plans and the cost report |
| `code/agent/tools.py` | Retrieves evidence as of the decision date |
| `code/agent/planner.py` | Baseline allocator, metrics, guardrails |
| `code/agent/agent.py` | LLM tool loop and traces |
| `code/agent/creative.py` | Image, video and audio inspection |
| `code/agent/llm.py` | OpenAI wrapper: retries, cache, usage |
| `code/agent/prompts.py` | System prompt and tool schemas |
| `code/evaluation/main.py` | Evaluator |

Developed with Claude as a coding assistant.
