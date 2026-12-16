"""Sites the app can't read are skipped and looked at again later; career pages are read only when they change."""
from __future__ import annotations

import pytest

from career_agent import access, browser, db, fetch, settings, sources


class Resp:
    def __init__(self, url, text="", status=200):
        self.url, self.text, self.status_code = url, text, status
        self.headers, self.content = {"content-type": "text/html"}, text.encode()


def test_a_closed_site_is_skipped_without_asking_and_looked_at_again_later(fake, monkeypatch):
    assert access.seed() == 2 and access.seed() == 0, "seeded once"
    assert access.closed("https://careers.vestas.com/job/x/1") is None, "its live ads show in full (2026-12-16)"
    asked = []
    monkeypatch.setattr(fetch, "_get",lambda url, **k: asked.append(url) or Resp(url, "<p>ok</p>"))
    try:
        fetch.get("https://dk.linkedin.com/jobs/view/123")
        raise AssertionError("a closed site must be skipped")
    except fetch.FetchError as e:
        assert "linkedin.com needs you to be logged in" in str(e)
    assert asked == [], "not even one request"
    assert access.closed("https://twodaydenmark.teamtailor.com/jobs") is None, "robots are asked live, every time"

    monkeypatch.setattr(fetch, "_get",lambda url, **k: Resp(url, "", 403))
    try:
        fetch.get("https://blocky.example/job/1")
    except fetch.FetchError:
        pass
    row = db.q1("SELECT * FROM site_access WHERE host = 'blocky.example'")
    assert row["reason"] == "blocked" and row["recheck_at"] > row["found_at"], "a 403 puts the site on the list"

    db.ex("UPDATE site_access SET recheck_at = ?", (db.days_ago(1),))
    monkeypatch.setattr(fetch, "_get",lambda url, **k: Resp(url, "<p>Welcome</p>") if "blocky" in url else Resp(url, "", 403))
    monkeypatch.setattr(browser, "render", lambda url, **k: None)
    out = access.recheck()
    assert "blocky.example" in out["opened"], "the door opened: off the list"
    assert db.q1("SELECT 1 FROM site_access WHERE host = 'linkedin.com'"), "still refused: stays on"


def test_a_career_page_is_read_in_the_browser_and_by_the_model_only_when_it_changed(fake, monkeypatch):
    db.insert("facts", {"category": "skill", "title": "Scrum", "created_at": db.now()})
    page = {"html": '<a href="https://jobs.example/1">Udvikler</a><a href="https://jobs.example/about">Om os</a>'}
    monkeypatch.setattr(browser, "render", lambda url, **k: (url, page["html"]))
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


def test_a_career_page_that_only_links_on_to_its_job_list_is_followed_once_and_remembered(fake, monkeypatch):
    db.insert("facts", {"category": "skill", "title": "Scrum", "created_at": db.now()})
    pages = {"https://havbro.example/karriere": '<p>Karriere hos Havbro</p><a href="https://havbro.emply.com/jobs">Se ledige stillinger</a>',
             "https://havbro.emply.com/jobs": '<a href="https://havbro.emply.com/job/1">Udvikler</a>'}
    monkeypatch.setattr(browser, "render", lambda url, **k: (url, pages[url]) if url in pages else None)
    base = fake.answer
    fake.answer = lambda s, u, schema: ({"jobs": [{"n": 0, "title": "Udvikler", "company": "Havbro", "location": ""}]}
                                        if schema is sources.PAGE_SCHEMA and "Page: https://havbro.emply.com" in u
                                        else {"jobs": []} if schema is sources.PAGE_SCHEMA else base(s, u, schema))
    sid = db.insert("sources", {"name": "Havbro – karriere", "kind": "career", "url": "https://havbro.example/karriere",
                                "interval_minutes": 1440, "created_at": db.now()})
    assert sources.poll(sid)["listings"] == 1
    assert db.q1("SELECT url FROM sources WHERE id = ?", (sid,))["url"] == "https://havbro.emply.com/jobs", "used from now on"


