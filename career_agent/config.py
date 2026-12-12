"""Paths and runtime configuration.

All personal data lives in DATA_DIR (default: ./data next to the code). Override with
the CAREER_AGENT_DATA environment variable or `python -m career_agent --data <dir>`.
"""
from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "Career Agent"
ROOT = Path(__file__).resolve().parent.parent
PACKAGE_DIR = Path(__file__).resolve().parent

HOST = os.environ.get("CAREER_AGENT_HOST", "127.0.0.1")
PORT = int(os.environ.get("CAREER_AGENT_PORT", "8765"))


def _host_names(value: str) -> frozenset[str]:
    """`a.local, 192.168.0.5:8446, [fd00::1]` -> {"a.local", "192.168.0.5", "fd00::1"}: lower case, no ports."""
    from urllib.parse import urlsplit

    names = set()
    for part in value.split(","):
        part = part.strip()
        if part:
            try:
                names.add((urlsplit(part if "//" in part else "//" + part).hostname or "").lower())
            except ValueError:  # a malformed entry (an unclosed IPv6 bracket) is left out
                continue
    return frozenset(names - {""})


# Names the app answers to besides this computer's own (127.0.0.1, localhost): the names a reverse proxy serves it
# under to other devices, with a login in front, e.g. CAREER_AGENT_HOSTS="server.local,192.168.0.147". It still
# listens on 127.0.0.1 only; these just let the proxied requests (and their form posts) through the host check.
EXTRA_HOSTS = _host_names(os.environ.get("CAREER_AGENT_HOSTS", ""))

# On a server, a secret only the proxy with the login knows (it adds it to every request as X-Career-Agent-Proxy).
# With it set, the app answers nothing that comes without it: the port has no login of its own, and without this
# any other program or container on the server could read and change everything by asking 127.0.0.1:8765 directly.
# Empty (a computer of your own, no proxy): no such check.
PROXY_SECRET = os.environ.get("CAREER_AGENT_PROXY_SECRET", "").strip()

# The browser pages are opened in (browser.py). Empty: the Chromium Playwright downloaded with its own version,
# which changes only when Playwright does, so on a computer that runs for months it falls behind on security fixes.
# On a server, name the system's own instead (CAREER_AGENT_CHROMIUM=/usr/bin/chromium on Debian): the system's
# automatic security updates keep that one patched. Named, it is the only browser used.
CHROMIUM = os.environ.get("CAREER_AGENT_CHROMIUM", "").strip()

DATA_DIR: Path
DB_PATH: Path
FILES_DIR: Path
EXPORTS_DIR: Path


def configure(data_dir: str | os.PathLike | None = None) -> None:
    """(Re)point every data path at `data_dir`."""
    global DATA_DIR, DB_PATH, FILES_DIR, EXPORTS_DIR
    base = data_dir or os.environ.get("CAREER_AGENT_DATA") or (ROOT / "data")
    DATA_DIR = Path(base).expanduser().resolve()
    DB_PATH = DATA_DIR / "career.db"
    FILES_DIR = DATA_DIR / "files"
    EXPORTS_DIR = DATA_DIR / "exports"


def ensure_dirs() -> None:
    for d in (DATA_DIR, FILES_DIR, EXPORTS_DIR):
        d.mkdir(parents=True, exist_ok=True)


configure()
