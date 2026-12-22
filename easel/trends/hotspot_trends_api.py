"""Read-only Bearer-authenticated API exposing structured hotspot trends for downstream backend services."""
from __future__ import annotations

import math
import re
import secrets
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .agent_studio_research import clean_env_labels, sanitize_external_url
from .desk import EditorialDesk
from .hotspot_briefing import BriefingTrack, ensure_hotspot_briefing_schema, load_window_briefing_sql_only

TrendsKindFilter = Literal["all", "event", "evergreen"]
MAX_BEARER_HEADER_LEN = 512

DIRECTION_LABELS: dict[str, str] = {
    "health_insurance": "健康保险",
    "healthy_living": "健康生活",
    "healthy_sports": "健康运动",
    "ai_content": "AI 选题",
    "child_insurance": "少儿保险",
    "adult_insurance": "成人保险",
    "claim_case": "理赔案例",
    "policy_update": "新政解读",
}

VERIFIED_SOURCE_STATUSES = frozenset({"web_verified", "native_summary"})

_trends_bearer = HTTPBearer(scheme_name="HotspotTrendsToken", auto_error=False)


def parse_trends_api_tokens(raw_value: str | None) -> tuple[str, ...]:
    """Parse one or more comma-separated high-entropy ASCII tokens (each >= 24 chars, no whitespace)."""
    if not raw_value:
        return ()
    valid: list[str] = []
    for part in raw_value.split(","):
        candidate = part.strip()
        if len(candidate) >= 24 and candidate.isascii() and not any(ch.isspace() for ch in candidate):
            valid.append(candidate)
    return tuple(valid)


