"""What else the review of 2026-12-11 fixed: applications that were sent, a fact check of an earlier text, the queue
and the daily tidy, History's undo, the backup, and the data tidied once."""
from __future__ import annotations

import os
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from career_agent import backup, config, cvrender, db, history, jobs, profile, settings, tasks, tracker, writer
from career_agent.llm import LLMTransient, providers
from career_agent.web.app import app

from .conftest import CV_TEXT, JOB_TEXT, approve_waiting


def _sent_application() -> tuple[int, int]:
    from career_agent import ingest

    profile.analyze_document(ingest.import_bytes("cv.txt", CV_TEXT.encode())[0])
    approve_waiting()
    job_id = jobs.add_from_text(JOB_TEXT)
    jobs.parse(job_id, use_text=True)
    app_id = jobs.create_application(job_id, draft=False)
    writer.draft(app_id)
    tracker.add_event(app_id, "applied")
    return job_id, app_id


# --- An application that has been sent ---------------------------------------------------------------------------

def test_a_sent_application_cant_be_made_a_draft_again_and_then_deleted(fake):
    job_id, app_id = _sent_application()
    c = TestClient(app)
    for status in ("ready", "draft"):
        r = c.post(f"/applications/{app_id}/status", data={"status": status}, follow_redirects=False)
        assert "err=" in r.headers["location"] and tracker.app_with_job(app_id)["status"] == "applied", status
    assert tracker.set_status(app_id, "ready") is False
    c.post(f"/applications/{app_id}/delete")
    c.post(f"/jobs/{job_id}/delete")
    assert db.q1("SELECT 1 FROM applications WHERE id = ?", (app_id,)) and jobs.get(job_id), "sent, so it stays"
    assert tracker.set_status(app_id, "rejected") is True and tracker.app_with_job(app_id)["status"] == "rejected"

    draft = jobs.create_application(jobs.add_from_text(JOB_TEXT + " another"), draft=False)
    assert tracker.set_status(draft, "ready") is True and tracker.app_with_job(draft)["status"] == "ready"


def test_a_model_doesnt_rewrite_what_was_sent(fake):
    _, app_id = _sent_application()
    before = db.q1("SELECT letter, cv, status FROM applications WHERE id = ?", (app_id,))
    c = TestClient(app)
    for url, data in ((f"/applications/{app_id}/redraft", {}), (f"/applications/{app_id}/revise", {"instructions": "Shorter"}),
                      (f"/applications/{app_id}/cv-reset", {}), (f"/applications/{app_id}/voice-revise", {})):
        r = c.post(url, data=data, follow_redirects=False)
        assert "has+been+sent" in r.headers["location"], url
    assert not db.q1("SELECT 1 FROM tasks WHERE kind IN ('draft_application', 'revise_application') AND status = 'queued'")
    calls = len(fake.calls)
    # …nor does work that was queued before it was sent, or asked for from a page left open
    assert writer.draft(app_id) == {"skipped": "the application has been sent"}
    assert writer.revise(app_id, "Shorter") == {"skipped": "the application has been sent"} and len(fake.calls) == calls
    assert db.q1("SELECT letter, cv, status FROM applications WHERE id = ?", (app_id,)) == before
    # Your own edit still saves (what you sent may differ a little from the draft).
    c.post(f"/applications/{app_id}/save", data={"subject": "S", "letter": before["letter"] + "\n\nPS. Hilsen fra mig."})
    assert db.q1("SELECT letter FROM applications WHERE id = ?", (app_id,))["letter"].endswith("Hilsen fra mig.")


