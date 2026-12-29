"""Shared authenticated follower uploads and Shanghai-day observations."""
from __future__ import annotations

from datetime import timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Header, Request, Response
from pydantic import Field, ValidationError
from starlette.concurrency import run_in_threadpool

from .desk import DeskError
from .note_ingest import EXTENSION_ORIGIN

SHANGHAI = timezone(timedelta(hours=8))
Count = Annotated[int, Field(strict=True, ge=0, le=10**10)]


def record_daily(db, account, data, now):
    aid = account["id"]
    day = data.captured_at.astimezone(SHANGHAI).date().isoformat()
    captured = data.captured_at.timestamp()
    # One point per Shanghai day, even when both rolling windows are uploaded.
    # Never add rolling-window gains together or overwrite newer observations.
    saved = db.execute("""
        INSERT INTO desk_account_follower_logs(publishing_account_id,observed_day,followers_count,updated_at)
        VALUES (?,?,?,?) ON CONFLICT(publishing_account_id,observed_day) DO UPDATE SET
            followers_count=excluded.followers_count, updated_at=excluded.updated_at
        WHERE excluded.updated_at > desk_account_follower_logs.updated_at
    """, (aid, day, data.followers_count, captured)).rowcount
    latest = db.execute("""
        SELECT MAX(observed_day) FROM desk_account_follower_logs WHERE publishing_account_id=?
    """, (aid,)).fetchone()[0]
    current = bool(saved and latest == day)
    if current and account["followers_count"] != data.followers_count:
        db.execute("""
            UPDATE desk_publishing_accounts SET followers_count=?,updated_at=?,revision=revision+1 WHERE id=?
        """, (data.followers_count, now, aid))
    return current


def snapshot_router(desk, session_cookie, path, model, save_snapshot):
    router = APIRouter()

    @router.post(path, status_code=201)
    async def upload(request: Request, response: Response, key: Annotated[str, Header(alias="Idempotency-Key")]):
        if request.headers.get("origin") != EXTENSION_ORIGIN:
            raise DeskError("请从笔记数据采集扩展上传", 403)
        actor = await run_in_threadpool(desk.account, request.cookies.get(session_cookie))
        if not actor or actor["must_change_password"]:
            raise DeskError("请登录热点工作台", 401)
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 16384:
                raise DeskError("关注人数超出大小限制", 413)
            raw.extend(chunk)
        try:
            data = model.model_validate_json(bytes(raw))
        except ValidationError:
            raise DeskError("关注人数格式不正确，请刷新后重试", 422) from None
        if key != str(data.batch_id):
            raise DeskError("提交编号与采集记录不一致", 422)
        result, created = await run_in_threadpool(save_snapshot, desk, actor, data)
        if not created:
            response.status_code = 200
        return result

    return router
