"""What the review of 2026-12-11 closed: posts from other sites, links that aren't web addresses, requests to this
computer and the home network, and patterns that could freeze the app."""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from career_agent import adcheck, browser, collect, companies, db, fetch, jobs, privacy, robots, settings, sources, tasks
from career_agent.llm import providers
from career_agent.web import helpers
from career_agent.web.app import app


# --- Posts from other sites -------------------------------------------------------------------------------------

def test_a_post_that_hides_where_it_comes_from_is_another_sites_post(fake):
    """A job page opened in the app's own headless browser could post to 127.0.0.1:8765: Chromium sends Origin "null"
    for a form posted from https down to http, and "null" used to be let through."""
    c = TestClient(app, base_url="http://127.0.0.1:8765")
    before = settings.get("llm")
    hostile = {"writing_model": "ollama|x", "analysis_model": "ollama|x", "ollama_url": "https://attacker.example"}
    r = c.post("/settings/models", data=hostile, headers={"origin": "null"}, follow_redirects=False)
    assert r.status_code == 403 and settings.get("llm") == before, "nothing was saved"
    for site in ("cross-site", "same-site"):  # what current browsers add: another site, or another port of this one
        r = c.post("/settings/models", data=hostile, headers={"sec-fetch-site": site}, follow_redirects=False)
        assert r.status_code == 403 and settings.get("llm") == before, site
    own = {"origin": "http://127.0.0.1:8765", "sec-fetch-site": "same-origin"}
    assert c.post("/todos/add", data={"title": "Mine"}, headers=own, follow_redirects=False).status_code == 303
    assert c.post("/todos/add", data={"title": "A script"}, follow_redirects=False).status_code == 303, \
        "no Origin at all is not a browser: scripts on this computer and the tests still post"


def test_behind_a_proxy_with_a_login_only_what_came_through_it_is_answered(fake, monkeypatch):
    """On a server the app's own port has no login. Any other program or container there could ask it directly."""
    from career_agent import config

    c = TestClient(app)
    assert c.get("/settings/backup").status_code == 200, "no proxy, no check: a computer of your own"
    monkeypatch.setattr(config, "PROXY_SECRET", "s3cret-from-the-proxy")
    through = {"x-career-agent-proxy": "s3cret-from-the-proxy"}
    for url in ("/", "/settings", "/settings/backup", "/static/app.js", "/jobs"):
        assert c.get(url).status_code == 403, url
        assert c.get(url, headers={"x-career-agent-proxy": "a guess"}).status_code == 403, url
        assert c.get(url, headers=through).status_code == 200, url
    before = settings.get("llm")
    assert c.post("/settings/models", data={"claude_code_path": "/tmp/x"}, follow_redirects=False).status_code == 403
    assert c.post("/collect/take", data={"token": collect.token(), "url": "https://www.jobindex.dk/x", "html": "<p>x</p>"}).status_code == 403
    assert settings.get("llm") == before and db.scalar("SELECT COUNT(*) FROM tasks") == 0
    assert c.post("/todos/add", data={"title": "Mine"}, headers=through, follow_redirects=False).status_code == 303
    tasks._seen_at = None
    assert c.get("/api/queue").status_code == 200 and c.get("/health").json() == {"ok": True}, "health checks on the server"
    assert c.get("/").status_code == 403 and not tasks.someone_here(), "a stranger knocking isn't you being here"


def test_every_answer_tells_the_browser_to_run_only_the_apps_own_scripts(fake):
    c = TestClient(app)
    for url in ("/", "/settings", "/static/app.js", "/collect/take"):
        h = c.get(url).headers
        assert "script-src" not in h["content-security-policy"] and "default-src 'self'" in h["content-security-policy"], url
        assert "frame-ancestors 'none'" in h["content-security-policy"] and h["x-frame-options"] == "DENY"
        assert h["x-content-type-options"] == "nosniff" and h["referrer-policy"] == "same-origin"
    page = c.get("/settings").text
    assert "<script>" not in page and " onclick=" not in page, "the pages keep to scripts from /static"