def test_marked_sent_while_the_model_was_writing_keeps_what_was_sent(fake, monkeypatch):
    from career_agent import ingest

    profile.analyze_document(ingest.import_bytes("cv.txt", CV_TEXT.encode())[0])
    approve_waiting()
    job_id = jobs.add_from_text(JOB_TEXT)
    jobs.parse(job_id, use_text=True)
    app_id = jobs.create_application(job_id, draft=False)
    writer.draft(app_id)
    sent = db.q1("SELECT letter, cv FROM applications WHERE id = ?", (app_id,))
    answer = fake.answer

    def answer_and_send(system, user, schema):  # you press "Mark as sent" while the model is still writing
        if schema is writer.LETTER_SCHEMA and not tracker.app_with_job(app_id)["applied_at"]:
            tracker.add_event(app_id, "applied")
        out = answer(system, user, schema)
        return {**out, "letter": out["letter"] + "\n\nEn helt ny sætning."} if schema is writer.LETTER_SCHEMA else out

    monkeypatch.setattr(fake, "answer", answer_and_send)
    assert "sent while" in writer.draft(app_id)["skipped"]
    a = db.q1("SELECT letter, cv, status, applied_at FROM applications WHERE id = ?", (app_id,))
    assert a["status"] == "applied" and a["applied_at"] and (a["letter"], a["cv"]) == (sent["letter"], sent["cv"])
    assert TestClient(app).post(f"/applications/{app_id}/delete", follow_redirects=False).headers["location"].count("err=") == 1

    other = jobs.create_application(jobs.add_from_text(JOB_TEXT + " en anden"), draft=False)
    jobs.parse(db.q1("SELECT job_id FROM applications WHERE id = ?", (other,))["job_id"], use_text=True)
    monkeypatch.setattr(fake, "answer", answer)
    writer.draft(other)
    before = db.q1("SELECT letter FROM applications WHERE id = ?", (other,))["letter"]

    def revise_and_send(system, user, schema):
        if schema is writer.LETTER_SCHEMA and not tracker.app_with_job(other)["applied_at"]:
            tracker.add_event(other, "applied")
        return answer(system, user, schema)

    monkeypatch.setattr(fake, "answer", revise_and_send)
    assert "sent while" in writer.revise(other, "Shorter")["skipped"]
    assert db.q1("SELECT letter, status FROM applications WHERE id = ?", (other,)) == {"letter": before, "status": "applied"}


# --- The fact check and the text it was of -------------------------------------------------------------------------

def test_the_send_tab_says_when_the_text_changed_after_the_fact_check(fake):
    job_id = jobs.add_from_text(JOB_TEXT)
    from career_agent import ingest

    profile.analyze_document(ingest.import_bytes("cv.txt", CV_TEXT.encode())[0])
    approve_waiting()
    jobs.parse(job_id, use_text=True)
    app_id = jobs.create_application(job_id, draft=False)
    writer.draft(app_id)
    a = db.q1("SELECT * FROM applications WHERE id = ?", (app_id,))
    assert writer.unchecked(a) == 0
    c = TestClient(app)
    assert "not fact-checked" not in c.get(f"/applications/{app_id}?tab=send").text

    edited = a["letter"].replace("Med venlig hilsen", "Databricks har jeg ikke prøvet endnu.\r\n\r\nMed venlig hilsen")
    c.post(f"/applications/{app_id}/save", data={"subject": a["subject"], "letter": edited})
    a = db.q1("SELECT * FROM applications WHERE id = ?", (app_id,))
    assert "\r" not in a["letter"], "saved with plain line breaks, whatever the browser sent"
    assert writer.unchecked(a) == 1
    send = c.get(f"/applications/{app_id}?tab=send").text
    assert "1 sentence or line not fact-checked" in send and "found nothing unsupported" not in send
    assert "1 sentence or line not checked" in c.get(f"/applications/{app_id}?tab=check").text

    writer.run_checks(app_id)
    assert writer.unchecked(db.q1("SELECT * FROM applications WHERE id = ?", (app_id,))) == 0
    assert "not fact-checked" not in c.get(f"/applications/{app_id}?tab=send").text


# --- The model's limits, the queue and the daily tidy ---------------------------------------------------------------

@pytest.mark.parametrize("said, a_limit", [
    ("You've hit your session limit · resets 3pm", True), ("You've reached your weekly limit · resets Dec 14", True),
    ("You've hit your limit · resets 7pm (Europe/Copenhagen)", True), ("You're out of usage credits", True),
    ("Claude AI usage limit reached|1765476000", True), ("API Error: 529 Overloaded", False),
])
def test_a_plan_limit_holds_the_queue_however_claude_code_words_it(tmp_path, said, a_limit):
    import json

    cli = tmp_path / "claude"
    cli.write_text("#!/bin/sh\ncat > /dev/null\ncat <<'EOF'\n" + json.dumps({"is_error": True, "result": said}) + "\nEOF\n")
    cli.chmod(0o755)
    with pytest.raises(LLMTransient) as e:
        providers.ClaudeCodeProvider("claude-sonnet-5-5", str(cli)).complete("system", "user", None, 100)
    assert (e.value.retry_after == 3600) is a_limit
    assert tasks.is_passing(str(e.value)), "and work that failed on it is picked up again"
    if a_limit:
        e.value.provider = "claude_code"
        assert tasks.why_wait(e.value)[:2] == ("claude_code", 3600), "the queue waits an hour instead of failing each task"


