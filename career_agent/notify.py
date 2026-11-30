"""Notifications: macOS Notification Center via osascript, or a command of your own (CAREER_AGENT_NOTIFY_CMD).

On a server there is no Notification Center, so CAREER_AGENT_NOTIFY_CMD names a program that sends one instead,
e.g. a push through ntfy: `CAREER_AGENT_NOTIFY_CMD="/usr/local/bin/ntfy-notify -t briefcase"`. It's split like a
shell would split it (no shell runs it) and gets the title and the message as two more arguments.
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys

from . import settings


def _command() -> list[str]:
    try:
        return shlex.split(os.environ.get("CAREER_AGENT_NOTIFY_CMD", ""))
    except ValueError:  # unbalanced quotes: no notifications rather than a crash
        return []


def send(title: str, message: str) -> None:
    if os.environ.get("CAREER_AGENT_NO_NOTIFY"):
        return
    command = _command()
    if not command and sys.platform != "darwin":
        return
    try:
        if not settings.get("automation").get("notifications", True):
            return
        if command:
            subprocess.Popen([*command, title[:120], message[:1000]], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return
        script = f"display notification {json.dumps(message[:240])} with title {json.dumps('Career Agent')} subtitle {json.dumps(title[:120])}"
        subprocess.Popen(["osascript", "-e", script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:  # noqa: BLE001 - notifications are best effort
        pass