def test_a_career_page_that_says_it_has_no_openings_is_not_a_broken_source(fake, monkeypatch):
    from career_agent import health

    db.insert("facts", {"category": "skill", "title": "Scrum", "created_at": db.now()})
    monkeypatch.setattr(browser, "render", lambda url, **k: (url, "<p>Vi har i øjeblikket ingen ledige stillinger.</p>"))
    fake.answer = lambda s, u, schema: {"jobs": []} if schema is sources.PAGE_SCHEMA else None
    sid = db.insert("sources", {"name": "Nilan – karriere", "kind": "career", "url": "https://nilan.example/job",
                                "interval_minutes": 1440, "created_at": db.now()})
    sources.poll(sid)
    assert db.q1("SELECT last_status FROM sources WHERE id = ?", (sid,))["last_status"].startswith("no openings right now")
    assert not [i for c in health.source_checks() for i in c["items"] if i["id"] == sid]


def test_a_quiet_page_is_fine_while_every_link_on_it_is_accounted_for(fake, monkeypatch):
    """2026-12-07: Skanderby showed the same two jobs for three weeks and was called quiet every day."""
    import re
    from datetime import datetime, timedelta

    from career_agent import health, jobs

    db.insert("facts", {"category": "skill", "title": "Scrum", "created_at": db.now()})
    about = '<a href="https://skanderby.example/om">Om os</a>'
    job = lambda n, title: f'<a href="https://jobs.example/{n}">{title}</a>'
    page = {"html": about + job(1, "Udvikler") + job(2, "Konsulent")}
    monkeypatch.setattr(browser, "render", lambda url, **k: (url, page["html"]))
    base = fake.answer
    fake.answer = lambda s, u, schema: ({"jobs": [{"n": int(n), "title": t, "company": "Skanderby", "location": ""}
                                                  for n, t in re.findall(r"^\[(\d+)\] (\w+) → https://jobs\.example/", u, re.M)]}
                                        if schema is sources.PAGE_SCHEMA else base(s, u, schema))
    sid = db.insert("sources", {"name": "Skanderby", "kind": "page", "url": "https://skanderby.example/job/",
                                "interval_minutes": 1440, "created_at": db.now()})
    quiet = lambda: [i["detail"] for c in health.source_checks() if c["key"] == "source_quiet"
                     for i in c["items"] if i["id"] == sid]

    assert sources.poll(sid)["listings"] == 2
    old = (datetime.now() - timedelta(days=health.QUIET_DAYS + 2)).isoformat(timespec="seconds")
    db.ex("UPDATE jobs SET created_at = ? WHERE source_id = ?", (old, sid))
    assert sources.poll(sid)["unchanged"] and quiet() == [], "the links it found its jobs among: nothing new was posted"

    page["html"] = about + job(2, "Konsulent")
    sources.poll(sid)
    assert quiet() == [], "a job taken down isn't anything new"

    jobs.add_from_url("https://jobs.example/3", title="Tekniker", company="Skanderby", queue=False)
    page["html"] += job(3, "Tekniker")
    assert sources.poll(sid)["new"] == 0 and quiet() == [], "a new job the app already had from elsewhere is accounted for"

    page["html"] += '<a href="https://skanderby.example/nyheder/julefrokost">Julefrokost</a>'
    sources.poll(sid)
    assert quiet() == [f"last job {old[:10]}; new on its page, not read as a job: "
                       "https://skanderby.example/nyheder/julefrokost"], "may be a job the reading missed: named"

    page["html"] = about + job(2, "Konsulent") + job(3, "Tekniker")
    sources.poll(sid)
    assert quiet() == [], "gone again"
    db.update("sources", sid, {"last_status": "waiting: the site shows a bot wall; looked at again 2026-12-14"})
    assert quiet(), "a page that wasn't looked at can't say nothing new was posted"


def test_a_job_list_names_the_place_on_each_card(fake):
    html = ("<ul><li><a href='/job/1'>Senior MuleSoft Integration Developer</a><p>Software, Data &amp; Digital</p><p>Kolding</p></li>"
            "<li><a href='/job/2'>Senior Mechanical Engineer</a><p>Mechanical Engineering</p><p>Chennai</p></li>"
            "<li><a href='/job/3'>Udvikler</a><p>Se detaljer</p></li></ul>")
    items = [{"title": "Senior MuleSoft Integration Developer", "url": "a"}, {"title": "Senior Mechanical Engineer", "url": "b"},
             {"title": "Udvikler", "url": "c"}, {"title": "Kendt sted", "url": "d", "location": "Horsens"}]
    sources._places_from_cards(items, html)
    assert [i.get("location") for i in items] == ["Kolding", "Chennai", None, "Horsens"], "a card without a place gets none"


