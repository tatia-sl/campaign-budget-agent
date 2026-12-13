"""Run the campaign-plan agent over a request file and write output.csv.

Examples (from the repository root):
    python3 code/main.py                                   # 500 scored requests -> ./output.csv
    python3 code/main.py --requests dataset/sample_marketing_requests.csv --out code/sample_run.csv
    python3 code/main.py --llm none                        # deterministic fallback only (no API key)
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

from agent import tools as T  # noqa: E402
from agent.llm import USAGE  # noqa: E402

COLUMNS = ["case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
           "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale"]


def load_env():
    for p in (HERE / ".env", ROOT / ".env"):
        if p.exists():
            for line in p.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ[k.strip()] = v.strip().strip('"').strip("'")  # .env wins over the shell


def dumps(x):
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"), default=str)


def write_csv(rows, path):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(COLUMNS)
        for r in rows:
            w.writerow([r["case_id"]] + [dumps(r[c]) if c.endswith("_json") else r[c] for c in COLUMNS[1:]])


def write_usage(path, n_requests, model_cfg, elapsed):
    lines = ["# Token usage and cost report", "",
             f"Run: {time.strftime('%Y-%m-%d %H:%M:%S')} · requests: **{n_requests}** · wall time: {elapsed / 60:.1f} min", "",
             f"Provider: OpenAI · configuration: `{model_cfg}`", "",
             "| Model | Calls | Cache hits | Input tokens | Cached input | Output tokens | Total tokens | Est. cost (USD) |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    tot = {"calls": 0, "cache_hits": 0, "input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0}
    tot_cost, unknown = 0.0, False
    for model, m in sorted(USAGE.by_model.items()):
        c = USAGE.cost(model, m)
        if c is None:
            unknown = True
        tot_cost += c or 0
        for k in tot:
            tot[k] += m[k]
        lines.append(f"| {model} | {m['calls']} | {m['cache_hits']} | {m['input_tokens']:,} | {m['cached_input_tokens']:,} | {m['output_tokens']:,} | {m['input_tokens'] + m['output_tokens']:,} | {'n/a' if c is None else f'{c:.4f}'} |")
    total_tokens = tot["input_tokens"] + tot["output_tokens"]
    lines.append(f"| **Total** | {tot['calls']} | {tot['cache_hits']} | {tot['input_tokens']:,} | {tot['cached_input_tokens']:,} | {tot['output_tokens']:,} | {total_tokens:,} | {tot_cost:.4f} |")
    n = max(n_requests, 1)
    lines += ["", f"- Total tokens: **{total_tokens:,}**; average per request: **{total_tokens / n:,.0f}**",
              f"- Estimated total cost: **${tot_cost:.4f}**; per request: **${tot_cost / n:.5f}**",
              "- Prices are list prices per 1M tokens from `agent/llm.py` (override with `PRICE_<MODEL>=in,out`)."
              + (" Some models had no known price and are excluded from cost." if unknown else ""),
              "- Cache hits replay a stored response (tokens of the original call are counted again so the report reflects the full run)."]
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    load_env()
    if "--trace-dir" in sys.argv:
        os.environ["AGENT_TRACE_DIR"] = sys.argv[sys.argv.index("--trace-dir") + 1]
    ap = argparse.ArgumentParser()
    ap.add_argument("--requests", default=str(ROOT / "dataset" / "marketing_requests.csv"))
    ap.add_argument("--out", default=str(ROOT / "output.csv"))
    ap.add_argument("--llm", choices=["openai", "none"], default="openai" if os.environ.get("OPENAI_API_KEY") else "none")
    ap.add_argument("--workers", type=int, default=int(os.environ.get("AGENT_WORKERS", "8")))
    ap.add_argument("--cases", default="", help="comma-separated case ids to run")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--trace-dir", default="", help="where to write per-case traces (default code/traces)")
    ap.add_argument("--usage-report", default=str(HERE / "evaluation" / "usage_report.md"))
    args = ap.parse_args()

    from agent.agent import CaseRunner, TRACE_DIR
    reqs = T.load_requests(args.requests)
    ids = list(reqs)
    if args.cases:
        want = set(args.cases.split(","))
        ids = [i for i in ids if i in want]
    if args.limit:
        ids = ids[: args.limit]

    llm = None
    if args.llm == "openai":
        from agent.llm import LLM, preflight
        llm = LLM()
        preflight(llm)
        print(f"LLM: {llm.model} (vision: {llm.vision_model}, reasoning_effort: {llm.reasoning_effort})", flush=True)
    else:
        print("LLM disabled: deterministic fallback mode", flush=True)

    t0 = time.time()
    results = {}

    def one(cid):
        return cid, CaseRunner(reqs[cid], llm).run()

    with ThreadPoolExecutor(max_workers=max(1, args.workers if llm else 1)) as ex:
        futs = [ex.submit(one, c) for c in ids]
        for i, f in enumerate(as_completed(futs), 1):
            cid, row = f.result()
            results[cid] = row
            if i % 10 == 0 or i == len(ids):
                print(f"[{i}/{len(ids)}] {time.time() - t0:.0f}s", flush=True)
    rows = [results[c] for c in ids]
    write_csv(rows, args.out)
    cfg = f"OPENAI_MODEL={llm.model}, OPENAI_VISION_MODEL={llm.vision_model}, reasoning_effort={llm.reasoning_effort}" if llm else "no LLM (fallback)"
    write_usage(args.usage_report, len(ids), cfg, time.time() - t0)
    print(f"wrote {args.out} ({len(rows)} rows); traces in {TRACE_DIR}; usage in {args.usage_report}")


if __name__ == "__main__":
    main()
