"""Zero-dependency stdlib LLM client supporting Zhipu BigModel (GLM) and xAI Grok."""
from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable
from urllib.error import HTTPError
from urllib.request import Request as UrlRequest, urlopen

DEFAULT_GLM_URL = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
DEFAULT_GLM_MODEL = "glm-5.3-flash"
FALLBACK_GLM_MODEL = "glm-4.5-air"
FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_LLM_OBSERVER: Callable[[dict], None] | None = None


def set_llm_observer(observer: Callable[[dict], None] | None) -> None:
    global _LLM_OBSERVER
    _LLM_OBSERVER = observer


def _emit_llm_telemetry(event: dict) -> None:
    obs = _LLM_OBSERVER
    if obs is None:
        return
    try:
        obs(event)
    except Exception:
        pass


class LLMError(RuntimeError):
    """Base error for LLM invocation failures."""


class ContentSafetyFilterError(LLMError):
    """Raised when upstream content safety filter blocks an input batch (e.g. Zhipu code 1301)."""


class LLMTruncatedError(LLMError):
    """Raised when model output hits max_tokens truncation."""


def llm_config() -> dict | None:
    zhipu_key = os.getenv("ZHIPU_API_KEY", "").strip()
    if zhipu_key:
        return {
            "provider": "zhipu",
            "api_key": zhipu_key,
            "model": os.getenv("HOTSPOT_GLM_MODEL", "").strip() or DEFAULT_GLM_MODEL,
            "url": os.getenv("HOTSPOT_GLM_URL", "").strip() or DEFAULT_GLM_URL,
        }
    xai_key = os.getenv("XAI_API_KEY", "").strip()
    xai_model = os.getenv("HOTSPOT_XAI_MODEL", "").strip()
    if xai_key:
        return {
            "provider": "xai",
            "api_key": xai_key,
            "model": xai_model or "grok-3-mini",
            "url": "https://api.x.ai/v1/responses",
        }
    return None


def llm_enabled_for_desk() -> bool:
    zhipu_key = os.getenv("ZHIPU_API_KEY", "").strip()
    if zhipu_key:
        return True
    return bool(os.getenv("XAI_API_KEY", "").strip() and os.getenv("HOTSPOT_XAI_MODEL", "").strip())