def test_a_page_that_found_nothing_is_looked_at_again_not_remembered(fake, monkeypatch):
    db.insert("facts", {"category": "skill", "title": "Scrum", "created_at": db.now()})
    shown = {"html": '<a href="https://x.example/om">Om os</a>'}
    monkeypatch.setattr(browser, "render", lambda url, **k: (url, shown["html"]))
    fake.answer = lambda s, u, schema: {"jobs": []} if schema is sources.PAGE_SCHEMA else None
    sid = db.insert("sources", {"name": "Tom – karriere", "kind": "career", "url": "https://x.example/job",
                                "interval_minutes": 1440, "created_at": db.now()})
    sources.poll(sid)
    assert db.q1("SELECT page_hash FROM sources WHERE id = ?", (sid,))["page_hash"] is None
    assert not sources.poll(sid).get("unchanged"), "tried again, so the step that follows a job-list link gets its chance"
    shown["html"] += "<p>We currently have no positions that match your selection.</p>"
    sources.poll(sid)
    row = db.q1("SELECT page_hash, last_status FROM sources WHERE id = ?", (sid,))
    assert row["last_status"].startswith("no openings") and row["page_hash"], "says so in English too, and is remembered"


def test_a_page_saying_it_has_no_openings_is_not_followed_elsewhere(fake, monkeypatch):
    db.insert("facts", {"category": "skill", "title": "Scrum", "created_at": db.now()})
    page = ('<p>Vacant positions</p><p>We currently have no positions that match your selection.</p>'
            '<a href="https://ats.example/vacancies/about">Learn more about this provider</a>')
    opened = []
    monkeypatch.setattr(browser, "render", lambda url, **k: opened.append(url) or (url, page))
    fake.answer = lambda s, u, schema: {"jobs": []} if schema is sources.PAGE_SCHEMA else None
    sid = db.insert("sources", {"name": "Nine – karriere", "kind": "career", "url": "https://ats.example/list",
                                "interval_minutes": 1440, "created_at": db.now()})
    sources.poll(sid)
    assert opened == ["https://ats.example/list"], "nothing followed"
    assert db.q1("SELECT last_status FROM sources WHERE id = ?", (sid,))["last_status"].startswith("no openings")
    assert sources._job_list_link(page, "https://ats.example/list") is None, "a link is judged by what it says"


def test_the_usual_ways_of_saying_there_are_no_openings_are_understood():
    for said in ("Vi har i øjeblikket ingen ledige stillinger.", "We currently have no positions that match your selection.",
                 "We currently have no jobs available.", "We do not currently have any available positions in this department.",
                 "There are no open positions right now."):
        assert sources._NO_OPENINGS.search(said), said
    assert not sources._NO_OPENINGS.search("We are always interested in hearing from skilled software professionals")


def test_a_job_boards_results_page_is_read_as_the_browser_shows_it(fake, monkeypatch):
    db.insert("facts", {"category": "skill", "title": "Scrum", "created_at": db.now()})
    monkeypatch.setattr(fetch, "_get",lambda url, **k: Resp(url, "<div id='app'>Indlæser…</div>"))
    opened = []
    monkeypatch.setattr(browser, "render", lambda url, **k: opened.append((url, k)) or (
        url, '<a href="https://board.example/job/1">Udvikler</a><a href="https://board.example/om">Om os</a>'))
    sid = db.insert("sources", {"name": "Board – udvikler", "kind": "page", "url": "https://board.example/jobs",
                                "interval_minutes": 360, "created_at": db.now()})
    assert sources.poll(sid)["listings"] == 1, "the plain page shows nothing; the browser shows the job"
    assert opened[0] == ("https://board.example/jobs", {}), "a list: opened fully, show more and next pages"