def test_what_you_asked_for_goes_before_the_bulk_work(fake, monkeypatch):
    import asyncio

    for n in range(250):
        tasks.enqueue("parse_job", {"job_id": 1000 + n}, ref=f"job:{1000 + n}")
    mine = tasks.enqueue("draft_application", {"application_id": 7}, ref="app:7")
    started = []
    monkeypatch.setattr(tasks, "run_task", lambda row: started.append(row["id"]))
    monkeypatch.setattr(tasks, "unavailable", lambda needed: set())
    monkeypatch.setattr(tasks, "needs", lambda row: set())
    tasks.seen()

    async def one_round():
        stop = asyncio.Event()
        loop = asyncio.create_task(tasks.worker_loop(stop))
        for _ in range(100):
            await asyncio.sleep(0.05)
            if started:
                break
        stop.set()
        tasks._wake.set()
        await asyncio.wait_for(loop, 10)

    asyncio.run(one_round())
    assert started and started[0] == mine, "not behind the 250 ads queued before it"


def test_the_daily_tidy_runs_without_a_restart(fake, monkeypatch):
    import asyncio

    ran = []
    monkeypatch.setattr(history, "prune", lambda: ran.append("prune"))
    monkeypatch.setattr(cvrender, "forget_old", lambda: ran.append("cache"))
    monkeypatch.setattr(tasks, "catch_up", lambda: ran.append("catch up"))
    monkeypatch.setattr(history, "snapshot_when_due", lambda: None)  # however often snapshots are taken

    async def a_scheduler_round(until: int):  # the scheduler itself, as it runs on a server for weeks
        stop = asyncio.Event()
        loop = asyncio.create_task(tasks.scheduler_loop(stop))
        for _ in range(200):
            await asyncio.sleep(0.05)
            if len(ran) == until:
                break
        stop.set()
        await asyncio.wait_for(loop, 10)

    asyncio.run(a_scheduler_round(3))
    assert ran == ["prune", "cache", "catch up"]
    monkeypatch.setattr(tasks, "queue_due", lambda: ran.append("another round"))
    asyncio.run(a_scheduler_round(4))
    assert ran[3:] == ["another round"], "once a day"
    settings.update("state", {"last_tidy": "2026-01-01"})
    asyncio.run(a_scheduler_round(8))
    assert ran[4:] == ["another round", "prune", "cache", "catch up"], "and again the next day"


def test_typeset_cvs_nobody_looked_at_for_a_month_are_forgotten(fake):
    from career_agent import cvdata

    root = config.DATA_DIR / "cache" / "cv"
    old = root / "old"
    old.mkdir(parents=True)
    (old / "cv.pdf").write_bytes(b"x")
    data = cvdata.clean({"label": "Engineer", "work": [{"name": "Acme", "position": "Dev", "start": "2024", "end": "2025"}]})
    used = cvrender.render(data, "en")
    long_ago = time.time() - 40 * 86400
    for folder in (old, used):
        os.utime(folder, (long_ago, long_ago))
    assert cvrender.render(data, "en") == used, "looked at again today"
    assert cvrender.forget_old() == 1 and used.exists() and not old.exists()


def test_a_leftover_from_an_interrupted_model_call_is_removed_but_not_one_in_use(fake, tmp_path, monkeypatch):
    import tempfile

    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    stale, live = tmp_path / "career-agent-claude-stale", tmp_path / "career-agent-claude-live"
    for folder in (stale, live):
        folder.mkdir()
        (folder / "system.txt").write_text("your facts")
    an_hour_ago = time.time() - 3600
    os.utime(stale, (an_hour_ago, an_hour_ago))
    tasks.recover()
    assert not stale.exists() and live.exists()


# --- History, the backup, the snapshots ------------------------------------------------------------------------------