def _repair_unescaped_json_quotes(raw_text: str) -> str:
    """Repair common LLM JSON defects: raw control newlines and unescaped ASCII double quotes inside Chinese strings."""
    out: list[str] = []
    stack: list[str] = []
    expecting_key = False
    in_string = False
    escape = False
    n = len(raw_text)

    def _next_non_ws(start: int) -> tuple[str, int]:
        j = start
        while j < n and raw_text[j] in (" ", "\t", "\r", "\n"):
            j += 1
        return (raw_text[j] if j < n else "", j)

    def _looks_like_json_object_key(quote_idx: int) -> bool:
        """Verify whether raw_text[quote_idx] starts a clean `"key":` token rather than prose `, "word"`."""
        j = quote_idx + 1
        esc = False
        while j < n:
            c = raw_text[j]
            if esc:
                esc = False
                j += 1
                continue
            if c == "\\":
                esc = True
                j += 1
                continue
            if c in ("\r", "\n"):
                return False
            if c == '"':
                after_key, _ = _next_non_ws(j + 1)
                return after_key == ":"
            j += 1
        return False

    inner_quote_open = False
    for i, ch in enumerate(raw_text):
        if not in_string:
            out.append(ch)
            if ch == '"':
                in_string = True
                inner_quote_open = False
            elif ch == "{":
                stack.append("{")
                expecting_key = True
            elif ch == "[":
                stack.append("[")
            elif ch == "}":
                if stack and stack[-1] == "{":
                    stack.pop()
                expecting_key = False
            elif ch == "]":
                if stack and stack[-1] == "[":
                    stack.pop()
            elif ch == ":" and stack and stack[-1] == "{":
                expecting_key = False
            elif ch == "," and stack and stack[-1] == "{":
                expecting_key = True
            continue

        if escape:
            out.append(ch)
            escape = False
            continue
        if ch == "\\":
            out.append(ch)
            escape = True
            continue
        if ch == "\n":
            out.append("\\n")
            continue
        if ch == "\r":
            out.append("\\r")
            continue
        if ch == "\t":
            out.append("\\t")
            continue
        if ch != '"':
            out.append(ch)
            continue

        nxt, nxt_idx = _next_non_ws(i + 1)
        is_key_slot = bool(stack and stack[-1] == "{" and expecting_key)
        if is_key_slot:
            if nxt == ":":
                out.append('"')
                in_string = False
                inner_quote_open = False
            else:
                out.append('\\"')
                inner_quote_open = not inner_quote_open
            continue

        # Value string closing quote checks (must match current container top on '}' / ']' AND be followed by valid JSON delimiter)
        after_close, _ = _next_non_ws(nxt_idx + 1) if nxt in ("}", "]") else ("", nxt_idx)
        valid_close_follow = after_close in (",", "}", "]", "")
        if nxt == "" or (
            valid_close_follow
            and ((nxt == "}" and (not stack or stack[-1] == "{")) or (nxt == "]" and (not stack or stack[-1] == "[")))
        ):
            out.append('"')
            in_string = False
            inner_quote_open = False
            continue
        if nxt == ",":
            after_comma, after_comma_idx = _next_non_ws(nxt_idx + 1)
            if stack and stack[-1] == "{":
                if after_comma == "}" or (after_comma == '"' and _looks_like_json_object_key(after_comma_idx)):
                    out.append('"')
                    in_string = False
                    inner_quote_open = False
                else:
                    out.append('\\"')
                    inner_quote_open = not inner_quote_open
            else:
                # Inside array or root: if an inner quote is open and next token is '"', stay inside string unless clearly array element
                if not inner_quote_open and (
                    after_comma in ('"', "{", "[", "]", "-", "t", "f", "n") or after_comma.isdigit()
                ):
                    out.append('"')
                    in_string = False
                    inner_quote_open = False
                else:
                    out.append('\\"')
                    inner_quote_open = not inner_quote_open
            continue

        out.append('\\"')
        inner_quote_open = not inner_quote_open

    return "".join(out)


def extract_first_json_object(
    raw_text: str,
    *,
    required_keys: tuple[str, ...] = (),
) -> dict:
    cleaned = FENCE_RE.sub("", raw_text.strip()).strip()
    if not cleaned:
        raise LLMError("模型未返回有效 JSON 对象")

    def _matches_required(obj: object) -> bool:
        if not isinstance(obj, dict):
            return False
        return all(k in obj for k in required_keys)

    # Step 1 & 2: Full-object parse (raw then quote-repaired) so outer object defects NEVER fall through to an inner child dict!
    first_brace = cleaned.find("{")
    last_brace = cleaned.rfind("}")
    last_err: Exception | None = None
    if first_brace >= 0 and last_brace > first_brace:
        outer_slice = cleaned[first_brace : last_brace + 1]
        for candidate in (outer_slice, _repair_unescaped_json_quotes(outer_slice)):
            try:
                parsed = json.loads(candidate)
                if _matches_required(parsed):
                    return parsed
            except json.JSONDecodeError as err:
                last_err = err

    # Step 3: Prefix-prose fallback (e.g. '说明{备注}: {"items": [1]}'), still strictly enforcing required_keys
    decoder = json.JSONDecoder()
    for source in (cleaned, _repair_unescaped_json_quotes(cleaned)):
        pos = 0
        while True:
            idx = source.find("{", pos)
            if idx < 0:
                break
            try:
                obj, _ = decoder.raw_decode(source, idx)
                if _matches_required(obj):
                    return obj
            except json.JSONDecodeError as err:
                last_err = err
            pos = idx + 1

    if required_keys:
        raise LLMError(f"模型返回 JSON 缺少必需顶层字段 {required_keys}")
    if last_err is not None:
        raise LLMError(f"JSON 解析失败: {last_err}") from last_err
    raise LLMError("模型未返回有效 JSON 对象")