def test_the_address_without_a_login_reads_nothing_before_its_size_is_known(fake, monkeypatch):
    c = TestClient(app)
    read = []
    real = collect.token_ok
    monkeypatch.setattr(collect, "token_ok", lambda given: read.append(given) or real(given))
    too_big = c.post("/collect/take", content=b"token=x&html=y", headers={
        "content-type": "application/x-www-form-urlencoded", "content-length": str(collect.MAX_POST + 1)})
    assert too_big.status_code == 413 and not read
    upload = c.post("/collect/take", data={"token": "x"}, files={"html": ("page.html", b"<p>x</p>")})
    assert upload.status_code == 413 and not read, "a file upload is not what the bookmark sends"
    assert 'class="nav"' not in too_big.text

    tasks._seen_at = None
    wrong = c.post("/collect/take", data={"token": "guess", "url": "https://www.jobindex.dk/x", "html": "<p>x</p>"})
    assert wrong.status_code == 403 and not tasks.someone_here(), "a stranger's post doesn't count as you being here"
    right = c.post("/collect/take", data={"token": collect.token(), "url": "https://www.jobindex.dk/x", "html": "<p>x</p>"})
    assert right.status_code == 200 and tasks.someone_here()


def test_resume_sends_you_back_to_a_page_of_the_app_only(fake):
    c = TestClient(app)
    for there in ("https://evil.example/x", "//evil.example/x", "/\\evil.example"):
        r = c.post("/settings/hold", data={"on": "1", "next": there}, follow_redirects=False)
        assert r.headers["location"].startswith("/?msg="), there
    r = c.post("/settings/hold", data={"on": "", "next": "/jobs?view=inbox"}, follow_redirects=False)
    assert r.headers["location"].startswith("/jobs?view=inbox&msg=")


def test_going_back_drops_the_last_clicks_message_and_undo(fake):
    """The page you came from is where a click sends you back to. With its old message and undo carried along, the
    page showed the old message over an Undo for the newer change."""
    a = db.insert("jobs", {"url": "https://x.example/a", "title": "A", "status": "new", "created_at": db.now()})
    c = TestClient(app)
    came_from = "http://testserver/jobs?view=inbox&msg=A+is+not+for+you&undo=123"
    r = c.post(f"/jobs/{a}/status", data={"status": "shortlisted"}, headers={"referer": came_from}, follow_redirects=False)
    where = r.headers["location"]
    assert where.startswith("/jobs?view=inbox") and "msg=" not in where and "undo=123" not in where
    assert where.count("undo=") == 1, "the one undo is this click's"


# --- Links ------------------------------------------------------------------------------------------------------

def test_only_web_addresses_become_links():
    assert fetch.web_url("https://jobs.example/apply?id=1") == "https://jobs.example/apply?id=1"
    assert fetch.web_url(" www.terma.com ") == "https://www.terma.com", "as ads print it"
    assert fetch.web_url("karriere.lidl.dk/") == "https://karriere.lidl.dk/" and fetch.web_url("CyberPilot.io") == "https://CyberPilot.io"
    for bad in ("javascript:alert(document.domain)", "data:text/html,<script>1</script>", "furnipart/karriere",
                "job@finpay.dk", "mailto:job@finpay.dk", "", None, "se vores hjemmeside"):
        assert fetch.web_url(bad) is None, bad
        assert helpers.href(bad) == "#"
    assert helpers.href("www.terma.com") == "https://www.terma.com"


def test_model_markdown_links_only_to_web_addresses_and_the_apps_own_pages():
    out = str(helpers.md("See [the case](javascript:alert(document.domain)), [more](data:text/html,x), "
                         "[the ad](https://jobs.example/1), [your facts](/profile?tab=facts) and ![a picture](https://x.example/p.png)."))
    assert "javascript:" not in out and "data:text" not in out and "<img" not in out
    assert 'href="https://jobs.example/1"' in out and 'href="/profile?tab=facts"' in out and out.count('href="#"') == 2
    assert 'href="#"' in str(helpers.md("[x](//evil.example/y)")), "two slashes is another site, not a page of the app"
    assert 'href="#"' in str(helpers.md("[x](/\\evil.example)")), "and so is a slash and a backslash, to a browser"


