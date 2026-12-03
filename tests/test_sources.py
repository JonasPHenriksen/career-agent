"""Career sites watched directly: Workday job lists and results pages spread over several pages."""
from __future__ import annotations

import pytest

from career_agent import db, fetch, robots, sources

LEGO = "https://lego.wd103.myworkdayjobs.com/en-US/LEGO_External?Location=49ab&Location=77cd&q=engineer"


def test_a_workday_address_names_its_job_list_and_filters():
    wd = sources.workday_parts(LEGO)
    assert wd == {"api": "https://lego.wd103.myworkdayjobs.com/wday/cxs/lego/LEGO_External/jobs",
                  "site_url": "https://lego.wd103.myworkdayjobs.com/LEGO_External", "search": "engineer",
                  "facets": {"Location": ["49ab", "77cd"]}}
    assert sources.workday_parts("https://www.jobindex.dk/jobsoegning") is None
    assert sources.workday_parts("https://lego.wd103.myworkdayjobs.com/") is None
    assert sources.detect_kind(LEGO) == "workday"


class _Json:
    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


def _workday_site(monkeypatch, n_jobs: int):
    """A Workday list of n_jobs that, like the real one, says how many there are in its first answer only."""
    calls = []

    def post_json(url, payload, timeout=25, page=None):
        calls.append(payload)
        off = payload["offset"]
        posts = [{"title": f"Engineer {i}", "externalPath": f"/job/Billund/Engineer-{i}_{i:04d}",
                  "locationsText": "2 Locations" if i % 2 else "Billund"}
                 for i in range(off, min(off + payload["limit"], n_jobs))]
        return _Json({"total": n_jobs if off == 0 else 0, "jobPostings": posts})

    monkeypatch.setattr(fetch, "post_json", post_json)
    monkeypatch.setattr(sources, "PAGE_PAUSE", 0)
    return calls


def test_a_workday_list_is_read_to_the_end(monkeypatch):
    calls = _workday_site(monkeypatch, 47)
    items = sources._workday_items(LEGO, "LEGO")
    assert len(items) == 47 and len(calls) == 3 and [c["offset"] for c in calls] == [0, 20, 40]
    assert calls[0]["appliedFacets"] == {"Location": ["49ab", "77cd"]} and calls[0]["searchText"] == "engineer"
    first = items[0]
    assert first == {"url": "https://lego.wd103.myworkdayjobs.com/LEGO_External/job/Billund/Engineer-0_0000",
                     "title": "Engineer 0", "company": "LEGO", "location": "Billund", "text": ""}
    assert items[1]["location"] == "Billund", "'2 Locations' says nothing: the place comes from the address"


def test_a_workday_site_that_forbids_its_list_is_not_read(monkeypatch):
    monkeypatch.setattr(robots, "rules_for", lambda url: robots.parse("User-agent: *\nDisallow: /wday/"))
    with pytest.raises(fetch.FetchError, match="doesn't let robots"):
        sources._workday_items(LEGO, "LEGO")


def test_a_workday_source_is_checked_and_its_jobs_stored(fake, monkeypatch):
    _workday_site(monkeypatch, 3)
    sid = sources.add("LEGO", LEGO)
    assert db.q1("SELECT kind FROM sources WHERE id = ?", (sid,))["kind"] == "workday"
    result = sources.poll(sid)
    assert result["listings"] == 3 and result["new"] == 3
    job = db.q1("SELECT * FROM jobs WHERE url LIKE '%Engineer-0_0000'")
    assert job["company_name"] == "LEGO" and job["source_id"] == sid
    assert sources.poll(sid)["new"] == 0


VESTAS = "https://careers.vestas.com/search/?q=&locationsearch=Aarhus&sortDirection=desc"


def _page(job: str, pager: str = "") -> str:
    return (f'<html><body><table><tr><td><a href="/job/{job}/">Engineer {job} in Aarhus</a></td></tr></table>'
            f'<ul class="pagination">{pager}</ul></body></html>')


PAGER = ('<li><a href="?q=&amp;locationsearch=Aarhus&amp;sortDirection=desc&amp;startrow=10">2</a></li>'
         '<li><a href="?q=&amp;locationsearch=Aarhus&amp;sortDirection=desc&amp;startrow=20">3</a></li>'
         '<li><a href="?q=&amp;locationsearch=Aarhus&amp;sortDirection=asc">Sort</a></li>'
         '<li><a href="/search/?q=&amp;locationsearch=Aalborg&amp;startrow=10">Aalborg</a></li>')