def _safe_int(value: Any, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_float(value: Any, default: float = 0.0, *, digits: int | None = None) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(num):
        return default
    return round(num, digits) if digits is not None else num


def _normalize_angle_key(text: str) -> str:
    return re.sub(r"\s+", "", text).lower()


def _format_grok_angles(raw_angles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    for item in raw_angles:
        if not isinstance(item, dict):
            continue
        angle_text = clean_env_labels(str(item.get("angle") or "").strip())
        if not angle_text:
            continue
        track = str(item.get("track") or "").strip() or None
        dedup_key = (track or "", _normalize_angle_key(angle_text))
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        direction = str(item.get("direction") or "").strip()
        raw_cat = item.get("category")
        category = clean_env_labels(str(raw_cat).strip()) if raw_cat else DIRECTION_LABELS.get(direction)
        reason_text = clean_env_labels(str(item.get("reason") or "").strip())
        relevance = _safe_float(item.get("relevance"), 0.0, digits=4)
        cleaned.append(
            {
                "track": track,
                "direction": direction,
                "category": category,
                "angle": angle_text,
                "reason": reason_text,
                "relevance": relevance,
            }
        )
    return cleaned


def _format_platform_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        out.append(
            {
                "platform": str(entry.get("platform") or ""),
                "label": clean_env_labels(str(entry.get("label") or "")),
                "rank": _safe_int(entry.get("rank"), 99),
                "title": clean_env_labels(str(entry.get("title") or "")),
                "url": sanitize_external_url(str(entry.get("url") or "")),
            }
        )
    return out


def _format_sources(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for src in sources:
        if not isinstance(src, dict):
            continue
        out.append(
            {
                "media": clean_env_labels(str(src.get("media") or "")),
                "title": clean_env_labels(str(src.get("title") or "")),
                "url": sanitize_external_url(str(src.get("url") or "")),
            }
        )
    return out


def _serialize_trend_card(card: dict[str, Any], angles: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "topic_id": _safe_int(card.get("topic_id"), 0),
        "title": clean_env_labels(str(card.get("title") or "").strip()),
        "one_liner": clean_env_labels(str(card.get("one_liner") or "").strip()),
        "what_happened": clean_env_labels(str(card.get("what_happened") or "").strip()),
        "public_focus": clean_env_labels(str(card.get("public_focus") or "").strip()),
        "grok_angles": angles,
        "content_kind": "evergreen" if card.get("content_kind") == "evergreen" else "event",
        "dynamic_tag": clean_env_labels(str(card.get("dynamic_tag") or "热点速览")),
        "is_focus": bool(card.get("is_focus", True)),
        "editorial_tier": str(card.get("editorial_tier") or ""),
        "source_status": str(card.get("source_status") or "headline_only"),
        "heat_score": _safe_float(card.get("heat_score"), 0.0, digits=1),
        "event_score": _safe_float(card.get("event_score"), 0.0, digits=2),
        "in_board": bool(card.get("in_board", False)),
        "best_rank": _safe_int(card.get("best_rank"), 99),
        "platform_count": max(1, _safe_int(card.get("platform_count"), 1)),
        "last_seen_at": str(card.get("last_seen_at") or ""),
        "related_count": _safe_int(card.get("related_count"), len(card.get("related_items") or [])),
        "signals": _format_platform_entries(card.get("signals") or []),
        "platform_headlines": _format_platform_entries(card.get("platform_headlines") or []),
        "sources": _format_sources(card.get("sources") or []),
    }


def _is_card_complete(card: dict[str, Any], angles: list[dict[str, Any]]) -> bool:
    if card.get("source_status") not in VERIFIED_SOURCE_STATUSES:
        return False
    if not str(card.get("title") or "").strip():
        return False
    if not str(card.get("what_happened") or "").strip():
        return False
    if not str(card.get("public_focus") or "").strip():
        return False
    if not angles:
        return False
    return True


def hotspot_trends_api_router(desk: EditorialDesk, raw_trends_token: str = "") -> APIRouter:
    router = APIRouter(prefix="/api/v1/hotspots", tags=["热点走势开放接口"])
    ensure_hotspot_briefing_schema(desk)
    allowed_tokens = tuple(tok.encode("ascii") for tok in parse_trends_api_tokens(raw_trends_token))

    def require_trends_token(
        credentials: HTTPAuthorizationCredentials | None = Depends(_trends_bearer),
    ) -> None:
        if not allowed_tokens:
            raise HTTPException(503, "热点走势开放接口令牌尚未配置启用")
        if credentials is None or not credentials.credentials:
            raise HTTPException(
                401,
                "需要有效的热点走势接口 Bearer Token",
                headers={"WWW-Authenticate": "Bearer"},
            )
        raw_cred = credentials.credentials
        if len(raw_cred) > MAX_BEARER_HEADER_LEN or not raw_cred.isascii():
            raise HTTPException(
                401,
                "需要有效的热点走势接口 Bearer Token",
                headers={"WWW-Authenticate": "Bearer"},
            )
        provided = raw_cred.encode("ascii")
        matched = False
        for expected in allowed_tokens:
            matched |= secrets.compare_digest(provided, expected)
        if not matched:
            raise HTTPException(
                401,
                "需要有效的热点走势接口 Bearer Token",
                headers={"WWW-Authenticate": "Bearer"},
            )

    @router.get("/trends", dependencies=[Depends(require_trends_token)])
    def list_hotspot_trends(
        snapshot_id: Annotated[int | None, Query(gt=0, le=253402300799)] = None,
        hours: Annotated[int, Query(ge=1, le=168)] = 24,
        track: BriefingTrack = "main",
        kind: TrendsKindFilter = "all",
        focus_only: bool = False,
        require_complete: bool = True,
        platform: Annotated[str | None, Query(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
    ) -> dict[str, Any]:
        """Return deduplicated primary hotspot clusters with verified background context, public focus, and angles."""
        briefing = load_window_briefing_sql_only(
            desk,
            snapshot_id=snapshot_id,
            hours=hours,
            mode="curated",
            track_filter=track,
            platform_filter=platform,
            viewer_org="总部",
            include_mini_trends=False,
            include_curated_lookup=False,
        )
        candidates: list[dict[str, Any]] = []
        for raw_card in briefing.get("items") or []:
            card_kind = "evergreen" if raw_card.get("content_kind") == "evergreen" else "event"
            if kind != "all" and card_kind != kind:
                continue
            if focus_only and not raw_card.get("is_focus", True):
                continue
            angles = _format_grok_angles(raw_card.get("grok_angles") or [])
            if require_complete and not _is_card_complete(raw_card, angles):
                continue
            candidates.append(_serialize_trend_card(raw_card, angles))

        candidates.sort(
            key=lambda c: (
                -int(bool(c["is_focus"])),
                -float(c["event_score"]),
                -int(bool(c["in_board"])),
                int(c["topic_id"]),
            )
        )
        items_out = candidates[:limit]
        return {
            "snapshot_id": briefing.get("snapshot_id"),
            "effective_snapshot_id": briefing.get("effective_snapshot_id"),
            "scheduled_at": briefing.get("scheduled_at"),
            "captured_at": briefing.get("captured_at"),
            "hours": hours,
            "track": track,
            "kind": kind,
            "focus_only": focus_only,
            "require_complete": require_complete,
            "total": len(items_out),
            "total_candidates": len(candidates),
            "has_more": len(candidates) > len(items_out),
            "items": items_out,
        }

    return router