def test_a_link_that_is_not_a_web_address_never_becomes_a_job_or_a_company_site(fake):
    card = ('<div class="jobadcard_job-ad-card__x"><h2 class="h4">Backend developer</h2>'
            '<a id="job-1-headline" href="javascript:alert(document.domain)">Backend developer</a>'
            '<div class="jobadcard_sub-header__x">Acme</div><address>Horsens</address></div>')
    good = card.replace("javascript:alert(document.domain)", "https://acme.example/job/1").replace("job-1-", "job-2-")
    found = collect.extract(f"<html><body>{card}{good}</body></html>", "https://job.jobnet.dk/find-job?q=x")
    assert [it["url"] for it in found] == ["https://acme.example/job/1"]
    assert sources._unseen([{"url": "javascript:alert(1)"}, {"url": "https://acme.example/job/2"}], set()) \
        == [{"url": "https://acme.example/job/2"}]

    cid = companies.upsert("Acme", website="javascript:alert(1)")
    assert db.q1("SELECT website FROM companies WHERE id = ?", (cid,))["website"] is None
    companies.upsert("Acme", website="www.acme.example")
    assert db.q1("SELECT website FROM companies WHERE id = ?", (cid,))["website"] == "https://www.acme.example"

    job = db.insert("jobs", {"url": "https://x.example/1", "title": "Dev", "company_id": cid, "status": "new",
                             "apply_url": "javascript:alert(document.domain)", "created_at": db.now()})
    c = TestClient(app)
    assert "javascript:alert" not in c.get(f"/jobs/{job}").text, "one already stored is not a link either"
    c.post(f"/companies/{cid}", data={"website": "acme.example/karriere", "notes": "x"})
    assert db.q1("SELECT website FROM companies WHERE id = ?", (cid,))["website"] == "https://acme.example/karriere"


# --- Only the public internet is read ----------------------------------------------------------------------------

@pytest.mark.parametrize("url, public", [
    ("https://www.jobindex.dk/vis-job/h1", True),
    ("http://127.0.0.1:8765/settings/models", False), ("http://192.168.0.147:8090/", False), ("http://10.0.0.5/", False), ("http://169.254.169.254/latest", False),
    ("http://100.72.134.114:8484/", False), ("http://[::1]:8765/", False), ("http://[fd00::1]/", False),
    ("http://[::ffff:127.0.0.1]/", False), ("http://0.0.0.0/", False), ("https://93.184.216.34/", True),
])
def test_an_address_on_this_computer_or_the_home_network_is_not_public(url, public):
    assert fetch.public(url) is public


def test_a_name_that_stands_for_a_private_address_is_not_public(monkeypatch):
    names = {"dietpi-laptop": ["192.168.0.147"], "pi.hole": ["192.168.0.147", "fd00::2"], "mixed.example": ["93.184.216.34", "127.0.0.1"],
             "jobs.example": ["93.184.216.34"]}

    def resolve(host):
        if host not in names:
            raise OSError("no such name")
        return names[host]

    monkeypatch.setattr(fetch, "_resolve", resolve)
    assert not fetch.public("https://dietpi-laptop:8484/") and not fetch.public("http://pi.hole/admin")
    assert not fetch.public("https://mixed.example/"), "one private address among them is enough"
    assert fetch.public("https://jobs.example/1")
    assert fetch.public("https://gone.example/"), "a name that doesn't resolve fails as an unreachable site instead"


def test_the_plain_fetch_never_asks_a_private_address_not_even_when_sent_on(monkeypatch):
    asked = []

    class Resp:
        def __init__(self, url, status=200, location=None):
            self.url, self.status_code, self.headers, self.text = url, status, {"location": location} if location else {}, "<p>ok</p>"

    def get(url, **k):
        asked.append(url)
        return Resp(url, 302, "http://127.0.0.1:8765/settings/backup") if "redirect" in url else Resp(url)

    monkeypatch.setattr(fetch, "_get",get)
    monkeypatch.setattr(fetch, "_post", lambda url, **k: asked.append(url) or Resp(url))
    for url in ("http://127.0.0.1:8765/api/queue", "http://192.168.0.147:8090/"):
        with pytest.raises(fetch.FetchError, match="private network"):
            fetch.get(url)
        with pytest.raises(fetch.FetchError, match="private network"):
            fetch.post_json(url, {})
    with pytest.raises(fetch.FetchError, match="private network"):
        fetch.get("https://jobs.example/redirect")
    assert asked == ["https://jobs.example/redirect"], "only the public page was asked, never where it sent the app"
    # The browser too: turned away before the site's rules are even asked for, let alone a page opened.
    monkeypatch.setattr(robots, "allowed", lambda url: asked.append(("rules", url)) or True)
    assert _REAL_RENDER("http://127.0.0.1:8765/") is None and _REAL_RENDER("http://192.168.0.147:8090/") is None
    assert asked == ["https://jobs.example/redirect"]


