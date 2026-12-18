"""Local loopback HTTP preview server for Hotspot Workbench (development only, excluded from Docker image)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import uvicorn

from easel.trends.archive import HotspotArchive
from easel.trends.cloud import CloudSettings, create_app
from easel.trends.desk import EditorialDesk

PREVIEW_DB = Path(os.getenv("HOTSPOT_PREVIEW_DB", "/tmp/hotspot-workbench-preview.sqlite3"))
PREVIEW_PORT = int(os.getenv("HOTSPOT_PREVIEW_PORT", "8788"))
PREVIEW_USER = os.getenv("HOTSPOT_PREVIEW_USER", "admin")
PREVIEW_PASSWORD = os.getenv("HOTSPOT_PREVIEW_PASSWORD", "Hotspot2026!#")
READ_TOKEN = os.getenv("HOTSPOT_READ_TOKEN", "local-preview-read-token-20261210")
WRITE_TOKEN = os.getenv("HOTSPOT_WRITE_TOKEN", "local-preview-write-token-20261210")


class LoopbackCookieAdapter:
    """Adapts __Host- Secure session cookie and HTTPS Origin check strictly for 127.0.0.1/localhost HTTP preview."""

    LOCAL_COOKIE = "hotspot_local_session"
    PROD_COOKIE = "__Host-hotspot-session"

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        host_val = f"localhost:{PREVIEW_PORT}"
        for k, v in scope.get("headers", []):
            if k == b"host":
                host_val = v.decode("latin1")

        rewritten = []
        for k, v in scope.get("headers", []):
            kl = k.lower()
            if kl == b"origin":
                val = v.decode("latin1")
                if val.startswith("http://localhost:") or val.startswith("http://127.0.0.1:"):
                    v = f"https://{host_val}".encode("latin1")
            elif kl == b"cookie":
                val = v.decode("latin1")
                if f"{self.LOCAL_COOKIE}=" in val:
                    v = val.replace(f"{self.LOCAL_COOKIE}=", f"{self.PROD_COOKIE}=").encode("latin1")
            rewritten.append((k, v))

        async def send_local(message):
            if message["type"] == "http.response.start":
                out = []
                for k, v in message.get("headers", []):
                    if k.lower() == b"set-cookie":
                        val = v.decode("latin1")
                        if val.startswith(f"{self.PROD_COOKIE}="):
                            val = val.replace(f"{self.PROD_COOKIE}=", f"{self.LOCAL_COOKIE}=", 1)
                            val = ";".join(p for p in val.split(";") if p.strip().lower() != "secure")
                            v = val.encode("latin1")
                    out.append((k, v))
                message = {**message, "headers": out}
            await send(message)

        await self.app({**scope, "headers": rewritten}, receive, send_local)


def ensure_preview_admin(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    archive = HotspotArchive(db_path)
    desk = EditorialDesk(archive)
    with archive.connect() as db:
        exists = db.execute(
            "SELECT 1 FROM desk_accounts WHERE username = ? AND password_hash IS NOT NULL",
            (PREVIEW_USER,),
        ).fetchone()
    if not exists:
        inv = desk.invite(PREVIEW_USER, "本地管理员", "admin")
        desk.activate(inv["code"], PREVIEW_PASSWORD)


def build_app():
    ensure_preview_admin(PREVIEW_DB)
    settings = CloudSettings(PREVIEW_DB, READ_TOKEN, WRITE_TOKEN, team_owner_username=PREVIEW_USER)
    return LoopbackCookieAdapter(create_app(settings, schedule=True))


if __name__ == "__main__":
    print(f"Local preview ready: http://localhost:{PREVIEW_PORT}/#accounts-overview")
    print(f"Login: {PREVIEW_USER} / {PREVIEW_PASSWORD} (DB: {PREVIEW_DB})")
    # Static files are read on every request. Rebuild the API router on Python edits too.
    uvicorn.run(
        "deploy.hotspots.dev_preview:build_app",
        factory=True,
        host="127.0.0.1",
        port=PREVIEW_PORT,
        reload=True,
        reload_dirs=[str(ROOT / "easel" / "trends")],
    )