def test_a_results_page_names_its_later_pages_and_nothing_else():
    assert sources.next_pages(_page("a", PAGER), VESTAS) == [VESTAS + "&startrow=10", VESTAS + "&startrow=20"]
    assert sources.next_pages(_page("a"), VESTAS) == []


class _Resp:
    def __init__(self, url, text):
        self.url, self.text, self.content = url, text, text.encode()
        self.headers = {"content-type": "text/html"}


def test_a_page_source_follows_its_pages_while_they_show_new_jobs(fake, monkeypatch):
    site = {VESTAS: _page("a", PAGER), VESTAS + "&startrow=10": _page("b", PAGER),
            VESTAS + "&startrow=20": _page("c", PAGER)}
    fetched = []

    def get(url, timeout=25):
        fetched.append(url)
        return _Resp(url, site[url])

    monkeypatch.setattr(fetch, "get", get)
    monkeypatch.setattr(sources, "PAGE_PAUSE", 0)
    sid = sources.add("Vestas", VESTAS, kind="page")
    first = sources.poll(sid)
    assert first["new"] == 3 and fetched == [VESTAS, VESTAS + "&startrow=10", VESTAS + "&startrow=20"]
    assert db.scalar("SELECT COUNT(*) FROM jobs WHERE source_id = ?", (sid,)) == 3

    fetched.clear()
    assert sources.poll(sid)["new"] == 0 and fetched == [VESTAS], "nothing new on page 1: the later pages wait"


class _Status:
    def __init__(self, status: int, headers: dict | None = None):
        self.status_code, self.headers, self.text = status, headers or {}, "ok"


def test_one_site_is_asked_at_its_own_pace_and_a_slow_down_is_obeyed(monkeypatch):
    naps: list[float] = []
    answers = [_Status(429, {"retry-after": "3"}), _Status(429), _Status(200)]
    monkeypatch.setattr(fetch, "SITE_GAP", 1.5)
    monkeypatch.setattr(fetch.time, "sleep", naps.append)
    monkeypatch.setattr(fetch.httpx2, "get", lambda *a, **k: answers.pop(0))
    fetch._next_free.clear()
    assert fetch.get("https://jobs.example.com/a").status_code == 200
    assert 3.0 in naps and 30 in naps, "waits as long as the site says, else 10 then 30 seconds"
    assert any(0 < n <= fetch.SITE_GAP for n in naps), "and never asks the same site faster than its gap"

    # Still told to slow down after two waits: a failure that is tried again later, not a blocked page.
    monkeypatch.setattr(fetch.httpx2, "get", lambda *a, **k: _Status(429))
    with pytest.raises(fetch.FetchError, match="slow down") as caught:
        fetch.get("https://jobs.example.com/b")
    from career_agent import tasks
    assert caught.value.later and tasks.is_transient(caught.value) and tasks.is_passing(str(caught.value))
    monkeypatch.setattr(fetch.httpx2, "get", lambda *a, **k: _Status(403))
    with pytest.raises(fetch.FetchError, match="blocked") as caught:
        fetch.get("https://jobs.example.com/c")
    assert not tasks.is_transient(caught.value)


def test_a_job_list_asked_for_by_post_obeys_a_slow_down_and_is_tried_again_later(monkeypatch):
    # LEGO's Workday answered 429 once (2026-12-03) and the run failed outright, as a "source that fails"
    from career_agent import tasks

    naps: list[float] = []
    answers = [_Status(429, {"retry-after": "4"}), _Status(200)]
    monkeypatch.setattr(fetch.time, "sleep", naps.append)
    monkeypatch.setattr(fetch.httpx2, "post", lambda *a, **k: answers.pop(0))
    fetch._next_free.clear()
    assert fetch.post_json("https://lego.wd103.myworkdayjobs.com/wday/cxs/lego/X/jobs", {}).status_code == 200
    assert 4.0 in naps, "waits as long as the site says"

    monkeypatch.setattr(fetch.httpx2, "post", lambda *a, **k: _Status(429))
    with pytest.raises(fetch.FetchError, match="slow down") as caught:
        fetch.post_json("https://lego.wd103.myworkdayjobs.com/wday/cxs/lego/X/jobs", {})
    assert caught.value.later and tasks.is_transient(caught.value), "the task tries again in a few minutes"
    monkeypatch.setattr(fetch.httpx2, "post", lambda *a, **k: _Status(500))
    with pytest.raises(fetch.FetchError, match="HTTP 500 for its job list"):
        fetch.post_json("https://lego.wd103.myworkdayjobs.com/wday/cxs/lego/X/jobs", {})


