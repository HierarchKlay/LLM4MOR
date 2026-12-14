"""Provider-independent LLM communication using standard-library HTTP."""
from http.client import HTTPException
import json
import os
import re
import urllib.request
import urllib.error


def is_openai_url(base_url):
    """Match the public v1 endpoint exactly before attaching OpenAI credentials."""
    return (base_url or "").rstrip("/").lower() in (
        "https://api.openai.com/v1", "https://api.openai.com:443/v1")


def api_key_for(base_url):
    """Keep provider keys distinct when switching between local and public models."""
    if not is_openai_url(base_url):
        return os.getenv("LLM_API_KEY", "")
    key = os.getenv("OPENAI_API_KEY", "")
    if not key and is_openai_url(os.getenv("LLM_BASE_URL")):
        key = os.getenv("LLM_API_KEY", "")
    return key


def _usage(data):
    """Normalize provider-reported counts. Cached and reasoning tokens are subsets."""
    usage = data.get("usage")

    def count(*paths):
        for path in paths:
            value = usage
            for field in path.split("."):
                value = value.get(field) if isinstance(value, dict) else None
            if type(value) is int and value >= 0:
                return value
        return None

    return {
        "input_tokens": count("input_tokens", "prompt_tokens"),
        "output_tokens": count("output_tokens", "completion_tokens"),
        "cached_tokens": count("input_tokens_details.cached_tokens", "prompt_tokens_details.cached_tokens"),
        "reasoning_tokens": count("output_tokens_details.reasoning_tokens",
                                  "completion_tokens_details.reasoning_tokens"),
        "total_tokens": count("total_tokens"),
    }


def new_call_record():
    """A fresh per-invocation sink. A client can serve unrelated cases or threads."""
    return dict(model=None, wire_api=None, http_attempts=None, reasoning_effort=None,
                summary_requested=False, reasoning_summary=None, usage=_usage({}))


def _safe_metadata(value, secret):
    if not isinstance(value, str) or not value:
        return None
    if secret:
        value = value.replace(secret, "[redacted]")
    value = re.sub(r"(?i)\b(?:sk-[\w.*-]+|bearer\s+\S+)", "[redacted]", value)
    return re.sub(r"(?i)\b(?:api[_ -]?key|authorization)\s*[:=]\s*\S+", "[redacted]", value)


def _public_summary(data, secret):
    """Read only the public Responses summary_text fields, never reasoning content."""
    parts = []
    output = data.get("output")
    if not isinstance(output, list):
        return None
    for item in output:
        if not isinstance(item, dict) or item.get("type") != "reasoning":
            continue
        summaries = item.get("summary")
        if not isinstance(summaries, list):
            continue
        for entry in summaries:
            if isinstance(entry, dict) and entry.get("type") == "summary_text":
                text = _safe_metadata(entry.get("text"), secret)
                if text:
                    parts.append(text)
    return "\n\n".join(parts) or None


class LLMRequestError(RuntimeError):
    def __init__(self, message, *, retryable):
        super().__init__(message)
        self.retryable = retryable


class LLMHTTPError(LLMRequestError):
    def __init__(self, status, body):
        super().__init__(f'LLM API HTTP {status}: {body}',
                         retryable=(status in (408, 409, 429) or status >= 500)
                         and "insufficient_quota" not in body)
        self.status = status
        self.body = body


def _response_text(data):
    """Read a complete Responses reply, without returning reasoning or preambles."""
    if not isinstance(data, dict):
        raise LLMRequestError("Invalid Responses reply", retryable=True)
    if data.get("status") == "incomplete":
        details = data.get("incomplete_details")
        reason = details.get("reason") if isinstance(details, dict) else None
        if reason not in ("max_output_tokens", "content_filter", "reasoning_deadline_exceeded"):
            reason = "unknown"
        raise LLMRequestError(f"Incomplete Responses reply ({reason})", retryable=False)
    if data.get("error") or data.get("status") not in (None, "completed"):
        raise LLMRequestError("Responses API did not complete the request", retryable=False)
    parts = []
    output = data.get("output") or []
    if not isinstance(output, list):
        raise LLMRequestError("Invalid Responses output", retryable=True)
    for item in output:
        if not isinstance(item, dict) or item.get("type") != "message" or item.get("phase") == "commentary":
            continue
        if item.get("status") == "incomplete":
            raise LLMRequestError("Incomplete Responses message", retryable=False)
        content = item.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "refusal":
                raise LLMRequestError("Responses API returned a refusal", retryable=False)
            if part.get("type") in ("output_text", "text") and isinstance(part.get("text"), str):
                parts.append(part["text"])
    text = "".join(parts) or data.get("output_text")
    if not isinstance(text, str) or not text.strip():
        raise LLMRequestError("No text output found in Responses reply", retryable=True)
    return text


