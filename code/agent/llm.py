"""Thin OpenAI client wrapper: retries, usage accounting, on-disk cache."""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path

CACHE_DIR = Path(os.environ.get("AGENT_CACHE_DIR", Path(__file__).resolve().parents[1] / "cache" / "llm"))

# USD per 1M tokens (input, cached_input, output). Override with PRICE_<MODEL>="in,out".
DEFAULT_PRICES = {
    "gpt-6.1-terra": (1.00, 0.05, 5.00),
    "gpt-6.2-sol": (2.00, 0.10, 10.00),
    "gpt-6-luna": (0.10, 0.01, 0.50),
    "gpt-5": (1.25, 0.125, 10.0),
    "gpt-5-mini": (0.25, 0.025, 2.0),
    "gpt-5-nano": (0.05, 0.005, 0.40),
    "gpt-4.1": (2.0, 0.5, 8.0),
    "gpt-4.1-mini": (0.40, 0.10, 1.60),
    "gpt-4o": (2.5, 1.25, 10.0),
    "gpt-4o-mini": (0.15, 0.075, 0.60),
    "gpt-4o-mini-transcribe": (1.25, 1.25, 5.0),
    "whisper-1": (0.0, 0.0, 0.0),
}


class Usage:
    def __init__(self):
        self.lock = threading.Lock()
        self.by_model: dict[str, dict] = {}

    def add(self, model, inp, out, cached=0, from_cache=False):
        with self.lock:
            m = self.by_model.setdefault(model, {"calls": 0, "cache_hits": 0, "input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0})
            if from_cache:
                m["cache_hits"] += 1
            m["calls"] += 1
            m["input_tokens"] += inp
            m["cached_input_tokens"] += cached
            m["output_tokens"] += out

    def cost(self, model, m):
        env = os.environ.get("PRICE_" + model.upper().replace("-", "_").replace(".", "_"))
        if env:
            pin, pout = map(float, env.split(","))
            pc = pin
        else:
            key = next((k for k in sorted(DEFAULT_PRICES, key=len, reverse=True) if model.startswith(k)), None)
            if key is None:
                return None
            pin, pc, pout = DEFAULT_PRICES[key]
        unc = m["input_tokens"] - m["cached_input_tokens"]
        return (unc * pin + m["cached_input_tokens"] * pc + m["output_tokens"] * pout) / 1e6


USAGE = Usage()


class LLM:
    def __init__(self, model: str | None = None, vision_model: str | None = None):
        from openai import OpenAI  # imported lazily so offline mode needs no dependency

        key = (os.environ.get("OPENAI_API_KEY") or "").strip().strip('"').strip("'")
        bad = [(i, c) for i, c in enumerate(key) if ord(c) > 127 or c.isspace()]
        if not key.startswith("sk-") or bad:
            where = f" (character #{bad[0][0] + 1} is {bad[0][1]!r})" if bad else ""
            raise SystemExit("OPENAI_API_KEY in code/.env looks malformed" + where +
                             ": the line must be exactly OPENAI_API_KEY=sk-... with no spaces, quotes, dashes or comments.")
        os.environ["OPENAI_API_KEY"] = key
        self.client = OpenAI(max_retries=0, timeout=float(os.environ.get("OPENAI_TIMEOUT", "180")))
        self.model = model or os.environ.get("OPENAI_MODEL", "gpt-6.1-terra")
        self.vision_model = vision_model or os.environ.get("OPENAI_VISION_MODEL", self.model)
        self.reasoning_effort = os.environ.get("OPENAI_REASONING_EFFORT", "medium")
        CACHE_DIR.mkdir(parents=True, exist_ok=True)

    def _supports_reasoning(self, model):
        return model.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4"))

    def chat(self, messages, tools=None, model=None, tool_choice=None, max_tokens=6000, cache=True):
        """Chat-style interface. Uses the Responses API by default (OPENAI_API_STYLE=responses|chat)."""
        model = model or self.model
        style = os.environ.get("OPENAI_API_STYLE", "responses")
        if style == "responses":
            payload = {"model": model, "input": _to_responses_input(messages), "max_output_tokens": max(max_tokens, 16000)}
            if tools:
                payload["tools"] = [_to_responses_tool(t) for t in tools]
                if tool_choice:
                    payload["tool_choice"] = _to_responses_tool_choice(tool_choice)
            if self._supports_reasoning(model) and self.reasoning_effort:
                payload["reasoning"] = {"effort": self.reasoning_effort}
        else:
            payload = {"model": model, "messages": [{k: v for k, v in m.items() if k != "_items"} for m in messages], "max_completion_tokens": max_tokens}
            if tools:
                payload["tools"] = tools
                if tool_choice:
                    payload["tool_choice"] = tool_choice
            if self._supports_reasoning(model) and self.reasoning_effort:
                payload["reasoning_effort"] = self.reasoning_effort
        key = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
        cpath = CACHE_DIR / f"{key}.json"
        if cache and cpath.exists():
            data = json.loads(cpath.read_text())
            u = data.get("usage", {})
            USAGE.add(model, u.get("prompt_tokens", 0), u.get("completion_tokens", 0), u.get("cached_tokens", 0), from_cache=True)
            return data["message"], data.get("usage", {})
        last = None
        for attempt in range(6):
            try:
                if style == "responses":
                    resp = self.client.responses.create(**payload)
                else:
                    resp = self.client.chat.completions.create(**payload)
                break
            except Exception as e:  # rate limits, timeouts, transient 5xx
                last = e
                msg = str(e)
                name = type(e).__name__
                if name in ("AuthenticationError", "PermissionDeniedError", "NotFoundError", "UnicodeEncodeError") or "codec" in msg:
                    raise RuntimeError(f"OpenAI call failed (not retryable): {name}: {msg}")
                if "reasoning" in msg and ("reasoning" in payload or "reasoning_effort" in payload) and name == "BadRequestError":
                    payload.pop("reasoning", None)
                    payload.pop("reasoning_effort", None)
                    continue
                if "max_completion_tokens" in msg and "max_completion_tokens" in payload:
                    payload["max_tokens"] = payload.pop("max_completion_tokens")
                    continue
                if name == "BadRequestError" and "rate" not in msg.lower():
                    raise RuntimeError(f"OpenAI bad request: {msg}")
                time.sleep(min(60, 2 ** attempt * 2))
        else:
            raise RuntimeError(f"OpenAI call failed after retries: {last}")
        if style == "responses":
            m, usage = _from_responses(resp)
        else:
            msg = resp.choices[0].message
            m = {"role": "assistant", "content": msg.content}
            if msg.tool_calls:
                m["tool_calls"] = [{"id": t.id, "type": "function", "function": {"name": t.function.name, "arguments": t.function.arguments}} for t in msg.tool_calls]
            cached = 0
            try:
                cached = resp.usage.prompt_tokens_details.cached_tokens or 0
            except Exception:
                pass
            usage = {"prompt_tokens": resp.usage.prompt_tokens, "completion_tokens": resp.usage.completion_tokens, "cached_tokens": cached}
        USAGE.add(model, usage["prompt_tokens"], usage["completion_tokens"], usage.get("cached_tokens", 0))
        if cache:
            cpath.write_text(json.dumps({"message": m, "usage": usage}, default=str))
        return m, usage

    def transcribe(self, path: Path) -> str:
        model = os.environ.get("OPENAI_TRANSCRIBE_MODEL", "whisper-1")
        key = hashlib.sha256((model + str(path.name)).encode()).hexdigest()
        cpath = CACHE_DIR / f"tr_{key}.json"
        if cpath.exists():
            return json.loads(cpath.read_text())["text"]
        with open(path, "rb") as f:
            resp = self.client.audio.transcriptions.create(model=model, file=f, response_format="verbose_json")
        segs = getattr(resp, "segments", None) or []
        if segs:
            text = " ".join(f"[{_ts(s.start)}–{_ts(s.end)}] {s.text.strip()}" for s in segs)
        else:
            text = resp.text
        USAGE.add(model, 0, 0)
        cpath.write_text(json.dumps({"text": text}))
        return text


def _ts(sec: float) -> str:
    sec = float(sec)
    return f"{int(sec // 60):02d}:{sec % 60:04.1f}"


def preflight(llm: "LLM"):
    """One tiny call before a long run, so a bad key/model stops the run instead of silently falling back."""
    try:
        msg, _ = llm.chat([{"role": "user", "content": "Reply with OK."}], max_tokens=200, cache=False)
    except Exception as e:
        raise SystemExit(f"OpenAI preflight failed for model {llm.model}: {e}")
    if llm.vision_model != llm.model:
        try:
            llm.chat([{"role": "user", "content": "Reply with OK."}], model=llm.vision_model, max_tokens=200, cache=False)
        except Exception as e:
            raise SystemExit(f"OpenAI preflight failed for vision model {llm.vision_model}: {e}")


# --------------------------------------------------------------------------- Responses API adapters

def _to_responses_input(messages):
    items = []
    for m in messages:
        role = m.get("role")
        if role == "system":
            items.append({"role": "developer", "content": m["content"]})
        elif role == "user":
            c = m["content"]
            if isinstance(c, str):
                items.append({"role": "user", "content": c})
            else:
                parts = []
                for p in c:
                    if p.get("type") == "text":
                        parts.append({"type": "input_text", "text": p["text"]})
                    elif p.get("type") == "image_url":
                        iu = p["image_url"]
                        parts.append({"type": "input_image", "image_url": iu["url"], "detail": iu.get("detail", "auto")})
                items.append({"role": "user", "content": parts})
        elif role == "assistant":
            if m.get("_items"):
                items.extend(m["_items"])
            elif m.get("content"):
                items.append({"role": "assistant", "content": m["content"]})
        elif role == "tool":
            items.append({"type": "function_call_output", "call_id": m["tool_call_id"], "output": m["content"]})
    return items


def _to_responses_tool(t):
    f = t.get("function", t)
    return {"type": "function", "name": f["name"], "description": f.get("description", ""), "parameters": f.get("parameters", {"type": "object", "properties": {}}), "strict": False}


def _to_responses_tool_choice(tc):
    if isinstance(tc, dict):
        name = (tc.get("function") or {}).get("name") or tc.get("name")
        return {"type": "function", "name": name}
    return tc


def _from_responses(resp):
    raw = []
    texts, calls = [], []
    for it in resp.output or []:
        d = it.model_dump(exclude_none=True) if hasattr(it, "model_dump") else dict(it)
        raw.append(d)
        if d.get("type") == "message":
            for c in d.get("content") or []:
                if c.get("type") == "output_text":
                    texts.append(c.get("text", ""))
        elif d.get("type") == "function_call":
            calls.append({"id": d["call_id"], "type": "function", "function": {"name": d["name"], "arguments": d.get("arguments") or "{}"}})
    m = {"role": "assistant", "content": "\n".join(texts) or None, "_items": raw}
    if calls:
        m["tool_calls"] = calls
    u = resp.usage
    cached = 0
    try:
        cached = u.input_tokens_details.cached_tokens or 0
    except Exception:
        pass
    usage = {"prompt_tokens": getattr(u, "input_tokens", 0) or 0, "completion_tokens": getattr(u, "output_tokens", 0) or 0, "cached_tokens": cached}
    return m, usage
