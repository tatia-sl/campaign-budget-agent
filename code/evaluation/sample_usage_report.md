# Token usage and cost report

Run: 2026-12-12 19:45:55 · requests: **37** · wall time: 1.4 min

Provider: OpenAI · configuration: `OPENAI_MODEL=gpt-6.1-terra, OPENAI_VISION_MODEL=gpt-6.1-terra, reasoning_effort=medium`

| Model | Calls | Cache hits | Input tokens | Cached input | Output tokens | Total tokens | Est. cost (USD) |
|---|---:|---:|---:|---:|---:|---:|---:|
| gpt-6.1-terra | 70 | 0 | 477,637 | 150,423 | 38,903 | 516,540 | 0.5293 |
| **Total** | 70 | 0 | 477,637 | 150,423 | 38,903 | 516,540 | 0.5293 |

- Total tokens: **516,540**; average per request: **13,961**
- Estimated total cost: **$0.5293**; per request: **$0.01430**
- Prices are list prices per 1M tokens from `agent/llm.py` (override with `PRICE_<MODEL>=in,out`).
- Cache hits replay a stored response (tokens of the original call are counted again so the report reflects the full run).
