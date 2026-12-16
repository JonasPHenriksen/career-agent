"""Pages the plain fetch can't read are opened in a browser, and as a last step the model reads them."""
from __future__ import annotations

import pytest

from career_agent import adcheck, browser, db, fetch, jobs, settings

real_page_state = adcheck.page_state  # the real one; an autouse fixture swaps it out during tests


class Resp:
    def __init__(self, url, text):
        self.url, self.text, self.headers, self.status_code = url, text, {"content-type": "text/html"}, 200


@pytest.fixture()
def plain(monkeypatch):
    """What the plain fetch gets: {url: html}. A page built in the browser gives next to nothing."""
    site: dict = {}
    monkeypatch.setattr(fetch, "get", lambda url, timeout=25: Resp(url, site[url]))
    return site


@pytest.fixture()
def shown(monkeypatch):
    """What a browser shows once the page's scripts ran: {url: html}."""
    site: dict = {}
    monkeypatch.setattr(browser, "render", lambda url, **k: (url, site[url]) if url in site else None)
    return site


def _real(url, title, company):
    return real_page_state(url, title, company)


def test_a_page_built_in_the_browser_is_judged_on_what_the_browser_shows(fake, plain, shown):
    plain["https://au2mate.example/job"] = "<div id='app'></div><p>Lokation</p>"
    shown["https://au2mate.example/job"] = "<h1>MES Specialist</h1><p>Lokation: Silkeborg. " + "Vi søger. " * 30 + "</p>"
    state, note = _real("https://au2mate.example/job", "MES Specialist", "Havbro")
    assert state == "open" and "opened in a browser" in note
    assert not fake.calls, "the rules could tell from the browser's page: no model"


def test_when_even_the_browser_page_doesnt_tell_the_model_reads_it_a_few_times_a_day(fake, plain, shown):
    plain["https://odd.example/job"] = "<div></div>"
    shown["https://odd.example/job"] = "<p>Thanks for your interest. Positions are filled as they come in.</p>"
    fake.answer = lambda system, user, schema: (
        {"state": "gone", "location": "", "reason": "The page shows no ad, only a general message."}
        if schema is browser.LOOK_SCHEMA else None)
    state, note = _real("https://odd.example/job", "MES Specialist", "Havbro")
    assert state == "gone" and "the model read odd.example in a browser" in note
    assert settings.get("state")["page_looks"][-1]["url"] == "https://odd.example/job", "kept for Data checks"
    for _ in range(browser.MODEL_LOOKS_PER_DAY):
        _real("https://odd.example/job", "MES Specialist", "Havbro")
    looks = sum(1 for c in fake.calls if c[2] is browser.LOOK_SCHEMA)
    assert looks == browser.MODEL_LOOKS_PER_DAY, "never more than the daily number: no batches"
    assert _real("https://odd.example/job", "MES Specialist", "Havbro")[0] == "unknown"


def test_reading_an_ad_built_in_the_browser_uses_what_the_browser_shows(fake, monkeypatch, shown):
    class Page:
        text, url = "<div id='app'>Indlæser…</div>", "https://au2mate.example/job"

    monkeypatch.setattr(fetch, "ad_page", lambda url: Page())
    shown["https://au2mate.example/job"] = ("<h1>MES Specialist</h1><p>Lokation: Silkeborg</p><p>"
                                            + "Du skal arbejde med MES i fødevareindustrien. " * 20 + "</p>")
    job_id, _ = jobs.add_from_url("https://au2mate.example/job", queue=False)
    jobs.parse(job_id)
    reading = next(u for _, u, schema in fake.calls if schema is jobs.PARSE_SCHEMA)
    assert "MES i fødevareindustrien" in reading and jobs.get(job_id)["parse_status"] == "parsed"
    assert db.q1("SELECT 1 FROM jobs WHERE id = ?", (job_id,))


