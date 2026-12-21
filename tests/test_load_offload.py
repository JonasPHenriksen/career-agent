"""load-offload.sh: switching the app on the home server on and off, run against fake sudo, systemctl,
docker, ufw and curl that keep their state in files, so nothing on the machine is touched."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "load-offload.sh"
APP, LOGIN_PAGE = "career-agent.service", "career-agent-login-page.service"
RULE = "from 192.168.0.0/24 to any port 8484 proto tcp"

FAKES = {
    "sudo": '#!/bin/bash\nexec "$@"\n',
    "systemctl": r'''#!/bin/bash
echo "systemctl $*" >> "$FAKE/calls"
case "$1" in
    is-enabled) if grep -qxF "$2" "$FAKE/enabled"; then echo enabled; else echo disabled; exit 1; fi ;;
    is-active) u="${@: -1}"; if grep -qxF "$u" "$FAKE/active"; then [ "$2" = --quiet ] || echo active
               else [ "$2" = --quiet ] || echo inactive; exit 3; fi ;;
    enable) for u in "${@:3}"; do echo "$u" >> "$FAKE/enabled"; echo "$u" >> "$FAKE/active"; done ;;
    disable) for u in "${@:3}"; do sed -i "\|^$u\$|d" "$FAKE/enabled" "$FAKE/active"; done ;;
esac
''',
    "docker": r'''#!/bin/bash
case "$1" in
    compose) echo "docker $*" >> "$FAKE/calls"
             case "${@: -1}" in down) rm -f "$FAKE/container" ;; *) echo "Up 2 seconds" > "$FAKE/container" ;; esac ;;
    ps) cat "$FAKE/container" 2>/dev/null || true ;;
esac
''',
    "ufw": r'''#!/bin/bash
case "$1" in
    status) echo "Status: active"
            [ -e "$FAKE/rule" ] && echo "8484/tcp                   ALLOW       192.168.0.0/24             # Career Agent" ;;
    allow) echo "ufw $*" >> "$FAKE/calls"; touch "$FAKE/rule" ;;
    delete) echo "ufw $*" >> "$FAKE/calls"; rm "$FAKE/rule" ;;
esac
exit 0
''',
    "curl": r'''#!/bin/bash
grep -qxF career-agent.service "$FAKE/active" || exit 7
cat "$FAKE/queue"
''',
}


class Box:
    def __init__(self, tmp: Path):
        self.fake = tmp / "fake"
        self.fake.mkdir()
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        for name, body in FAKES.items():
            (bin_dir / name).write_text(body)
            (bin_dir / name).chmod(0o755)
        self.data = tmp / "data"
        self.data.mkdir()
        (self.data / "career.db").write_bytes(b"")
        login = tmp / "host-maintenance" / "career-agent"
        login.mkdir(parents=True)
        (login / "compose.yaml").write_text("services: {}\n")
        (login / "proxy.env").write_text("")
        self.compose = login / "compose.yaml"
        self.env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", FAKE=str(self.fake),
                        CAREER_AGENT_DATA=str(self.data), CAREER_AGENT_COMPOSE=str(self.compose), WAIT_SECONDS="3")
        self.queue(running=0)
        self.loaded(True)

    def loaded(self, on: bool):
        units = f"{APP}\n{LOGIN_PAGE}\n" if on else ""
        (self.fake / "enabled").write_text(units)
        (self.fake / "active").write_text(units)
        for name, text in (("container", "Up 6 days\n"), ("rule", "")):
            (self.fake / name).write_text(text) if on else (self.fake / name).unlink(missing_ok=True)

    def queue(self, running: int):
        (self.fake / "queue").write_text(f'{{"running":{running},"queued":98,"waiting":0}}')

    def run(self, *args: str) -> subprocess.CompletedProcess:
        (self.fake / "calls").write_text("")
        return subprocess.run(["bash", str(SCRIPT), *args], env=self.env, capture_output=True, text=True, timeout=60)

    def changes(self) -> list[str]:
        """What was switched, in order; the questions (is-enabled, is-active, status) left out."""
        return [c for c in (self.fake / "calls").read_text().splitlines() if not c.startswith("systemctl is-")]


def test_script_parses_and_is_executable():
    assert subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True).returncode == 0
    assert os.access(SCRIPT, os.X_OK)


def test_offload_stops_the_units_before_the_container_and_closes_the_port(tmp_path):
    box = Box(tmp_path)
    r = box.run("offload")
    assert r.returncode == 0, r.stderr
    assert box.changes() == [
        f"systemctl disable --now {APP} {LOGIN_PAGE}",
        f"docker compose -f {box.compose} down",
        f"ufw delete allow {RULE}",
    ]
    assert "Career Agent is offloaded" in r.stdout


def test_load_starts_the_container_before_the_units_and_waits_for_the_app(tmp_path):
    box = Box(tmp_path)
    box.loaded(False)
    r = box.run("load")
    assert r.returncode == 0, r.stderr
    assert box.changes() == [
        f"ufw allow {RULE} comment Career Agent",
        f"docker compose -f {box.compose} up -d",
        f"systemctl enable --now {LOGIN_PAGE} {APP}",
    ]
    assert "Career Agent is loaded: https://dietpi-laptop:8484" in r.stdout


def test_twice_is_safe(tmp_path):
    box = Box(tmp_path)
    box.loaded(False)
    r = box.run("offload")
    assert r.returncode == 0, r.stderr
    assert not any(c.startswith("ufw") for c in box.changes()), "no rule to delete"
    box.loaded(True)
    r = box.run("load")
    assert r.returncode == 0, r.stderr
    assert not any(c.startswith("ufw") for c in box.changes()), "the rule is there already"


def test_offload_waits_for_a_running_task_unless_told_now(tmp_path):
    box = Box(tmp_path)
    box.queue(running=1)
    r = box.run("offload")
    assert r.returncode == 1
    assert "a task is running" in r.stderr and "offload --now" in r.stderr
    assert box.changes() == [], "nothing switched"
    r = box.run("offload", "--now")
    assert r.returncode == 0, r.stderr
    assert box.changes()[0] == f"systemctl disable --now {APP} {LOGIN_PAGE}"


def test_load_refuses_an_empty_data_folder(tmp_path):
    """Started on an empty folder, the app would make a new, empty database there."""
    box = Box(tmp_path)
    box.loaded(False)
    (box.data / "career.db").unlink()
    r = box.run("load")
    assert r.returncode == 1
    assert "no database" in r.stderr
    assert box.changes() == []


def test_status_names_a_half_way_state(tmp_path):
    box = Box(tmp_path)
    box.loaded(False)
    assert "Career Agent is offloaded" in box.run("status").stdout
    (box.fake / "container").write_text("Exited (0) 2 hours ago\n")
    r = box.run("status")
    assert r.returncode == 0, r.stderr
    assert "partly loaded" in r.stdout
    assert box.changes() == [], "status changes nothing"


def test_load_says_so_when_the_app_does_not_answer(tmp_path):
    box = Box(tmp_path)
    box.loaded(False)
    box.env["PATH"] = f"{tmp_path / 'nocurl'}:{box.env['PATH']}"
    (tmp_path / "nocurl").mkdir()
    (tmp_path / "nocurl" / "curl").write_text("#!/bin/bash\nexit 7\n")
    (tmp_path / "nocurl" / "curl").chmod(0o755)
    r = box.run("load")
    assert r.returncode == 1
    assert "has not answered" in r.stderr and "journalctl -u career-agent.service" in r.stderr


def test_without_a_command_it_shows_how_to_use_it(tmp_path):
    r = Box(tmp_path).run()
    assert r.returncode == 2
    assert "./load-offload.sh offload" in r.stdout and "./load-offload.sh load" in r.stdout
