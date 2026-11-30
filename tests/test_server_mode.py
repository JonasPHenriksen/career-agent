"""Running on a Linux server behind a proxy with a login: the extra host names, notifications through a command,
and the letter fonts that stand in for Arial and Georgia."""
from __future__ import annotations

import sys
import time

from fastapi.testclient import TestClient

from career_agent import config, exporter, notify, settings
from career_agent.web.app import app



def test_host_names_from_the_setting_lose_ports_and_brackets():
    names = config._host_names(" Server.local:8446, 192.168.0.147 ,[fd00::1]:8446,, https://x.ts.net:8446 ")
    assert names == {"server.local", "192.168.0.147", "fd00::1", "x.ts.net"}
    assert config._host_names("") == frozenset()
    assert config._host_names("[fd00::1, ok.local") == {"ok.local"}


def test_proxy_names_get_through_and_others_still_dont(fake, monkeypatch):
    c = TestClient(app)
    assert c.get("/", headers={"host": "server.local:8446"}).status_code == 403, "not allowed until it's in the setting"
    monkeypatch.setattr(config, "EXTRA_HOSTS", frozenset({"server.local", "192.168.0.147"}))
    assert c.get("/", headers={"host": "server.local:8446"}).status_code == 200
    assert c.get("/", headers={"host": "192.168.0.147:8446"}).status_code == 200
    assert c.get("/", headers={"host": "evil.example.com"}).status_code == 403
    assert c.get("/", headers={"host": "evil.example.com@server.local"}).status_code == 403
    assert c.get("/", headers={"host": "[::1]:8765"}).status_code == 200, "this computer over IPv6 still works"
    assert c.get("/", headers={"host": "[::1"}).status_code == 403, "a malformed host is refused, not an error"

    ok = c.post("/profile/about", data={"name": "Sara Lund"}, follow_redirects=False,
                headers={"host": "server.local:8446", "origin": "https://server.local:8446"})
    assert ok.status_code == 303
    bad = c.post("/profile/about", data={"name": "x"}, follow_redirects=False,
                 headers={"host": "server.local:8446", "origin": "https://evil.example.com"})
    assert bad.status_code == 403
    other_port = c.post("/profile/about", data={"name": "x"}, follow_redirects=False,
                        headers={"host": "server.local:8446", "origin": "https://server.local:8081"})
    assert other_port.status_code == 403, "another site on another port of the same server can't post here"
    local = c.post("/profile/about", data={"name": "Sara Lund"}, follow_redirects=False,
                   headers={"host": "127.0.0.1:8765", "origin": "http://127.0.0.1:8765"})
    assert local.status_code == 303, "on the Mac, the page's own posts still go through"


def test_notifications_go_through_the_command_when_one_is_set(fake, tmp_path, monkeypatch):
    out = tmp_path / "sent.txt"
    script = tmp_path / "notify.py"
    script.write_text("import sys, pathlib\npathlib.Path(sys.argv[1]).write_text('\\n'.join(sys.argv[2:]))\n")
    monkeypatch.delenv("CAREER_AGENT_NO_NOTIFY", raising=False)
    monkeypatch.setenv("CAREER_AGENT_NOTIFY_CMD", f'{sys.executable} {script} "{out}" -t briefcase')
    notify.send("Draft ready to review", "Product Owner at FinPay")
    for _ in range(100):
        if out.exists() and out.read_text():
            break
        time.sleep(0.05)
    assert out.read_text().splitlines() == ["-t", "briefcase", "Draft ready to review", "Product Owner at FinPay"]

    out.unlink()
    settings.update("automation", {"notifications": False})
    notify.send("Draft ready to review", "Product Owner at FinPay")
    time.sleep(0.5)
    assert not out.exists(), "switched off in Settings means no command either"


def test_letter_fonts_fall_back_to_the_ones_drawn_to_the_same_measurements(tmp_path, monkeypatch):
    linux = tmp_path / "usr-share-fonts" / "truetype"
    for name in ("LiberationSans-Regular.ttf", "LiberationSans-Bold.ttf", "LiberationSans-Italic.ttf",
                 "LiberationSans-BoldItalic.ttf", "Gelasio-Regular.ttf", "Gelasio-Bold.ttf"):
        (linux / name.split("-")[0].lower()).mkdir(parents=True, exist_ok=True)
        (linux / name.split("-")[0].lower() / name).write_bytes(b"")
    monkeypatch.setattr(exporter, "FONT_DIRS", [str(tmp_path / "no-such-folder"), str(tmp_path / "usr-share-fonts")])
    exporter._font_index.cache_clear()
    try:
        sans = exporter.font_files("sans")
        assert [p.rsplit("/", 1)[-1] for p in sans] == ["LiberationSans-Regular.ttf", "LiberationSans-Bold.ttf",
                                                        "LiberationSans-Italic.ttf", "LiberationSans-BoldItalic.ttf"]
        assert exporter.font_files("serif") is None, "half a Gelasio isn't a font set"
    finally:
        exporter._font_index.cache_clear()
