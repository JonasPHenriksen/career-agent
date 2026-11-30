"""Sites the app can't read are skipped and looked at again later; career pages are read only when they change."""
from __future__ import annotations

from career_agent import access, browser, db, fetch, settings, sources


class Resp:
    def __init__(self, url, text="", status=200):
        self.url, self.text, self.status_code = url, text, status
        self.headers, self.content = {"content-type": "text/html"}, text.encode()


def test_a_closed_site_is_skipped_without_asking_and_looked_at_again_later(fake, monkeypatch):
    assert access.seed() == 4 and access.seed() == 0, "seeded once"
    asked = []
    monkeypatch.setattr(fetch.httpx2, "get", lambda url, **k: asked.append(url) or Resp(url, "<p>ok</p>"))
    try:
        fetch.get("https://dk.linkedin.com/jobs/view/123")
        raise AssertionError("a closed site must be skipped")
    except fetch.FetchError as e:
        assert "linkedin.com needs you to be logged in" in str(e)
    assert asked == [], "not even one request"
    assert access.closed("https://twodaydenmark.teamtailor.com/jobs") is None, "robots are asked live, every time"

    monkeypatch.setattr(fetch.httpx2, "get", lambda url, **k: Resp(url, "", 403))
    try:
        fetch.get("https://blocky.example/job/1")
    except fetch.FetchError:
        pass
    row = db.q1("SELECT * FROM site_access WHERE host = 'blocky.example'")
    assert row["reason"] == "blocked" and row["recheck_at"] > row["found_at"], "a 403 puts the site on the list"

    db.ex("UPDATE site_access SET recheck_at = ?", (db.days_ago(1),))
    monkeypatch.setattr(fetch.httpx2, "get", lambda url, **k: Resp(url, "<p>Welcome</p>") if "blocky" in url else Resp(url, "", 403))
    monkeypatch.setattr(browser, "render", lambda url: None)
    out = access.recheck()
    assert "blocky.example" in out["opened"], "the door opened: off the list"
    assert db.q1("SELECT 1 FROM site_access WHERE host = 'jobs.siemens-energy.com'"), "still refused: stays on"


def test_a_career_page_is_read_in_the_browser_and_by_the_model_only_when_it_changed(fake, monkeypatch):
    db.insert("facts", {"category": "skill", "title": "Scrum", "created_at": db.now()})
    page = {"html": '<a href="https://jobs.example/1">Udvikler</a><a href="https://jobs.example/about">Om os</a>'}
    monkeypatch.setattr(browser, "render", lambda url: (url, page["html"]))
    sid = db.insert("sources", {"name": "Havbro – karriere", "kind": "career", "url": "https://havbro.example/job",
                                "interval_minutes": 1440, "created_at": db.now()})
    first = sources.poll(sid)
    reads = lambda: sum(1 for c in fake.calls if c[2] is sources.PAGE_SCHEMA)
    assert reads() == 1 and first["listings"] == 1
    assert sources.poll(sid)["unchanged"] and reads() == 1, "the same links: no model"
    page["html"] += '<a href="https://jobs.example/2">Tekniker</a>'
    sources.poll(sid)
    assert reads() == 2, "a new link: the model looks again"

    settings.update("state", {"page_reads_day": __import__("datetime").date.today().isoformat(),
                              "page_reads_count": sources.PAGE_READS_PER_DAY})
    page["html"] += '<a href="https://jobs.example/3">Konsulent</a>'
    assert sources.poll(sid)["waiting"] and reads() == 2, "never more than the daily number"