def test_undo_never_puts_a_deleted_thing_back_over_something_else(fake):
    from career_agent import todos

    with history.op("add", source="you"):
        first = todos.add("Call the recruiter")
    with history.op("delete", source="you") as gone:
        todos.delete(first)
    with history.op("add another", source="you"):
        other = todos.add("An unrelated to-do")
    assert other == first, "the newest row's number is given out again"
    for force in (False, True):
        with pytest.raises(history.Conflict) as e:
            history.undo(gone.id, force=force)
        assert e.value.forceable is False and "place is taken" in str(e.value)
    assert db.q1("SELECT title FROM todos WHERE id = ?", (other,))["title"] == "An unrelated to-do"

    todos.delete(other)
    history.undo(gone.id)
    assert db.q1("SELECT title FROM todos WHERE id = ?", (first,))["title"] == "Call the recruiter", "with its place free, it comes back"


def test_the_backup_holds_the_agent_folder(fake, tmp_path):
    folder = config.DATA_DIR / "Agents" / "Career Agent"
    folder.mkdir(parents=True)
    (folder / "profile.md").write_text("# Who I am\n", encoding="utf-8")
    backup.write_zip(tmp_path / "b.zip")
    with zipfile.ZipFile(tmp_path / "b.zip") as z:
        assert "Agents/Career Agent/profile.md" in z.namelist() and "Agents/" in z.read("README.txt").decode()


def test_a_snapshot_is_yours_alone_and_takes_its_side_files_along(fake):
    made = history.snapshot_when_due()
    assert made and oct(os.stat(made).st_mode & 0o777) == "0o600"
    folder = config.DATA_DIR / "snapshots"
    for n in range(1, 9):
        (folder / f"career-2020-01-0{n}.db").write_bytes(b"")
    (folder / "career-2020-01-01.db-wal").write_bytes(b"")
    (folder / "career-2020-01-01.db-shm").write_bytes(b"")
    history.snapshot_when_due()
    left = sorted(p.name for p in folder.iterdir())
    assert len([n for n in left if n.endswith(".db")]) == settings.DEFAULTS["snapshots"]["keep"]
    assert not [n for n in left if n.endswith(("-wal", "-shm"))], "an old copy's side files go with it"


# --- The data, tidied once (migration 26) ---------------------------------------------------------------------------

def test_the_review_tidies_what_it_found_in_the_data(tmp_path):
    config.configure(tmp_path / "data")
    db.init()
    conn = db.connect()
    history.detach(conn)
    now = db.now()
    conn.execute("INSERT INTO companies (id, name, website, created_at) VALUES (1, 'Terma', 'www.terma.com', ?), "
                 "(2, 'Lidl', 'karriere.lidl.dk/', ?), (3, 'Odd', 'se vores side', ?), (4, 'Bad', 'javascript:alert(1)', ?), "
                 "(5, 'Fine', 'https://fine.example', ?), (6, 'None', NULL, ?)", (now,) * 6)
    conn.execute("INSERT INTO jobs (id, url, apply_url, duplicate_of, created_at) VALUES (1, 'https://x.example/1', 'www.terma.com', NULL, ?), "
                 "(2, 'https://x.example/2', 'furnipart/karriere', 1, ?), (3, 'https://x.example/3', 'https://ok.example/a', 2, ?), "
                 "(4, 'https://x.example/4', 'job@finpay.dk', NULL, ?)", (now,) * 4)
    conn.execute("INSERT INTO applications (id, job_id, letter, subject, cv, created_at) VALUES (1, 1, ?, ?, ?, ?)",
                 ("Hej Kasper,\r\n\r\nFørste sætning.\r\nAnden.", "Ansøgning\r\n", "# CV\r\n- punkt", now))
    conn.execute("PRAGMA user_version = 25")
    db.init()
    sites = {r["id"]: r["website"] for r in db.q("SELECT id, website FROM companies")}
    assert sites == {1: "https://www.terma.com", 2: "https://karriere.lidl.dk/", 3: None, 4: None, 5: "https://fine.example", 6: None}
    links = {r["id"]: (r["apply_url"], r["duplicate_of"]) for r in db.q("SELECT id, apply_url, duplicate_of FROM jobs")}
    assert links == {1: ("https://www.terma.com", None), 2: (None, 1), 3: ("https://ok.example/a", 2), 4: (None, None)}, \
        "links tidied; which job is a copy of which is left as it was"
    a = db.q1("SELECT letter, subject, cv FROM applications")
    assert a == {"letter": "Hej Kasper,\n\nFørste sætning.\nAnden.", "subject": "Ansøgning", "cv": "# CV\n- punkt"}
    plan = " ".join(r["detail"] for r in db.q("EXPLAIN QUERY PLAN SELECT COUNT(*) FROM jobs WHERE company_id = 3"))
    assert "jobs_company" in plan
    plan = " ".join(r["detail"] for r in db.q("EXPLAIN QUERY PLAN SELECT MAX(created_at) FROM jobs WHERE source_id = 3"))
    assert "jobs_source" in plan