def test_a_page_that_isnt_an_ad_gets_a_second_look_in_the_browser(fake, monkeypatch, shown):
    class Page:  # following on from the board landed on the employer's list of jobs
        text, url = "<h1>Ledige stillinger</h1>" + "<p>Se alle vores job.</p>" * 40, "https://employer.example/jobs"

    monkeypatch.setattr(fetch, "ad_page", lambda url: Page())
    base = fake.answer
    fake.answer = lambda system, user, schema: (
        {**base(system, user, schema), "is_job_ad": "Reliability" in user} if schema is jobs.PARSE_SCHEMA
        else base(system, user, schema))
    shown["https://www.jobindex.dk/vis-job/h1"] = ("<h1>Global Reliability Specialist</h1><p>"
                                                    + "Du skal sikre driften af vores vindmøller. " * 20 + "</p>")
    job_id, _ = jobs.add_from_url("https://www.jobindex.dk/vis-job/h1", queue=False)
    jobs.parse(job_id)
    assert jobs.get(job_id)["parse_status"] == "parsed", "read from what the browser shows at the ad's own address"
    assert sum(1 for c in fake.calls if c[2] is jobs.PARSE_SCHEMA) == 2


def test_a_page_that_says_it_doesnt_exist_is_gone(fake, plain, shown):
    plain["https://jobnet.example/x"] = "<div id='root'></div>"
    shown["https://jobnet.example/x"] = "<p>Gå til sidens indhold</p><p>Vi beklager, men siden eksisterer ikke</p>"
    assert _real("https://jobnet.example/x", "IT-supporter", "NRGI")[0] == "gone"
    assert not fake.calls, "a free rule, no model"


def test_jobindex_in_english_saying_the_ad_has_expired_is_gone(fake, plain, shown):
    plain["https://www.jobindex.dk/vis-job/h2"] = "<div></div>"
    shown["https://www.jobindex.dk/vis-job/h2"] = "<p>Job ad: Lean Specialist</p><p>The job ad has expired!</p>"
    assert _real("https://www.jobindex.dk/vis-job/h2", "Lean Specialist", "Havbro")[0] == "gone"


def test_hr_manager_saying_the_position_is_offline_is_gone_though_its_title_is_there(fake, plain, shown):
    page = ("<title>Talentech - Erfaren softwareudvikler</title><p>Din browser er forældet.</p>"
            "<p>Info</p><p>Stillingen er ikke online.</p>")
    plain["https://hr.example/x"] = page
    assert _real("https://hr.example/x", "Erfaren softwareudvikler", "Havbro")[0] == "gone"


def test_an_open_application_page_is_set_aside_not_left_waiting_for_text(fake, monkeypatch):
    class Page:
        text, url = "<h1>Unsolicited Application</h1>" + "<p>Send us your CV if nothing fits.</p>" * 30, "https://e.example/u"

    monkeypatch.setattr(fetch, "ad_page", lambda url: Page())
    base = fake.answer
    fake.answer = lambda s, u, schema: ({**base(s, u, schema), "is_job_ad": False, "title": "Unsolicited Application"}
                                        if schema is jobs.PARSE_SCHEMA else base(s, u, schema))
    job_id, _ = jobs.add_from_url("https://e.example/u", title="Unsolicited Application", queue=False)
    assert jobs.parse(job_id)["open_application"]
    job = jobs.get(job_id)
    assert job["status"] == "filtered" and "open-application page" in job["notes"] and jobs.needs_text(job) is None


