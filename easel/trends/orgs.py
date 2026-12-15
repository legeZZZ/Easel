"""Organization taxonomy, platform metadata, scope authorization, and CSV formula sanitization."""
from __future__ import annotations

from typing import Literal

from .desk import DeskError

PlatformCode = Literal["douyin", "xiaohongshu", "wechat_channels", "kuaishou"]

ORGANIZATIONS: tuple[str, ...] = (
    "总部",
    "北京", "上海", "天津", "重庆",
    "广东", "深圳", "浙江", "江苏", "四川",
    "湖北", "陕西", "河南", "湖南",
    "山东", "安徽", "福建", "江西",
    "辽宁", "山西", "内蒙古", "云南",
    "贵州", "广西", "海南", "西藏",
)
ORG_SET = frozenset(ORGANIZATIONS)

PLATFORMS_ORDER: tuple[PlatformCode, ...] = (
    "douyin",
    "xiaohongshu",
    "wechat_channels",
    "kuaishou",
)

PLATFORM_LABELS: dict[str, str] = {
    "douyin": "抖音",
    "xiaohongshu": "小红书",
    "wechat_channels": "微信视频号",
    "kuaishou": "快手",
}

PLATFORM_BY_LABEL: dict[str, PlatformCode] = {
    "抖音": "douyin",
    "douyin": "douyin",
    "小红书": "xiaohongshu",
    "xiaohongshu": "xiaohongshu",
    "微信视频号": "wechat_channels",
    "视频号": "wechat_channels",
    "wechat_channels": "wechat_channels",
    "快手": "kuaishou",
    "kuaishou": "kuaishou",
}

PLATFORM_META: dict[str, dict[str, str]] = {
    "douyin": {
        "label": "抖音",
        "color": "#0F172A",
        "mechanism": "单列沉浸式赛马机制 · 聚焦完播与停留",
        "note": "核心：5秒完播/整体完播率、平均播放时长；图文无完播率",
    },
    "xiaohongshu": {
        "label": "小红书",
        "color": "#EF4444",
        "mechanism": "双列瀑布流 + CES 评分 · 聚焦点击与收藏",
        "note": "核心：封面点击率(CTR)与 CES 互动分（评论/收藏高权重）",
    },
    "wechat_channels": {
        "label": "微信视频号",
        "color": "#10B981",
        "mechanism": "社交裂变 + 算法混合推荐 · 聚焦转发与红心",
        "note": "核心：推荐(红心)与好友/社群转发裂变，结合视频完播率",
    },
    "kuaishou": {
        "label": "快手",
        "color": "#F97316",
        "mechanism": "双列发现页 + 普惠社区 · 聚焦封面与老铁粘性",
        "note": "核心：双列封面点击率(CTR)、完播率与老铁评论粘性",
    },
}

FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def validate_org(org: str | None) -> str:
    cleaned = (org or "总部").strip() or "总部"
    if cleaned not in ORG_SET:
        raise ValueError("所属机构须从总部或标准分支机构中选择")
    return cleaned


def is_hq_actor(actor: dict) -> bool:
    return (actor.get("org") or "总部") == "总部"


def effective_org_scope(actor: dict, requested_org: str | None = None) -> str | None:
    """Enforce server-side organization isolation.

    - Non-HQ members are strictly locked to their own actor['org'].
    - HQ members ('总部') may view all organizations (None) or filter/simulate any single org.
    """
    actor_org = actor.get("org") or "总部"
    req = (requested_org or "").strip()
    if actor_org != "总部":
        if req and req not in ("all", actor_org):
            raise DeskError(f"当前账号仅限查看本机构（{actor_org}）数据", 403)
        return actor_org
    if not req or req == "all":
        return None
    if req not in ORG_SET:
        raise DeskError("未知的所属机构筛选参数", 422)
    return req


def can_write_publishing_account(actor: dict, account_row: dict) -> bool:
    actor_org = actor.get("org") or "总部"
    acc_org = account_row.get("org") or "总部"
    if actor_org != "总部" and acc_org != actor_org:
        return False
    if actor["role"] in ("admin", "editor"):
        return True
    return int(account_row["owner_id"]) == int(actor["id"])


def sanitize_csv_cell(value: object) -> str | int | float:
    """Prevent Excel/WPS formula injection while keeping numeric columns numeric."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        return value
    text = str(value)
    stripped = text.lstrip(" \t\r\n")
    if stripped.startswith(FORMULA_PREFIXES):
        return "'" + text
    return text