# --- How an employer is graded ---------------------------------------------------------------------------------------

def _applied(company: str, days_ago: float, **job) -> tuple[int, int]:
    from career_agent import companies

    cid = companies.upsert(company)
    job_id = db.insert("jobs", {"url": f"https://x.example/{company}/{days_ago}", "title": "Udvikler", "company_name": company,
                                "company_id": cid, "status": "shortlisted", "created_at": db.days_ago(days_ago), **job})
    app_id = db.insert("applications", {"job_id": job_id, "status": "draft", "created_at": db.days_ago(days_ago)})
    tracker.add_event(app_id, "applied", occurred_at=db.days_ago(days_ago))
    return cid, app_id


def test_an_interview_counts_silence_counts_at_thirty_days_and_a_copy_is_not_a_repost(fake):
    from career_agent import companies

    # A template rejection after two days, and an invitation after two days: no longer the same grade.
    polite, a = _applied("Polite ApS", 20)
    tracker.add_event(a, "rejected_generic", occurred_at=db.days_ago(18))
    keen, b = _applied("Keen ApS", 20)
    tracker.add_event(b, "interview_invite", occurred_at=db.days_ago(18))
    assert companies.metrics(polite)["score"] == 80 and companies.metrics(polite)["grade"] == "B"
    m = companies.metrics(keen)
    assert m["score"] == 90 and m["grade"] == "A" and "Invited you to an interview" in m["reasons"]

    # Twenty days without a word isn't "never answered" yet: the app itself says so at 30.
    quiet, _ = _applied("Quiet ApS", 20)
    assert companies.metrics(quiet)["grade"] == "–" and companies.badge(quiet) is None
    silent, _ = _applied("Silent ApS", 31)
    assert companies.metrics(silent)["grade"] == "F" and "Answered 0 of 1" in companies.metrics(silent)["reasons"][0]

    # The same ad found again on another job board is a copy, not the employer posting the job again.
    first = db.q1("SELECT id FROM jobs WHERE company_id = ?", (keen,))["id"]
    db.insert("jobs", {"url": "https://board.example/1", "title": "Udvikler", "company_name": "Keen ApS", "company_id": keen,
                       "status": "filtered", "reposted": 1, "duplicate_of": first, "created_at": db.now()})
    assert companies.metrics(keen)["reposts"] == 0 and companies.metrics(keen)["score"] == 90
    db.insert("jobs", {"url": "https://board.example/2", "title": "Udvikler", "company_name": "Keen ApS", "company_id": keen,
                       "status": "new", "reposted": 1, "created_at": db.now()})
    m = companies.metrics(keen)
    assert m["reposts"] == 1 and m["score"] == 85 and "Re-posted the same job 1 time" in m["reasons"]


# --- Smaller things -------------------------------------------------------------------------------------------------

def test_a_letter_pdf_keeps_stars_and_underscores_that_are_part_of_the_text(fake):
    from io import BytesIO

    from pypdf import PdfReader

    from career_agent import exporter

    assert exporter._emphasis("5 * 3 = 15 and 2 * 4 = 8") == "5 * 3 = 15 and 2 * 4 = 8"
    assert exporter._emphasis("__init__, 2 ** 3 og ~~ikke~~") == "\\__init\\__, 2 \\** 3 og \\~~ikke\\~~"
    assert exporter._emphasis("**Vigtigt** og *kursiv*, men a*b*c") == "**Vigtigt** og __kursiv__, men a*b*c"
    _, app_id = _sent_application()
    db.update("applications", app_id, {"letter": "Kære Mette\n\nVi regnede 5 * 3 = 15 og 2 * 4 = 8 i __init__ hver dag. "
                                                 "Det var **vigtigt** for mig.\n\nMed venlig hilsen\nSara Lund"})
    pdf, _ = exporter.render(tracker.app_with_job(app_id), "letter", "pdf")
    text = " ".join(" ".join(page.extract_text().split()) for page in PdfReader(BytesIO(pdf)).pages)
    assert "5 * 3 = 15 og 2 * 4 = 8 i __init__ hver dag" in text and "vigtigt for mig" in text and "**" not in text


