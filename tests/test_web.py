from __future__ import annotations

from fastapi.testclient import TestClient

from career_agent import db, jobs, profile, tracker, writer
from career_agent.web.app import app

from .conftest import CV_TEXT, JOB_TEXT, approve_waiting


def _seed():
    from career_agent import ingest

    doc_id, _ = ingest.import_bytes("cv.txt", CV_TEXT.encode())
    profile.analyze_document(doc_id)
    approve_waiting()
    job_id = jobs.add_from_text(JOB_TEXT)
    jobs.parse(job_id, use_text=True)
    jobs.score(job_id)
    app_id = db.q1("SELECT id FROM applications WHERE job_id = ?", (job_id,))["id"]
    writer.draft(app_id)
    tracker.add_event(app_id, "applied")
    return doc_id, job_id, app_id


def test_every_page_renders(fake):
    doc_id, job_id, app_id = _seed()
    company_id = jobs.get(job_id)["company_id"]
    c = TestClient(app)
    pages = ["/", "/jobs", "/jobs?view=all&sort=deadline", "/jobs?view=filtered", f"/jobs/{job_id}",
             "/tracker", "/companies", "/companies?show=all", f"/companies/{company_id}", "/insights", "/settings",
             "/tasks", "/tasks/indicator", f"/documents/{doc_id}", "/history", "/history?show=deleted"]
    pages += [f"/profile?tab={t}" for t in ("about", "documents", "facts", "style")]
    pages += [f"/applications/{app_id}?tab={t}" for t in ("letter", "cv", "check", "voice", "send", "timeline", "interview", "history")]
    for url in pages:
        r = c.get(url)
        assert r.status_code == 200, f"{url} -> {r.status_code}\n{r.text[:2000]}"
    r = c.get(f"/applications/{app_id}?tab=check")
    assert 'claim-unsupported' in r.text, "unsupported claims are highlighted in the letter"