def _call_zhipu_once(
    url: str,
    api_key: str,
    model: str,
    system_prompt: str,
    user_text: str,
    *,
    max_tokens: int,
    timeout: int,
    json_mode: bool,
    thinking: bool = False,
    reasoning_effort: str | None = None,
) -> tuple[str, str]:
    m_low = model.lower()
    is_glm5 = m_low.startswith("glm-5")
    is_reasoning_glm = is_glm5 or m_low.startswith(("glm-4.5", "glm-4.6", "glm-4.7"))
    # Legacy glm-4-plus caps max_tokens strictly at 4095 (HTTP 400 code 1210 if >4095); GLM-4.5+/GLM-5+ support 96K~128K
    eff_max_tokens = max_tokens if is_reasoning_glm else min(max_tokens, 4095)
    payload: dict = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_text},
        ],
        "max_tokens": eff_max_tokens,
        "temperature": 0.35 if json_mode else 0.5,
    }
    if is_glm5:
        # Per Zhipu GLM-5.3-Flash / GLM-5 spec: thinking.type ONLY supports "enabled"; control budget via reasoning_effort
        payload["thinking"] = {"type": "enabled"}
        payload["reasoning_effort"] = reasoning_effort or ("medium" if thinking else "low")
    elif is_reasoning_glm:
        payload["thinking"] = {"type": "enabled" if thinking else "disabled"}
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    req = UrlRequest(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
    )
    try:
        with urlopen(req, timeout=timeout) as resp:
            returned = json.load(resp)
    except HTTPError as err:
        body = err.read().decode("utf-8", errors="replace")
        if err.code == 400 and ("1301" in body or "contentFilter" in body or "敏感" in body):
            raise ContentSafetyFilterError(f"内容安全过滤拦截: {body[:160]}") from err
        raise LLMError(f"智谱接口 HTTP {err.code}: {body[:180]}") from err
    except OSError as err:
        raise LLMError(f"智谱接口网络错误: {err}") from err

    choices = returned.get("choices") or []
    if not choices:
        raise LLMError("智谱接口返回空 choices")
    choice = choices[0]
    if choice.get("finish_reason") == "length":
        raise LLMTruncatedError("模型输出达到长度上限被截断")
    content = ((choice.get("message") or {}).get("content") or "").strip()
    if not content:
        raise LLMError("智谱接口返回空文本")
    return content, model


def _call_xai_once(
    url: str,
    api_key: str,
    model: str,
    system_prompt: str,
    user_text: str,
    *,
    max_tokens: int,
    timeout: int,
) -> tuple[str, str]:
    payload = {
        "model": model,
        "store": False,
        "max_output_tokens": max_tokens,
        "input": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_text},
        ],
    }
    req = UrlRequest(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
    )
    try:
        with urlopen(req, timeout=timeout) as resp:
            returned = json.load(resp)
    except HTTPError as err:
        body = err.read().decode("utf-8", errors="replace")
        raise LLMError(f"xAI 接口 HTTP {err.code}: {body[:180]}") from err
    except OSError as err:
        raise LLMError(f"xAI 接口网络错误: {err}") from err

    if returned.get("status") != "completed":
        raise LLMError("xAI 响应未完成")
    raw_text = "\n".join(
        part["text"]
        for item in returned.get("output", []) if item.get("type") == "message"
        for part in item.get("content", []) if part.get("type") == "output_text"
    ).strip()
    if not raw_text:
        raise LLMError("xAI 返回空文本")
    return raw_text, model


