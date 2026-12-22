"""Provider-independent LLM communication using standard-library HTTP."""
from email.utils import parsedate_to_datetime
from http.client import HTTPException
import json
import os
import random
import re
import ssl
import time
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
                retries=[], retry_count=0, retry_wait_seconds=0.0,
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
    def __init__(self, message, *, retryable, category="protocol"):
        super().__init__(message)
        self.retryable = retryable
        self.category = category


_PERMANENT = ("insufficient_quota", "quota_exceeded", "insufficient_balance", "billing_hard_limit_reached",
              "invalid_api_key", "authentication_error", "permission_denied",
              "context_length_exceeded", "model_not_found")
_TRANSIENT = {"api_error", "internal_server_error", "server_error", "rate_limit_exceeded", "rate_limit_error",
              "overloaded_error", "api_timeout", "timeout", "request_timeout", "service_unavailable",
              "gateway_timeout", "408", "409", "429", "500", "502", "503", "504"}
_HARD_CODES = set(_PERMANENT) | {"400", "401", "402", "403", "404", "405", "407", "413", "422"}


def _temporary_api_error(data):
    """Recognize short gateway labels without exposing or inferring from arbitrary provider text."""
    error = data["error"]
    values = [data.get("code"), data.get("status")]
    if isinstance(error, dict):
        values.extend(error.get(k) for k in ("code", "type", "status", "message"))
    else:
        values.append(error)
    codes = {re.sub(r"[\s-]+", "_", str(v).strip().lower())
             for v in values if type(v) in (str, int) and len(str(v)) <= 64}
    return bool(codes & _TRANSIENT) and codes.isdisjoint(_HARD_CODES)


def _retry_after(header):
    """Retry-After can be a number of seconds or an absolute HTTP date."""
    if not header:
        return 0
    try:
        return int(header) if header.strip().isdigit() else parsedate_to_datetime(header).timestamp() - time.time()
    except (ValueError, TypeError, OSError, OverflowError, AttributeError):
        return 0


class LLMHTTPError(LLMRequestError):
    def __init__(self, status, body, *, retry_after=None):
        self.body = body[:500]
        lower = body.lower()
        super().__init__(f'LLM API HTTP {status}: {self.body}',
                         retryable=(status in (408, 409, 429) or status >= 500)
                         and not any(code in lower for code in _PERMANENT), category=f"http_{status}")
        self.status = status
        self.retry_after = retry_after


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
                 *, json_mode=False, reasoning_effort=None, reasoning_summary=False, retries=0):
        if type(retries) is not int or not 0 <= retries <= 10:
            raise ValueError("LLM retries must be an integer between 0 and 10")
        self.retries = retries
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

    def chat(self, messages, temperature=1, max_tokens=None, reasoning_effort=None, *, record=None, on_retry=None):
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
            return self._post(f"{self.base_url}/responses", payload, record, on_retry)
        payload["messages"] = messages
        if native and self.json_mode:
            payload["response_format"] = {"type": "json_object"}
        if reasoning_effort:
            payload["reasoning_effort"] = reasoning_effort
        if max_tokens:
            payload["max_completion_tokens" if native else "max_tokens"] = max_tokens
        return self._post(f"{self.base_url}/chat/completions", payload, record, on_retry)

    def _assistant_text(self, data):
        # Some gateways wrap upstream failures in a successful HTTP 200 response.
        if isinstance(data, dict) and data.get("error"):
            raise LLMRequestError("LLM API returned an error object",
                                  retryable=_temporary_api_error(data),
                                  category="api_error")
        if self.wire_api == "responses":
            return _response_text(data)
        try:
            choice = data["choices"][0]
            if choice.get("finish_reason") in ("content_filter", "length") or choice["message"].get("refusal"):
                raise LLMRequestError("Chat Completions returned incomplete or refused output", retryable=False)
            text = choice["message"]["content"]
            if not isinstance(text, str):
                raise TypeError('assistant content must be text')
            if self.retries and not text.strip():
                raise LLMRequestError("No text output found in Chat reply", retryable=True)
            return text
        except (KeyError, IndexError, TypeError, AttributeError) as error:
            raise LLMRequestError('Invalid LLM reply: ' + str(error), retryable=True) from error

    def _post(self, url, payload, record=None, on_retry=None):
        # One logical call may resend only its own payload. No other lookup,
        # candidate validation, repair or solver work is repeated by this loop.
        count = 0
        while True:
            if record is not None:
                record["http_attempts"] += 1
            try:
                data = self._post_once(url, payload)
                if record is not None and isinstance(data, dict):
                    record["usage"] = _usage(data)
                    record["model"] = _safe_metadata(data.get("model"), self.api_key) or record["model"]
                    if self.reasoning_summary:
                        record["reasoning_summary"] = _public_summary(data, self.api_key)
                return self._assistant_text(data)
            except LLMRequestError as exc:
                # At most one compatibility retry, independent of reconnects.
                if (isinstance(exc, LLMHTTPError) and exc.status == 400
                        and "temperature" in exc.body and "temperature" in payload):
                    payload = {k: v for k, v in payload.items() if k != "temperature"}
                    continue
                if not exc.retryable or count >= self.retries:
                    raise
                count += 1
                backoff = (2 ** count) * random.uniform(1, 1.25)
                delay = round(min(60.0, max(backoff, _retry_after(getattr(exc, "retry_after", None)))), 3)
                if record is not None:
                    record["retries"].append({"reason": exc.category, "wait_seconds": delay})
                    record["retry_count"] = count
                    record["retry_wait_seconds"] = round(record["retry_wait_seconds"] + delay, 3)
                if on_retry is not None:
                    on_retry(count, exc.category, delay)
            time.sleep(delay)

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
                body = _safe_metadata(body, self.api_key) or ""
            raise LLMHTTPError(e.code, body, retry_after=(e.headers or {}).get("Retry-After")) from None
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            raise LLMRequestError('LLM API returned invalid JSON', retryable=True, category="invalid_json") from e
        except (HTTPException, ConnectionError) as e:
            raise LLMRequestError('LLM API connection interrupted', retryable=True, category="connection") from e
        except OSError as e:
            reason = e.reason if isinstance(e, urllib.error.URLError) else e
            if isinstance(reason, ssl.SSLError) and not isinstance(reason, ssl.SSLEOFError):
                raise LLMRequestError("LLM API TLS error. Check the endpoint and certificate chain.",
                                      retryable=False, category="tls") from e
            if isinstance(reason, TimeoutError) or re.search("timed out|timeout", str(reason), re.I):
                raise LLMRequestError(
                    f"LLM request timed out (>{self.timeout}s; adjust with {self.timeout_option})",
                    retryable=True, category="timeout") from e
            raise LLMRequestError("LLM network error. Check the endpoint and proxy.",
                                  retryable=True, category="connection") from e
