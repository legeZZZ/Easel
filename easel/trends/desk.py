"""Personal accounts and the editorial history shared by the hotspot workbench."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import time
import unicodedata
from contextlib import contextmanager
from datetime import datetime, time as midnight_time, timedelta, timezone
from statistics import median

from .archive import HotspotArchive, iso
from .editorial import insurance_category

SESSION_SECONDS = 12 * 3600
PASSWORD_SETUP_SECONDS = 15 * 60
INVITE_SECONDS = 48 * 3600
LOGIN_WINDOW = 15 * 60
USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{1,39}$")
INITIAL_PASSWORD_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"


def generate_initial_password() -> str:
    return "Aimcn-" + "".join(secrets.choice(INITIAL_PASSWORD_ALPHABET) for _ in range(8))


def normalize_role(role: str | None) -> str:
    cleaned = (role or "agent").strip()
    if cleaned in ("admin", "editor"):
        return "admin"
    if cleaned == "agent":
        return "agent"
    raise DeskError("账号角色须为普通账号或管理员账号", 422)


def validate_password_strength(password: str, label: str = "密码") -> str:
    if not isinstance(password, str) or len(password) < 8 or len(password) > 256:
        raise DeskError(f"{label}长度须在 8 至 256 个字符之间", 422)
    if not password.strip():
        raise DeskError(f"{label}不能全部为空白字符", 422)
    return password

SCHEMA = """
CREATE TABLE IF NOT EXISTS desk_accounts (
    id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE, display_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('agent','editor','admin')), password_hash TEXT,
    invite_hash TEXT UNIQUE, invite_expires REAL, created_at REAL NOT NULL,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    org TEXT NOT NULL DEFAULT '总部'
);
CREATE TABLE IF NOT EXISTS desk_sessions (
    token_hash TEXT PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES desk_accounts(id), expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS desk_login_attempts (identity TEXT NOT NULL, attempted_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS desk_login_attempts_at ON desk_login_attempts(attempted_at);
CREATE TABLE IF NOT EXISTS desk_activity (
    id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES desk_accounts(id),
    action TEXT NOT NULL, object_id INTEGER, occurred_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS desk_activity_login_time ON desk_activity(occurred_at,account_id)
WHERE action IN ('login','activate');
CREATE TABLE IF NOT EXISTS desk_choices (
    id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES desk_accounts(id), topic_id INTEGER NOT NULL,
    track TEXT NOT NULL, direction TEXT NOT NULL, option_id TEXT NOT NULL, topic_title TEXT NOT NULL,
    angle TEXT NOT NULL, details TEXT NOT NULL, run_id TEXT, result_index INTEGER,
    selected_at REAL NOT NULL, active INTEGER NOT NULL DEFAULT 1,
    UNIQUE(account_id, option_id)
);
CREATE INDEX IF NOT EXISTS desk_choices_account ON desk_choices(account_id, id);
CREATE INDEX IF NOT EXISTS desk_choices_topic ON desk_choices(topic_id, id);
CREATE TABLE IF NOT EXISTS desk_choice_claims (
    choice_id INTEGER PRIMARY KEY REFERENCES desk_choices(id),
    publishing_account_id INTEGER NOT NULL REFERENCES desk_publishing_accounts(id),
    content_type TEXT NOT NULL CHECK(content_type IN ('image_text','video_monologue','video_interview')),
    claimed_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS desk_drafts (
    id INTEGER PRIMARY KEY, choice_id INTEGER NOT NULL REFERENCES desk_choices(id), kind TEXT NOT NULL,
    body TEXT NOT NULL, generator TEXT NOT NULL, case_ids TEXT NOT NULL, generated_at REAL NOT NULL,
    updated_at REAL NOT NULL, updated_by INTEGER NOT NULL REFERENCES desk_accounts(id),
    UNIQUE(choice_id, kind)
);
CREATE TABLE IF NOT EXISTS desk_publications (
    id INTEGER PRIMARY KEY, draft_id INTEGER NOT NULL REFERENCES desk_drafts(id),
    platform TEXT NOT NULL, channel TEXT NOT NULL, url TEXT NOT NULL UNIQUE, published_at TEXT NOT NULL,
    promotion TEXT NOT NULL, body TEXT NOT NULL, publisher_id INTEGER NOT NULL REFERENCES desk_accounts(id),
    recorded_by INTEGER NOT NULL REFERENCES desk_accounts(id),
    recorded_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS desk_metrics (
    publication_id INTEGER NOT NULL REFERENCES desk_publications(id), day INTEGER NOT NULL,
    views INTEGER, likes INTEGER, comments INTEGER, saves INTEGER, shares INTEGER,
    recorded_by INTEGER NOT NULL REFERENCES desk_accounts(id), recorded_at REAL NOT NULL,
    PRIMARY KEY(publication_id, day)
);
CREATE TABLE IF NOT EXISTS desk_cases (
    id INTEGER PRIMARY KEY, publication_id INTEGER NOT NULL UNIQUE REFERENCES desk_publications(id),
    lesson TEXT NOT NULL, reviewer_id INTEGER NOT NULL REFERENCES desk_accounts(id), reviewed_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS desk_angle_notes (
    id INTEGER PRIMARY KEY, author_id INTEGER NOT NULL REFERENCES desk_accounts(id),
    run_id TEXT NOT NULL REFERENCES inference_runs(run_id), result_index INTEGER NOT NULL,
    topic_id INTEGER NOT NULL, topic_title TEXT NOT NULL, track TEXT NOT NULL, angle TEXT NOT NULL,
    body TEXT NOT NULL, registered_at REAL NOT NULL, request_id TEXT NOT NULL,
    UNIQUE(author_id,request_id)
);
CREATE INDEX IF NOT EXISTS desk_angle_notes_context ON desk_angle_notes(run_id,result_index,id);
CREATE INDEX IF NOT EXISTS desk_angle_notes_track ON desk_angle_notes(track,id);
"""


class DeskError(ValueError):
    def __init__(self, message: str, code: int = 400):
        super().__init__(message)
        self.code = code


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    result = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}:{result.hex()}"


class EditorialDesk:
    def __init__(self, archive: HotspotArchive, *, team_owner_username: str = ""):
        self.archive = archive
        self.owner_usernames = frozenset(
            u.strip().lower() for u in (team_owner_username or "").split(",") if u.strip()
        )
        self.dummy_hash = password_hash(secrets.token_hex(24))
        with archive.connect() as db:
            db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(desk_accounts)")}
            if "must_change_password" not in columns:
                db.execute("ALTER TABLE desk_accounts ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0")
            if "org" not in columns:
                db.execute("ALTER TABLE desk_accounts ADD COLUMN org TEXT NOT NULL DEFAULT '总部'")
            if "is_super_admin" not in columns:
                db.execute("ALTER TABLE desk_accounts ADD COLUMN is_super_admin INTEGER NOT NULL DEFAULT 0")
            if "disabled" not in columns:
                db.execute("ALTER TABLE desk_accounts ADD COLUMN disabled INTEGER NOT NULL DEFAULT 0")
            db.execute("UPDATE desk_accounts SET role='admin' WHERE role='editor'")
            if self.owner_usernames:
                placeholders = ",".join("?" for _ in self.owner_usernames)
                db.execute(
                    f"UPDATE desk_accounts SET is_super_admin=1, role='admin' WHERE username IN ({placeholders})",
                    tuple(self.owner_usernames),
                )
            publication_columns = {row["name"] for row in db.execute("PRAGMA table_info(desk_publications)")}
            if "publishing_account_id" not in publication_columns:
                db.execute("ALTER TABLE desk_publications ADD COLUMN publishing_account_id INTEGER REFERENCES desk_publishing_accounts(id)")
                db.execute("ALTER TABLE desk_publications ADD COLUMN content_type TEXT")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='desk_sessions_single_account'").fetchone():
                db.execute("DELETE FROM desk_sessions WHERE rowid NOT IN (SELECT MAX(rowid) FROM desk_sessions GROUP BY account_id)")
                db.execute("CREATE UNIQUE INDEX desk_sessions_single_account ON desk_sessions(account_id)")
            for row in db.execute("""
                SELECT id,track,angle,topic_title,details FROM desk_choices
                WHERE direction='health_insurance' AND (track='health' OR json_extract(details,'$.category') IS NULL)
            """).fetchall():
                details = json.loads(row["details"])
                details["track"] = "insurance"
                details["category"] = insurance_category(details.get("category"), row["angle"],
                                                         details.get("reason", ""), row["topic_title"])
                if row["track"] == "insurance" and details["category"] is None:
                    continue
                db.execute("UPDATE desk_choices SET track='insurance',details=? WHERE id=?",
                           (json.dumps(details, ensure_ascii=False), row["id"]))
            self.migrate_insurance_records(db, "desk_angle_notes")
        from .publishing_accounts import ensure_publishing_accounts_schema
        ensure_publishing_accounts_schema(archive)

    @contextmanager
    def write(self):
        with self.archive.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    @staticmethod
    def migrate_insurance_records(db, table: str) -> None:
        db.execute(f"""
            UPDATE {table} AS entry SET track='insurance'
            WHERE track='health' AND EXISTS (
                SELECT 1 FROM inference_runs r WHERE r.run_id=entry.run_id
                AND json_extract(r.payload,'$.results[' || (entry.result_index - 1) || '].direction')='health_insurance'
            )
        """)

    @staticmethod
    def activity(db, account_id: int, action: str, object_id: int | None = None) -> None:
        db.execute("INSERT INTO desk_activity(account_id,action,object_id,occurred_at) VALUES (?,?,?,?)",
                   (account_id, action, object_id, time.time()))

    def public_account(self, row) -> dict:
        keys = row.keys() if hasattr(row, "keys") else ()
        is_super = bool(row["is_super_admin"]) if "is_super_admin" in keys else False
        if row["username"] in self.owner_usernames:
            is_super = True
        eff_role = "admin" if (is_super or row["role"] in ("admin", "editor")) else "agent"
        return {
            "id": row["id"],
            "username": row["username"],
            "display_name": row["display_name"],
            "role": eff_role,
            "is_super_admin": is_super,
            "disabled": bool(row["disabled"]) if "disabled" in keys else False,
            "org": (row["org"] if "org" in keys and row["org"] else "总部"),
            "must_change_password": bool(row["must_change_password"]),
        }

    def _count_active_super_admins(self, db) -> int:
        if self.owner_usernames:
            placeholders = ",".join("?" for _ in self.owner_usernames)
            row = db.execute(
                f"""
                SELECT COUNT(*) FROM desk_accounts
                WHERE (COALESCE(is_super_admin, 0) = 1 OR username IN ({placeholders}))
                  AND COALESCE(disabled, 0) = 0
                  AND password_hash IS NOT NULL
                """,
                tuple(self.owner_usernames),
            ).fetchone()
        else:
            row = db.execute(
                """
                SELECT COUNT(*) FROM desk_accounts
                WHERE COALESCE(is_super_admin, 0) = 1
                  AND COALESCE(disabled, 0) = 0
                  AND password_hash IS NOT NULL
                """
            ).fetchone()
        return int(row[0] or 0)

    def create_agents(self, accounts: list[dict]) -> int:
        with self.write() as db:
            for entry in accounts:
                username, name, encoded = (entry[key] for key in ("username", "display_name", "password_hash"))
                existing = db.execute("""
                    SELECT display_name,role,password_hash,must_change_password FROM desk_accounts WHERE username=?
                """, (username,)).fetchone()
                if existing:
                    if tuple(existing) != (name, "agent", encoded, 1):
                        raise DeskError(f"账号 {username} 已存在", 409)
                    continue
                db.execute("""
                    INSERT INTO desk_accounts(username,display_name,role,password_hash,created_at,must_change_password)
                    VALUES (?,?,'agent',?,?,1)
                """, (username, name, encoded, time.time()))
        return len(accounts)

    def invite(self, username: str, display_name: str, role: str, actor: dict | None = None, *, org: str = "总部") -> dict:
        from .orgs import validate_org
        target_org = validate_org(org)
        norm_role = normalize_role(role)
        is_super = 1 if username in self.owner_usernames else 0
        if is_super:
            norm_role = "admin"
        code = secrets.token_urlsafe(32)
        now = time.time()
        with self.write() as db:
            if actor is None and norm_role == "admin" and target_org == "总部" and db.execute("""
                SELECT 1 FROM desk_accounts
                WHERE role='admin' AND COALESCE(NULLIF(org,''),'总部')='总部'
                  AND (username<>? OR password_hash IS NOT NULL)
            """, (username,)).fetchone():
                raise DeskError("管理员已存在", 409)
            row = db.execute("SELECT id,role,password_hash FROM desk_accounts WHERE username=?", (username,)).fetchone()
            if row:
                if row["password_hash"] or normalize_role(row["role"]) != norm_role:
                    raise DeskError("该账号已存在", 409)
                account_id = row["id"]
                db.execute(
                    "UPDATE desk_accounts SET display_name=?,role=?,is_super_admin=MAX(COALESCE(is_super_admin,0),?),disabled=0,org=?,invite_hash=?,invite_expires=? WHERE id=?",
                    (display_name, norm_role, is_super, target_org, digest(code), now + INVITE_SECONDS, account_id),
                )
            else:
                account_id = db.execute("""
                    INSERT INTO desk_accounts(username,display_name,role,is_super_admin,disabled,org,invite_hash,invite_expires,created_at)
                    VALUES (?,?,?,?,0,?,?,?,?)
                """, (username, display_name, norm_role, is_super, target_org, digest(code), now + INVITE_SECONDS, now)).lastrowid
            if actor:
                self.activity(db, actor["id"], "invite", account_id)
        return {"username": username, "role": norm_role, "org": target_org, "code": code, "expires_at": iso(now + INVITE_SECONDS)}

    def provision_members(self, entries: list[dict], actor: dict) -> list[dict]:
        from .orgs import validate_org

        if not entries or len(entries) > 50:
            raise DeskError("单次最多创建 50 个初始化账号", 422)

        prepared: list[dict] = []
        seen_usernames: set[str] = set()
        explicit_usernames: list[str] = []

        for idx, item in enumerate(entries, start=1):
            display_name = unicodedata.normalize("NFKC", str(item.get("display_name") or "")).strip()
            if not display_name or len(display_name) > 48:
                raise DeskError(f"第 {idx} 行姓名长度须在 1 至 48 个字符之间", 422)
            raw_username = unicodedata.normalize("NFKC", str(item.get("username") or "")).strip().lower()
            if raw_username:
                if not USERNAME_RE.fullmatch(raw_username):
                    raise DeskError(f"第 {idx} 行登录账号「{raw_username}」格式无效（须为 2~40 位小写字母、数字、点、下划线或短横线，且以字母或数字开头）", 422)
                if raw_username in seen_usernames:
                    raise DeskError(f"提交列表中存在重复登录账号：{raw_username}", 422)
                seen_usernames.add(raw_username)
                explicit_usernames.append(raw_username)
            norm_role = normalize_role(item.get("role"))
            try:
                target_org = validate_org(item.get("org"))
            except ValueError as err:
                raise DeskError(str(err), 422) from err
            raw_pw = item.get("initial_password")
            if raw_pw is not None and str(raw_pw) != "":
                plain_pw = validate_password_strength(str(raw_pw), "初始密码")
            else:
                plain_pw = generate_initial_password()
            prepared.append({
                "username": raw_username,
                "display_name": display_name,
                "role": norm_role,
                "org": target_org,
                "initial_password": plain_pw,
            })

        # Pre-check explicit username conflicts & generate unique usernames outside write lock
        with self.archive.connect() as db:
            if explicit_usernames:
                placeholders = ",".join("?" for _ in explicit_usernames)
                taken = [
                    r["username"]
                    for r in db.execute(
                        f"SELECT username FROM desk_accounts WHERE username IN ({placeholders}) AND password_hash IS NOT NULL",
                        tuple(explicit_usernames),
                    ).fetchall()
                ]
                if taken:
                    raise DeskError(f"登录账号已存在：{', '.join(taken)}", 409)
            for item in prepared:
                if not item["username"]:
                    for _ in range(20):
                        candidate = f"ag-{secrets.token_hex(4)}"
                        if candidate in seen_usernames:
                            continue
                        if not db.execute("SELECT 1 FROM desk_accounts WHERE username=?", (candidate,)).fetchone():
                            seen_usernames.add(candidate)
                            item["username"] = candidate
                            break
                    if not item["username"]:
                        raise DeskError("自动生成唯一登录账号失败，请重试", 500)

        # Compute expensive scrypt hashes OUTSIDE SQLite write lock ([High-4])
        for item in prepared:
            item["encoded_hash"] = password_hash(item["initial_password"])

        now = time.time()
        created_out: list[dict] = []
        with self.write() as db:
            for item in prepared:
                uname = item["username"]
                is_super = 1 if uname in self.owner_usernames else 0
                eff_role = "admin" if is_super else item["role"]
                existing = db.execute(
                    "SELECT id, password_hash FROM desk_accounts WHERE username=?",
                    (uname,),
                ).fetchone()
                if existing:
                    if existing["password_hash"] is not None:
                        raise DeskError(f"登录账号 {uname} 已存在", 409)
                    account_id = int(existing["id"])
                    db.execute(
                        """
                        UPDATE desk_accounts
                        SET display_name=?, role=?, is_super_admin=MAX(COALESCE(is_super_admin,0), ?),
                            disabled=0, org=?, password_hash=?, must_change_password=1,
                            invite_hash=NULL, invite_expires=NULL
                        WHERE id=?
                        """,
                        (item["display_name"], eff_role, is_super, item["org"], item["encoded_hash"], account_id),
                    )
                else:
                    account_id = int(
                        db.execute(
                            """
                            INSERT INTO desk_accounts(
                                username, display_name, role, is_super_admin, disabled, org,
                                password_hash, created_at, must_change_password, invite_hash, invite_expires
                            ) VALUES (?,?,?,?,0,?,?,?,1,NULL,NULL)
                            """,
                            (uname, item["display_name"], eff_role, is_super, item["org"], item["encoded_hash"], now),
                        ).lastrowid
                    )
                db.execute("DELETE FROM desk_sessions WHERE account_id=?", (account_id,))
                db.execute("DELETE FROM desk_login_attempts WHERE identity=?", (f"user:{uname}",))
                self.activity(db, actor["id"], "create_member", account_id)
                created_out.append({
                    "id": account_id,
                    "username": uname,
                    "display_name": item["display_name"],
                    "role": eff_role,
                    "is_super_admin": bool(is_super),
                    "org": item["org"],
                    "initial_password": item["initial_password"],
                    "must_change_password": True,
                })
        return created_out

    def update_member(self, member_id: int, changes: dict, actor: dict) -> dict:
        from .orgs import validate_org

        now = time.time()
        with self.write() as db:
            row = db.execute("SELECT * FROM desk_accounts WHERE id=?", (member_id,)).fetchone()
            if not row:
                raise DeskError("找不到该成员账号", 404)
            uname = row["username"]
            is_env_owner = uname in self.owner_usernames
            prev_super = bool(row["is_super_admin"]) or is_env_owner
            prev_role = "admin" if (prev_super or row["role"] in ("admin", "editor")) else "agent"
            prev_org = row["org"] or "总部"
            prev_disabled = bool(row["disabled"])

            next_name = row["display_name"]
            if changes.get("display_name") is not None:
                cleaned_name = unicodedata.normalize("NFKC", str(changes["display_name"])).strip()
                if not cleaned_name or len(cleaned_name) > 48:
                    raise DeskError("显示名称长度须在 1 至 48 个字符之间", 422)
                next_name = cleaned_name

            next_org = prev_org
            if changes.get("org") is not None:
                try:
                    next_org = validate_org(changes["org"])
                except ValueError as err:
                    raise DeskError(str(err), 422) from err

            next_disabled = prev_disabled
            if changes.get("disabled") is not None:
                next_disabled = bool(changes["disabled"])

            next_super = prev_super
            next_role = prev_role
            if changes.get("is_super_admin") is not None:
                next_super = bool(changes["is_super_admin"])
            if changes.get("role") is not None:
                next_role = normalize_role(changes["role"])
                if next_role == "agent" and changes.get("is_super_admin") is not True:
                    next_super = False
            if next_super:
                next_role = "admin"

            # Self-lockout & env-configured owner protection ([High-5])
            if int(member_id) == int(actor["id"]):
                if next_disabled:
                    raise DeskError("不能停用当前正在登录的本人账号", 400)
                if not next_super or next_role != "admin":
                    raise DeskError("不能取消当前登录本人的超级管理员权限", 400)
            if is_env_owner and (next_disabled or not next_super or next_role != "admin"):
                raise DeskError("该账号为系统环境变量绑定的主超级管理员，不可停用或降级", 409)

            db.execute(
                """
                UPDATE desk_accounts
                SET display_name=?, role=?, is_super_admin=?, disabled=?, org=?,
                    invite_hash=CASE WHEN ?=1 THEN NULL ELSE invite_hash END,
                    invite_expires=CASE WHEN ?=1 THEN NULL ELSE invite_expires END
                WHERE id=?
                """,
                (next_name, next_role, int(next_super), int(next_disabled), next_org, int(next_disabled), int(next_disabled), member_id),
            )

            if self._count_active_super_admins(db) < 1:
                raise DeskError("至少需保留一名已启用且已激活的超级管理员", 409)

            # Cascade org update to member's owned publishing accounts & studio drafts ([High-3])
            if next_org != prev_org:
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                if "desk_publishing_accounts" in tables:
                    db.execute(
                        "UPDATE desk_publishing_accounts SET org=?, updated_at=?, revision=revision+1 WHERE owner_id=?",
                        (next_org, now, member_id),
                    )
                if "desk_agent_personas" in tables:
                    db.execute(
                        "UPDATE desk_agent_personas SET org=?, updated_at=? WHERE owner_id=?",
                        (next_org, now, member_id),
                    )
                if "desk_agent_posts" in tables:
                    db.execute(
                        "UPDATE desk_agent_posts SET org=?, updated_at=? WHERE owner_id=?",
                        (next_org, now, member_id),
                    )
                if "desk_dreamina_tasks" in tables:
                    db.execute(
                        "UPDATE desk_dreamina_tasks SET org=?, updated_at=? WHERE account_id=?",
                        (next_org, now, member_id),
                    )
                if "desk_agent_daily_packages" in tables:
                    db.execute(
                        "UPDATE desk_agent_daily_packages SET org=?, updated_at=? WHERE owner_id=?",
                        (next_org, now, member_id),
                    )

            if prev_disabled and not next_disabled:
                db.execute("DELETE FROM desk_login_attempts WHERE identity=?", (f"user:{uname}",))

            if int(member_id) != int(actor["id"]) and (
                next_disabled != prev_disabled
                or next_role != prev_role
                or next_super != prev_super
                or next_org != prev_org
            ):
                db.execute("DELETE FROM desk_sessions WHERE account_id=?", (member_id,))

            action_name = (
                "disable_member" if (next_disabled and not prev_disabled)
                else "enable_member" if (prev_disabled and not next_disabled)
                else "update_member"
            )
            self.activity(db, actor["id"], action_name, member_id)
            updated_row = db.execute("SELECT * FROM desk_accounts WHERE id=?", (member_id,)).fetchone()
            return self.public_account(updated_row)

    def reset_member_password(self, member_id: int, new_initial_password: str | None, actor: dict) -> dict:
        if int(member_id) == int(actor["id"]):
            raise DeskError("不能在此重置当前登录账号为初始密码，请退出或使用个人改密", 400)
        if new_initial_password is not None and str(new_initial_password) != "":
            plain_pw = validate_password_strength(str(new_initial_password), "初始密码")
        else:
            plain_pw = generate_initial_password()

        with self.archive.connect() as db:
            exists = db.execute("SELECT id, username FROM desk_accounts WHERE id=?", (member_id,)).fetchone()
        if not exists:
            raise DeskError("找不到该成员账号", 404)

        # Compute scrypt OUTSIDE write lock ([High-4])
        encoded = password_hash(plain_pw)
        with self.write() as db:
            row = db.execute("SELECT * FROM desk_accounts WHERE id=?", (member_id,)).fetchone()
            if not row:
                raise DeskError("找不到该成员账号", 404)
            db.execute(
                """
                UPDATE desk_accounts
                SET password_hash=?, must_change_password=1, disabled=0,
                    invite_hash=NULL, invite_expires=NULL
                WHERE id=?
                """,
                (encoded, member_id),
            )
            db.execute("DELETE FROM desk_sessions WHERE account_id=?", (member_id,))
            db.execute("DELETE FROM desk_login_attempts WHERE identity=?", (f"user:{row['username']}",))
            self.activity(db, actor["id"], "reset_password", member_id)
            updated = db.execute("SELECT * FROM desk_accounts WHERE id=?", (member_id,)).fetchone()
            pub = self.public_account(updated)
            return {**pub, "initial_password": plain_pw}

    def new_session(self, db, account_id: int, action: str, *, lifetime: int = SESSION_SECONDS) -> str:
        token = secrets.token_urlsafe(32)
        db.execute("DELETE FROM desk_sessions WHERE account_id=? OR expires_at<=?", (account_id, time.time()))
        db.execute("INSERT INTO desk_sessions VALUES (?,?,?)", (digest(token), account_id, time.time() + lifetime))
        self.activity(db, account_id, action)
        return token

    def activate(self, code: str, password: str) -> tuple[dict, str]:
        validate_password_strength(password, "密码")
        code_hash = digest(code)
        with self.archive.connect() as db:
            account = db.execute("SELECT * FROM desk_accounts WHERE invite_hash=? AND invite_expires>?",
                                 (code_hash, time.time())).fetchone()
        if not account:
            raise DeskError("邀请已失效，请联系管理员", 400)
        if account["disabled"]:
            raise DeskError("该账号已停用，请联系管理员", 403)
        encoded = password_hash(password)
        with self.write() as db:
            updated = db.execute("""
                UPDATE desk_accounts SET password_hash=?, must_change_password=0, invite_hash=NULL, invite_expires=NULL
                WHERE id=? AND invite_hash=? AND invite_expires>? AND COALESCE(disabled, 0)=0
            """, (encoded, account["id"], code_hash, time.time()))
            if not updated.rowcount:
                cur = db.execute("SELECT disabled FROM desk_accounts WHERE id=?", (account["id"],)).fetchone()
                if cur and cur["disabled"]:
                    raise DeskError("该账号已停用，请联系管理员", 403)
                raise DeskError("邀请已失效，请联系管理员", 400)
            fresh = db.execute("SELECT * FROM desk_accounts WHERE id=?", (account["id"],)).fetchone()
            return self.public_account(fresh), self.new_session(db, account["id"], "activate")

    def login(self, username: str, password: str, address: str) -> tuple[dict, str]:
        now = time.time()
        identities = (f"user:{username}", f"ip:{address}")
        with self.write() as db:
            db.execute("DELETE FROM desk_login_attempts WHERE attempted_at <= ?", (now - LOGIN_WINDOW,))
            attempts = dict(db.execute("SELECT identity,COUNT(*) FROM desk_login_attempts WHERE identity IN (?,?) GROUP BY identity",
                                       identities))
            if attempts.get(identities[0], 0) >= 10 or attempts.get(identities[1], 0) >= 60:
                raise DeskError("尝试次数过多，请 15 分钟后再试", 429)
            db.executemany("INSERT INTO desk_login_attempts VALUES (?,?)", [(identity, now) for identity in identities])
            row = db.execute("SELECT * FROM desk_accounts WHERE username=?", (username,)).fetchone()
        encoded = row["password_hash"] if row and row["password_hash"] else self.dummy_hash
        salt = bytes.fromhex(encoded.split(":", 1)[0])
        if not hmac.compare_digest(password_hash(password, salt), encoded) or not row or not row["password_hash"]:
            raise DeskError("账号或密码不正确", 401)
        with self.write() as db:
            current = db.execute("SELECT * FROM desk_accounts WHERE id=?", (row["id"],)).fetchone()
            if not current or current["password_hash"] != encoded:
                raise DeskError("账号或密码不正确", 401)
            if current["disabled"]:
                raise DeskError("该账号已停用，请联系管理员", 403)
            db.execute("DELETE FROM desk_login_attempts WHERE identity=?", (identities[0],))
            lifetime = PASSWORD_SETUP_SECONDS if current["must_change_password"] else SESSION_SECONDS
            return self.public_account(current), self.new_session(db, row["id"], "login", lifetime=lifetime)

    def change_password(self, token: str, actor: dict, old_password: str | None, new_password: str) -> tuple[dict, str]:
        validate_password_strength(new_password, "新密码")
        using_setup_login = old_password is None
        if using_setup_login and not actor["must_change_password"]:
            raise DeskError("修改个人密码需要验证当前密码")
        account_id = actor["id"]
        with self.archive.connect() as db:
            encoded = db.execute("SELECT password_hash FROM desk_accounts WHERE id=?", (account_id,)).fetchone()[0]
        salt = bytes.fromhex(encoded.split(":", 1)[0])
        if old_password is not None and not hmac.compare_digest(password_hash(old_password, salt), encoded):
            raise DeskError("当前密码不正确", 400)
        if hmac.compare_digest(password_hash(new_password, salt), encoded):
            message = "你输入的是初始密码。请清空密码栏，再输入一个新密码。" if actor["must_change_password"] else "新密码须与当前密码不同"
            raise DeskError(message)
        replacement = password_hash(new_password)
        with self.write() as db:
            active = db.execute("""
                SELECT 1 FROM desk_sessions WHERE token_hash=? AND account_id=? AND expires_at>?
            """, (digest(token), account_id, time.time())).fetchone()
            if not active:
                raise DeskError("会话已失效，请重新登录", 401)
            if using_setup_login and not db.execute("""
                SELECT 1 FROM desk_activity WHERE account_id=? AND action='login' AND occurred_at>=? LIMIT 1
            """, (account_id, time.time() - PASSWORD_SETUP_SECONDS)).fetchone():
                raise DeskError("请重新使用初始密码登录，再设置新密码", 401)
            changed = db.execute("""
                UPDATE desk_accounts SET password_hash=?,must_change_password=0 WHERE id=? AND password_hash=?
            """, (replacement, account_id, encoded))
            if not changed.rowcount:
                raise DeskError("密码已更新，请重新登录", 401)
            return {**actor, "must_change_password": False}, self.new_session(db, account_id, "password_change")

    def account(self, token: str | None) -> dict | None:
        if not token or len(token) > 100:
            return None
        with self.archive.connect() as db:
            row = db.execute("""
                SELECT a.* FROM desk_sessions s JOIN desk_accounts a ON a.id=s.account_id
                WHERE s.token_hash=? AND s.expires_at>? AND COALESCE(a.disabled, 0)=0
            """, (digest(token), time.time())).fetchone()
            return self.public_account(row) if row else None

    def logout(self, token: str | None) -> None:
        if not token or len(token) > 100:
            return
        with self.write() as db:
            row = db.execute("DELETE FROM desk_sessions WHERE token_hash=? RETURNING account_id", (digest(token),)).fetchone()
            if row:
                self.activity(db, row["account_id"], "logout")

    def account_activity(self) -> list[dict]:
        with self.archive.connect() as db:
            return [{**dict(row), "occurred_at": iso(row["occurred_at"])} for row in db.execute("""
                SELECT a.username, a.display_name, l.action, l.occurred_at,
                       t.username AS target_username, t.display_name AS target_display_name
                FROM desk_activity l
                JOIN desk_accounts a ON a.id=l.account_id
                LEFT JOIN desk_accounts t
                  ON t.id=l.object_id
                 AND l.action IN ('invite','create_member','reset_password','update_member','disable_member','enable_member')
                WHERE l.action IN (
                    'login','activate','logout','password_change',
                    'invite','create_member','reset_password','update_member','disable_member','enable_member'
                )
                ORDER BY l.id DESC LIMIT 100
            """)]

    def login_report(self, days: int) -> dict:
        shanghai = timezone(timedelta(hours=8))
        now = datetime.now(shanghai)
        start_day = now.date() - timedelta(days=days - 1)
        start = datetime.combine(start_day, midnight_time.min, shanghai).timestamp()
        end = now.timestamp()
        with self.archive.connect() as db:
            db.execute("BEGIN")
            first = db.execute("""
                SELECT min(occurred_at) FROM desk_activity
                WHERE action IN ('login','activate') AND occurred_at<=?
            """, (end,)).fetchone()[0]
            rows = db.execute("""
                WITH recent AS (
                    SELECT account_id,count(*) AS login_count,
                           count(DISTINCT date(occurred_at,'unixepoch','+8 hours')) AS active_days
                    FROM desk_activity
                    WHERE action IN ('login','activate') AND occurred_at BETWEEN :start AND :end
                    GROUP BY account_id
                ), last_login AS (
                    SELECT account_id,max(occurred_at) AS occurred_at FROM desk_activity
                    WHERE action IN ('login','activate') AND occurred_at<=:end GROUP BY account_id
                )
                SELECT a.id,a.username,a.display_name,a.role,
                       COALESCE(a.is_super_admin,0) AS is_super_admin,
                       COALESCE(a.disabled,0) AS disabled,
                       COALESCE(a.must_change_password,0) AS must_change_password,
                       COALESCE(NULLIF(a.org,''),'总部') AS org,
                       a.password_hash IS NOT NULL AS activated,a.invite_expires,
                       coalesce(r.login_count,0) AS login_count,coalesce(r.active_days,0) AS active_days,
                       l.occurred_at AS last_login_at
                FROM desk_accounts a LEFT JOIN recent r ON r.account_id=a.id
                LEFT JOIN last_login l ON l.account_id=a.id
                ORDER BY COALESCE(a.disabled,0) ASC, active_days DESC, login_count DESC, last_login_at DESC, a.id
            """, {"start": start, "end": end}).fetchall()
        first_day = datetime.fromtimestamp(first, shanghai).date() if first is not None else None
        observed_days = min(days, (now.date() - first_day).days + 1) if first_day else 0
        high_days = max(1, (observed_days + 1) // 2)
        medium_days = max(1, (observed_days + 3) // 4)
        items = []
        for row in rows:
            item = dict(row)
            is_super = bool(item["is_super_admin"]) or (item["username"] in self.owner_usernames)
            item["is_super_admin"] = is_super
            item["role"] = "admin" if (is_super or item["role"] in ("admin", "editor")) else "agent"
            item["disabled"] = bool(item["disabled"])
            item["must_change_password"] = bool(item["must_change_password"])
            active_days = item["active_days"]
            item["frequency"] = ("none" if not active_days else "high" if active_days >= high_days
                                 else "medium" if active_days >= medium_days else "low")
            item["last_login_at"] = iso(item["last_login_at"])
            activated = bool(item.pop("activated"))
            item["status"] = (
                "disabled" if item["disabled"] else
                "active" if activated else
                "invitation_expired" if (item["invite_expires"] or 0) <= end else "pending"
            )
            del item["invite_expires"]
            items.append(item)
        return {"days": days, "start_day": start_day.isoformat(), "end_day": now.date().isoformat(),
                "first_record_day": first_day.isoformat() if first_day else None, "observed_days": observed_days,
                "high_days": high_days, "medium_days": medium_days, "items": items}

    def team(self, account: dict | None = None) -> list[dict]:
        actor_org = (account.get("org") or "总部") if account else "总部"
        org_filter = None if actor_org == "总部" else actor_org
        with self.archive.connect() as db:
            return [self.public_account(row) for row in db.execute("""
                SELECT * FROM desk_accounts
                WHERE password_hash IS NOT NULL AND COALESCE(disabled, 0)=0
                  AND (? IS NULL OR COALESCE(NULLIF(org,''),'总部')=?)
                ORDER BY display_name,id
            """, (org_filter, org_filter))]

    @staticmethod
    def activate_choice(db, owner: int, option: dict):
        return db.execute("""
            INSERT INTO desk_choices(account_id,topic_id,track,direction,option_id,topic_title,angle,details,
                                     run_id,result_index,selected_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(account_id,option_id) DO UPDATE SET active=1
            RETURNING id,selected_at
        """, (owner, option["topic_id"], option["track"], option["direction"], option["option_id"],
              option["topic_title"], option["angle"], json.dumps(option, ensure_ascii=False),
              option.get("run_id"), option.get("result_index"), time.time())).fetchone()

    def choose(self, account: dict, option: dict, selected: bool) -> dict:
        owner = account["id"]
        with self.write() as db:
            if selected:
                row = self.activate_choice(db, owner, option)
            else:
                row = db.execute("""
                    UPDATE desk_choices SET active=0 WHERE account_id=? AND option_id=? RETURNING id,selected_at
                """, (owner, option["option_id"])).fetchone()
            if row:
                self.activity(db, owner, "select" if selected else "unselect", row["id"])
            return {"id": row["id"] if row else None, "selected": selected,
                    "selected_at": iso(row["selected_at"]) if row and selected else None}

    @staticmethod
    def claim_rows(db, filter_sql: str, params: tuple):
        return db.execute("""
            SELECT k.*, c.option_id, p.platform, p.name AS account_name, p.owner_id
            FROM desk_choice_claims k JOIN desk_choices c ON c.id=k.choice_id
            JOIN desk_publishing_accounts p ON p.id=k.publishing_account_id
        """ + filter_sql, params)

    @staticmethod
    def public_claim(row) -> dict:
        return {**dict(row), "claimed_at": iso(row["claimed_at"]), "updated_at": iso(row["updated_at"])}

    def claims(self, account: dict, topic_id: int, track: str) -> list[dict]:
        with self.archive.connect() as db:
            return [self.public_claim(row) for row in self.claim_rows(db, """
                WHERE c.account_id=? AND c.topic_id=? AND c.track=? AND c.active=1
                ORDER BY k.updated_at DESC
            """, (account["id"], topic_id, track))]

    def claim(self, account: dict, option: dict, publishing_account_id: int, content_type: str) -> dict:
        owner = account["id"]
        with self.write() as db:
            registered = db.execute("""
                SELECT 1 FROM desk_publishing_accounts WHERE id=? AND owner_id=? AND active=1
            """, (publishing_account_id, owner)).fetchone()
            if not registered:
                raise DeskError("请选择自己名下正在使用的发布账号", 403)
            choice = self.activate_choice(db, owner, option)
            now = time.time()
            changed = db.execute("""
                INSERT INTO desk_choice_claims(choice_id,publishing_account_id,content_type,claimed_at,updated_at)
                VALUES (?,?,?,?,?) ON CONFLICT(choice_id) DO UPDATE SET
                  publishing_account_id=excluded.publishing_account_id,
                  content_type=excluded.content_type, updated_at=excluded.updated_at
                WHERE publishing_account_id<>excluded.publishing_account_id OR content_type<>excluded.content_type
                RETURNING choice_id
            """, (choice["id"], publishing_account_id, content_type, now, now)).fetchone()
            if changed:
                self.activity(db, owner, "claim", choice["id"])
            row = self.claim_rows(db, "WHERE k.choice_id=?", (choice["id"],)).fetchone()
            return {**self.public_claim(row), "selected_at": iso(choice["selected_at"])}

    def marks(self, account: dict) -> dict:
        with self.archive.connect() as db:
            return {row["option_id"]: iso(row["selected_at"]) for row in db.execute("""
                SELECT option_id,selected_at FROM desk_choices WHERE account_id=? AND active=1
            """, (account["id"],))}

    def add_angle_note(self, account: dict, option: dict, body: str, request_id: str) -> int:
        with self.write() as db:
            row = db.execute("""
                INSERT INTO desk_angle_notes(author_id,run_id,result_index,topic_id,topic_title,track,angle,
                                             body,registered_at,request_id)
                VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(author_id,request_id) DO NOTHING RETURNING id
            """, (account["id"], option["run_id"], option["result_index"], option["topic_id"],
                  option["topic_title"], option["track"], option["angle"], body, time.time(), request_id)).fetchone()
            if row:
                self.activity(db, account["id"], "angle_note", row["id"])
                return row["id"]
            existing = db.execute("""
                SELECT id,run_id,result_index,body FROM desk_angle_notes WHERE author_id=? AND request_id=?
            """, (account["id"], request_id)).fetchone()
            if tuple(existing)[1:] != (option["run_id"], option["result_index"], body):
                raise DeskError("该请求已登记过其他备注", 409)
            return existing["id"]

    def angle_notes(self, account: dict, *, track: str | None = None, run_id: str | None = None,
                    result_index: int | None = None, before: int | None = None, limit: int = 20) -> dict:
        owner = account["id"] if account["role"] == "agent" else None
        actor_org = account.get("org") or "总部"
        org_filter = None if actor_org == "总部" else actor_org
        with self.archive.connect() as db:
            rows = db.execute("""
                SELECT n.id,n.run_id,n.result_index,n.topic_id,n.topic_title,n.track,n.angle,n.body,
                       n.registered_at,a.display_name AS registered_by
                FROM desk_angle_notes n JOIN desk_accounts a ON a.id=n.author_id
                WHERE (:owner IS NULL OR n.author_id=:owner)
                AND (:org IS NULL OR COALESCE(NULLIF(a.org,''),'总部')=:org)
                AND (:track IS NULL OR n.track=:track)
                AND (:run IS NULL OR n.run_id=:run) AND (:idx IS NULL OR n.result_index=:idx)
                AND (:before IS NULL OR n.id<:before)
                ORDER BY n.id DESC LIMIT :limit
            """, {"owner": owner, "org": org_filter, "track": track, "run": run_id, "idx": result_index,
                  "before": before, "limit": limit + 1}).fetchall()
        items = [{**dict(row), "registered_at": iso(row["registered_at"])} for row in rows[:limit]]
        return {"items": items, "next_before": items[-1]["id"] if len(rows) > limit else None}

    @staticmethod
    def own(row, account: dict) -> None:
        if not row or (account["role"] == "agent" and row["account_id"] != account["id"]):
            raise DeskError("找不到这条工作记录", 404)
        actor_org = account.get("org") or "总部"
        if actor_org != "总部" and "owner_org" in row.keys() and (row["owner_org"] or "总部") != actor_org:
            raise DeskError("找不到这条工作记录", 404)

    def choice(self, db, account: dict, choice_id: int):
        row = db.execute("""
            SELECT c.*, COALESCE(NULLIF(a.org,''),'总部') AS owner_org
            FROM desk_choices c JOIN desk_accounts a ON a.id=c.account_id WHERE c.id=?
        """, (choice_id,)).fetchone()
        self.own(row, account)
        return row

    def cases(self, db, track: str, direction: str, limit: int = 3, *, org: str | None = None) -> list[dict]:
        org_filter = None if (not org or org == "总部") else org
        return [dict(row) for row in db.execute("""
            SELECT k.id,k.lesson,c.topic_title,c.angle,c.direction,p.body,p.platform,
                   (SELECT views FROM desk_metrics WHERE publication_id=p.id ORDER BY day DESC LIMIT 1) AS views,
                   (SELECT MAX(day) FROM desk_metrics WHERE publication_id=p.id) AS measured_day
            FROM desk_cases k JOIN desk_publications p ON p.id=k.publication_id
            JOIN desk_drafts d ON d.id=p.draft_id JOIN desk_choices c ON c.id=d.choice_id
            JOIN desk_accounts a ON a.id=c.account_id
            WHERE c.track=? AND (? IS NULL OR COALESCE(NULLIF(a.org,''),'总部')=?)
            ORDER BY (c.direction=?) DESC,k.reviewed_at DESC LIMIT ?
        """, (track, org_filter, org_filter, direction, limit))]

    def recent_choices(self, account: dict | None, *, track: str | None = None,
                       before: int | None = None, limit: int = 30, owner: int | None = None,
                       direction: str | None = None, platform: str | None = None, search: str | None = None) -> dict:
        owner = account["id"] if account and account["role"] == "agent" else owner
        actor_org = (account.get("org") or "总部") if account else "总部"
        org_filter = None if actor_org == "总部" else actor_org
        with self.archive.connect() as db:
            db.execute("BEGIN")
            rows = db.execute("""
                SELECT c.*,a.display_name AS selected_by FROM desk_choices c
                JOIN desk_accounts a ON a.id=c.account_id
                WHERE (:owner IS NULL OR c.account_id=:owner)
                AND (:org IS NULL OR COALESCE(NULLIF(a.org,''),'总部')=:org)
                AND (:track IS NULL OR c.track=:track)
                AND (:before IS NULL OR c.id<:before)
                AND (:direction IS NULL OR c.direction=:direction OR json_extract(c.details,'$.category')=:direction)
                AND (:search IS NULL OR instr(lower(c.topic_title || ' ' || c.angle),lower(:search))>0)
                AND (:platform IS NULL OR EXISTS (
                    SELECT 1 FROM desk_drafts d JOIN desk_publications p ON p.draft_id=d.id
                    WHERE d.choice_id=c.id AND p.platform=:platform))
                ORDER BY c.id DESC LIMIT :limit
            """, {"owner": owner, "org": org_filter, "track": track, "before": before, "direction": direction,
                  "platform": platform, "search": search, "limit": limit + 1}).fetchall()
            items = []
            for row in rows[:limit]:
                details = json.loads(row["details"])
                item = {**details, "id": row["id"], "selected_at": iso(row["selected_at"]), "active": bool(row["active"])}
                if account:
                    claim = self.claim_rows(db, "WHERE k.choice_id=?", (row["id"],)).fetchone()
                    item.update(account_id=row["account_id"], selected_by=row["selected_by"],
                                drafts=self.drafts(db, row["id"], org_filter=org_filter),
                                claim=self.public_claim(claim) if claim else None)
                items.append(item)
        return {"items": items, "next_before": rows[limit - 1]["id"] if len(rows) > limit else None}

    def drafts(self, db, choice_id: int, *, org_filter: str | None = None) -> list[dict]:
        drafts = []
        for row in db.execute("SELECT * FROM desk_drafts WHERE choice_id=? ORDER BY id", (choice_id,)):
            draft = {**dict(row), "generated_at": iso(row["generated_at"]), "updated_at": iso(row["updated_at"]),
                     "revision": row["updated_at"], "case_ids": json.loads(row["case_ids"])}
            draft["publications"] = self.publications(db, row["id"], org_filter=org_filter)
            drafts.append(draft)
        return drafts

    def publications(self, db, draft_id: int, *, org_filter: str | None = None) -> list[dict]:
        items = []
        for row in db.execute("""
            SELECT p.*,a.display_name AS publisher,r.display_name AS recorded_by_name,k.id AS case_id,k.lesson,d.kind
            FROM desk_publications p JOIN desk_accounts a ON a.id=p.publisher_id
            JOIN desk_accounts r ON r.id=p.recorded_by JOIN desk_drafts d ON d.id=p.draft_id
            LEFT JOIN desk_cases k ON k.publication_id=p.id
            WHERE p.draft_id=? ORDER BY p.published_at DESC
        """, (draft_id,)):
            item = {**dict(row), "recorded_at": iso(row["recorded_at"])}
            item["metrics"] = [dict(metric) for metric in db.execute("""
                SELECT m.day,m.views,m.likes,m.comments,m.saves,m.shares,a.display_name AS recorded_by
                FROM desk_metrics m JOIN desk_accounts a ON a.id=m.recorded_by
                WHERE publication_id=? ORDER BY day
            """, (row["id"],))]
            for metric in item["metrics"]:
                samples = [sample[0] for sample in db.execute("""
                    SELECT m.views FROM desk_metrics m JOIN desk_publications p ON p.id=m.publication_id
                    JOIN desk_drafts d ON d.id=p.draft_id
                    JOIN desk_accounts pub_a ON pub_a.id=p.publisher_id
                    WHERE p.channel=? AND p.platform=? AND d.kind=? AND p.promotion=? AND p.published_at<?
                    AND m.day=? AND m.views IS NOT NULL
                    AND (? IS NULL OR COALESCE(NULLIF(pub_a.org,''),'总部')=?)
                    ORDER BY p.published_at DESC LIMIT 20
                """, (row["channel"], row["platform"], row["kind"], row["promotion"], row["published_at"],
                      metric["day"], org_filter, org_filter))]
                metric["baseline_count"] = len(samples)
                metric["baseline_views"] = median(samples) if len(samples) >= 3 else None
            items.append(item)
        return items

    def draft(self, db, account: dict, draft_id: int):
        row = db.execute("""
            SELECT d.*,c.account_id,COALESCE(NULLIF(a.org,''),'总部') AS owner_org
            FROM desk_drafts d JOIN desk_choices c ON c.id=d.choice_id
            JOIN desk_accounts a ON a.id=c.account_id WHERE d.id=?
        """, (draft_id,)).fetchone()
        self.own(row, account)
        return row

    def publication(self, db, account: dict, publication_id: int):
        row = db.execute("""
            SELECT p.*,c.account_id,COALESCE(NULLIF(a.org,''),'总部') AS owner_org
            FROM desk_publications p JOIN desk_drafts d ON d.id=p.draft_id
            JOIN desk_choices c ON c.id=d.choice_id
            JOIN desk_accounts a ON a.id=c.account_id WHERE p.id=?
        """, (publication_id,)).fetchone()
        self.own(row, account)
        return row

    def save_draft(self, account: dict, choice_id: int, kind: str, body: str, generator: str, case_ids: list[int]) -> int:
        with self.write() as db:
            self.choice(db, account, choice_id)
            now = time.time()
            row = db.execute("""
                INSERT INTO desk_drafts(choice_id,kind,body,generator,case_ids,generated_at,updated_at,updated_by)
                VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(choice_id,kind) DO NOTHING RETURNING id
            """, (choice_id, kind, body, generator, json.dumps(case_ids), now, now, account["id"])).fetchone()
            if row:
                self.activity(db, account["id"], "generate", row["id"])
                return row["id"]
            return db.execute("SELECT id FROM desk_drafts WHERE choice_id=? AND kind=?", (choice_id, kind)).fetchone()[0]

    def update_draft(self, account: dict, draft_id: int, body: str, revision: float) -> None:
        with self.write() as db:
            self.draft(db, account, draft_id)
            changed = db.execute("UPDATE desk_drafts SET body=?,updated_at=?,updated_by=? WHERE id=? AND updated_at=?",
                                 (body, time.time(), account["id"], draft_id, revision))
            if not changed.rowcount:
                raise DeskError("草稿已更新，请刷新后再编辑", 409)
            self.activity(db, account["id"], "edit", draft_id)

    def publish(self, account: dict, draft_id: int, data: dict) -> int:
        from .publishing_accounts import PLATFORM_NAMES

        with self.write() as db:
            draft = self.draft(db, account, draft_id)
            row = db.execute("SELECT id,draft_id FROM desk_publications WHERE url=?", (data["url"],)).fetchone()
            if row:
                if row["draft_id"] == draft_id:
                    return row["id"]
                raise DeskError("该作品链接已经关联到另一条草稿", 409)
            claim = self.claim_rows(db, "WHERE k.choice_id=?", (draft["choice_id"],)).fetchone()
            publisher = claim["owner_id"] if claim else data.get("publisher_id") or account["id"]
            platform = PLATFORM_NAMES[claim["platform"]] if claim else data["platform"]
            channel = claim["account_name"] if claim else data["channel"]
            if account["role"] == "agent" and publisher != account["id"]:
                raise DeskError("只能以自己的账号登记发布", 403)
            if not db.execute("SELECT 1 FROM desk_accounts WHERE id=? AND password_hash IS NOT NULL", (publisher,)).fetchone():
                raise DeskError("找不到该发布人")
            result = db.execute("""
                INSERT INTO desk_publications(draft_id,platform,channel,url,published_at,promotion,body,publisher_id,
                                              recorded_by,recorded_at,publishing_account_id,content_type)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """, (draft_id, platform, channel, data["url"], data["published_at"], data["promotion"],
                  draft["body"], publisher, account["id"], time.time(),
                  claim["publishing_account_id"] if claim else None, claim["content_type"] if claim else None)).lastrowid
            self.activity(db, account["id"], "publication", result)
            return result

    def record_metrics(self, account: dict, rows: list[tuple[int, dict]]) -> None:
        with self.write() as db:
            for publication_id, stats in rows:
                self.publication(db, account, publication_id)
                db.execute("""
                    INSERT INTO desk_metrics VALUES (?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(publication_id,day) DO UPDATE SET views=excluded.views,likes=excluded.likes,
                    comments=excluded.comments,saves=excluded.saves,shares=excluded.shares,
                    recorded_by=excluded.recorded_by,recorded_at=excluded.recorded_at
                """, (publication_id, stats["day"], *(stats[key] for key in ("views","likes","comments","saves","shares")),
                      account["id"], time.time()))
                self.activity(db, account["id"], "metrics", publication_id)

    def approve_case(self, account: dict, publication_id: int, lesson: str) -> int:
        with self.write() as db:
            self.publication(db, account, publication_id)
            row = db.execute("""
                INSERT INTO desk_cases(publication_id,lesson,reviewer_id,reviewed_at) VALUES (?,?,?,?)
                ON CONFLICT(publication_id) DO UPDATE SET lesson=excluded.lesson,reviewer_id=excluded.reviewer_id,
                                                        reviewed_at=excluded.reviewed_at RETURNING id
            """, (publication_id, lesson, account["id"], time.time())).fetchone()
            self.activity(db, account["id"], "case", row["id"])
            return row["id"]
