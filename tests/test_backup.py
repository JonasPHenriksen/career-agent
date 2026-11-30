from __future__ import annotations

import asyncio
import io
import sqlite3
import zipfile
from datetime import date

from fastapi.testclient import TestClient

from career_agent import config, tasks
from career_agent.web.app import app


def test_the_backup_download_has_all_your_personal_data(fake, tmp_path):
    (config.FILES_DIR / "cv-photo.jpg").write_bytes(b"\xff\xd8 not really a jpeg")
    notes = config.DATA_DIR / "notes"
    notes.mkdir(parents=True, exist_ok=True)
    (notes / "why-the-numbers.md").write_text("Aarhus is -10.")
    (config.DATA_DIR / "secrets.json").write_text('{"ANTHROPIC_API_KEY": "sk-not-in-a-backup"}')

    r = TestClient(app).get("/settings/backup")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert f"career-agent-backup-{date.today().isoformat()}.zip" in r.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        names = set(z.namelist())
        assert {"README.txt", "career.db", "files/cv-photo.jpg", "notes/why-the-numbers.md"} <= names, \
            "personal notes kept out of git are in the backup"
        assert not any("secrets" in n for n in names), "API keys never go in a backup"
        z.extract("career.db", tmp_path / "restored")
    copy = sqlite3.connect(tmp_path / "restored" / "career.db")
    stored = copy.execute("SELECT value FROM settings WHERE key = 'profile'").fetchone()[0]
    assert "Sara Lund" in stored, "the backup is a working copy of the database"


def test_settings_offers_the_download_and_no_backup_folder(fake):
    page = TestClient(app).get("/settings").text
    assert 'href="/settings/backup"' in page and "Download a backup" in page
    assert "Nextcloud" not in page and 'name="folder"' not in page and "/settings/backup/run" not in page


def test_the_scheduler_keeps_a_daily_copy_of_the_database(fake, monkeypatch):
    monkeypatch.setattr(tasks, "queue_due", lambda: 0)
    snapshot = config.DATA_DIR / "snapshots" / f"career-{date.today().isoformat()}.db"
    snapshot.unlink(missing_ok=True)

    async def one_round():
        stop = asyncio.Event()
        loop = asyncio.create_task(tasks.scheduler_loop(stop))
        for _ in range(100):
            await asyncio.sleep(0.05)
            if snapshot.exists():
                break
        stop.set()
        await loop

    asyncio.run(one_round())
    assert snapshot.exists(), "a server that never restarts still gets a fresh consistent copy every day"
    assert sqlite3.connect(snapshot).execute("SELECT COUNT(*) FROM settings").fetchone()[0] > 0