def test_a_workday_list_behind_a_bot_wall_waits_for_the_site_instead_of_failing(fake, monkeypatch):
    # 2026-12-03: LEGO's Workday answered 429 with Cloudflare's "Security Check" page, to a real browser too
    from career_agent import access, health

    wall = _Status(429, {"content-type": "text/html; charset=UTF-8"})
    posts: list[str] = []
    monkeypatch.setattr(fetch.time, "sleep", lambda s: None)
    monkeypatch.setattr(fetch.httpx2, "post", lambda url, **k: posts.append(url) or wall)
    monkeypatch.setattr(robots, "rules_for", lambda url: robots.parse("User-agent: *\nAllow: /"))
    fetch._next_free.clear()
    sid = sources.add("LEGO", LEGO)
    result = sources.poll(sid)
    assert result["skipped"].startswith("waiting") and len(posts) == 3, "asked, waited twice, then saw the wall"
    row = access.closed(LEGO)
    assert row["reason"] == "blocked" and row["sample_url"] == "https://lego.wd103.myworkdayjobs.com/LEGO_External", \
        "looked at again where a person would open it, not the address only a POST answers"
    src = db.q1("SELECT * FROM sources WHERE id = ?", (sid,))
    assert src["last_status"].startswith("waiting: lego.wd103.myworkdayjobs.com refuses automated visitors")
    assert not [i for c in health.source_checks() if c["key"] == "source_error" for i in c["items"]]

    posts.clear()
    assert sources.poll(sid)["skipped"].startswith("waiting") and posts == [], "no knocking while it's on the list"
    db.ex("DELETE FROM site_access")  # the week's look found it open
    _workday_site(monkeypatch, 2)
    assert sources.poll(sid)["listings"] == 2, "then it's read as usual again"


def test_a_source_its_site_forbids_is_switched_off_once(monkeypatch):
    sid = db.insert("sources", {"name": "Closed", "kind": "rss", "url": "https://closed.example.com/jobs.rss", "created_at": db.now()})
    monkeypatch.setattr(robots, "rules_for", lambda url: robots.parse("User-agent: *\nDisallow: /"))
    monkeypatch.setattr(fetch, "get", lambda *a, **k: pytest.fail("a forbidden address must not be fetched"))
    assert "switched off" in sources.poll(sid)["skipped"]
    row = db.q1("SELECT enabled, last_status, last_error FROM sources WHERE id = ?", (sid,))
    assert row["enabled"] == 0 and row["last_status"] == "error" and "Switched off" in row["last_error"]
    assert sid not in [s["id"] for s in sources.due()], "and isn't checked again"
    db.ex("DELETE FROM sources WHERE id = ?", (sid,))


def test_a_remote_only_search_tells_the_screener_the_town_is_where_the_company_sits(fake):
    from career_agent import settings
    db.insert("facts", {"category": "skill", "title": "Python", "created_at": db.now()})
    settings.update("profile", {"city": "Horsens", "max_km": 50})
    remote = db.insert("sources", {"name": "Remote", "kind": "rss", "url": "https://jobbank.dk/job/rss/?fjernarbejde=helt&erf=31",
                                   "created_at": db.now()})
    local = db.insert("sources", {"name": "Local", "kind": "rss", "url": "https://jobbank.dk/job/rss/?amt=8&erf=31",
                                  "created_at": db.now()})
    assert sources.remote_only(remote) and not sources.remote_only(local) and not sources.remote_only(None)
    it = lambda url, title: {"url": url, "title": title, "company": "Performativ", "location": "København", "text": ""}
    sources._screen_and_store([it("https://x.example/1", "Cloud Engineer")], remote)
    sources._screen_and_store([it("https://x.example/2", "Data Engineer")], local)
    asked = [user for _, user, schema in fake.calls if schema is sources.TRIAGE_SCHEMA]
    assert "0. Cloud Engineer — Performativ — fully remote (the company sits in København)" in asked[0]
    assert "km from home" not in asked[0]
    assert "0. Data Engineer — Performativ — København (" in asked[1] and "km from home" in asked[1]


def test_the_screener_still_drops_jobs_far_from_your_level():
    # Checked 2026-11-23: senior ads near Horsens ask for a median of 5 years; about 2% invite early-career people.
    assert "far from their level" in sources.TRIAGE_SYSTEM