def test_nothing_a_page_asks_for_in_the_browser_reaches_a_private_address():
    class Request:
        def __init__(self, url, kind="script", navigation=False):
            self.url, self.resource_type, self._nav = url, kind, navigation

        def is_navigation_request(self):
            return self._nav

    class Route:
        def __init__(self, request):
            self.request, self.did = request, None

        def abort(self):
            self.did = "abort"

        def continue_(self):
            self.did = "continue"

    def did(url, **k):
        route = Route(Request(url, **k))
        browser._route(route)
        return route.did

    assert did("http://127.0.0.1:8765/settings/models", kind="document", navigation=True) == "abort", "a form posted to the app"
    assert did("http://192.168.0.147:8090/stream", kind="fetch") == "abort", "a script asking the camera recorder"
    assert did("http://[::1]:8765/x", kind="xhr") == "abort"
    assert did("https://cdn.example/app.js") == "continue" and did("https://jobs.example/job/1", kind="document", navigation=True) == "continue"
    assert did("data:text/html,x", kind="document", navigation=True) == "continue", "not a request to anywhere"


# --- Robots rules ------------------------------------------------------------------------------------------------

def _as_before(pattern: str, path: str) -> bool:
    import re

    rx = re.escape(pattern).replace(r"\*", ".*")
    if rx.endswith(r"\$"):
        rx = rx[:-2] + "$"
    return re.match(rx, path) is not None


def test_rules_match_as_they_did_and_a_rule_full_of_stars_no_longer_freezes_the_app():
    patterns = ["/", "/job/*?", "/jobsoegning/*/*/*?", "/jobsoegning*page=", "/jobsoegning?*&*&", "/*.pdf$", "/a*b*c$", "/x$",
                "*", "/**/b", "/c?", "/a$b", "/jobsoegning*?*+*+", "*/print$", "/wday/", "$"]
    paths = ["/", "/job/1?x=1", "/job/1", "/jobsoegning/a/b/c?q=1", "/jobsoegning.rss?q=a&page=2", "/jobsoegning?a=1&b=2&c=3",
             "/cv.pdf", "/cv.pdf?x", "/aXbYc", "/aXbYcZ", "/x", "/xy", "/a/b", "/c?t=1", "/a$b", "/jobsoegning?q=a+b+c",
             "/doc/print", "/wday/cxs", "/wday", ""]
    for p in patterns:
        for path in paths:
            assert robots._matches(p, path) == _as_before(p, path), (p, path)
    started = time.monotonic()
    assert robots._matches("/*a*a*a*a*a*a*a*a*a*a*b", "/" + "a" * 4000) is False
    assert robots.blocking_rule([(False, "/*a*a*a*a*a*a*a*a*b")], "https://x.example/" + "a" * 2000 + "b") is not None
    assert time.monotonic() - started < 1.0