def test_shortlisting_a_job_sets_aside_its_copies_already_in_the_inbox(fake):
    def job(n, **extra):
        return db.insert("jobs", {"url": f"https://site{n}.example/job", "title": "Digitalization Consultant", "company_name": "Nordvik",
                                  "location": "Horsens", "status": "new", "parse_status": "parsed", "description": "Vi søger. " * 300,
                                  "created_at": db.days_ago(extra.pop("age", 0)), **extra})

    mine, copy, other = job(1, age=30), job(2), job(3, title="Bogholder")
    alone = job(4, company_name="Someone Else", title="Tester")
    jobs.set_status(alone, "shortlisted")
    assert db.scalar("SELECT COUNT(*) FROM tasks") == 0, "no copies waiting, nothing to do"
    jobs.set_status(mine, "shortlisted")
    task = db.q1("SELECT kind, payload FROM tasks")
    assert task["kind"] == "sweep_copies" and db.jload(task["payload"]) == {"job_id": mine}
    assert tasks._handlers()["sweep_copies"]({"job_id": mine}) == {"copies": 0} and jobs.get(copy)["status"] == "new", \
        "only when a model is certain it is the same opening"
    fake.same_job = 1
    assert tasks._handlers()["sweep_copies"]({"job_id": mine}) == {"copies": 1}
    assert jobs.get(copy)["status"] == "filtered" and jobs.get(copy)["duplicate_of"] == mine and jobs.get(other)["status"] == "new"

    third = job(5)  # found later, while you write the application: the same on Write
    db.update("jobs", mine, {"status": "new"})
    db.ex("DELETE FROM tasks")
    jobs.create_application(mine, draft=False)
    assert db.q1("SELECT 1 FROM tasks WHERE kind = 'sweep_copies'") and third


def test_old_ads_without_any_date_get_a_look_now_and_then(fake):
    from career_agent import adcheck, settings

    settings.update("profile", {"city": "Horsens"})

    def job(n, age, **extra):
        return db.insert("jobs", {"url": f"https://x.example/{n}", "title": f"Job {n}", "company_name": "Nordvik", "location": "Horsens",
                                  "status": "new", "parse_status": "parsed", "fit_score": 30, "created_at": db.days_ago(age), **extra})

    few = adcheck.OLD_UNDATED_PER_LOOK
    old = [job(n + 20, 60 - n) for n in range(few + 2)]  # low-ranked, no deadline, no listing date, never looked at
    job(10, 5)  # too new
    job(11, 40, deadline="2031-01-01")  # has a date
    job(12, 40, checked_at=db.days_ago(3))  # looked at this fortnight
    job(13, 40, status="filtered")
    seen_long_ago = job(14, 40, checked_at=db.days_ago(20))
    assert adcheck.to_check() == old[:few], "a few at a time, the ones never looked at first, oldest first"
    for i in old:
        db.update("jobs", i, {"checked_at": db.now()})
    assert adcheck.to_check() == [seen_long_ago]


# --- Smaller things on the pages ------------------------------------------------------------------------------------

def test_the_jobs_list_says_when_it_shows_only_part_and_searches_for_the_words_as_typed(fake, monkeypatch):
    from career_agent.web import app as web

    monkeypatch.setattr(web, "JOBS_SHOWN", 3)
    for n in range(5):
        db.insert("jobs", {"url": f"https://x.example/{n}", "title": f"Udvikler {n}", "status": "new", "created_at": db.now()})
    db.insert("jobs", {"url": "https://x.example/p", "title": "100% remote_first", "status": "new", "created_at": db.now()})
    c = TestClient(app)
    assert "Showing the first 3 of 6" in c.get("/jobs").text
    assert "Showing the first" not in c.get("/jobs?q=Udvikler+1").text
    for q in ("%25", "_", "0%25+r"):
        page = c.get(f"/jobs?q={q}").text
        assert "100% remote_first" in page and "Udvikler" not in page, q