def test_an_open_application_post_is_set_aside_even_when_it_looks_like_an_ad(fake, monkeypatch):
    """2026-12-08: TestHuset's "Uopfordret ansøgning" on Homerun read as an ad, was scored 70 and drafted."""
    from career_agent import sources

    class Page:
        text, url = "<h1>Unsolicited Application</h1>" + "<p>Vi søger altid dygtige testere.</p>" * 30, "https://e.example/u"

    monkeypatch.setattr(fetch, "ad_page", lambda url: Page())
    base = fake.answer
    fake.answer = lambda s, u, schema: ({**base(s, u, schema), "is_job_ad": True, "title": "Unsolicited Application"}
                                        if schema is jobs.PARSE_SCHEMA else base(s, u, schema))
    source_id = sources.add("Test", "https://e.example/jobs")
    listed, _ = jobs.add_from_url("https://e.example/a", source_id=source_id, title="Uopfordret ansøgning, TestHuset",
                                  queue=False)
    assert jobs.parse(listed)["open_application"] and not fake.calls, "the listing's title says it: no model"
    listed_job = jobs.get(listed)
    assert listed_job["status"] == "filtered" and listed_job["fit_score"] is None
    assert "dygtige testere" in listed_job["description"], "its page is kept for the Open applications page"
    read, _ = jobs.add_from_url("https://e.example/b", source_id=source_id, title="Job hos TestHuset", queue=False)
    assert jobs.parse(read)["open_application"], "the ad's own title says it, though the model calls it an ad"
    assert jobs.get(read)["status"] == "filtered" and not db.q1("SELECT 1 FROM tasks WHERE kind = 'score_job'")
    yours, _ = jobs.add_from_url("https://e.example/c", title="Unsolicited Application", queue=False)
    assert "open_application" not in jobs.parse(yours), "one you added by hand is read like any ad"
    assert jobs.get(yours)["status"] == "new"


def test_a_page_showing_another_jobs_text_under_its_title_is_not_judged_on_that_text(fake, monkeypatch):
    """2026-12-09: jobbank.dk's Arla "Automationsspecialist/Programmør - Holstebro Mejeri" held a Dutch maintenance
    planner's ad in Nijkerk: stored as in Nijkerk, which the app can't measure, and scored 8 on that text."""
    from career_agent import sources

    settings.update("profile", {"city": "Horsens", "max_km": "50"})
    title = "Automationsspecialist/Programmør - Holstebro Mejeri"
    text = f"{title}\nLocation: RJ Nijkerk\n" + "De Maintenance Planner plant onderhoudswerkzaamheden in SAP PM. " * 30
    listing = {"Holstebro": "https://jobbank.example/1", "Aarhus": "https://jobbank.example/2"}
    monkeypatch.setattr(fetch, "read_ad", lambda url: fetch.AdRead(url, text=text, jsonld={
        "title": title, "location": next(k for k, v in listing.items() if v == url)}))
    base = fake.answer
    fake.answer = lambda s, u, schema: ({**base(s, u, schema), "same_job": False, "title": title, "location": "Nijkerk"}
                                        if schema is jobs.PARSE_SCHEMA else base(s, u, schema))
    source_id = sources.add("Arla", "https://jobbank.example/rss")
    far, _ = jobs.add_from_url(listing["Holstebro"], source_id=source_id, title=title, queue=False)
    assert jobs.parse(far)["skipped"] == "too far", "measured where the page lists the job, not where the text says"
    assert jobs.get(far)["status"] == "filtered" and jobs.get(far)["location"] == "Holstebro"

    near, _ = jobs.add_from_url(listing["Aarhus"], source_id=source_id, title=title, queue=False)
    db.update("jobs", near, {"fit_score": 8, "fit": db.jdump({"score": 8})})  # scored on the wrong text before
    assert jobs.parse(near)["mixed_up"]
    job = jobs.get(near)
    assert job["status"] == "new" and job["location"] == "Aarhus" and job["parse_error"] == jobs.MIXED_UP_ERROR
    assert job["fit_score"] is None and job["fit"] is None, "a score made from another job's text is dropped"
    assert not db.q1("SELECT 1 FROM tasks WHERE kind = 'score_job'"), "nothing to score until you paste the real ad"

    db.update("jobs", near, {"description": "Automationsspecialist i Aarhus. " * 40})
    assert "mixed_up" not in jobs.parse(near, use_text=True), "text you paste is the ad you meant"
    assert jobs.get(near)["parse_status"] == "parsed"