def test_every_request_asks_robots_first_redirects_included(monkeypatch):
    from career_agent import robots

    monkeypatch.setattr(robots, "rules_for", lambda url: [(False, "/")] if "closed.example" in url else [])
    asked = []

    def get(url, **k):
        asked.append(url)
        if url == "https://open.example/job/1":
            r = Resp(url, "", 302)
            r.headers = {"location": "https://closed.example/job/1"}
            return r
        if url == "https://open.example/old":
            r = Resp(url, "", 301)
            r.headers = {"location": "/new"}
            return r
        return Resp(url, "<p>ok</p>")

    monkeypatch.setattr(fetch, "_get",get)
    for url in ("https://closed.example/job/1", "https://open.example/job/1"):
        with pytest.raises(fetch.FetchError) as e:
            fetch.get(url)
        assert e.value.robots and "Disallow: /" in str(e.value)
    assert asked == ["https://open.example/job/1"], "a forbidden address is never requested, not even as a redirect"
    assert str(fetch.get("https://open.example/old").url) == "https://open.example/new", "allowed redirects are followed"
    asked.clear()
    fetch.get("https://closed.example/robots.txt", obey_robots=False)
    assert asked == ["https://closed.example/robots.txt"], "robots.txt itself is always asked"


def test_an_ad_the_robots_rules_forbid_is_never_read_and_says_why(fake, monkeypatch):
    from career_agent import jobs, robots

    monkeypatch.setattr(robots, "rules_for", lambda url: [(False, "/")] if "closed.example" in url else [])

    def never(url, **k):
        raise AssertionError(f"requested {url}")

    monkeypatch.setattr(fetch, "_get",never)
    jid = db.insert("jobs", {"url": "https://closed.example/jobs/1", "title": "Udvikler", "company_name": "Havbro",
                             "description": "Kort teaser fra feedet.", "status": "new", "parse_status": "pending",
                             "created_at": db.now(), "updated_at": db.now()})
    with pytest.raises(fetch.FetchError):
        jobs.parse(jid)
    err = jobs.get(jid)["parse_error"]
    assert "closed.example doesn't let robots read this page" in err and "paste the full ad text" in err
    assert not any(c[2] is jobs.PARSE_SCHEMA for c in fake.calls), "nothing to read: no model"


def test_a_career_page_showing_a_recruitment_systems_list_in_a_frame_is_followed_to_it():
    html = ('<p>Ledige stillinger</p><iframe src="https://www.googletagmanager.com/ns.html?id=1"></iframe>'
            '<iframe id="jobs" src="https://www.humanchart.dk/careers/abc"></iframe><a href="/kontakt">Kontakt</a>')
    assert sources._job_list_link(html, "https://steel.example/ledige-stillinger/") == "https://www.humanchart.dk/careers/abc"
    assert sources._job_list_link('<iframe src="https://maps.example/embed"></iframe>', "https://x.example/job") is None


def test_a_career_page_whose_job_list_frame_robots_forbid_is_switched_off_and_says_why(fake, monkeypatch):
    from career_agent import health, robots

    db.insert("facts", {"category": "skill", "title": "Scrum", "created_at": db.now()})
    monkeypatch.setattr(robots, "rules_for", lambda url: [(False, "/")] if "elvium.com" in url else [])
    # As SCU's page showed on 2026-12-01: the list's frame isn't opened, so only its heading is left.
    page = ('<p>Ledige stillinger</p><iframe src="https://www.googletagmanager.com/ns.html?id=1"></iframe>'
            '<iframe src=" https://app.elvium.com/da/organizations/scu/job_postings/export?referer_host=www.scu.example">'
            '</iframe><a href="https://scu.example/kontakt">Kontakt</a>')
    monkeypatch.setattr(browser, "render", lambda url, **k: (url, page))
    fake.answer = lambda s, u, schema: {"jobs": []} if schema is sources.PAGE_SCHEMA else None
    sid = db.insert("sources", {"name": "SCU – karriere", "kind": "career", "url": "https://scu.example/job",
                                "interval_minutes": 1440, "created_at": db.now()})
    assert "switched off" in sources.poll(sid)["skipped"]
    row = db.q1("SELECT enabled, last_status, last_error FROM sources WHERE id = ?", (sid,))
    assert row["enabled"] == 0 and row["last_status"] == "error" and "app.elvium.com" in row["last_error"]
    assert db.q1("SELECT reason FROM site_access WHERE host = 'app.elvium.com'")["reason"] == "robots"
    assert not [i for c in health.source_checks() for i in c["items"] if i["id"] == sid], "no longer a hole"
    assert sid not in [s["id"] for s in sources.due()], "and isn't checked again"