def test_a_job_you_bring_back_loses_the_apps_note_about_setting_it_aside(fake):
    src = db.insert("sources", {"name": "Feed", "kind": "rss", "url": "https://x.example/feed", "created_at": db.now()})
    job = db.insert("jobs", {"url": "https://x.example/1", "title": "Udvikler", "source_id": src, "status": "filtered",
                             "notes": "Already in your list as job 820 (Feed): same company and title.", "created_at": db.now()})
    locked = db.insert("jobs", {"url": "https://x.example/2", "title": "Udvikler", "source_id": src, "status": "new",
                                "parse_status": "skipped", "link_locked": 1, "created_at": db.now(),
                                "notes": "Collected from Jobnet. The site behind the link doesn't let the app open it."})
    mine = db.insert("jobs", {"url": "https://x.example/3", "title": "Udvikler", "status": "new", "parse_status": "parsed",
                              "notes": "Ring til Mette først.", "created_at": db.now()})
    c = TestClient(app)
    c.post(f"/jobs/{job}/reparse")
    c.post(f"/jobs/{locked}/text", data={"text": JOB_TEXT})
    c.post(f"/jobs/{mine}/text", data={"text": JOB_TEXT})
    assert jobs.get(job)["notes"] is None and jobs.get(job)["keep"] == 1 and jobs.get(locked)["notes"] is None
    assert jobs.get(mine)["notes"] == "Ring til Mette først.", "your own note stays"


def test_a_page_posted_for_something_that_is_gone_says_not_found(fake):
    c = TestClient(app)
    for url in ("/companies/999", "/open/999/fit", "/open/999/draft", "/open/999/hide", "/applications/999/event",
                "/applications/999/followup-sent", "/applications/999/redraft", "/jobs/999/text"):
        r = c.post(url, data={"type": "note", "text": "x" * 100}, follow_redirects=False)
        assert r.status_code == 404, url
    assert c.post("/cv/base", data={"doc_id": "abc"}, follow_redirects=False).status_code == 404
    assert db.scalar("SELECT COUNT(*) FROM tasks") == 0, "and no work is queued for what isn't there"


def test_a_company_website_that_isnt_one_is_refused_not_saved_as_nothing(fake):
    from career_agent import companies

    cid = companies.upsert("Acme", website="https://acme.example")
    c = TestClient(app)
    r = c.post(f"/companies/{cid}", data={"website": "se vores side", "notes": "ring"}, follow_redirects=False)
    assert "err=" in r.headers["location"]
    assert db.q1("SELECT website, notes FROM companies WHERE id = ?", (cid,)) == {"website": "https://acme.example", "notes": None}
    c.post(f"/companies/{cid}", data={"website": "", "notes": "ring"})
    assert db.q1("SELECT website, notes FROM companies WHERE id = ?", (cid,)) == {"website": None, "notes": "ring"}, "emptied on purpose"


def test_a_follow_up_counts_days_where_you_are(fake, monkeypatch):
    """Sent 12 days ago at 20:00 UTC is the next morning in Auckland: counted there, it is a day less than counted
    from the UTC date, which is what the app did (and one test failed at night)."""
    from datetime import datetime, timedelta, timezone
    from zoneinfo import ZoneInfo

    monkeypatch.setenv("TZ", "Pacific/Auckland")
    time.tzset()
    try:
        sent = (datetime.now(timezone.utc) - timedelta(days=12)).replace(hour=20, minute=0, second=0, microsecond=0)
        job = db.insert("jobs", {"url": "https://x.example/1", "title": "Udvikler", "status": "shortlisted", "created_at": db.now()})
        app_id = db.insert("applications", {"job_id": job, "status": "applied", "created_at": db.now(),
                                            "applied_at": sent.strftime("%Y-%m-%dT%H:%M:%S")})
        there = ZoneInfo("Pacific/Auckland")
        days = (datetime.now(there).date() - sent.astimezone(there).date()).days
        assert tracker.followup_due(db.q1("SELECT * FROM applications WHERE id = ?", (app_id,))) == days
        assert days == (datetime.now(there).date() - sent.date()).days - 1
    finally:
        monkeypatch.undo()
        time.tzset()