def test_forms_and_exports(fake):
    doc_id, job_id, app_id = _seed()
    c = TestClient(app)
    r = c.post("/profile/about", data={"name": "Sara Lund", "headline": "PO", "mode_remote": "1"}, follow_redirects=False)
    assert r.status_code == 303
    assert c.get("/profile?tab=about").text.count('value="PO"') == 1
    r = c.post(f"/applications/{app_id}/save", data={"subject": "S", "letter": "Kære Mette\n\nNy tekst her med mange ord."}, follow_redirects=False)
    assert r.status_code == 303 and db.q1("SELECT letter FROM applications WHERE id = ?", (app_id,))["letter"].startswith("Kære Mette")
    for name in ("letter.pdf", "cv.pdf", "letter.docx", "cv.docx"):
        r = c.get(f"/applications/{app_id}/export/{name}")
        assert r.status_code == 200 and len(r.content) > 1000, name
    r = c.post("/jobs/add", data={"url": "", "text": JOB_TEXT + " extra"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/jobs/")
    r = c.post(f"/applications/{app_id}/event", data={"type": "interview_invite", "date": "2026-11-01", "summary": "Call"}, follow_redirects=False)
    assert r.status_code == 303 and tracker.app_with_job(app_id)["status"] == "interview"
    r = c.post("/facts/add", data={"category": "skill", "title": "Python"}, follow_redirects=False)
    assert r.status_code == 303 and db.q1("SELECT * FROM facts WHERE title = 'Python'")["verified"] == 1
    r = c.get("/settings/backup")
    assert r.status_code == 200 and r.content[:2] == b"PK"


def test_interview_notes_can_be_changed_and_changed_back(fake):
    from career_agent import tasks

    _, _, app_id = _seed()
    c = TestClient(app)
    writer.interview_prep(app_id)
    first = db.q1("SELECT interview_prep FROM applications WHERE id = ?", (app_id,))["interview_prep"]
    assert "Ask for changes" in c.get(f"/applications/{app_id}?tab=interview").text

    r = c.post(f"/applications/{app_id}/prep", data={"revise": "1", "instructions": ""}, follow_redirects=False)
    assert r.status_code == 303 and not db.q1("SELECT 1 FROM tasks WHERE kind = 'interview_prep'"), "nothing asked, nothing queued"
    r = c.post(f"/applications/{app_id}/prep", data={"revise": "1", "instructions": "Drop the pitch."}, follow_redirects=False)
    assert r.status_code == 303
    fake.calls.clear()
    tasks.run_task(db.q1("SELECT * FROM tasks WHERE kind = 'interview_prep' AND status = 'queued'"))
    user = fake.calls[-1][1]
    assert "Drop the pitch." in user and first in user, "the model sees your request and the notes it changes"

    db.update("applications", app_id, {"interview_prep": "Changed notes."})  # what the change made
    page = c.get(f"/applications/{app_id}?tab=interview").text
    assert "Drop the pitch." in page and "Back to the previous notes" in page
    c.post(f"/applications/{app_id}/prep-swap")
    assert db.q1("SELECT interview_prep FROM applications WHERE id = ?", (app_id,))["interview_prep"] == first
    assert "Use the changed notes" in c.get(f"/applications/{app_id}?tab=interview").text
    c.post(f"/applications/{app_id}/prep-swap")
    assert db.q1("SELECT interview_prep FROM applications WHERE id = ?", (app_id,))["interview_prep"] == "Changed notes."


def test_model_markdown_shows_lists_under_a_line_and_every_citation():
    from career_agent.web.helpers import md

    out = str(md("**Why us?**\n- Point one [#27, #57]\n- Point two [#3]\n\n1. First\n2. Second"))
    assert "<li>Point one" in out and "- Point" not in out, "bullets straight under a bold line are a list"
    assert out.count('class="fact-ref"') == 3 and "#fact-57" in out
    assert out.count("<li>") == 4 and "<script>" not in str(md("<script>x</script>"))


def test_security_guards(fake):
    c = TestClient(app)
    assert c.get("/", headers={"host": "evil.example.com"}).status_code == 403
    r = c.post("/profile/about", data={"name": "x"}, headers={"origin": "https://evil.example.com"})
    assert r.status_code == 403


def test_not_for_me_on_a_draft_removes_it_and_offers_undo(fake):
    job = db.insert("jobs", {"url": "https://x.example/1", "title": "Product Owner", "company_name": "FinPay",
                             "status": "shortlisted", "parse_status": "parsed", "created_at": db.now()})
    app_id = db.insert("applications", {"job_id": job, "status": "draft", "created_at": db.now(), "updated_at": db.now()})
    c = TestClient(app)
    for url in ("/tracker", f"/applications/{app_id}", "/jobs?view=applying", f"/jobs/{job}"):
        assert "removes your draft" in c.get(url).text or "remove your draft" in c.get(url).text, url
    r = c.post(f"/jobs/{job}/status", data={"status": "dismissed", "next": "/tracker"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/tracker?") and "undo=" in r.headers["location"]
    assert "your draft was removed" in r.headers["location"].replace("+", " ").replace("%20", " ")
    assert not db.q1("SELECT 1 FROM applications WHERE id = ?", (app_id,)) and jobs.get(job)["status"] == "dismissed"
    assert c.get("/tracker").status_code == 200
    op = r.headers["location"].split("undo=")[1].split("&")[0].split("#")[0]
    c.post(f"/history/{op}/undo")
    assert db.q1("SELECT status FROM applications WHERE id = ?", (app_id,))["status"] == "draft"
    assert jobs.get(job)["status"] == "shortlisted"


def test_jobs_the_app_could_not_read_say_so_and_point_to_the_paste_box(fake):
    def job(n, **kw):
        return db.insert("jobs", {"url": f"https://x.example/{n}", "title": f"Job {n}", "company_name": "FinPay",
                                  "status": "new", "created_at": db.now(), **kw})
    locked = job(1, parse_status="skipped", link_locked=1, notes="Collected from Jobnet. The site behind the link doesn't let the app open it.")
    broken = job(2, parse_status="error", parse_error="This page doesn't look like a single job ad. Open the specific ad, or paste its text.")
    busy = job(3, parse_status="error", parse_error="The model is overloaded right now.")  # tried again by itself
    job(4, parse_status="skipped", status="filtered", notes="Filtered out by quick screening.")  # set aside: not yours to fix
    job(5, parse_status="error", parse_error="This page doesn't look like a single job ad.", fit_score=40)  # read before
    assert [j["id"] for j in jobs.needing_text()] == [broken, locked]
    c = TestClient(app)
    inbox = c.get("/jobs").text
    assert "2 jobs the app couldn't read." in inbox and 'href="/jobs?view=needs-text"' in inbox
    assert inbox.count(">needs the ad text</a>") == 2 and f'href="/jobs/{locked}#paste"' in inbox
    assert f'let the app open it. <a href="/jobs/{locked}#paste">Paste it' in inbox and "couldn't read, trying again" in inbox
    only = c.get("/jobs?view=needs-text").text
    assert "Job 1" in only and "Job 2" in only and "Job 3" not in only and "Job 4" not in only and "Job 5" not in only
    assert "2 jobs the app couldn't read." not in only, "no notice on the list itself"
    assert 'id="paste"' in c.get(f"/jobs/{locked}").text and 'id="paste"' in c.get(f"/jobs/{broken}").text
    assert "job</span>" not in c.get("/").text and "jobs the app couldn't read: paste the ad text" in c.get("/").text
    for j in (locked, broken):
        db.update("jobs", j, {"parse_status": "parsed"})
    assert "Needs the ad text" not in c.get("/jobs").text, "the tab goes away when there's nothing to paste"


def test_the_inbox_shows_job_ads_open_applications_or_both_and_remembers_it(fake):
    def job(title):
        return db.insert("jobs", {"url": f"https://x.example/{title}", "title": title, "company_name": "FinPay",
                                  "status": "new", "parse_status": "parsed", "created_at": db.now()})
    job("Product Owner"), job("Data Engineer"), job("Søg uopfordret i produktionen i Horsens")
    c = TestClient(app)
    page = c.get("/jobs").text
    assert all(t in page for t in ("Product Owner", "Data Engineer", "Søg uopfordret")), "both by default"
    assert 'value="both" aria-pressed="true"' in page and 'Open applications <span class="count">1</span>' in page

    r = c.post("/jobs/inbox-shows", data={"shows": "open", "sort": "newest", "q": "Horsens"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/jobs?view=inbox&sort=newest&q=Horsens"
    page = c.get("/jobs").text  # remembered on the next visit, with no parameter
    assert "Søg uopfordret" in page and "Product Owner" not in page and "Data Engineer" not in page
    assert 'Inbox<span class="count">1</span>' in page, "the tab counts what the list shows"

    c.post("/jobs/inbox-shows", data={"shows": "ads"})
    page = c.get("/jobs").text
    assert "Product Owner" in page and "Data Engineer" in page and "Søg uopfordret" not in page
    assert 'Inbox<span class="count">2</span>' in page
    assert "Søg uopfordret" in c.get("/jobs?view=all").text, "only the inbox is filtered"
    assert "No job ads in your inbox match your search." in c.get("/jobs?q=Horsens").text

    c.post("/jobs/inbox-shows", data={"shows": "nonsense"})
    assert 'value="ads" aria-pressed="true"' in c.get("/jobs").text, "an unknown choice changes nothing"


def test_an_employer_goes_by_one_name_in_the_lists(fake):
    from career_agent import companies

    assert companies.best_name(["Netcompany A/S", "Netcompany", "Netcompany"], "Netcompany A/S") == "Netcompany"
    assert companies.best_name(["DANFOSS A/S", "DANFOSS A/S", "Danfoss"], "DANFOSS A/S") == "Danfoss", "not in capitals"
    assert companies.best_name(["KMD A/S", "KMD"], "KMD A/S") == "KMD", "unless every ad writes it so"
    assert companies.best_name(["Eficode A/S", "Eficode"], "Eficode A/S") == "Eficode"
    assert companies.best_name(["JN DATA", "JN Data"], "JN DATA") == "JN Data"
    assert companies.best_name(["Lunar", "Lunar ApS", "Lunar ApS"], "Lunar") == "Lunar"
    assert companies.best_name([], "Kamstrup A/S") == "Kamstrup", "no ads yet: its own name, plain"
    assert companies.best_name(["VELUX A/S"] * 3 + ["VELUX Group"], "VELUX Group") == "VELUX", "capitals only choose a form"
    assert companies.best_name(["netIP", "netIP", "NetIP"], "NetIP") == "NetIP", "a tie keeps the name it has"
    assert companies.plain_name("erwin andersen a/s (rekrutterer for anonym virksomhed)") == \
        "erwin andersen a/s (rekrutterer for anonym virksomhed)", "there the recruiter comes first"
    assert companies.plain_name("LEGO Group (1001 LEGO System A/S)") == "LEGO Group (1001 LEGO System A/S)", "only at the end"
    assert companies.plain_name("NRGI (via MOMENT A/S)") == "NRGI", "a recruiter in brackets isn't the employer"
    assert companies.plain_name("A/S") == "A/S" and companies.plain_name("Terma, A/S") == "Terma"
    assert companies.plain_name("OK a.m.b.a.") == "OK" and companies.plain_name("Lidl Danmark K/S") == "Lidl Danmark"

    cid = companies.upsert("Netcompany A/S")
    assert companies.upsert("Netcompany") == cid

    def job(n, spelling):
        return db.insert("jobs", {"url": f"https://x.example/{n}", "title": f"Udvikler {n}", "company_name": spelling,
                                  "company_id": cid, "status": "new", "parse_status": "parsed", "fit_score": 80,
                                  "created_at": db.now()})
    first = job(1, "Netcompany A/S")
    job(2, "Netcompany"), job(3, "Netcompany")
    companies.settle_name(cid)
    assert db.q1("SELECT name FROM companies WHERE id = ?", (cid,))["name"] == "Netcompany"
    db.insert("companies", {"name": "SYSTEMATIC", "created_at": db.now()})  # two rows for one employer, from before
    taken = db.insert("companies", {"name": "Systematic A/S", "created_at": db.now()})
    companies.settle_name(taken)  # "Systematic" is taken (names are unique whatever their capitals): no crash
    assert db.q1("SELECT name FROM companies WHERE id = ?", (taken,))["name"] == "Systematic A/S"
    db.insert("applications", {"job_id": first, "status": "draft", "created_at": db.now(), "updated_at": db.now()})
    db.insert("jobs", {"url": "https://x.example/4", "title": "Udvikler 4", "company_name": "Netcompany A/S",
                       "status": "new", "parse_status": "skipped", "created_at": db.now()})  # not read: no company yet
    c = TestClient(app)
    for url in ("/jobs", "/jobs?view=all", "/jobs?view=applying", "/", "/tracker", "/companies?show=all"):
        page = c.get(url).text
        assert "Netcompany" in page and "Netcompany A/S" not in page, url
    assert "Udvikler 1" in c.get("/jobs?view=all&q=Netcompany").text
    assert "Netcompany A/S" in c.get(f"/jobs/{first}").text, "the job itself keeps the ad's spelling"


def test_a_sent_application_and_its_job_cannot_be_removed(fake):
    _, job_id, app_id = _seed()
    c = TestClient(app)
    note = tracker.KEPT_NOTE.replace("'", "&#39;")
    page = c.get(f"/jobs/{job_id}").text
    assert f'aria-disabled="true" title="{note}">Delete job</button>' in page
    assert f'aria-disabled="true" title="{note}">Not for me</button>' in page
    assert f'action="/jobs/{job_id}/delete"' not in page
    assert f'aria-label="Not for me">✕</button>' in c.get("/jobs?view=all").text
    assert f'title="{note}">Delete application</button>' in c.get(f"/applications/{app_id}?tab=history").text

    r = c.post(f"/jobs/{job_id}/delete", follow_redirects=False)
    assert r.status_code == 303 and "err=" in r.headers["location"] and jobs.get(job_id)
    c.post(f"/jobs/{job_id}/status", data={"status": "dismissed"}, follow_redirects=False)
    assert jobs.get(job_id)["status"] != "dismissed"
    c.post(f"/applications/{app_id}/delete", follow_redirects=False)
    assert db.q1("SELECT 1 FROM applications WHERE id = ?", (app_id,)), "the guard is on the server too"

    for e in tracker.timeline(app_id):
        tracker.delete_event(app_id, e["id"])
    assert f'action="/applications/{app_id}/delete"' in c.get(f"/applications/{app_id}?tab=history").text
    c.post(f"/applications/{app_id}/delete", follow_redirects=False)
    assert not db.q1("SELECT 1 FROM applications WHERE id = ?", (app_id,)), "back to a draft: it can go"


def test_unread_jobs_you_left_alone_for_3_months_are_set_aside(fake):
    # Asked 2026-12-07: "if i have not done anything about them for 3 months can we just have it removed"
    from career_agent import history

    src = db.insert("sources", {"name": "Jobnet", "kind": "collect", "url": "https://jobnet.example", "created_at": db.now()})
    old = db.days_ago(100)

    def job(n, **kw):
        return db.insert("jobs", {"url": f"https://x.example/{n}", "title": f"Job {n}", "company_name": "FinPay",
                                  "status": "new", "parse_status": "error", "source_id": src, "created_at": old,
                                  "parse_error": "No text found on the page (it may need JavaScript). Paste the ad text "
                                  "instead.", **kw})
    stale, closed = job(1), job(2, deadline="2026-01-01")  # closed: already off the list, set aside all the same
    fresh, kept, yours = job(3, created_at=db.now()), job(4, keep=1), job(5, source_id=None)
    busy = job(6, parse_error="The model is overloaded right now.")  # tried again by itself, not waiting for you
    applied, touched = job(7), job(8)
    db.insert("applications", {"job_id": applied, "status": "drafting", "created_at": db.now()})
    with history.op("POST /jobs/8/notes", source="you"):
        db.update("jobs", touched, {"notes": "Ask about it at the fair"})
    with history.op("Housekeeping") as o:
        assert jobs.set_aside_unread() == 2
    status = {r["id"]: (r["status"], r["notes"]) for r in db.q("SELECT id, status, notes FROM jobs")}
    assert status[stale] == status[closed] == ("filtered", jobs.UNREAD_NOTE)
    assert all(status[j][0] == "new" for j in (fresh, kept, yours, busy, applied, touched))
    assert stale not in [j["id"] for j in jobs.needing_text()]
    history.undo(o.id)
    assert db.q1("SELECT status FROM jobs WHERE id = ?", (stale,))["status"] == "new", "History brings it back"
