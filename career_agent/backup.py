"""A backup of your personal data: one zip you download from Settings → Your data, on whatever device you're using.

It holds a consistent copy of the database (made while the app runs), your files (uploaded documents, attachments,
your CV photo), exported PDFs, your notes and the agent folder. Passwords and API keys are never in it. On a server the whole data folder is also in
the server's own backups; the scheduler keeps consistent copies of the database in data/snapshots for those
(history.snapshot_when_due), since a copy of the live file taken mid-write may not open.
"""
from __future__ import annotations

import sqlite3
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

from . import config, db

RESTORE_NOTE = """Career Agent backup, made {when}.

What's in it: career.db (your career database, jobs, applications and settings), files/ (documents you uploaded,
the attachments you send along, your CV photo), exports/ (PDFs and Word files the app made), notes/ (your personal
notes) and Agents/ (the agent folder: the summaries and style guides letters are written with). Passwords and API
keys are not in this backup.

To restore: stop the app. In the app's data folder, move career.db, career.db-wal and career.db-shm aside, then put
this career.db there and copy files/, exports/, notes/ and Agents/ into it. Start the app again.
"""


def write_zip(target: Path) -> dict:
    """Write the backup zip to `target`: the database, your files and exports, and your notes (data/notes: personal
    notes kept out of git, such as why the ranking numbers are what they are)."""
    counts = {"files": 0}
    with tempfile.TemporaryDirectory() as tmp:
        snap = Path(tmp) / "career.db"
        dst = sqlite3.connect(snap)
        try:
            db.connect().backup(dst)  # consistent even while the app is writing
        finally:
            dst.close()
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("README.txt", RESTORE_NOTE.format(when=datetime.now().strftime("%-d %B %Y, %H:%M")))
            z.write(snap, "career.db")
            # Agents: the agent folder kept in the data folder (knowledge.py), which every letter is written with
            for base, name in ((config.FILES_DIR, "files"), (config.EXPORTS_DIR, "exports"),
                               (config.DATA_DIR / "notes", "notes"), (config.DATA_DIR / "Agents", "Agents")):
                if not base.is_dir():
                    continue
                for p in sorted(base.rglob("*")):
                    if p.is_file() and not p.name.startswith("."):
                        z.write(p, f"{name}/{p.relative_to(base)}")
                        counts["files"] += 1
    return counts
