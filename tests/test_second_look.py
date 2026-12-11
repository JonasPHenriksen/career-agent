"""Jobs that dropped out of sight get another look (the review of 2026-12-11): a job board's "listing ends" day that
passed while the ad stayed up, a job found gone on a page's bad day; and the smaller rules found beside them."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from career_agent import adcheck, db, health, jobkinds, jobs, places, settings
from career_agent.adcheck import page_state as real_page_state  # before the tests' stand-in (conftest) replaces it


def _job(url="https://jobbank.dk/job/1/x", **extra) -> int:
    return db.insert("jobs", {"url": url, "title": "IT Technician", "company_name": "Nordvik", "location": "Horsens",
                              "work_mode": "onsite", "status": "new", "parse_status": "parsed", "fit_score": 74,
                              "created_at": db.now(), **extra})


def _days(n: int) -> str:
    return (date.today() + timedelta(days=n)).isoformat()


def test_an_apply_soon_job_seen_up_after_its_listing_day_is_open_again(fake, monkeypatch):
    settings.update("profile", {"city": "Horsens"})
    ended = db.jdump({"listing_ends": _days(-5), "deadline_note": "Snarest muligt"})
    job = _job(details=ended, checked_at=db.days_ago(3))
    poor = _job("https://jobbank.dk/job/2/x", details=ended, fit_score=30, checked_at=db.days_ago(3))
    long_ago = _job("https://jobbank.dk/job/3/x", details=db.jdump({"listing_ends": _days(-60)}), checked_at=db.days_ago(3))
    real_deadline = _job("https://jobbank.dk/job/4/x", deadline=_days(-5), checked_at=db.days_ago(3))
    assert jobs.is_expired(jobs.get(job)), "out of the inbox on the day the board was to take the listing down"
    assert set(adcheck.to_check()) == {job}, "looked at again for a while; not a poorly ranked one, an old one, or a real deadline"
    assert poor and long_ago and real_deadline

    monkeypatch.setattr(adcheck, "page_state", lambda url, title, company=None: ("open", "up on jobbank.dk"))
    assert adcheck.check_job(job)["state"] == "open"
    after = jobs.get(job)
    assert not jobs.is_expired(after) and "listing_ends" not in after["d"] and after["d"]["deadline_note"] == "Snarest muligt"
    assert job in adcheck.to_check() or adcheck.seen_recently(after, adcheck.CHECK_HOURS), "back in the regular look"

    adcheck.check_job(real_deadline)
    assert jobs.is_expired(jobs.get(real_deadline)), "a deadline the ad states stays a deadline, up or not"

    monkeypatch.setattr(adcheck, "page_state", lambda url, title, company=None: ("gone", "jobbank.dk says the page doesn't exist"))
    other = _job("https://jobbank.dk/job/5/x", details=ended, checked_at=db.days_ago(3))
    assert adcheck.check_job(other)["state"] == "gone"
    assert other not in adcheck.to_check(), "found gone after its listing day: nothing more to look at"


def test_a_job_found_gone_is_looked_at_again_for_a_week(fake, monkeypatch):
    settings.update("profile", {"city": "Horsens"})
    yesterday = db.days_ago(1.2)
    gone = _job(gone_at=yesterday, checked_at=yesterday, deadline=_days(60))
    shortlisted = _job("https://a.example/2", status="shortlisted", fit_score=40, gone_at=yesterday, checked_at=yesterday)
    poor = _job("https://a.example/3", fit_score=30, gone_at=yesterday, checked_at=yesterday)
    today_ = _job("https://a.example/4", gone_at=db.now(), checked_at=db.now())
    old = _job("https://a.example/5", gone_at=db.days_ago(9), checked_at=db.days_ago(9))
    passed = _job("https://a.example/6", gone_at=yesterday, checked_at=yesterday, deadline=_days(-2))
    said_open = _job("https://a.example/7", gone_at=yesterday, checked_at=yesterday, open_said_at=db.now())
    unread = _job("https://a.example/8", fit_score=None, parse_status="error", parse_error="The ad is gone: its page no "
                  "longer exists.", gone_at=yesterday, checked_at=yesterday, deadline=_days(60))
    unread_no_date = _job("https://a.example/9", fit_score=None, parse_status="error", parse_error="The ad is gone: x.",
                          gone_at=yesterday, checked_at=yesterday)
    assert set(adcheck.to_check()) == {gone, shortlisted, unread}
    assert poor and today_ and old and passed and said_open and unread_no_date

    monkeypatch.setattr(adcheck, "page_state", lambda url, title, company=None: ("open", "up on a.example (opened in a browser)"))
    adcheck.check_job(gone)
    assert jobs.get(gone)["gone_at"] is None, "it was the page's bad day"
    adcheck.check_job(unread)
    back = jobs.get(unread)
    assert back["gone_at"] is None and back["parse_status"] == "pending" and back["parse_error"] is None
    assert db.q1("SELECT 1 FROM tasks WHERE kind = 'parse_job' AND ref = ? AND status = 'queued'", (f"job:{unread}",)), \
        "never read because it looked gone: read now"
    db.update("jobs", unread, {"parse_status": "error", "parse_error": "The ad is gone: again.", "gone_at": db.now()})
    db.ex("DELETE FROM tasks")
    adcheck.check_job(unread)
    assert not db.q1("SELECT 1 FROM tasks WHERE kind = 'parse_job'"), "read again once, not every day"
    not_for_me = _job("https://a.example/10", status="dismissed", fit_score=None, parse_status="error",
                      parse_error="The ad is gone: its page no longer exists.", gone_at=yesterday, checked_at=yesterday)
    adcheck.check_job(not_for_me)
    assert jobs.get(not_for_me)["parse_status"] == "error" and not db.q1("SELECT 1 FROM tasks WHERE kind = 'parse_job'"), \
        "a job you said no to isn't read because its ad is up again"


def test_the_jobs_found_gone_before_there_was_a_second_look_get_theirs_once(fake):
    settings.update("profile", {"city": "Horsens"})
    weeks_ago = db.days_ago(13)
    a = _job(gone_at=weeks_ago, checked_at=weeks_ago, deadline=_days(60))
    b = _job("https://a.example/2", status="shortlisted", gone_at=weeks_ago, checked_at=weeks_ago)
    _job("https://a.example/3", gone_at=db.days_ago(45), checked_at=db.days_ago(45))
    assert adcheck.to_check() == [], "past the week of daily looks"
    settings.update("automation", {"on_hold": True})
    assert adcheck.second_look_once() == 0 and db.scalar("SELECT COUNT(*) FROM tasks") == 0, "nothing while on hold"
    settings.update("automation", {"on_hold": False})
    assert adcheck.second_look_once() == 2, "…and it isn't forgotten: it comes at the next start"
    task = db.q1("SELECT payload FROM tasks WHERE kind = 'check_ads'")
    assert sorted(db.jload(task["payload"])["job_ids"]) == [a, b]
    assert adcheck.second_look_once() == 0 and db.scalar("SELECT COUNT(*) FROM tasks") == 1


def test_one_sites_rules_being_out_of_reach_doesnt_end_the_look_at_the_others(fake, monkeypatch):
    from career_agent import fetch, robots

    real = real_page_state

    def check(url):
        if "down.example" in url:
            raise fetch.FetchError("Couldn't load the page (ConnectError).", connection=True)
        return None

    monkeypatch.setattr(robots, "check", check)
    monkeypatch.setattr(fetch, "get", lambda url, **k: (_ for _ in ()).throw(fetch.FetchError("Page not found.", gone=True)))
    assert real("https://down.example/job/1", "Developer") == ("unknown", "Couldn't load the page (ConnectError).")
    assert real("https://up.example/job/1", "Developer")[0] == "gone"


def test_a_job_you_chose_to_keep_is_scored_whatever_its_kind(fake):
    from .conftest import CV_TEXT, approve_waiting
    from career_agent import ingest, profile

    profile.analyze_document(ingest.import_bytes("cv.txt", CV_TEXT.encode())[0])
    approve_waiting()
    settings.update("profile", {"job_kinds": {"temporary": False}})
    settings.update("automation", {"auto_draft": False})
    src = db.insert("sources", {"name": "Feed", "kind": "rss", "url": "https://x.example/feed", "created_at": db.now()})
    kept = _job("https://x.example/1", source_id=src, employment_type="Fuldtid, tidsbegrænset", keep=1, fit_score=None)
    not_kept = _job("https://x.example/2", source_id=src, employment_type="Fuldtid, tidsbegrænset", fit_score=None)
    assert "score" in jobs.score(kept) and jobs.get(kept)["status"] == "new"
    assert jobs.score(not_kept) == {"skipped": "temporary job"} and jobs.get(not_kept)["status"] == "filtered"


def test_a_copys_own_copies_count_as_the_jobs_and_go_with_the_copy_when_you_bring_it_back(fake):
    first, second, third = _job("https://a.example/1"), _job("https://b.example/1"), _job("https://c.example/1")
    db.update("jobs", third, {"apply_url": "https://c.example/apply"})
    jobs.mark_repeat(third, jobs.get(second))
    jobs.mark_repeat(second, jobs.get(first))
    assert jobs.get(third)["duplicate_of"] == second and jobs.get(second)["duplicate_of"] == first, "each keeps its own link"
    assert [r["id"] for r in jobs.repeats_of(first)] == [second, third], "the job's page lists the copy of its copy too"
    assert adcheck._addresses(jobs.get(first)) == ["https://a.example/1", "https://b.example/1", "https://c.example/1"]
    assert adcheck._apply_pages(jobs.get(first), []) == ["https://c.example/apply"]

    db.update("jobs", second, {"status": "new", "duplicate_of": None, "keep": 1})  # "Keep it as its own job"
    assert jobs.repeats_of(first) == [] and [r["id"] for r in jobs.repeats_of(second)] == [third]
    assert adcheck._addresses(jobs.get(first)) == ["https://a.example/1"]
    assert adcheck._addresses(jobs.get(second)) == ["https://b.example/1", "https://c.example/1"]

    db.update("jobs", first, {"duplicate_of": third})  # a circle, should one ever arise, ends
    db.update("jobs", second, {"duplicate_of": first})
    assert sorted(r["id"] for r in jobs.repeats_of(third)) == [first, second] and len(adcheck._addresses(jobs.get(third))) == 3


def test_a_title_offering_part_time_or_full_time_is_not_a_part_time_job():
    assert "part_time" not in jobkinds.kinds_of("PPWR- samt DPP-specialist til deltids-/eller fuldtidsstilling")
    assert "part_time" not in jobkinds.kinds_of("Receptionist, full-time or part-time")
    assert "part_time" in jobkinds.kinds_of("Receptionist på deltid") and "part_time" in jobkinds.kinds_of("Part-time developer")
    assert "part_time" in jobkinds.kinds_of("Fast deltidsstilling som receptionist"), "permanent says nothing about the hours"


def test_the_towns_the_review_found_missing_are_measured():
    for written, town, lo, hi in (("Erritsø", "Erritsø", 30, 42), ("7182 Bredsten", "Bredsten", 28, 40),
                                  ("Holsted", "Holsted", 65, 80), ("6230 Rødekro", "Rødekro", 85, 100),
                                  ("Padborg", "Padborg", 110, 125), ("Roslev", "Roslev", 100, 115),
                                  ("Munkebo", "Munkebo", 80, 100), ("5550 Langeskov", "Langeskov", 80, 105),
                                  ("Kvistgård", "Kvistgård", 200, 260), ("Rønnede", "Rønnede", 170, 210),
                                  ("4690 Haslev", "Haslev", 160, 210), ("Smørum", "Smørum", 180, 240),
                                  ("Kokkedal", "Kokkedal", 200, 255), ("Virum", "Virum", 195, 250),
                                  ("Lille Skensved", "Lille Skensved", 170, 220), ("Stovring", "Støvring", 105, 125)):
        r = places.reach(written, "Horsens", 50)
        assert r and r["town"] == town and lo < r["km"] < hi and r["inside"] is (r["km"] <= 50), (written, r)
    for written in ("4130 Viby Sjælland", "Viby Sj.", "4130 Viby"):
        r = places.reach(written, "Horsens", 50)
        assert r["town"] == "Viby Sjælland" and r["km"] > 150 and r["inside"] is False, (written, r)
    for written in ("Viby J", "8260 Viby", "Viby"):
        assert places.reach(written, "Horsens", 50)["town"] == "Viby J", written
    assert places.reach("Holme-Olstrup", "Horsens", 50)["town"] == "Holme-Olstrup"
    assert places.reach("Holme", "Horsens", 50)["town"] == "Holme", "the one in Aarhus stays itself"


def test_a_job_boards_area_page_that_lists_jobs_is_not_called_quiet(fake):
    old = (datetime.now() - timedelta(days=health.QUIET_DAYS + 2)).isoformat(timespec="seconds")

    def source(name, url, status, kind="page"):
        sid = db.insert("sources", {"name": name, "kind": kind, "url": url, "enabled": 1, "last_status": status,
                                    "created_at": db.now()})
        db.update("jobs", _job(f"https://x.example/{name}", fit_score=60), {"source_id": sid, "created_at": old})
        return sid

    source("Hedensted", "https://www.jobindex.dk/jobsoegning/it/hedensted", "unchanged since the last look")
    source("Vejle", "https://www.jobindex.dk/jobsoegning/it/vejle", "6 listings, 0 new, 0 kept for review")
    source("Empty area", "https://www.jobindex.dk/jobsoegning/it/odder", "0 listings, 0 new, 0 kept for review")
    source("Employer page", "https://acme.example/jobs", "unchanged since the last look")
    quiet = [i["title"] for c in health.source_checks() if c["key"] == "source_quiet" for i in c["items"]]
    assert quiet == ["Employer page", "Empty area"], \
        "an employer's page still needs its links accounted for, and a board page that lists nothing is broken; the two that list jobs work"
    empty = [i["title"] for c in health.source_checks() if c["key"] == "source_empty" for i in c["items"]]
    assert empty == ["Empty area"]
