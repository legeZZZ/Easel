"""Zero-dependency stdlib LLM client supporting Zhipu BigModel (GLM) and xAI Grok."""
from __future__ import annotations

import json
import os
import re
from urllib.error import HTTPError
from urllib.request import Request as UrlRequest, urlopen

DEFAULT_GLM_URL = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
DEFAULT_GLM_MODEL = "glm-4.7"
FALLBACK_GLM_MODEL = "glm-4-plus"
FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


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


def extract_first_json_object(raw_text: str) -> dict:
    cleaned = FENCE_RE.sub("", raw_text.strip()).strip()
    decoder = json.JSONDecoder()
    pos = 0
    last_err: Exception | None = None
    while True:
        idx = cleaned.find("{", pos)
        if idx < 0:
            break
        try:
            obj, _ = decoder.raw_decode(cleaned, idx)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError as err:
            last_err = err
        pos = idx + 1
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
) -> tuple[str, str]:
    payload: dict = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_text},
        ],
        "max_tokens": max_tokens,
        "temperature": 0.35 if json_mode else 0.5,
    }
    if model.lower().startswith(("glm-4.5", "glm-4.6", "glm-4.7", "glm-5")):
        payload["thinking"] = {"type": "disabled"}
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
) -> tuple[str, str]:
    cfg = llm_config()
    if not cfg:
        raise LLMError("尚未配置大模型密钥")
    user_text = user_payload if isinstance(user_payload, str) else json.dumps(user_payload, ensure_ascii=False)

    if cfg["provider"] == "zhipu":
        try:
            return _call_zhipu_once(
                cfg["url"], cfg["api_key"], cfg["model"], system_prompt, user_text,
                max_tokens=max_tokens, timeout=timeout, json_mode=json_mode,
            )
        except ContentSafetyFilterError:
            raise
        except LLMError:
            if cfg["model"] != FALLBACK_GLM_MODEL:
                return _call_zhipu_once(
                    cfg["url"], cfg["api_key"], FALLBACK_GLM_MODEL, system_prompt, user_text,
                    max_tokens=max_tokens, timeout=timeout, json_mode=json_mode,
                )
            raise

    return _call_xai_once(
        cfg["url"], cfg["api_key"], cfg["model"], system_prompt, user_text,
        max_tokens=max_tokens, timeout=timeout,
    )


def call_llm_json(
    system_prompt: str,
    user_payload: dict | list,
    *,
    max_tokens: int = 2600,
    timeout: int = 35,
) -> tuple[dict, str]:
    text, used_model = call_llm_text(
        system_prompt, user_payload, max_tokens=max_tokens, timeout=timeout, json_mode=True,
    )
    return extract_first_json_object(text), used_model
