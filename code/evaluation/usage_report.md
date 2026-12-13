# Token usage and cost report

Run: 2026-12-12 21:07:45 · requests: **500** · wall time: 26.4 min

Provider: OpenAI · configuration: `OPENAI_MODEL=gpt-6.1-terra, OPENAI_VISION_MODEL=gpt-6.1-terra, reasoning_effort=medium`

| Model | Calls | Cache hits | Input tokens | Cached input | Output tokens | Total tokens | Est. cost (USD) |
|---|---:|---:|---:|---:|---:|---:|---:|
| gpt-6.1-terra | 1775 | 4 | 6,872,100 | 4,165,216 | 746,935 | 7,619,035 | 6.6498 |
| **Total** | 1775 | 4 | 6,872,100 | 4,165,216 | 746,935 | 7,619,035 | 6.6498 |

- Total tokens: **7,619,035**; average per request: **15,238**
- Estimated total cost: **$6.6498**; per request: **$0.01330**
- Prices are list prices per 1M tokens from `agent/llm.py` (override with `PRICE_<MODEL>=in,out`).
- Cache hits replay a stored response (tokens of the original call are counted again so the report reflects the full run).
