# Token usage and cost report

Run: 2026-12-15 15:25:15 · requests: **500** · wall time: 36.6 min

Provider: OpenAI · configuration: `OPENAI_MODEL=gpt-6.1-terra, OPENAI_VISION_MODEL=gpt-6.1-terra, reasoning_effort=medium`

| Model | Calls | Cache hits | Input tokens | Cached input | Output tokens | Total tokens | Est. cost (USD) |
|---|---:|---:|---:|---:|---:|---:|---:|
| gpt-6.1-terra | 1944 | 7 | 8,162,108 | 5,124,174 | 842,301 | 9,004,409 | 7.5056 |
| **Total** | 1944 | 7 | 8,162,108 | 5,124,174 | 842,301 | 9,004,409 | 7.5056 |

- Total tokens: **9,004,409**; average per request: **18,009**
- Estimated total cost: **$7.5056**; per request: **$0.01501**
- Prices are list prices per 1M tokens from `agent/llm.py` (override with `PRICE_<MODEL>=in,out`).
- Cache hits replay a stored response (tokens of the original call are counted again so the report reflects the full run).
