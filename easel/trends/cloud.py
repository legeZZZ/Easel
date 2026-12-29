"""Standalone dashboard, hourly job, and authenticated Grok API."""
from __future__ import annotations

import asyncio
import logging
import os
import secrets
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .agent_studio_pregen import daily_pregen_loop
from .archive import ArchiveConflict, ArchiveWindow, HOUR, HotspotArchive, hour_id
from .desk import DeskError, EditorialDesk
from .desk_api import SESSION_COOKIE, desk_router
from .editorial import INSURANCE_CATEGORIES, Track, inference_track
from .hotspot_briefing import run_hourly_briefing_pipeline
from .hotspot_dispatch import get_dispatch_engine
from .hotspot_trends_api import hotspot_trends_api_router, parse_trends_api_tokens
from .llm_client import llm_config
from .monitor import TrendMonitor, monitor_sources
from .note_ingest import collector_router
from .xhs_fans import collector_router as xhs_fans_collector_router
from .kuaishou_overview import collector_router as ks_overview_router
from .kuaishou_ingest import collector_router as kuaishou_collector_router
from .channels_ingest import collector_router as channels_collector_router
from .channels_followers import collector_router as channels_followers_router
from .douyin_overview import collector_router as douyin_overview_router
from .douyin_ingest import collector_router as douyin_collector_router
from .wechat_mcn_ingest import wechat_mcn_collector_router
from .report import render_archived_markdown

ROOT = Path(__file__).resolve().parents[2]
STATIC = Path(__file__).with_name("cloud_static")
LOGGER = logging.getLogger(__name__)
PlatformId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")]
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")]
SnapshotId = Annotated[int, Field(gt=0, le=253402300799)]
TopicId = Annotated[int, Field(gt=0, le=9223372036854775807)]
Direction = Literal["health_insurance", "healthy_living", "healthy_sports", "ai_content", "other",
                    "child_insurance", "adult_insurance", "claim_case", "policy_update"]
InferenceCategory = Literal["少儿保险", "成人保险", "理赔案例", "新政解读",
                            "child_insurance", "adult_insurance", "claim_case", "policy_update",
                            "AI科普", "AI讲解", "AI工具", "AI产业", "AI生活"]


def requested_window(start: datetime | None, end: datetime | None, hours: int | None) -> ArchiveWindow | None:
    if start is None and end is None:
        return None
    if start is None or end is None or hours is not None:
        raise HTTPException(422, "请同时传入 start、end，或单独使用 hours")
    if start.utcoffset() is None or end.utcoffset() is None:
        raise HTTPException(422, "start 与 end 需包含时区，例如 +08:00 或 Z")
    try:
        left, right = start.timestamp(), end.timestamp()
    except (OverflowError, ValueError):
        raise HTTPException(422, "时间窗口超出可表示范围") from None
    if not 0 <= left < right <= 253402300799:
        raise HTTPException(422, "start 必须早于 end，并在可表示的快照时间范围内")
    return ArchiveWindow(left, right)


@dataclass(frozen=True)
class CloudSettings:
    database: Path
    read_token: str
    write_token: str
    team_owner_username: str = ""
    trends_api_token: str = ""

    @classmethod
    def from_env(cls) -> CloudSettings:
        return cls(Path(os.getenv("HOTSPOT_DB", "outputs/_hotspot-cloud.sqlite3")),
                   os.getenv("HOTSPOT_READ_TOKEN", ""), os.getenv("HOTSPOT_WRITE_TOKEN", ""),
                   os.getenv("HOTSPOT_TEAM_OWNER_USERNAME", "").strip(),
                   os.getenv("HOTSPOT_TRENDS_API_TOKEN", "").strip())

    def validate(self) -> None:
        tokens = (self.read_token, self.write_token)
        if tokens[0] == tokens[1] or any(len(token) < 24 or not token.isascii() or any(c.isspace() for c in token)
                                        for token in tokens):
            raise ValueError("HOTSPOT_READ_TOKEN 和 HOTSPOT_WRITE_TOKEN 需分别设置不同的长随机值")
        trends_tokens = parse_trends_api_tokens(self.trends_api_token)
        if self.trends_api_token.strip() and not trends_tokens:
            LOGGER.warning(
                "HOTSPOT_TRENDS_API_TOKEN 长度不足 24 位或包含非 ASCII/空白字符，热点走势开放接口将保持 503 未启用状态"
            )
        if set(trends_tokens) & {self.read_token, self.write_token}:
            raise ValueError("HOTSPOT_TRENDS_API_TOKEN 须与 HOTSPOT_READ_TOKEN 和 HOTSPOT_WRITE_TOKEN 严格隔离，不得复用相同令牌")


class InferenceEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshot_id: SnapshotId
    platform: PlatformId
    rank: int = Field(ge=1, le=30)


class InferenceResult(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    topic_id: int = Field(gt=0, le=9223372036854775807)
    direction: Direction
    category: InferenceCategory | None = None
    relevance: float = Field(ge=0, le=1, allow_inf_nan=False)
    reason: str = Field(min_length=1, max_length=1200)
    angle: str = Field(min_length=1, max_length=800)
    evidence: list[InferenceEvidence] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def category_matches_track(self):
        if self.category is None:
            return self
        track = inference_track(self.direction, self.angle, self.reason)
        label = INSURANCE_CATEGORIES.get(self.category, self.category)
        if track == "insurance":
            if label not in INSURANCE_CATEGORIES.values():
                raise ValueError("保险选题细分须为少儿保险、成人保险、理赔案例或新政解读")
            if self.direction in INSURANCE_CATEGORIES and INSURANCE_CATEGORIES[self.direction] != label:
                raise ValueError("保险选题的 direction 和 category 细分不一致")
        elif track != "ai" or not label.startswith("AI"):
            raise ValueError("选题细分与方向不匹配")
        return self


class InferenceBatch(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    run_id: Identifier
    model: str = Field(min_length=1, max_length=100)
    snapshot_ids: list[SnapshotId] = Field(min_length=1)
    summary: str = Field(default="", max_length=2000)
    results: list[InferenceResult] = Field(max_length=100)


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    selected: bool


def create_app(settings: CloudSettings | None = None, *, schedule: bool = True) -> FastAPI:
    settings = CloudSettings.from_env() if settings is None else settings
    settings.validate()
    environment = dict(os.environ)
    boards = monitor_sources(ROOT, environment)
    archive = HotspotArchive(settings.database)
    desk = EditorialDesk(archive, team_owner_username=settings.team_owner_username)
    dispatch_engine = get_dispatch_engine(desk)
    monitor = TrendMonitor(settings.database, boards, environment)

    async def hourly(stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                if await asyncio.to_thread(archive.capture, monitor, boards):
                    LOGGER.info("Archived an hourly board snapshot")
            except Exception:
                LOGGER.exception("Hourly snapshot failed")
            if not stop.is_set() and llm_config():
                try:
                    res = await asyncio.to_thread(dispatch_engine.run_incremental_pipeline, stop)
                    if res.get("stage1", {}).get("evaluated") or res.get("stage2", {}).get("evaluated_topics"):
                        LOGGER.info("Incremental AI dispatch completed: %s", res)
                except Exception:
                    LOGGER.exception("Incremental AI dispatch failed")
            if not stop.is_set() and llm_config():
                try:
                    brief_res = await asyncio.to_thread(run_hourly_briefing_pipeline, desk, stop)
                    if brief_res.get("profiled") or brief_res.get("curated_clusters"):
                        LOGGER.info("Hourly AI hotspot briefing pipeline completed: %s", brief_res)
                except Exception:
                    LOGGER.exception("Hourly AI hotspot briefing pipeline failed")
            now = time.time()
            wait = min(60, max(1, hour_id(now) + HOUR - now))
            try:
                await asyncio.wait_for(stop.wait(), timeout=wait)
            except asyncio.TimeoutError:
                pass

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        stop = asyncio.Event()
        job = asyncio.create_task(hourly(stop)) if schedule else None
        pregen_job = asyncio.create_task(daily_pregen_loop(desk, stop)) if schedule else None
        try:
            yield
        finally:
            if job is not None or pregen_job is not None:
                stop.set()
            if job is not None:
                await job
            if pregen_job is not None:
                await pregen_job

    app = FastAPI(title="Easel 热点走势 API", version="1.0", lifespan=lifespan)
    app.state.archive = archive
    read_bearer = HTTPBearer(scheme_name="ReadToken", auto_error=False)
    write_bearer = HTTPBearer(scheme_name="WriteToken", auto_error=False)

    def require_token(credentials: HTTPAuthorizationCredentials | None, expected: str) -> None:
        if credentials is None or not secrets.compare_digest(credentials.credentials.encode(), expected.encode()):
            raise HTTPException(401, "需要对应权限的 Bearer Token", headers={"WWW-Authenticate": "Bearer"})

    def read_machine(credentials: HTTPAuthorizationCredentials | None = Depends(read_bearer)) -> None:
        require_token(credentials, settings.read_token)

    def read(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(read_bearer)) -> None:
        if credentials is not None:
            require_token(credentials, settings.read_token)
            return
        actor = desk.account(request.cookies.get(SESSION_COOKIE))
        if not actor or actor["must_change_password"]:
            require_token(None, settings.read_token)
        if actor["role"] != "admin":
            raise HTTPException(403, "普通账号仅开放我的账号与图文创作功能")

    def write(credentials: HTTPAuthorizationCredentials | None = Depends(write_bearer)) -> None:
        require_token(credentials, settings.write_token)

    @app.exception_handler(DeskError)
    async def desk_error(_request: Request, error: DeskError):
        return JSONResponse({"detail": str(error)}, status_code=error.code)

    @app.middleware("http")
    async def no_api_cache(request, call_next):
        origin = request.headers.get("origin")
        origin_expected = f"https://{request.headers.get('host', '')}"
        if (request.url.path.startswith("/api/v1/desk/") and request.method not in ("GET", "HEAD")
                and origin is not None and origin != origin_expected):
            response = JSONResponse({"detail": "请在工作台内提交请求"}, status_code=403)
        else:
            response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/healthz", include_in_schema=False)
    def health():
        return {"status": "ok"}

    @app.get("/", include_in_schema=False)
    def dashboard():
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/api/v1/hotspots", dependencies=[Depends(read)])
    def hotspots(hours: Annotated[int | None, Query(ge=1)] = None, platform: PlatformId | None = None,
                 format: Literal["json", "md"] = "json", start: datetime | None = None, end: datetime | None = None,
                 topic_id: TopicId | None = None, limit: Annotated[int, Query(ge=1, le=48)] = 24,
                 before: SnapshotId | None = None, include_fallback: bool = False):
        """Read per-platform Top 30 snapshots in [start, end), optionally for one topic. Follow next_before to page back."""
        window = requested_window(start, end, hours)
        data = archive.snapshots(hours or 6, platform, window=window, topic_id=topic_id, limit=limit, before=before,
                                 include_fallback=include_fallback and format == "json")
        if format == "md":
            headers = {"X-Next-Before": str(data["next_before"])} if data["next_before"] is not None else None
            return Response(render_archived_markdown(data), media_type="text/markdown", headers=headers)
        return data

    @app.get("/api/v1/topics/{topic_id}/trajectory", dependencies=[Depends(read)])
    def trajectory(topic_id: int, hours: Annotated[int | None, Query(ge=1)] = None,
                   start: datetime | None = None, end: datetime | None = None,
                   limit: Annotated[int, Query(ge=1, le=336)] = 168, before: SnapshotId | None = None):
        """Read hourly ranks in [start, end), with off-board and missing buckets. Follow next_before to page back."""
        if not 1 <= topic_id <= 9223372036854775807:
            raise HTTPException(404, "未找到话题")
        window = requested_window(start, end, hours)
        result = archive.trajectory(topic_id, hours or 24, window=window, limit=limit, before=before)
        if result is None:
            raise HTTPException(404, "未找到话题")
        return result

    @app.get("/api/v1/inferences", dependencies=[Depends(read)])
    def inferences(limit: Annotated[int, Query(ge=1, le=100)] = 20, run_id: Identifier | None = None,
                   snapshot_id: SnapshotId | None = None, track: Track | None = None):
        """Read inference results by track, run ID, or input snapshot ID."""
        return {"runs": archive.inferences(limit, run_id, snapshot_id, track)}

    @app.get("/api/v1/spotlight/{snapshot_id}", dependencies=[Depends(read)])
    def spotlight(snapshot_id: SnapshotId, track: Track | None = None, workbench: bool = False, unmatched: bool = False,
                  hours: Annotated[int | None, Query(ge=1, le=168)] = None, platform: PlatformId | None = None,
                  include_angles: bool = False):
        """Rank topics by heat. Request include_angles to include available Grok results for each topic."""
        return {"topics": archive.spotlight(snapshot_id, track, workbench=workbench, unmatched=unmatched,
                                            hours=hours, platform=platform, include_angles=include_angles)}

    @app.get("/api/v1/storage", dependencies=[Depends(read)])
    def storage():
        """Report database size, disk headroom, and recent hourly record counts."""
        return archive.storage()

    @app.get("/api/v1/selections", dependencies=[Depends(read)])
    def selections(limit: Annotated[int, Query(ge=1, le=100)] = 30, before: TopicId | None = None,
                   topic_id: TopicId | None = None, direction: Direction | None = None, track: Track | None = None):
        """Read previously selected angles, including their topics and source evidence."""
        return archive.selections(limit, before, topic_id, direction, track)

    @app.put("/api/v1/selections/{run_id}/{result_index}", dependencies=[Depends(write)])
    def select_angle(run_id: Identifier, result_index: Annotated[int, Field(ge=1, le=100)], change: Selection):
        """Set or clear the selection flag for one angle in a Grok result batch."""
        result = archive.select_angle(run_id, result_index, change.selected)
        if result is None:
            raise HTTPException(404, "找不到这条切入点")
        return result

    @app.post("/api/v1/inferences", dependencies=[Depends(write)], status_code=201,
              responses={200: {"description": "Same run and payload already stored"}, 409: {"description": "Conflicting run or evidence"}})
    def save_inference(batch: InferenceBatch, response: Response):
        """Store an inference batch once, with verifiable references to archived ranks."""
        try:
            result, created = archive.save_inference(batch.model_dump(mode="json", exclude_none=True))
        except ArchiveConflict as error:
            raise HTTPException(409, str(error)) from None
        if not created:
            response.status_code = 200
        else:
            dispatch_engine.on_external_inference()
        return result

    app.include_router(hotspot_trends_api_router(desk, settings.trends_api_token))
    app.include_router(desk_router(desk, read_machine, settings.team_owner_username))
    app.include_router(collector_router(desk, SESSION_COOKIE))
    app.include_router(xhs_fans_collector_router(desk, SESSION_COOKIE))
    app.include_router(kuaishou_collector_router(desk, SESSION_COOKIE))
    app.include_router(ks_overview_router(desk, SESSION_COOKIE))
    app.include_router(channels_collector_router(desk, SESSION_COOKIE))
    app.include_router(channels_followers_router(desk, SESSION_COOKIE))
    app.include_router(douyin_collector_router(desk, SESSION_COOKIE))
    app.include_router(douyin_overview_router(desk, SESSION_COOKIE))
    app.include_router(
        wechat_mcn_collector_router(
            desk,
            SESSION_COOKIE,
            write_token=settings.write_token,
            team_owner_username=settings.team_owner_username,
        )
    )
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
