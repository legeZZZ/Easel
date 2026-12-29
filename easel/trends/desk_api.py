"""HTTP endpoints for using the editorial desk with a personal session."""
from __future__ import annotations

import csv
import io
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Annotated, Literal
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .accounts_overview import accounts_overview_router
from .agent_studio import agent_studio_router
from .creations import generate_draft, grok_option, topic_options
from .curated_topics import curated_topics_router
from .desk import DeskError, EditorialDesk, PASSWORD_SETUP_SECONDS, SESSION_SECONDS
from .editorial import Track
from .hotspot_briefing import hotspot_briefing_router
from .hotspot_dispatch import hotspot_dispatch_router
from .llm_client import llm_enabled_for_desk
from .matrix import AccountMatrix, matrix_router
from .matrix_dashboard import matrix_dashboard_router
from .matrix_funnel import matrix_funnel_router
from .note_ingest import note_router
from .xhs_fans import fans_router
from .orgs import is_hq_actor, validate_org
from .persona_onboarding import persona_onboarding_router
from .platform_insights import platform_insights_router
from .publishing_accounts import publishing_accounts_router
from .spark_studio import spark_studio_router

SESSION_COOKIE = "__Host-hotspot-session"
Username = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_.-]{1,39}$")]
PositiveId = Annotated[int, Field(gt=0, le=9223372036854775807)]
Count = Annotated[int, Field(ge=0, le=10**12, strict=True)]
Role = Literal["agent", "editor", "admin"]
LingxiPage = Literal["topics", "content", "learnings", "ideas"]
LingxiCover = Annotated[str, Field(pattern=r"^[a-f0-9]{24}\.jpg$")]
LINGXI_REPORT = Path(__file__).with_name("lingxi_data")


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: Username
    password: str = Field(min_length=1, max_length=256)


class Activation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=40, max_length=80)
    password: str = Field(min_length=8, max_length=256)


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    old_password: str | None = Field(default=None, min_length=1, max_length=256)
    new_password: str = Field(min_length=8, max_length=256)
    confirmation: str | None = Field(default=None, min_length=8, max_length=256)


class Invitation(Input):
    username: Username
    display_name: str = Field(min_length=1, max_length=48)
    role: Role = "agent"
    org: str = Field(default="总部", max_length=24)


class MemberProvisionItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(default="", max_length=40)
    display_name: str = Field(min_length=1, max_length=48)
    role: Role = "agent"
    org: str = Field(default="总部", max_length=24)
    initial_password: str | None = Field(default=None, min_length=8, max_length=256)


class MemberBatchProvision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[MemberProvisionItem] = Field(min_length=1, max_length=50)


class MemberUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: str | None = Field(default=None, min_length=1, max_length=48)
    role: Role | None = None
    is_super_admin: bool | None = None
    org: str | None = Field(default=None, max_length=24)
    disabled: bool | None = None


class MemberPasswordReset(BaseModel):
    model_config = ConfigDict(extra="forbid")
    initial_password: str | None = Field(default=None, min_length=8, max_length=256)


class OptionSource(Input):
    option_id: str = Field(min_length=3, max_length=140)
    topic_id: PositiveId | None = None
    snapshot_id: PositiveId | None = None
    track: Track | None = None
    run_id: str | None = Field(None, min_length=1, max_length=100)
    result_index: int | None = Field(None, ge=1, le=100)


class Choice(OptionSource):
    selected: bool = True


class ChoiceClaim(OptionSource):
    publishing_account_id: PositiveId
    content_type: Literal["image_text", "video_monologue", "video_interview"]


class Generation(Input):
    kind: Literal["monologue", "series"]
    mode: Literal["template", "grok"] = "template"


class DraftEdit(Input):
    body: str = Field(min_length=1, max_length=24000)
    revision: float = Field(gt=0, allow_inf_nan=False)


class Publication(Input):
    platform: str = Field(min_length=1, max_length=40)
    channel: str = Field(min_length=1, max_length=100)
    url: str = Field(min_length=11, max_length=2000)
    published_at: datetime
    promotion: Literal["organic", "paid", "unknown"] = "unknown"
    publisher_id: PositiveId | None = None


