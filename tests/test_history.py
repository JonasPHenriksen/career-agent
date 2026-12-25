"""History: every change can be undone, deletions can be restored, and the facts tab groups facts by place."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from career_agent import config, db, history, profile, settings, tasks, tracker
from career_agent.web.app import app

from .test_web import _seed


def _fact(title: str, **kw) -> int:
    with history.op("seed", source="you"):
        return db.insert("facts", {"category": "project", "title": title, "created_at": db.now(), "verified": 1, **kw})


def _row(table: str, row_id: int) -> dict | None:
    return db.q1(f"SELECT * FROM {table} WHERE id = ?", (row_id,))


def _undo_id(location: str) -> int:
    return int(location.split("undo=")[1].split("&")[0].split("#")[0])


def test_a_deleted_fact_comes_back_exactly_as_it_was(fake):
    fid = _fact("Video game modding", organization="Personal", detail="Ghidra reverse engineering", tags="confidential")
    before = _row("facts", fid)
    c = TestClient(app)
    r = c.post(f"/facts/{fid}/delete", follow_redirects=False)
    assert r.status_code == 303 and "undo=" in r.headers["location"] and _row("facts", fid) is None
    page = c.get(r.headers["location"]).text
    assert ">Undo</button>" in page, "the message after a change offers to undo it"
    assert "Recently deleted" in page and "Video game modding" in page
    r = c.post(f"/history/{_undo_id(r.headers['location'])}/undo", data={"next": "/profile?tab=facts"}, follow_redirects=False)
    assert r.status_code == 303 and _row("facts", fid) == before, "same id, same fields"
    assert ">Redo</button>" in c.get(r.headers["location"]).text, "and the undo can be undone in turn"


def test_restore_one_fact_from_recently_deleted(fake):
    keep, gone = _fact("Kept"), _fact("Merged away")
    with history.op("Tidying up your career database"):  # a tidy-up that removed two facts in one go
        db.ex("DELETE FROM facts WHERE id IN (?, ?)", (keep, gone))
    deleted = history.recently_deleted("facts")
    assert {d["row"]["title"] for d in deleted} == {"Kept", "Merged away"}
    change = next(d for d in deleted if d["row"]["title"] == "Kept")
    r = TestClient(app).post(f"/history/change/{change['id']}/restore", data={"next": "/profile?tab=facts"}, follow_redirects=False)
    assert r.status_code == 303 and _row("facts", keep) and not _row("facts", gone)
    assert [d["row"]["title"] for d in history.recently_deleted("facts")] == ["Merged away"]


def test_undoing_an_edit_that_was_changed_again_asks_first(fake):
    fid = _fact("Go")
    with history.op("first edit", source="you") as first:
        db.update("facts", fid, {"title": "Go (Golang)", "detail": "Microservices"})
    with history.op("second edit", source="you"):
        db.update("facts", fid, {"title": "Golang"})
    with pytest.raises(history.Conflict) as e:
        history.undo(first.id)
    assert "changed again" in e.value.problems[0] and _row("facts", fid)["title"] == "Golang", "nothing changed"
    r = TestClient(app).post(f"/history/{first.id}/undo", data={}, follow_redirects=False)
    assert "force_ok=1" in r.headers["location"] and "Not+undone" in r.headers["location"]
    history.undo(first.id, force=True)
    assert (_row("facts", fid)["title"], _row("facts", fid)["detail"]) == ("Go", None)


def test_an_application_comes_back_with_its_drafts_and_timeline(fake):
    doc_id, job_id, app_id = _seed()
    with history.op("save", source="you"):
        db.insert("app_versions", {"application_id": app_id, "label": "v1", "letter": "Kære Mette", "created_at": db.now()})
        for e in tracker.timeline(app_id):  # a sent application can't be deleted: make it a draft with a note
            tracker.delete_event(app_id, e["id"])
        tracker.add_event(app_id, "note", summary="Spoke to Mette at the fair")
    versions = db.q("SELECT * FROM app_versions WHERE application_id = ? ORDER BY id", (app_id,))
    events = db.q("SELECT * FROM events WHERE application_id = ? ORDER BY id", (app_id,))
    application = _row("applications", app_id)
    assert versions and events
    c = TestClient(app)
    r = c.post(f"/applications/{app_id}/delete", follow_redirects=False)
    assert not _row("applications", app_id) and not db.q("SELECT 1 FROM app_versions WHERE application_id = ?", (app_id,))
    c.post(f"/history/{_undo_id(r.headers['location'])}/undo", data={})
    assert _row("applications", app_id) == application
    assert db.q("SELECT * FROM app_versions WHERE application_id = ? ORDER BY id", (app_id,)) == versions
    assert db.q("SELECT * FROM events WHERE application_id = ? ORDER BY id", (app_id,)) == events


def test_a_restored_document_gets_its_facts_and_passages_back(fake):
    doc_id, _, _ = _seed()
    linked = [r["id"] for r in db.q("SELECT id FROM facts WHERE document_id = ?", (doc_id,))]
    passages = db.scalar("SELECT COUNT(*) FROM chunks WHERE document_id = ?", (doc_id,))
    assert linked and passages
    c = TestClient(app)
    r = c.post(f"/documents/{doc_id}/delete", data={}, follow_redirects=False)
    assert not _row("documents", doc_id) and not db.q("SELECT 1 FROM facts WHERE document_id = ?", (doc_id,))
    c.post(f"/history/{_undo_id(r.headers['location'])}/undo", data={})
    assert _row("documents", doc_id)
    assert sorted(r["id"] for r in db.q("SELECT id FROM facts WHERE document_id = ?", (doc_id,))) == sorted(linked)
    assert db.scalar("SELECT COUNT(*) FROM chunks WHERE document_id = ?", (doc_id,)) == passages


def test_background_work_is_automatic_and_old_automatic_edits_are_forgotten(fake, monkeypatch):
    fid = _fact("A")
    monkeypatch.setattr(tasks, "_handlers", lambda: {"score_job": lambda p: db.update("facts", fid, {"title": "B"})})
    task_id = db.insert("tasks", {"kind": "score_job", "payload": "{}", "status": "queued", "created_at": db.now()})
    tasks.run_task(db.q1("SELECT * FROM tasks WHERE id = ?", (task_id,)))
    entry = history.ops("automatic")[0]
    assert (entry["context"], entry["source"]) == ("Scoring fit", "automatic") and entry["summary"].startswith("Edited fact")
    with history.op("Tidying up your career database"):
        db.ex("DELETE FROM facts WHERE id = ?", (fid,))
    db.ex("UPDATE changes SET at = '2020-01-01T00:00:00'")
    db.ex("UPDATE change_ops SET at = '2020-01-01T00:00:00'")
    history.prune()
    left = db.q("SELECT c.action, o.source FROM changes c JOIN change_ops o ON o.id = c.op_id ORDER BY c.id")
    assert left == [{"action": "insert", "source": "you"}, {"action": "delete", "source": "automatic"}], \
        "your own changes and every deletion stay; old automatic edits go"
    assert history.recently_deleted("facts")[0]["row"]["title"] == "B"


def test_what_is_not_recorded(fake):
    n = db.scalar("SELECT COUNT(*) FROM changes")  # the test setup's own settings are recorded
    with history.op("x", source="you"):
        settings.update("state", {"last_digest": "2026-11-17"})  # rewritten by the scheduler every minute
        db.insert("tasks", {"kind": "score_job", "payload": "{}", "status": "queued", "created_at": db.now()})
    assert db.scalar("SELECT COUNT(*) FROM changes") == n, "bookkeeping and the task queue aren't history"
    other = sqlite3.connect(config.DB_PATH)  # outside the app: covered by the snapshots instead
    other.execute("INSERT INTO facts (category, title, created_at) VALUES ('skill', 'Outside', 'x')")
    other.commit()
    other.close()
    assert db.scalar("SELECT COUNT(*) FROM changes") == n


def test_a_new_column_is_recorded_too(fake):
    conn = db.connect()
    conn.execute("ALTER TABLE todos ADD COLUMN colour TEXT")
    history.attach(conn)  # what init() does after every migration
    with history.op("x", source="you") as o:
        db.insert("todos", {"title": "T", "created_at": db.now(), "colour": "red"})
    assert json.loads(db.q1("SELECT after FROM changes WHERE op_id = ?", (o.id,))["after"])["colour"] == "red"


def test_a_snapshot_once_a_day_keeping_seven_unless_set_otherwise(fake):
    folder = config.DATA_DIR / "snapshots"
    folder.mkdir()
    for d in range(1, 10):
        (folder / f"career-2020-01-{d:02d}.db").write_bytes(b"old")
    _fact("In the copy")
    made = history.snapshot_when_due()
    assert made and history.snapshot_when_due() is None, "at most one a day"
    names = sorted(p.name for p in folder.glob("career-*.db"))
    assert len(names) == 7 and names[-1] == Path(made).name
    assert sqlite3.connect(made).execute("SELECT title FROM facts WHERE title = 'In the copy'").fetchone()


def _snapshots_over(hours: int, start: datetime) -> list[str]:
    """What the scheduler leaves in data/snapshots when it asks every half hour for this long."""
    for n in range(hours * 2 + 1):
        history.snapshot_when_due(start + timedelta(minutes=30 * n))
    return [p.name for _, p in history.snapshots()]


def test_how_often_a_snapshot_is_made(fake):
    settings.update("snapshots", {"every_hours": 6})
    assert _snapshots_over(24, datetime(2026, 3, 2, 14, 20)) == [
        "career-2026-03-02_1420.db", "career-2026-03-02_2020.db", "career-2026-03-03_0220.db",
        "career-2026-03-03_0820.db", "career-2026-03-03_1420.db"]
    settings.update("snapshots", {"every_hours": 168})
    assert _snapshots_over(24 * 15, datetime(2026, 3, 3, 15, 0))[5:] == ["career-2026-03-10.db", "career-2026-03-17.db"]


def test_a_daily_snapshot_comes_with_the_day_not_24_hours_after_the_last(fake):
    assert history.snapshot_when_due(datetime(2026, 3, 2, 22, 0)).endswith("career-2026-03-02.db")
    assert history.snapshot_when_due(datetime(2026, 3, 2, 23, 59)) is None
    assert history.snapshot_when_due(datetime(2026, 3, 3, 7, 0)).endswith("career-2026-03-03.db")


def test_how_many_snapshots_are_kept(fake):
    start = datetime(2026, 3, 1, 9, 0)
    settings.update("snapshots", {"keep": 0})
    assert len(_snapshots_over(24 * 20, start)) == 21, "0 is endless"
    settings.update("snapshots", {"keep": 3})
    assert history.snapshot_when_due(start + timedelta(days=20)) is None, "no new one is due"
    assert [p.name for _, p in history.snapshots()] == [f"career-2026-03-{d}.db" for d in (19, 20, 21)]


def test_only_real_snapshots_count(fake):
    folder = config.DATA_DIR / "snapshots"
    folder.mkdir()
    for name in ("career-before-the-big-tidy.db", "career-2031-01-01.db"):  # made by hand; made while the clock was wrong
        (folder / name).write_bytes(b"x")
    (folder / "career.db.part").write_bytes(b"cut short by a full disk")
    settings.update("snapshots", {"keep": 1})
    for day in (2, 3):
        assert history.snapshot_when_due(datetime(2026, 3, day, 9, 0))
        assert history.snapshot_when_due(datetime(2026, 3, day, 9, 1)) is None
    assert sorted(p.name for p in folder.iterdir()) == ["career-2026-03-03.db", "career-2031-01-01.db", "career-before-the-big-tidy.db"]


def test_the_snapshot_settings_are_on_the_settings_page(fake):
    c = TestClient(app)
    page = c.get("/settings").text
    assert 'name="keep" value="7"' in page and 'name="every_hours" value="24"' in page and "There are none yet." in page
    page = c.post("/settings/snapshots", data={"keep": "0", "every_hours": "12"}).text
    assert settings.get("snapshots") == {"keep": 0, "every_hours": 12}
    assert "A snapshot is made every 12 hours, and all of them are kept." in page
    history.snapshot_when_due()
    assert "Now: 1 copy," in c.get("/settings").text
    for wrong in ({"keep": "", "every_hours": ""}, {"keep": "a few", "every_hours": "2.5"}, {}):
        c.post("/settings/snapshots", data=wrong)
        assert settings.get("snapshots") == {"keep": 0, "every_hours": 12}, "not a number: nothing changes, so nothing is deleted"
    c.post("/settings/snapshots", data={"keep": "-4", "every_hours": "0"})
    assert settings.get("snapshots") == {"keep": 0, "every_hours": 1}


def test_history_page(fake):
    fid = _fact("Shown in history")
    c = TestClient(app)
    c.post(f"/facts/{fid}/delete")
    for show in ("all", "you", "automatic", "deleted"):
        r = c.get(f"/history?show={show}")
        assert r.status_code == 200
    page = c.get("/history?show=deleted").text
    assert "Deleted fact “Shown in history”" in page and "Restore just this" in page


def test_facts_grouped_by_place_and_time():
    def f(i, cat, org, start=None, end=None):
        return {"id": i, "category": cat, "title": f"t{i}", "organization": org, "start_date": start, "end_date": end}

    facts = [f(1, "experience", "Nordvik P/S", "2026-05", "present"), f(2, "project", "Nordvik"),
             f(3, "education", "Nordhavn University College", "2022", "2026-01"),
             f(4, "project", "Nordhavn University College, Campus Horsens", "2022-10", "2022-12"),
             f(5, "project", "Nordhavn University College, Campus Horsens", "2024-02", "2024-05"),
             f(6, "project", "Brinkholm Horsens, Teknisk Gymnasium HTX", "2020-10", "2020-12"),
             f(7, "project", "Brinkholm HTX", "2021-08", "2021-10"), f(8, "project", None),
             f(9, "skill", "Havbro"), f(10, "experience", "Havbro ApS", "2024-08", "2024-12")]
    index = profile.places(facts)
    sections = profile.by_place([x for x in facts if x["category"] == "project"], index)
    assert [(place, years) for place, years, _ in sections] == [
        ("Nordvik P/S", "2026 – present"), ("Nordhavn University College", "2022 – 2026"),
        ("Brinkholm HTX", "2020 – 2021"), ("No place given", "")]  # spellings tied: the shortest names it
    assert [x["id"] for x in sections[1][2]] == [5, 4], "newest first within a place"
    assert profile.by_place([facts[8]], index) == [("Havbro ApS", "2024", [facts[8]])]


def test_recently_added_and_changed_lists_new_facts_and_edits_and_who_made_them(fake):
    from career_agent import ingest

    doc_id, _ = ingest.import_bytes("cv.txt", b"Jonas, developer at Nordvik since 2026.")
    old = _fact("Old one")
    db.ex("UPDATE changes SET at = ? WHERE tbl = 'facts' AND row_key = ?", (db.days_ago(profile.RECENT_DAYS + 5), str(old)))
    _fact("From the CV", document_id=doc_id, source="extracted")
    _fact("Starts 1 February", tags="your answer", source="manual")
    typed = _fact("Typed in by hand", source="manual", detail="Built a tray app.")
    with history.op("Putting your answers in your career database"):  # the app by itself, as before suggestions
        db.update("facts", typed, {"detail": "Built a tray app. Talks to the devices directly."})
    with history.op("seed", source="you"):
        db.update("facts", typed, {"verified": 0})  # ticking or unticking isn't listed
    entries, total = profile.recently_changed()
    assert total == 4 and [e["title"] for e in entries] == ["Typed in by hand", "Typed in by hand", "Starts 1 February",
                                                            "From the CV"]
    changed = entries[0]
    assert changed["action"] == "update" and changed["by"].startswith("the app by itself")
    assert changed["changes"][0]["adds"] == "Talks to the devices directly.", "an edit to a fact you had is listed too"
    assert [e["origin"] for e in entries[1:]] == ["added by you", "your answer in a review", "from cv"]
    assert entries[1]["by"] == "you"
    page = TestClient(app).get("/profile?tab=facts").text
    assert "Recently added and changed" in page and "Talks to the devices directly." in page
    assert f'href="/documents/{doc_id}"' in page and page.index('id="added"') < page.index('id="deleted"')
    entries, total = profile.recently_changed(limit=2)
    assert (len(entries), total) == (2, 4)