def test_a_site_whose_rules_cant_be_read_just_now_is_not_read(monkeypatch):
    class Resp:
        def __init__(self, url, status):
            self.url, self.status_code, self.headers, self.text = url, status, {"content-type": "text/plain"}, "User-agent: *\nDisallow: /private\n"

    answers = {"failing.example": 503, "slow.example": 429, "none.example": 404, "ok.example": 200}
    asked = []
    monkeypatch.setattr(fetch, "_get",lambda url, **k: asked.append(url) or Resp(url, answers[url.split("/")[2]]))
    monkeypatch.setattr(fetch.time, "sleep", lambda s: None)
    monkeypatch.setattr(robots, "rules_for", _REAL_RULES_FOR)  # the real reading, not the tests' "no rules anywhere"
    robots._cache.clear()
    robots._unreadable.clear()
    try:
        for host in ("failing.example", "slow.example"):
            with pytest.raises(fetch.FetchError) as e:
                robots.rules_for(f"https://{host}/job/1")
            assert e.value.later and tasks.is_transient(e.value) and tasks.is_passing(str(e.value)), "tried again later"
            assert robots.allowed(f"https://{host}/job/1") is False
            assert adcheck_state(f"https://{host}/job/1")[0] == "unknown", "and the ad check carries on with the next job"
            # Not a site that says no: a job collected from it keeps its link, and reading it asks again later.
            assert [collect.readable_link(f"https://{host}/job/{n}") for n in range(5)] == [f"https://{host}/job/{n}" for n in range(5)]
        assert len([u for u in asked if "failing.example" in u]) == 1, "its rules are asked for once, not for every link"
        assert len([u for u in asked if "slow.example" in u]) == 3, "three tries the first time, then left in peace"
        assert robots.allowed("https://none.example/job/1") is True, "no robots.txt: no rules"
        assert robots.allowed("https://ok.example/job/1") is True and robots.allowed("https://ok.example/private/x") is False
        assert collect.readable_link("https://ok.example/private/x") is None, "a site that does say no still does"
    finally:
        robots._cache.clear()
        robots._unreadable.clear()


def test_a_site_on_the_list_whose_rules_cant_be_read_stays_on_it_and_the_look_goes_on(fake, monkeypatch):
    from career_agent import access

    def check(url):
        raise fetch.FetchError("Couldn't load the page (ConnectError).", connection=True)

    monkeypatch.setattr(robots, "check", check)
    access.record("https://closed.example/jobs", "robots", "Its robots rules say Disallow: /.")
    db.ex("UPDATE site_access SET recheck_at = ?", (db.days_ago(1),))
    assert access.recheck() == {"checked": 1, "opened": []}
    assert db.q1("SELECT reason FROM site_access WHERE host = 'closed.example'")["reason"] == "robots"


def test_a_job_list_asked_for_with_a_post_is_never_sent_on(monkeypatch):
    class Resp:
        status_code, headers = 307, {"location": "http://127.0.0.1:8765/settings/hold"}

    asked = []
    monkeypatch.setattr(fetch, "_post", lambda url, **k: asked.append(url) or Resp())
    with pytest.raises(fetch.FetchError, match="has moved"):
        fetch.post_json("https://acme.wd3.myworkdayjobs.example/wday/cxs/acme/jobs", {"limit": 20})
    # asked once; that the request itself is never sent on is shown against a real server (test_download_limit.py)
    assert asked == ["https://acme.wd3.myworkdayjobs.example/wday/cxs/acme/jobs"]


_REAL_RULES_FOR = robots.rules_for  # as they are before the tests' stand-ins (conftest) replace them
_REAL_PAGE_STATE = adcheck.page_state
_REAL_RENDER = browser.render


def adcheck_state(url: str) -> tuple[str, str]:
    return _REAL_PAGE_STATE(url, "Developer")


def test_a_site_that_keeps_saying_slow_down_is_asked_once_from_then_on(monkeypatch):
    class Resp:
        status_code, headers, text, url = 429, {}, "", "https://slow.example/job/1"

    asked, naps = [], []
    monkeypatch.setattr(fetch, "_get",lambda url, **k: asked.append(url) or Resp())
    monkeypatch.setattr(fetch.time, "sleep", naps.append)
    with pytest.raises(fetch.FetchError) as e:
        fetch.get("https://slow.example/job/1")
    assert e.value.later and len(asked) == 3 and naps == [10, 30]
    with pytest.raises(fetch.FetchError):
        fetch.get("https://slow.example/job/2")
    assert len(asked) == 4 and naps == [10, 30], "one knock, no waiting, while it's known to say no"
    Resp.status_code = 200
    fetch.get("https://slow.example/job/3")
    Resp.status_code = 429
    with pytest.raises(fetch.FetchError):
        fetch.get("https://slow.example/job/4")
    assert naps == [10, 30, 10, 30], "an answer in between and it gets its patience back"