def test_every_ad_is_read_as_the_browser_shows_it_not_only_when_the_plain_page_is_short(fake, monkeypatch):
    teaser = "<h1>ERP-udvikler</h1><p>" + "Kort teaser om jobbet. " * 40 + "</p>"  # long enough to pass as an ad

    class Page:
        text, url, headers = teaser, "https://havbro.example/job/1", {"content-type": "text/html"}

    monkeypatch.setattr(fetch, "ad_page", lambda url: Page())
    asked = []
    full = teaser.replace("</p>", "Du skal udvikle i Business Central og X++. " * 20 + "</p>")
    monkeypatch.setattr(browser, "render", lambda url, **k: asked.append((url, k)) or (url, full))
    job_id, _ = jobs.add_from_url("https://havbro.example/job/1", queue=False)
    jobs.parse(job_id)
    reading = next(u for _, u, schema in fake.calls if schema is jobs.PARSE_SCHEMA)
    assert "Business Central og X++" in reading
    assert asked == [("https://havbro.example/job/1", {"ad": True})], "opened once, as one ad: no next pages"


def test_a_board_teaser_leading_to_a_page_built_in_the_browser_is_read_from_that_page(plain, shown):
    # 2026-12-07: Jobindex's card for a Søstrene Grene ad leads to contactrh.com, which gives the plain fetch a
    # nearly empty page, so the card won; 27 open jobs had been read from the card.
    wrapper, employer = "https://www.jobindex.dk/vis-job/h1720543", "https://ats.example/jobs/44600891"
    card = ("<h1>Senior IT Supporter</h1><p>" + "Brænder du for IT-support? Vis interesse. Del annoncen. " * 30
            + f'</p><a class="seejobdesktop" href="{employer}">Se jobbet</a>')
    plain[wrapper], plain[employer] = card, "<div id='app'></div>"
    shown[wrapper] = card
    shown[employer] = "<h1>Senior IT Supporter</h1><p>" + "Du skal supportere vores butikker og kontorer. " * 60 + "</p>"
    seen = fetch.read_ad(wrapper)
    assert seen.url == employer and seen.browser and "supportere vores butikker" in seen.text
    assert "Brænder du for IT-support" not in seen.text

    shown[employer] = "<p>Accepter cookies.</p>"  # the employer's page shows next to nothing in the browser too
    seen = fetch.read_ad(wrapper)
    assert seen.url == wrapper and "Brænder du for IT-support" in seen.text, "then the card is still the best there is"


def test_a_browser_page_showing_much_less_than_the_plain_one_isnt_used(monkeypatch):
    class Page:
        text = "<h1>Udvikler</h1><p>" + "Vi søger en udvikler. " * 60 + "</p>"
        url, headers = "https://e.example/j", {"content-type": "text/html"}

    monkeypatch.setattr(fetch, "ad_page", lambda url: Page())
    monkeypatch.setattr(browser, "render", lambda url, **k: (url, "<p>Accepter cookies for at se siden.</p>"))
    seen = fetch.read_ad("https://e.example/j")
    assert not seen.browser and "Vi søger en udvikler" in seen.text, "a cookie wall doesn't replace the ad"


def test_a_page_marked_by_its_cookie_plugin_isnt_thrown_away_as_the_banner():
    # 2026-12-16: Enzee Commodities' theme writes "av-cookies-no-cookie-consent" on <html> itself, and the ad's 9,000
    # characters came out as none. Other plugins mark <body>, or a wrapper around the whole page.
    ad, banner = "<h1>Senior Software Engineer</h1><p>You build our trading platforms.</p>", '<div id="cookie-bar">We use cookies.</div>'
    for page in (f'<html class="responsive av-cookies-no-cookie-consent"><body>{banner}{ad}</body></html>',
                 f'<html><body class="home cookies-not-set">{banner}{ad}</body></html>',
                 f'<html><body><div class="has-cookie-bar">{banner}<main>{ad}</main></div></body></html>',
                 f'<html><body><div class="cookie-wall"><div class="cookie-text">We use cookies.</div></div>{ad}</body></html>'):
        text = fetch.html_to_text(page)[1]
        assert "You build our trading platforms." in text and "We use cookies" not in text, page


def test_the_browser_has_the_last_word_when_the_plain_page_still_carries_a_closed_ad(fake, plain, shown):
    data = '<script type="application/ld+json">{"@type": "JobPosting", "title": "ERP-udvikler"}</script>'
    plain["https://ats.example/job/7"] = data + "<div id='app'></div>"
    shown["https://ats.example/job/7"] = data + "<p>Stillingen er ikke længere online.</p>"
    state, note = _real("https://ats.example/job/7", "ERP-udvikler", "Havbro")
    assert state == "gone" and "opened in a browser" in note