class Metrics(Input):
    day: Literal[1, 3, 7]
    views: Count | None = None
    likes: Count | None = None
    comments: Count | None = None
    saves: Count | None = None
    shares: Count | None = None


class MetricsImport(Input):
    csv: str = Field(min_length=1, max_length=50000)


class CaseReview(Input):
    lesson: str = Field(min_length=10, max_length=2000)

class AngleNote(Input):
    body: str = Field(min_length=1, max_length=2000)
    request_id: UUID


def desk_router(desk: EditorialDesk, read_machine, team_owner_username: str = "") -> APIRouter:
    router = APIRouter(prefix="/api/v1/desk", tags=["创作工作台"])
    matrix = AccountMatrix(desk)
    draft_locks = [Lock() for _ in range(16)]

    owner_usernames = frozenset(
        u.strip().lower() for u in (team_owner_username or "").split(",") if u.strip()
    )

    def signed_in(request: Request) -> dict:
        actor = desk.account(request.cookies.get(SESSION_COOKIE))
        if not actor:
            raise HTTPException(401, "请使用个人账号登录")
        return actor

    def account(actor: dict = Depends(signed_in)) -> dict:
        if actor["must_change_password"]:
            raise HTTPException(403, "请先修改初始密码")
        return actor

    def can_manage_members(actor: dict) -> bool:
        is_super = bool(actor.get("is_super_admin")) or (actor["username"] in owner_usernames)
        return is_super and not actor["must_change_password"]

    def admin_actor(actor: dict = Depends(account)) -> dict:
        if actor["role"] not in ("editor", "admin") and not can_manage_members(actor):
            raise HTTPException(403, "需要管理员权限")
        return actor

    def hq_admin_actor(actor: dict = Depends(admin_actor)) -> dict:
        if not is_hq_actor(actor) and not can_manage_members(actor):
            raise HTTPException(403, "仅总部管理员或超级管理员可执行全局配置操作")
        return actor

    editor = admin_actor

    def team_owner(actor: dict = Depends(account)) -> dict:
        if not can_manage_members(actor):
            raise HTTPException(403, "仅超级管理员可管理成员和查看登录报表")
        return actor

    def session_account(actor: dict) -> dict:
        is_super = bool(actor.get("is_super_admin")) or (actor["username"] in owner_usernames)
        eff_role = "admin" if (is_super or actor["role"] in ("admin", "editor")) else "agent"
        return {
            **actor,
            "role": eff_role,
            "is_super_admin": is_super,
            "model_enabled": llm_enabled_for_desk(),
            "can_manage_members": is_super and not actor["must_change_password"],
        }

    def establish(response: Response, actor: dict, token: str) -> dict:
        response.set_cookie(SESSION_COOKIE, token, httponly=True, secure=True, samesite="strict",
                            path="/", max_age=PASSWORD_SETUP_SECONDS if actor["must_change_password"] else SESSION_SECONDS)
        return session_account(actor)

    @router.post("/login")
    def login(data: Login, request: Request, response: Response):
        actor, token = desk.login(data.username, data.password, request.client.host if request.client else "unknown")
        desk.logout(request.cookies.get(SESSION_COOKIE))
        return establish(response, actor, token)

    @router.post("/activate")
    def activate(data: Activation, request: Request, response: Response):
        actor, token = desk.activate(data.code, data.password)
        desk.logout(request.cookies.get(SESSION_COOKIE))
        return establish(response, actor, token)

    @router.post("/logout")
    def logout(request: Request, response: Response):
        desk.logout(request.cookies.get(SESSION_COOKIE))
        response.delete_cookie(SESSION_COOKIE, httponly=True, secure=True, samesite="strict", path="/")
        return {"status": "ok"}

    @router.get("/me")
    def me(actor: dict = Depends(signed_in)):
        return session_account(actor)

    @router.get("/lingxi-report/{page}", response_class=FileResponse)
    def lingxi_report(page: LingxiPage, actor: dict = Depends(admin_actor)):
        source = LINGXI_REPORT / f"{page}.json"
        if not source.is_file():
            raise HTTPException(404, "本期报告尚未归档")
        return FileResponse(source, media_type="application/json")

    @router.get("/lingxi-report/covers/{filename}", response_class=FileResponse)
    def lingxi_cover(filename: LingxiCover, actor: dict = Depends(admin_actor)):
        source = LINGXI_REPORT / "covers" / filename
        if not source.is_file():
            raise HTTPException(404, "原封面尚未归档")
        return FileResponse(source)

    @router.post("/password")
    def password(data: PasswordChange, request: Request, response: Response, actor: dict = Depends(signed_in)):
        if (data.old_password is None or data.confirmation is not None) and data.confirmation != data.new_password:
            raise DeskError("两次输入的新密码不一致")
        actor, token = desk.change_password(request.cookies[SESSION_COOKIE], actor, data.old_password, data.new_password)
        return establish(response, actor, token)

    @router.post("/invitations")
    def invite(data: Invitation, actor: dict = Depends(team_owner)):
        try:
            target_org = validate_org(data.org)
        except ValueError as err:
            raise DeskError(str(err), 422) from err
        return desk.invite(data.username, data.display_name, data.role, actor, org=target_org)

    @router.post("/members", status_code=201)
    def create_member(data: MemberProvisionItem, actor: dict = Depends(team_owner)):
        created = desk.provision_members([data.model_dump()], actor)
        return created[0]

    @router.post("/members/batch", status_code=201)
    def create_members_batch(data: MemberBatchProvision, actor: dict = Depends(team_owner)):
        created = desk.provision_members([item.model_dump() for item in data.items], actor)
        return {"count": len(created), "items": created}

    @router.patch("/members/{member_id}")
    def patch_member(member_id: PositiveId, data: MemberUpdate, actor: dict = Depends(team_owner)):
        changes = data.model_dump(exclude_unset=True)
        if not changes:
            raise DeskError("请至少提供一项待修改的成员属性", 422)
        return desk.update_member(member_id, changes, actor)

    @router.post("/members/{member_id}/reset-password")
    def reset_member_password(
        member_id: PositiveId,
        data: MemberPasswordReset | None = None,
        actor: dict = Depends(team_owner),
    ):
        pw = data.initial_password if data is not None else None
        return desk.reset_member_password(member_id, pw, actor)

    @router.get("/activity", dependencies=[Depends(team_owner)])
    def activity():
        return {"items": desk.account_activity()}

    @router.get("/login-report", dependencies=[Depends(team_owner)])
    def login_report(days: Literal["7", "14", "30"] = "7"):
        return desk.login_report(int(days))

    @router.get("/team")
    def team(actor: dict = Depends(admin_actor)):
        return {"items": desk.team(actor)}

    @router.get("/topics/{topic_id}/options")
    def options(topic_id: PositiveId, snapshot_id: PositiveId, track: Track,
                include_grok: bool = True, actor: dict = Depends(admin_actor)):
        result = topic_options(desk.archive, topic_id, snapshot_id, track, include_grok=include_grok)
        marks = desk.marks(actor)
        for option in result["options"]:
            option["selected"] = option["option_id"] in marks
        return result

    @router.get("/marks")
    def marks(actor: dict = Depends(admin_actor)):
        return {"marks": desk.marks(actor)}

    def resolve_option(data: OptionSource) -> dict:
        if data.run_id and data.result_index:
            option = grok_option(desk.archive, data.run_id, data.result_index)
        elif data.topic_id and data.snapshot_id and data.track:
            options = topic_options(desk.archive, data.topic_id, data.snapshot_id, data.track,
                                    include_grok=not data.option_id.startswith("preset:"))["options"]
            option = next((item for item in options if item["option_id"] == data.option_id), None)
        else:
            raise DeskError("选题缺少榜单或推理来源")
        if not option or option["option_id"] != data.option_id:
            raise DeskError("该选题方向已更新，请刷新页面", 409)
        return option

    @router.put("/choices")
    def choose(data: Choice, actor: dict = Depends(admin_actor)):
        return desk.choose(actor, resolve_option(data), data.selected)

    @router.get("/claims")
    def claims(topic_id: PositiveId, track: Track, actor: dict = Depends(admin_actor)):
        return {"items": desk.claims(actor, topic_id, track)}

    @router.put("/claims")
    def claim(data: ChoiceClaim, actor: dict = Depends(admin_actor)):
        return desk.claim(actor, resolve_option(data), data.publishing_account_id, data.content_type)

    @router.get("/choices")
    def choices(track: Track | None = None, before: PositiveId | None = None,
                limit: Annotated[int, Query(ge=1, le=50)] = 20, owner: PositiveId | None = None,
                direction: Annotated[str | None, Query(max_length=40)] = None,
                platform: Annotated[str | None, Query(max_length=40)] = None,
                search: Annotated[str | None, Query(max_length=120)] = None,
                actor: dict = Depends(admin_actor)):
        return desk.recent_choices(actor, track=track, before=before, limit=limit, owner=owner,
                                   direction=direction, platform=platform, search=search)

    @router.post("/notes/{run_id}/{result_index}", status_code=201)
    def add_angle_note(run_id: Annotated[str, Field(min_length=1, max_length=100)],
                       result_index: Annotated[int, Field(ge=1, le=100)], data: AngleNote,
                       actor: dict = Depends(admin_actor)):
        option = grok_option(desk.archive, run_id, result_index)
        return {"id": desk.add_angle_note(actor, option, data.body, str(data.request_id))}

    @router.get("/notes")
    def angle_notes(track: Track | None = None, run_id: Annotated[str | None, Query(max_length=100)] = None,
                    result_index: Annotated[int | None, Query(ge=1, le=100)] = None,
                    before: PositiveId | None = None, limit: Annotated[int, Query(ge=1, le=50)] = 20,
                    actor: dict = Depends(admin_actor)):
        if result_index is not None and run_id is None:
            raise DeskError("查询切入点时需提供推理批次")
        return desk.angle_notes(actor, track=track, run_id=run_id, result_index=result_index, before=before, limit=limit)

    @router.get("/selection-history", dependencies=[Depends(read_machine)])
    def selection_history(track: Track | None = None, before: PositiveId | None = None,
                          limit: Annotated[int, Query(ge=1, le=100)] = 30):
        """Return selected angles without personal identifiers for Grok deduplication."""
        return desk.recent_choices(None, track=track, before=before, limit=limit)

    @router.post("/choices/{choice_id}/drafts")
    def draft(choice_id: PositiveId, data: Generation, actor: dict = Depends(admin_actor)):
        lock = draft_locks[choice_id % len(draft_locks)]
        if not lock.acquire(blocking=False):
            raise DeskError("有草稿正在生成，请稍后再试", 409)
        try:
            with desk.archive.connect() as db:
                choice = desk.choice(db, actor, choice_id)
                existing = db.execute("SELECT id FROM desk_drafts WHERE choice_id=? AND kind=?",
                                      (choice_id, data.kind)).fetchone()
                if existing:
                    return {"id": existing["id"]}
                if not choice["active"]:
                    raise DeskError("请先选取该方向", 409)
                references = desk.cases(db, choice["track"], choice["direction"], org=actor.get("org"))
                previous = [row["angle"] for row in db.execute("""
                    SELECT angle FROM desk_choices WHERE account_id=? AND track=? AND id<>?
                    ORDER BY selected_at DESC LIMIT 8
                """, (choice["account_id"], choice["track"], choice_id))]
                matrix_assignment = matrix.draft_assignment(db, choice)
            option = json.loads(choice["details"])
            if matrix_assignment:
                option["matrix"] = matrix_assignment
            body, generator = generate_draft(option, data.kind, references, data.mode == "grok", previous)
            draft_id = desk.save_draft(actor, choice_id, data.kind, body, generator, [ref["id"] for ref in references])
            return {"id": draft_id}
        finally:
            lock.release()

    @router.put("/drafts/{draft_id}")
    def edit(draft_id: PositiveId, data: DraftEdit, actor: dict = Depends(admin_actor)):
        desk.update_draft(actor, draft_id, data.body, data.revision)
        return {"id": draft_id}

    @router.post("/drafts/{draft_id}/publications")
    def publish(draft_id: PositiveId, data: Publication, actor: dict = Depends(admin_actor)):
        if data.published_at.utcoffset() is None:
            raise DeskError("发布时间需要时区")
        try:
            url = urlsplit(data.url)
            valid_url = url.scheme == "https" and url.hostname and not (url.username or url.password)
        except ValueError:
            valid_url = False
        if not valid_url or any(character.isspace() for character in data.url):
            raise DeskError("请提交有效的 HTTPS 作品链接")
        fields = data.model_dump()
        fields["url"] = urlunsplit((url.scheme, url.netloc.lower(), url.path, url.query, ""))
        fields["published_at"] = data.published_at.astimezone(timezone.utc).isoformat(timespec="seconds")
        return {"id": desk.publish(actor, draft_id, fields)}

    @router.put("/publications/{publication_id}/metrics")
    def metrics(publication_id: PositiveId, data: Metrics, actor: dict = Depends(admin_actor)):
        desk.record_metrics(actor, [(publication_id, data.model_dump())])
        return {"id": publication_id}

    @router.post("/metrics/import")
    def import_metrics(data: MetricsImport, actor: dict = Depends(admin_actor)):
        fields = ("publication_id", "day", "views", "likes", "comments", "saves", "shares")
        reader = csv.DictReader(io.StringIO(data.csv.lstrip("\ufeff")))
        if not reader.fieldnames or len(reader.fieldnames) != len(fields) or set(reader.fieldnames) != set(fields):
            raise DeskError("CSV 表头需包含 publication_id,day,views,likes,comments,saves,shares")
        rows = {}
        for line, row in enumerate(reader, start=2):
            if line > 201:
                raise DeskError("一次最多导入 200 行")
            try:
                if None in row or any(value is None for value in row.values()):
                    raise ValueError()
                publication_id = int(row.pop("publication_id"))
                if not 1 <= publication_id <= 9223372036854775807:
                    raise ValueError()
                values = Metrics(**{name: int(value) if value.strip() else None for name, value in row.items()})
                if (publication_id, values.day) in rows:
                    raise ValueError()
                rows[(publication_id, values.day)] = values.model_dump()
            except (ValidationError, ValueError):
                raise DeskError(f"CSV 第 {line} 行格式无效或含重复作品与观察日") from None
        if not rows:
            raise DeskError("CSV 中没有表现数据")
        desk.record_metrics(actor, [(publication_id, metric) for (publication_id, _), metric in rows.items()])
        return {"count": len(rows)}

    @router.put("/publications/{publication_id}/case")
    def review(publication_id: PositiveId, data: CaseReview, actor: dict = Depends(admin_actor)):
        return {"id": desk.approve_case(actor, publication_id, data.lesson)}

    @router.get("/cases")
    def cases(track: Track, actor: dict = Depends(admin_actor)):
        with desk.archive.connect() as db:
            return {"items": desk.cases(db, track, "", limit=30, org=actor.get("org"))}

    router.include_router(matrix_router(matrix, admin_actor, hq_admin_actor, read_machine))
    router.include_router(publishing_accounts_router(desk, account))
    router.include_router(note_router(desk, account))
    router.include_router(fans_router(desk, account))
    router.include_router(accounts_overview_router(desk, admin_actor))
    router.include_router(hotspot_briefing_router(desk, admin_actor))
    router.include_router(curated_topics_router(desk, admin_actor, team_owner))
    router.include_router(hotspot_dispatch_router(desk, admin_actor, hq_admin_actor))
    router.include_router(matrix_dashboard_router(desk, admin_actor, hq_admin_actor))
    router.include_router(matrix_funnel_router(desk, admin_actor))
    router.include_router(spark_studio_router(desk, admin_actor))
    router.include_router(platform_insights_router(desk, admin_actor))
    router.include_router(agent_studio_router(desk, account))
    router.include_router(persona_onboarding_router(desk, account))
    return router
