"""Server-side account matrix and attributed editorial classifications."""
from __future__ import annotations

import json
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .archive import iso
from .creations import grok_option
from .desk import DeskError, EditorialDesk
from .editorial import Track
from .matrix_planning import Planning, default_planning

Key = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")]
Title = Annotated[str, Field(min_length=1, max_length=100)]
PositiveId = Annotated[int, Field(gt=0, le=9223372036854775807)]
Role = Literal["lead", "support"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Pillar(Input):
    id: Key
    name: Title


class Cell(Input):
    pillar_id: Key
    title: Title
    role: Role


class Profile(Input):
    id: Key
    name: Title
    voice: str = Field(max_length=500)
    platform: str = Field(max_length=80)
    stage: str = Field(max_length=40)
    cells: list[Cell] = Field(max_length=20)


class ContentAccount(Input):
    id: Key
    name: Title
    profile_id: Key
    platform: Title
    handle: str = Field(max_length=160)
    active: bool = True


class Column(Input):
    name: Title
    description: str = Field(max_length=400)


class Series(Input):
    name: Title
    profile_id: Key
    pillar_id: Key
    regular: Title
    hotspot: Title
    followup: Title


class Catalog(Input):
    pillars: list[Pillar] = Field(max_length=20)
    profiles: list[Profile] = Field(max_length=60)
    accounts: list[ContentAccount] = Field(max_length=120)
    evergreen: list[Column] = Field(max_length=20)
    series: list[Series] = Field(max_length=30)
    planning: Planning | None = None

    @model_validator(mode="after")
    def check_links(self):
        pillars = {pillar.id for pillar in self.pillars}
        profiles = {profile.id: profile for profile in self.profiles}
        if len(pillars) != len(self.pillars) or len(profiles) != len(self.profiles):
            raise ValueError("内容方向或 IP 标识重复")
        if len({account.id for account in self.accounts}) != len(self.accounts):
            raise ValueError("内容账号标识重复")
        for profile in self.profiles:
            keys = {cell.pillar_id for cell in profile.cells}
            if len(keys) != len(profile.cells) or not keys.issubset(pillars):
                raise ValueError("IP 下的内容方向须存在且只能配置一次")
        if any(account.profile_id not in profiles for account in self.accounts):
            raise ValueError("内容账号须关联已有 IP")
        for series in self.series:
            profile = profiles.get(series.profile_id)
            if not profile or not any(cell.pillar_id == series.pillar_id for cell in profile.cells):
                raise ValueError("系列须关联已有 IP 和内容方向")
        return self


class CatalogUpdate(Input):
    revision: int = Field(ge=1)
    catalog: Catalog


class Assignment(Input):
    profile_id: Key | None = None
    pillar_id: Key | None = None
    account_id: Key | None = None
    path_id: Key | None = None
    revision: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def check_destination(self):
        if self.path_id:
            if self.profile_id or self.pillar_id or self.account_id:
                raise ValueError("一次登记只能选择一条创作路径")
        elif not self.profile_id or not self.pillar_id:
            raise ValueError("请选择创作路径，或选择原有 IP 与内容方向")
        return self


def health_catalog() -> Catalog:
    pillars = [
        ("food", "饮食与养生"), ("activity", "日常运动"), ("sleep", "睡眠与放松"),
        ("care", "照护与慢病"), ("screening", "体检与早筛"), ("insurance", "保险服务"),
    ]
    profiles = [
        ("family", "家庭健康倡导型", "用家庭约定带动实践", "微信视频号", "首发",
         [("food", "家庭饮食约定", "support"), ("activity", "全家一起活动", "support"),
          ("sleep", "规律作息与放松", "lead"), ("care", "家人随访分工", "support")]),
        ("diet", "日常饮食示范型", "用实物演示怎么选", "小红书", "首发",
         [("food", "日常饮食与节气餐", "lead")]),
        ("elder", "长辈照护陪伴型", "从成年子女视角讲", "微信视频号", "首发",
         [("care", "陪诊与随访协作", "lead"), ("screening", "复查资料交接", "support")]),
        ("child", "少儿就医导航型", "把家长遇到的问题拆成步骤", "小红书", "首发",
         [("sleep", "家庭作息协作", "support"), ("care", "少儿就医准备", "lead")]),
        ("light-exercise", "轻运动实践型", "实拍普通人如何开始", "抖音", "首发",
         [("activity", "日常运动入门", "lead")]),
        ("checkup", "体检流程导航型", "用清单帮读者准备下一步", "小红书", "试刊",
         [("screening", "报告整理与复查", "lead")]),
        ("tcm", "中医养生解读型", "由认证中医师讲来源与边界", "小红书优先", "认证合作",
         [("food", "节气养生与食养", "lead"), ("sleep", "节气作息与身心调养", "support")]),
        ("cardiovascular", "心脑血管专科型", "由认证专科人员解释", "视频号优先", "认证合作",
         [("care", "防治政策与随访", "lead"), ("screening", "专科风险评估科普", "support")]),
        ("screening-decision", "筛查决策解读型", "由认证专业人员讲适用范围", "抖音优先", "认证合作",
         [("screening", "适用人群与局限", "lead")]),
        ("claims", "保险流程说明型", "用情景演绎讲办理流程", "小红书优先", "授权后",
         [("insurance", "理赔材料与补件", "lead")]),
    ]
    evergreen = [
        ("好好吃饭", "看懂标签，选一餐"), ("好好运动", "从散步等日常活动开始"),
        ("好好睡觉", "安排可持续的作息"), ("好好放松", "在日程里留休息时间"),
        ("好好早筛", "了解适用性，准备问诊"),
    ]
    return Catalog(
        pillars=[Pillar(id=key, name=name) for key, name in pillars],
        profiles=[
            Profile(id=key, name=name, voice=voice, platform=platform, stage=stage,
                    cells=[Cell(pillar_id=column, title=title, role=role) for column, title, role in cells])
            for key, name, voice, platform, stage, cells in profiles
        ],
        accounts=[], evergreen=[Column(name=name, description=description) for name, description in evergreen],
        series=[
            Series(name="心脑血管随访系列", profile_id="cardiovascular", pillar_id="care",
                   regular="家庭血压记录，医生怎么看？", hotspot="基层慢病服务政策，和谁有关？",
                   followup="下次随访前，要带哪些资料？"),
            Series(name="节气养生系列", profile_id="tcm", pillar_id="food",
                   regular="节气养生，哪些说法有出处？", hotspot="冬至养生热议，哪些说法有依据？",
                   followup="下一节气，日常作息怎么安排？"),
        ],
    )


SCHEMA = """
CREATE TABLE IF NOT EXISTS desk_matrix_catalog (
    track TEXT PRIMARY KEY, revision INTEGER NOT NULL, payload TEXT NOT NULL,
    updated_at REAL NOT NULL, updated_by INTEGER REFERENCES desk_accounts(id)
);
CREATE TABLE IF NOT EXISTS desk_matrix_assignments (
    id INTEGER PRIMARY KEY, author_id INTEGER NOT NULL REFERENCES desk_accounts(id),
    run_id TEXT NOT NULL REFERENCES inference_runs(run_id), result_index INTEGER NOT NULL,
    topic_id INTEGER NOT NULL, topic_title TEXT NOT NULL, angle TEXT NOT NULL, track TEXT NOT NULL,
    profile_id TEXT NOT NULL, pillar_id TEXT NOT NULL, account_key TEXT NOT NULL,
    destination TEXT NOT NULL, registered_at REAL NOT NULL,
    UNIQUE(author_id,run_id,result_index,profile_id,pillar_id,account_key)
);
CREATE INDEX IF NOT EXISTS desk_matrix_assigned_track ON desk_matrix_assignments(track,id);
"""


class AccountMatrix:
    def __init__(self, desk: EditorialDesk):
        self.desk = desk
        with desk.archive.connect() as db:
            db.executescript(SCHEMA)
            for track, catalog in (("health", health_catalog()), ("ai", Catalog(
                pillars=[], profiles=[], accounts=[], evergreen=[], series=[])), ("insurance", Catalog(
                pillars=[], profiles=[], accounts=[], evergreen=[], series=[]))):
                catalog.planning = default_planning(track)
                db.execute("INSERT OR IGNORE INTO desk_matrix_catalog VALUES (?,1,?,?,NULL)",
                           (track, catalog.model_dump_json(), time.time()))
            desk.migrate_insurance_records(db, "desk_matrix_assignments")

    @staticmethod
    def read(db, track: Track) -> dict:
        row = db.execute("SELECT * FROM desk_matrix_catalog WHERE track=?", (track,)).fetchone()
        catalog = json.loads(row["payload"])
        if catalog.get("planning") is None:
            catalog["planning"] = default_planning(track).model_dump()
        return {"track": track, "revision": row["revision"], "catalog": catalog}

    def save(self, actor: dict, track: Track, data: CatalogUpdate) -> dict:
        with self.desk.write() as db:
            catalog = data.catalog.model_dump()
            if data.catalog.planning is None:
                catalog["planning"] = self.read(db, track)["catalog"]["planning"]
            updated = db.execute("""
                UPDATE desk_matrix_catalog SET revision=revision+1,payload=?,updated_at=?,updated_by=?
                WHERE track=? AND revision=?
            """, (json.dumps(catalog, ensure_ascii=False), time.time(), actor["id"], track, data.revision))
            if not updated.rowcount:
                raise DeskError("矩阵配置已更新，请刷新后再保存", 409)
            self.desk.activity(db, actor["id"], "matrix_config")
            return self.read(db, track)

    @staticmethod
    def legacy_destination(catalog: dict, data: Assignment) -> dict:
        profile = next((item for item in catalog["profiles"] if item["id"] == data.profile_id), None)
        cell = next((item for item in profile["cells"] if item["pillar_id"] == data.pillar_id), None) if profile else None
        if not profile or not cell:
            raise DeskError("请选择已配置的 IP 和内容方向", 409)
        pillar = next(item for item in catalog["pillars"] if item["id"] == data.pillar_id)
        account = None
        if data.account_id:
            account = next((item for item in catalog["accounts"] if item["id"] == data.account_id
                            and item["profile_id"] == data.profile_id and item["active"]), None)
            if not account:
                raise DeskError("该内容账号不属于这个 IP，或已停用", 409)
        series = [item for item in catalog["series"] if item["profile_id"] == data.profile_id
                  and item["pillar_id"] == data.pillar_id]
        return {"profile_name": profile["name"], "voice": profile["voice"], "platform": profile["platform"],
                "stage": profile["stage"], "pillar_name": pillar["name"], "content_angle": cell["title"],
                "role": cell["role"], "account": account, "series": series}

    @staticmethod
    def planning_destination(planning: dict, path_id: str) -> dict:
        path = next((item for item in planning["paths"] if item["id"] == path_id), None)
        if not path:
            raise DeskError("这条创作路径已变更，请重新打开矩阵选择", 409)
        ip = next(item for item in planning["ips"] if item["id"] == path["ip_id"])
        content = next(item for item in planning["contents"] if item["id"] == path["content_id"])
        goal = next(item for item in planning["goals"] if item["id"] == path["goal_id"])
        return {"path": path, "ip": ip, "content": content, "goal": goal}

    def assign(self, actor: dict, option: dict, data: Assignment) -> int:
        with self.desk.write() as db:
            active = self.read(db, option["track"])
            catalog = active["catalog"]
            profile_id, pillar_id, account_key = data.profile_id, data.pillar_id, data.account_id or ""
            if data.path_id:
                if data.revision is not None and data.revision != active["revision"]:
                    raise DeskError("矩阵已更新，请重新打开后选择创作路径", 409)
                destination = self.planning_destination(catalog["planning"], data.path_id)
                # The colon separates these identifiers from all legacy profile keys.
                profile_id, pillar_id = "planning:path", data.path_id
                path = destination["path"]
                account_key = ":".join((path["ip_id"], path["content_id"], path["goal_id"]))
            else:
                destination = self.legacy_destination(catalog, data)
            destination["revision"] = active["revision"]
            row = db.execute("""
                INSERT INTO desk_matrix_assignments(author_id,run_id,result_index,topic_id,topic_title,angle,track,
                    profile_id,pillar_id,account_key,destination,registered_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(author_id,run_id,result_index,profile_id,pillar_id,account_key) DO NOTHING RETURNING id
            """, (actor["id"], option["run_id"], option["result_index"], option["topic_id"], option["topic_title"],
                  option["angle"], option["track"], profile_id, pillar_id, account_key,
                  json.dumps(destination, ensure_ascii=False), time.time())).fetchone()
            if row:
                self.desk.activity(db, actor["id"], "matrix_assignment", row["id"])
                return row["id"]
            return db.execute("""
                SELECT id FROM desk_matrix_assignments
                WHERE author_id=? AND run_id=? AND result_index=? AND profile_id=? AND pillar_id=? AND account_key=?
            """, (actor["id"], option["run_id"], option["result_index"], profile_id,
                  pillar_id, account_key)).fetchone()[0]

    def assignments(self, actor: dict, track: Track, run_id: str | None, result_index: int | None,
                    before: int | None, limit: int) -> dict:
        owner = actor["id"] if actor["role"] == "agent" else None
        actor_org = actor.get("org") or "总部"
        org_filter = None if actor_org == "总部" else actor_org
        with self.desk.archive.connect() as db:
            rows = db.execute("""
                SELECT m.id,m.run_id,m.result_index,m.topic_id,m.topic_title,m.angle,m.destination,
                       m.registered_at,a.display_name AS registered_by
                FROM desk_matrix_assignments m JOIN desk_accounts a ON a.id=m.author_id
                WHERE m.track=:track AND (:owner IS NULL OR m.author_id=:owner)
                    AND (:org IS NULL OR COALESCE(NULLIF(a.org,''),'总部')=:org)
                    AND (:run IS NULL OR m.run_id=:run) AND (:idx IS NULL OR m.result_index=:idx)
                    AND (:before IS NULL OR m.id<:before) ORDER BY m.id DESC LIMIT :limit
            """, {"track": track, "owner": owner, "org": org_filter, "run": run_id, "idx": result_index,
                  "before": before, "limit": limit + 1}).fetchall()
        items = [{**dict(row), "destination": json.loads(row["destination"]),
                  "registered_at": iso(row["registered_at"])} for row in rows[:limit]]
        return {"items": items, "next_before": items[-1]["id"] if len(rows) > limit else None}

    @staticmethod
    def draft_assignment(db, choice) -> dict | None:
        if not choice["run_id"]:
            return None
        row = db.execute("""
            SELECT destination FROM desk_matrix_assignments WHERE author_id=? AND run_id=? AND result_index=?
            ORDER BY id DESC LIMIT 1
        """, (choice["account_id"], choice["run_id"], choice["result_index"])).fetchone()
        return json.loads(row["destination"]) if row else None


def matrix_router(matrix: AccountMatrix, account, editor, read_machine) -> APIRouter:
    router = APIRouter(prefix="/matrix")

    @router.get("/catalog", dependencies=[Depends(account)])
    def catalog(track: Track = "health"):
        with matrix.desk.archive.connect() as db:
            return matrix.read(db, track)

    @router.get("/reference", dependencies=[Depends(read_machine)])
    def reference(track: Track = "health"):
        """Read account-matrix editorial planning with the Grok read token."""
        with matrix.desk.archive.connect() as db:
            result = matrix.read(db, track)
        result["catalog"].pop("accounts")
        return result

    @router.put("/catalog")
    def update(data: CatalogUpdate, track: Track, actor: dict = Depends(editor)):
        return matrix.save(actor, track, data)

    @router.post("/assignments/{run_id}/{result_index}", status_code=201)
    def assign(run_id: Annotated[str, Field(min_length=1, max_length=100)],
               result_index: Annotated[int, Field(ge=1, le=100)], data: Assignment,
               actor: dict = Depends(account)):
        option = grok_option(matrix.desk.archive, run_id, result_index)
        return {"id": matrix.assign(actor, option, data)}

    @router.get("/assignments")
    def assignments(track: Track, run_id: Annotated[str | None, Query(max_length=100)] = None,
                    result_index: Annotated[int | None, Query(ge=1, le=100)] = None,
                    before: PositiveId | None = None, limit: Annotated[int, Query(ge=1, le=50)] = 20,
                    actor: dict = Depends(account)):
        if result_index is not None and run_id is None:
            raise DeskError("查询切入点时需提供推理批次")
        return matrix.assignments(actor, track, run_id, result_index, before, limit)

    return router