def test_a_site_that_refused_the_app_isnt_opened_in_the_browser_to_get_around_it(fake, monkeypatch):
    from career_agent import access

    opened = []
    monkeypatch.setattr(browser, "render", lambda url, **k: opened.append(url) or (url, "<p>Udvikler</p>"))
    access.record("https://walled.example/job/1", "blocked", "HTTP 403 to the app.")

    def refuse(url, timeout=25, skip_closed=True):
        raise fetch.FetchError("walled.example refuses automated visitors")

    monkeypatch.setattr(fetch, "get", refuse)
    assert _real("https://walled.example/job/1", "Udvikler", "Havbro")[0] == "unknown"
    with pytest.raises(fetch.FetchError):
        fetch.read_ad("https://walled.example/job/1")
    assert opened == []


def test_a_teaser_whose_page_says_the_ad_is_gone_is_marked_gone_not_waiting_for_a_paste(fake, monkeypatch):
    class Page:
        text = "<p>Din browser er forældet.</p><p>Stillingen er ikke online.</p>"
        url, headers = "https://candidate.hr-manager.example/ApplicationInit.aspx?ProjectId=1", {"content-type": "text/html"}

    monkeypatch.setattr(fetch, "ad_page", lambda url: Page())
    job_id = db.insert("jobs", {"url": "https://techjob.example/job/1", "title": "Erfaren softwareudvikler",
                                "company_name": "Havbro", "description": "Kort teaser fra feedet.", "status": "new",
                                "parse_status": "pending", "source_id": None, "created_at": db.now(), "updated_at": db.now()})
    assert jobs.parse(job_id) == {"title": "Erfaren softwareudvikler", "skipped": "ad gone"}
    job = jobs.get(job_id)
    assert job["gone_at"] and "Stillingen er ikke online" in job["check_note"] and jobs.needs_text(job) is None
    assert not any(c[2] is jobs.PARSE_SCHEMA for c in fake.calls), "nothing to read: no model"


def test_a_card_saying_the_ad_has_expired_is_marked_gone_though_it_is_long_enough_to_read(fake, monkeypatch):
    # 2026-12-07: five Jobindex cards read again all said "Annoncen er udløbet!", with 2,400 characters around it.
    card = ("<p>Jobannonce: Senior .NET Developer</p><p>Annoncen er udløbet!</p><p>"
            + "Vil du udvikle software til vores forretning? Vis interesse. Del annoncen. " * 20 + "</p>")

    class Page:
        text, url, headers = card, "https://www.jobindex.dk/vis-job/h9", {"content-type": "text/html"}

    monkeypatch.setattr(fetch, "ad_page", lambda url: Page())
    base = fake.answer
    fake.answer = lambda s, u, schema: ({**base(s, u, schema), "is_job_ad": False} if schema is jobs.PARSE_SCHEMA
                                        else base(s, u, schema))
    job_id = db.insert("jobs", {"url": "https://www.jobindex.dk/vis-job/h9", "title": "Senior .NET Developer",
                                "company_name": "Havbro", "description": "Fra feedet.", "status": "new",
                                "parse_status": "pending", "source_id": None, "created_at": db.now(),
                                "updated_at": db.now()})
    assert jobs.parse(job_id) == {"title": "Senior .NET Developer", "skipped": "ad gone"}
    job = jobs.get(job_id)
    assert job["gone_at"] and "Annoncen er udløbet" in job["check_note"] and jobs.needs_text(job) is None


