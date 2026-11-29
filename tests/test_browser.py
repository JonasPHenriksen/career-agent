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
    monkeypatch.setattr(browser, "render", lambda url: (url, site[url]) if url in site else None)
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