def call_llm_text(
    system_prompt: str,
    user_payload: dict | list | str,
    *,
    max_tokens: int = 2400,
    timeout: int = 35,
    json_mode: bool = False,
    thinking: bool = False,
    reasoning_effort: str | None = None,
    allow_model_fallback: bool = True,
    purpose: str = "general",
) -> tuple[str, str]:
    cfg = llm_config()
    if not cfg:
        raise LLMError("尚未配置大模型密钥")
    user_text = user_payload if isinstance(user_payload, str) else json.dumps(user_payload, ensure_ascii=False)
    t0 = time.perf_counter()
    used_model = cfg["model"]
    status = "ok"
    err_code = ""
    try:
        if cfg["provider"] == "zhipu":
            try:
                text, used_model = _call_zhipu_once(
                    cfg["url"], cfg["api_key"], cfg["model"], system_prompt, user_text,
                    max_tokens=max_tokens, timeout=timeout, json_mode=json_mode,
                    thinking=thinking, reasoning_effort=reasoning_effort,
                )
                return text, used_model
            except ContentSafetyFilterError:
                status = "safety_filter"
                err_code = "1301"
                raise
            except LLMError:
                if allow_model_fallback and cfg["model"] != FALLBACK_GLM_MODEL:
                    used_model = FALLBACK_GLM_MODEL
                    text, used_model = _call_zhipu_once(
                        cfg["url"], cfg["api_key"], FALLBACK_GLM_MODEL, system_prompt, user_text,
                        max_tokens=min(max_tokens, 4095), timeout=min(timeout, 32), json_mode=json_mode,
                        thinking=False, reasoning_effort="low",
                    )
                    return text, used_model
                status = "error"
                err_code = "llm_error"
                raise

        text, used_model = _call_xai_once(
            cfg["url"], cfg["api_key"], cfg["model"], system_prompt, user_text,
            max_tokens=max_tokens, timeout=timeout,
        )
        return text, used_model
    except Exception as exc:
        if status == "ok":
            status = "error"
            err_code = type(exc).__name__
        raise
    finally:
        latency_ms = int(round((time.perf_counter() - t0) * 1000))
        _emit_llm_telemetry({
            "called_at": time.time(),
            "purpose": purpose,
            "provider": cfg["provider"],
            "model": used_model,
            "latency_ms": latency_ms,
            "status": status,
            "error_code": err_code,
        })


def call_llm_json(
    system_prompt: str,
    user_payload: dict | list,
    *,
    max_tokens: int = 2600,
    timeout: int = 35,
    purpose: str = "general",
    thinking: bool = False,
    reasoning_effort: str | None = None,
    allow_model_fallback: bool = True,
    required_keys: tuple[str, ...] = (),
    validator: Callable[[dict], None] | None = None,
) -> tuple[dict, str]:
    # Fast single-shot bounded mode (e.g. Stage-3 VisualDirector with deterministic local fallback)
    if not allow_model_fallback and not thinking:
        text, used_model = call_llm_text(
            system_prompt,
            user_payload,
            max_tokens=max_tokens,
            timeout=timeout,
            json_mode=True,
            thinking=False,
            reasoning_effort=reasoning_effort or "low",
            allow_model_fallback=False,
            purpose=purpose,
        )
        parsed = extract_first_json_object(text, required_keys=required_keys)
        if validator is not None:
            validator(parsed)
        return parsed, used_model

    has_retry_policy = bool(thinking or required_keys or validator is not None)
    if not has_retry_policy:
        text, used_model = call_llm_text(
            system_prompt,
            user_payload,
            max_tokens=max_tokens,
            timeout=timeout,
            json_mode=True,
            thinking=False,
            reasoning_effort=reasoning_effort or "low",
            allow_model_fallback=allow_model_fallback,
            purpose=purpose,
        )
        return extract_first_json_object(text), used_model

    # Two-stage bounded pipeline:
    # Stage 0: primary glm-5.3-flash (medium effort when thinking=True, low effort when thinking=False)
    # Stage 1: fast low-effort retry (<=4600 tokens, <=30s timeout) with glm-4.5-air safety fallback
    last_err: LLMError | None = None
    stages = (
        (thinking, reasoning_effort or ("medium" if thinking else "low"), max_tokens, timeout, False),
        (False, "low", min(max_tokens, 4600), min(timeout, 30), allow_model_fallback),
    )
    for idx, (use_thinking, stage_effort, tok_budget, stage_timeout, allow_fb) in enumerate(stages):
        try:
            text, used_model = call_llm_text(
                system_prompt,
                user_payload,
                max_tokens=tok_budget,
                timeout=stage_timeout,
                json_mode=True,
                thinking=use_thinking,
                reasoning_effort=stage_effort,
                allow_model_fallback=allow_fb,
                purpose=purpose if idx == 0 else f"{purpose}_retry",
            )
            parsed = extract_first_json_object(text, required_keys=required_keys)
            if validator is not None:
                validator(parsed)
            return parsed, used_model
        except ContentSafetyFilterError:
            raise
        except LLMError as err:
            last_err = err
    assert last_err is not None
    raise last_err