def test_failed_reads_that_wait_for_a_paste_or_are_gone_stay_off_the_failed_work_box(fake):
    import json

    from fastapi.testclient import TestClient

    from career_agent.web.app import app

    teaser = db.insert("jobs", {"url": "https://e.example/t", "title": "Teaser job", "company_name": "Havbro", "status": "new",
                                "parse_status": "error", "parse_error": "Only a teaser of the ad could be read (72 characters): "
                                "too little to judge the job. Paste the full ad text.", "created_at": db.now()})
    gone = db.insert("jobs", {"url": "https://e.example/g", "title": "Gone job", "company_name": "Havbro", "status": "new",
                              "parse_status": "error", "parse_error": "x", "gone_at": db.now(), "created_at": db.now()})
    for jid, err in ((teaser, "Only a teaser of the ad could be read (72 characters)"), (gone, "Page not found"),
                     (None, "Writing the letter failed: the model stopped")):
        db.insert("tasks", {"kind": "parse_job" if jid else "draft_application", "payload": json.dumps({"job_id": jid}),
                            "status": "error", "error": err, "created_at": db.now(), "finished_at": db.now()})
    page = TestClient(app).get("/").text
    assert "Writing the letter failed" in page, "a real error still shows"
    assert "Only a teaser of the ad could be read (72" not in page and "Page not found" not in page
    assert teaser in [r["id"] for r in jobs.needing_text()], "it's in the list of jobs the app couldn't read instead"
    assert teaser in adcheck.to_check(), "and the ad check looks whether its ad is still there"


def test_a_failed_source_check_leaves_the_failed_work_box_once_the_source_is_fine_again(fake):
    import json

    from fastapi.testclient import TestClient

    from career_agent.web.app import app

    moved = db.insert("sources", {"name": "Omterra – Danmark", "kind": "page", "url": "https://jobs.omterra.example/jobs",
                                  "last_status": "error", "last_error": "Not read", "last_run_at": db.days_ago(0.5),
                                  "created_at": db.now()})
    off = db.insert("sources", {"name": "Dinel – karriere", "kind": "career", "url": "https://dinel.example/job",
                                "enabled": 0, "created_at": db.now()})
    for sid, err in ((moved, "Not read: jobs.old.example refuses automated visitors"),
                     (off, "Couldn't load the page (ConnectError).")):
        db.insert("tasks", {"kind": "poll_source", "payload": json.dumps({"source_id": sid}), "ref": f"source:{sid}",
                            "status": "error", "error": err, "created_at": db.days_ago(0.5),
                            "finished_at": db.days_ago(0.5)})
    page = lambda: TestClient(app).get("/").text
    assert "jobs.old.example refuses automated visitors" in page(), "still failing: it shows"
    assert "ConnectError" not in page(), "a source switched off since isn't failed work"
    db.update("sources", moved, {"last_status": "20 listings, 3 new, 1 kept for review", "last_error": None,
                                 "last_run_at": db.now()})
    assert "jobs.old.example refuses automated visitors" not in page(), "checked fine since: settled"


def test_an_ad_in_a_frame_whose_robots_rules_say_no_says_so(fake, monkeypatch):
    # 2026-12-07: Kamstrup's ads sit in recruit.hr-on.com frames (Disallow: /); they said "No text found (it may need
    # JavaScript)", which sent you looking for the wrong cause.
    from career_agent import robots, tasks

    class Page:
        text = '<div id="__next"><iframe src="https://recruit.hr-on.example/frame-api/job/1"></iframe></div>'
        url, headers = "https://www.kamstrup.example/job-post?jobId=1", {"content-type": "text/html"}

    monkeypatch.setattr(fetch, "ad_page", lambda url: Page())
    monkeypatch.setattr(robots, "rules_for", lambda url: [(False, "/")] if "hr-on" in url else [])
    job_id = db.insert("jobs", {"url": Page.url, "title": "Personal Assistant to CFO", "company_name": "Kamstrup",
                                "status": "new", "parse_status": "pending", "source_id": None, "created_at": db.now()})
    with pytest.raises(fetch.FetchError, match="frame from recruit.hr-on.example, whose robots rules"):
        jobs.parse(job_id)
    job = jobs.get(job_id)
    assert jobs.needs_text(job).startswith("The ad sits in a frame") and not tasks.is_passing(job["parse_error"])
    assert not fake.calls, "nothing to read: no model"
    monkeypatch.setattr(robots, "rules_for", lambda url: [])
    with pytest.raises(fetch.FetchError, match="No text found"):
        jobs.parse(job_id)  # a frame robots may read isn't blamed