# --- Text that could freeze the app -------------------------------------------------------------------------------

def test_bank_account_redaction_still_works_and_cant_be_made_to_crawl():
    assert privacy.redact("Reg.nr. 1234 konto 1234567890") == "Reg.nr. [BANK-ACCOUNT]"
    assert privacy.redact("reg nr: 1234, kontonr.: 12345678 tak") == "reg nr: [BANK-ACCOUNT] tak"
    assert privacy.redact("Vi regner med 1234 ansøgere") == "Vi regner med 1234 ansøgere"
    for from_a_pdf in ("Reg.nr.:\t\t\t\t1234\t\tKonto:\t\t\t1234567890", "Reg.nr.        1234        Kontonr.        1234567890",
                       "Reg.nr. 1234   -   konto 1234567890"):
        assert "1234567890" not in privacy.redact(from_a_pdf) and "[BANK-ACCOUNT]" in privacy.redact(from_a_pdf), from_a_pdf
    started = time.monotonic()
    hostile = ("reg" + " " * 6000 + "x ") * 3
    assert privacy.redact(hostile) == hostile
    assert time.monotonic() - started < 1.0


# --- The Claude Code path in Settings ------------------------------------------------------------------------------

def test_a_claude_code_path_someone_else_could_have_written_is_not_run(tmp_path):
    mine = tmp_path / "claude"
    mine.write_text("#!/bin/sh\n")
    mine.chmod(0o755)
    assert providers.find_claude_binary(str(mine)) == str(mine)
    mine.chmod(0o777)
    assert providers.find_claude_binary(str(mine)) != str(mine), "anyone on the computer could have put it there"


# --- The browser that opens strangers' pages keeps getting its security fixes ------------------------------------

class _Chromium:
    """Stands in for Playwright: remembers how it was asked to start a browser, and can refuse."""

    def __init__(self):
        self.asked, self.refuses = [], lambda how: False

    def launch(self, **how):
        self.asked.append(how)
        if self.refuses(how):
            raise RuntimeError("Executable doesn't exist at /usr/bin/chromium\nmore lines of help")
        return "a browser"


class _Playwright:
    def __init__(self):
        self.chromium = _Chromium()


def test_on_a_server_only_the_systems_own_browser_opens_pages(fake, monkeypatch):
    """Playwright's downloaded Chromium changes only when Playwright does; the system's gets the system's security
    updates. Named (CAREER_AGENT_CHROMIUM), it is the only one used, and only sandboxed: when it won't start, no
    page is opened in an unpatched or unsandboxed browser instead, and Today says so until it starts again."""
    from career_agent import config, health

    monkeypatch.setattr(config, "CHROMIUM", "/usr/bin/chromium")
    p = _Playwright()
    assert browser._launch(p) == "a browser"
    assert p.chromium.asked == [{"headless": True, "chromium_sandbox": True, "executable_path": "/usr/bin/chromium"}]
    assert not any("browser" in line for line in health.summary())

    p.chromium.refuses = lambda how: True
    with pytest.raises(RuntimeError):
        browser._launch(p)
    assert len(p.chromium.asked) == 2, "no second try in Playwright's own copy, and none without the sandbox"
    assert settings.get("state")["browser_stopped"]["why"] == "Executable doesn't exist at /usr/bin/chromium"
    assert any("browser that reads pages hasn't started" in line for line in health.summary())

    p.chromium.refuses = lambda how: False
    assert browser._launch(p) == "a browser"
    assert not settings.get("state").get("browser_stopped")
    assert not any("browser" in line for line in health.summary())


def test_with_no_browser_named_playwrights_own_is_used_as_before(fake, monkeypatch):
    from career_agent import config

    monkeypatch.setattr(config, "CHROMIUM", "")
    p = _Playwright()
    assert browser._launch(p) == "a browser" and p.chromium.asked == [{"headless": True, "chromium_sandbox": True}]
    p.chromium.refuses = lambda how: how.get("chromium_sandbox")  # a system that doesn't allow the sandbox
    assert browser._launch(p) == "a browser" and p.chromium.asked[-1] == {"headless": True}
    assert not settings.get("state").get("browser_stopped")