class LLMClient:
    def __init__(self, base_url, api_key, model, timeout=600, wire_api="chat", timeout_option="--llm-timeout",
                 *, json_mode=False, reasoning_effort=None, reasoning_summary=False):
        self.base_url = base_url.rstrip("/") if base_url else ""
        self.api_key = api_key or ""
        self.model = model
        self.timeout = timeout
        self.wire_api = wire_api   # chat=OpenAI /chat/completions; responses=GPT /responses
        self.timeout_option = timeout_option
        self.json_mode = json_mode
        self.reasoning_effort = reasoning_effort
        self.reasoning_summary = reasoning_summary
        if reasoning_summary and wire_api != "responses":
            raise ValueError("A reasoning summary requires the Responses API")

    def chat(self, messages, temperature=1, max_tokens=None, reasoning_effort=None, *, record=None):
        """Run a single- or multi-turn conversation and return assistant text. Each modeling file has an independent conversation."""
        if reasoning_effort is None:
            reasoning_effort = self.reasoning_effort
        if record is not None:
            record.update(new_call_record())
            record.update(model=_safe_metadata(self.model, self.api_key), wire_api=self.wire_api,
                          reasoning_effort=reasoning_effort, summary_requested=self.reasoning_summary,
                          http_attempts=0)
        native = is_openai_url(self.base_url)
        if native and not self.api_key:
            raise LLMRequestError("OpenAI API key required. Set OPENAI_API_KEY or enter it in the dashboard.",
                                  retryable=False)
        payload = {"model": self.model}
        # Some reasoning models reject sampling parameters entirely. Avoid spending
        # a round trip on a predictable HTTP 400 for each lookup and repair.
        if not (native and self.model.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4"))):
            payload["temperature"] = temperature
        if native:
            payload["store"] = False
        if self.wire_api == "responses":
            payload["stream"] = False
            payload["input"] = [{"role": m["role"], "content": m["content"]} for m in messages]
            if native and self.json_mode:
                payload["text"] = {"format": {"type": "json_object"}}
            if reasoning_effort:
                payload["reasoning"] = {"effort": reasoning_effort}
            if self.reasoning_summary:
                payload.setdefault("reasoning", {})["summary"] = "auto"
            if max_tokens:
                payload["max_output_tokens"] = max_tokens
            return _response_text(self._post(f"{self.base_url}/responses", payload, record))
        payload["messages"] = messages
        if native and self.json_mode:
            payload["response_format"] = {"type": "json_object"}
        if reasoning_effort:
            payload["reasoning_effort"] = reasoning_effort
        if max_tokens:
            payload["max_completion_tokens" if native else "max_tokens"] = max_tokens
        data = self._post(f"{self.base_url}/chat/completions", payload, record)
        try:
            choice = data["choices"][0]
            if choice.get("finish_reason") in ("content_filter", "length") or choice["message"].get("refusal"):
                raise LLMRequestError("Chat Completions returned incomplete or refused output", retryable=False)
            text = choice["message"]["content"]
            if not isinstance(text, str):
                raise TypeError('assistant content must be text')
            return text
        except (KeyError, IndexError, TypeError, AttributeError) as error:
            raise LLMRequestError('Invalid LLM reply: ' + str(error), retryable=True) from error

    def _post(self, url, payload, record=None):
        if record is not None:
            record["http_attempts"] = 1
        try:
            data = self._post_once(url, payload)
        except LLMHTTPError as e:
            # Reasoning models (such as the GPT-5 family) may reject temperature with HTTP 400.
            # If the error mentions temperature, remove that field and retry once.
            if e.status == 400 and "temperature" in e.body and "temperature" in payload:
                payload = {k: v for k, v in payload.items() if k != "temperature"}
                if record is not None:
                    record["http_attempts"] += 1
                data = self._post_once(url, payload)
            else:
                raise
        if record is not None and isinstance(data, dict):
            record["usage"] = _usage(data)
            record["model"] = _safe_metadata(data.get("model"), self.api_key) or record["model"]
            if self.reasoning_summary:
                record["reasoning_summary"] = _public_summary(data, self.api_key)
        return data

    def _request(self, url, payload):
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        if self.api_key:
            if not self.api_key.isascii() or any(c.isspace() for c in self.api_key):
                raise LLMRequestError("Invalid API key format", retryable=False)
            # urllib copies ordinary headers into redirect requests, including
            # requests to another host. Keep credentials on the original URL.
            req.add_unredirected_header("Authorization", f"Bearer {self.api_key}")
        return req

    def _post_once(self, url, payload):
        req = self._request(url, payload)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            with e:
                try:
                    body = e.read().decode("utf-8", "replace")
                except (HTTPException, OSError):
                    body = "The service did not return a complete error response."
            if e.code in (401, 403):
                body = "Check the API key, project permissions and model access."
            else:
                if self.api_key:
                    body = body.replace(self.api_key, "[redacted]")
                body = re.sub(r"\bsk-[A-Za-z0-9_.*-]+", "[redacted]", body)
            raise LLMHTTPError(e.code, body[:500]) from None
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            raise LLMRequestError('LLM API returned invalid JSON', retryable=True) from e
        except (HTTPException, ConnectionError) as e:
            raise LLMRequestError('LLM API connection interrupted', retryable=True) from e
        except (urllib.error.URLError, TimeoutError) as e:
            reason = str(e)
            if "timed out" in reason or "timeout" in reason.lower():
                raise LLMRequestError(
                    f"LLM request timed out (>{self.timeout}s; adjust with {self.timeout_option})", retryable=True) from e
            raise LLMRequestError(f"LLM network error (not a timeout): {reason}", retryable=True) from e
