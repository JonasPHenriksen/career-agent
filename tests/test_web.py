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
    r = c.post(f"/applications/{app_id}/prep", data={}, follow_redirects=False)
    rnd = tracker.rounds(app_id)
    assert len(rnd) == 1 and rnd[0]["name"] == "First interview", "the first notes start the first round"
    assert f"round={rnd[0]['id']}" in r.headers["location"]
    tasks.run_task(db.q1("SELECT * FROM tasks WHERE kind = 'interview_prep' AND status = 'queued'"))
    prep = lambda: tracker.rounds(app_id)[0]["prep"]  # noqa: E731
    first = prep()
    page = c.get(f"/applications/{app_id}?tab=interview").text
    assert "Ask for changes" in page and "Prepared by" in page

    r = c.post(f"/applications/{app_id}/prep", data={"revise": "1", "instructions": ""}, follow_redirects=False)
    assert r.status_code == 303 and not db.q1("SELECT 1 FROM tasks WHERE kind = 'interview_prep' AND status = 'queued'"), "nothing asked, nothing queued"
    r = c.post(f"/applications/{app_id}/prep", data={"revise": "1", "instructions": "Drop the pitch.", "round_id": rnd[0]["id"]},
               follow_redirects=False)
    assert r.status_code == 303
    fake.calls.clear()
    tasks.run_task(db.q1("SELECT * FROM tasks WHERE kind = 'interview_prep' AND status = 'queued'"))
    user = fake.calls[-1][1]
    assert "Drop the pitch." in user and first in user, "the model sees your request and the notes it changes"

    db.update("interview_rounds", rnd[0]["id"], {"prep": "Changed notes."})  # what the change made
    page = c.get(f"/applications/{app_id}?tab=interview").text
    assert "Drop the pitch." in page and "Back to the previous notes" in page
    c.post(f"/applications/{app_id}/prep-swap", data={"round_id": rnd[0]["id"]})
    assert prep() == first
    assert "Use the changed notes" in c.get(f"/applications/{app_id}?tab=interview").text
    c.post(f"/applications/{app_id}/prep-swap", data={"round_id": rnd[0]["id"]})
    assert prep() == "Changed notes."


def test_interview_notes_can_be_edited_in_the_text(fake):
    import html

    _, _, app_id = _seed()
    c = TestClient(app)
    writer.interview_prep(app_id)
    rnd = tracker.rounds(app_id)[0]
    rid, first, made = rnd["id"], rnd["prep"], rnd["made"]
    url = f"/applications/{app_id}?tab=interview&round={rid}"
    notes_url = f"/applications/{app_id}/rounds/{rid}/notes"
    assert "Edit the text" in c.get(url).text
    page = c.get(url + "&edit=1").text
    assert 'name="prep"' in page and "Save edits" in page and first in html.unescape(page), "the editor holds the notes"
    assert "Edit the text" not in page

    r = c.post(notes_url, data={"prep": first + "\r\n- Bring the case on paper.\r\n"}, follow_redirects=False)
    assert r.status_code == 303 and "edits are saved" in r.headers["location"].replace("+", " ")
    rnd = tracker.get_round(app_id, rid)
    assert rnd["prep"] == first + "\n- Bring the case on paper." and rnd["made"] == made
    page = c.get(url).text
    assert "You edited the text" in page and "Bring the case on paper." in page and "Back to the previous notes" in page
    c.post(notes_url, data={"prep": rnd["prep"] + "\n- Arrive ten minutes early."})
    assert db.jload(tracker.get_round(app_id, rid)["prep_before"])["text"] == first, \
        "edits one after another keep the way back to the notes before you started"

    c.post(f"/applications/{app_id}/prep-swap", data={"round_id": rid})
    assert tracker.get_round(app_id, rid)["prep"] == first
    page = c.get(url).text
    assert "before your edits" in page and "Use your edited notes" in page
    c.post(f"/applications/{app_id}/prep-swap", data={"round_id": rid})
    edited = tracker.get_round(app_id, rid)["prep"]
    assert edited.endswith("- Arrive ten minutes early.")

    r = c.post(notes_url, data={"prep": "  \r\n "}, follow_redirects=False)
    assert "edit=1" in r.headers["location"] and tracker.get_round(app_id, rid)["prep"] == edited, "empty notes are refused"
    r = c.post(notes_url, data={"prep": edited}, follow_redirects=False)
    assert "Nothing changed" in r.headers["location"].replace("+", " ")
    assert c.post(f"/applications/{app_id}/rounds/{rid + 99}/notes", data={"prep": "x"}).status_code == 404


CASE = "Forbered en kort, mundtlig præsentation: kundeservice modtager B2B-ordrer som PDF i en mail og taster dem ind i D365."


def test_each_interview_round_gets_its_own_tab_and_notes(fake):
    _, _, app_id = _seed()
    c = TestClient(app)
    invite = {"type": "interview_invite", "summary": "Invitation."}
    fake.reply = {**invite, "new_round": True, "round_name": "Phone call", "interview_at": "2026-12-04 00:00"}
    tracker.classify_response(app_id, "Ring til mig fredag den 4. december.")
    fake.reply = {**invite, "new_round": False, "interview_at": "2026-12-04 14:00"}
    tracker.classify_response(app_id, "Vi bekræfter kl. 14.")
    rs = tracker.rounds(app_id)
    assert [(r["name"], r["at"]) for r in rs] == [("Phone call", "2026-12-04 14:00")], "a confirmation fills in its round"
    assert "arranged:\n- Phone call (2026-12-04)\n" in fake.calls[-1][1], "the reader knows the rounds already arranged"
    writer.interview_prep(app_id)
    first_notes = tracker.rounds(app_id)[0]["prep"]
    heading = "Your 60-second pitch"  # what the fake model's notes say
    assert heading in first_notes

    fake.reply = {**invite, "new_round": True, "round_name": "Second interview", "interview_at": "2026-12-17 10:30",
                  "assignment": CASE}
    tracker.classify_response(app_id, "Tak for en god første samtale. Vi inviterer til 2. samtale. " + CASE)
    fake.reply = {**invite, "new_round": False, "interview_at": "2026-12-17 00:00"}
    tracker.classify_response(app_id, "Mødeindkaldelse torsdag.")
    first, second = tracker.rounds(app_id)
    assert (second["name"], second["at"], second["assignment"]) == ("Second interview", "2026-12-17 10:30", CASE), \
        "a further round is a new one, with its case; a bare date never wipes its time"

    page = c.get(f"/applications/{app_id}?tab=interview").text
    assert "Phone call" in page and "Second interview" in page and CASE in page
    assert "Prepare me" in page and heading not in page, "the latest round shows first, before its notes exist"
    fake.calls.clear()
    writer.interview_prep(app_id, round_id=second["id"])
    user = fake.calls[-1][1]
    assert "THE INTERVIEW TO PREPARE FOR: Second interview, 2026-12-17 10:30" in user
    assert "## The case" in user and CASE in user, "the case gets a section of its own"
    assert "isn't their first interview" in user and first_notes in user.split("EARLIER ROUNDS:")[1], "it builds on the earlier notes"
    assert "Their message for the round to prepare" in user
    assert tracker.rounds(app_id)[0]["prep"] == first_notes, "each round keeps its own notes"
    assert heading in c.get(f"/applications/{app_id}?tab=interview&round={first['id']}").text

    fake.reply = {**invite, "new_round": True, "round_name": "Final interview"}
    tracker.classify_response(app_id, "Vi vil gerne se dig til en sidste samtale.")
    third = tracker.rounds(app_id)[-1]
    tracker.delete_event(app_id, third["event_id"])
    tracker.delete_event(app_id, second["event_id"])
    assert [r["name"] for r in tracker.rounds(app_id)] == ["Phone call", "Second interview"], \
        "a removed invitation takes its round along, unless the round has notes"
    today = c.get("/").text
    assert "Second interview Thu 17 Dec, 10:30" in today, "Today names the round to prepare for"


def test_interview_rounds_can_be_added_changed_and_removed(fake):
    _, _, app_id = _seed()
    c = TestClient(app)
    r = c.post(f"/applications/{app_id}/event", data={"type": "interview_invite", "date": "2026-12-04"}, follow_redirects=False)
    assert "its own tab" in r.headers["location"].replace("+", " ")
    r = c.post(f"/applications/{app_id}/rounds", follow_redirects=False)
    one, two = tracker.rounds(app_id)
    assert (one["name"], one["at"], two["name"]) == ("First interview", "2026-12-04", "Second interview")
    assert r.headers["location"].startswith(f"/applications/{app_id}?tab=interview&round={two['id']}")
    c.post(f"/applications/{app_id}/rounds/{two['id']}",
           data={"name": "Case interview", "date": "2026-12-17", "time": "12:30", "assignment": CASE})
    two = tracker.get_round(app_id, two["id"])
    assert (two["name"], two["at"], two["assignment"]) == ("Case interview", "2026-12-17 12:30", CASE)
    assert "Case interview<span" in c.get(f"/applications/{app_id}?tab=interview").text
    r = c.post(f"/applications/{app_id}/rounds/{two['id']}/delete", follow_redirects=False)
    assert r.status_code == 303 and [x["id"] for x in tracker.rounds(app_id)] == [one["id"]]
    assert c.post(f"/applications/{app_id}/rounds/{two['id']}/delete", follow_redirects=False).status_code == 404


def test_the_notes_so_far_become_the_first_interview_round(fake):
    """Yesterday's database kept one set of notes per application (migration 25, 2026-12-11)."""
    from career_agent import history

    _, _, app_id = _seed()
    conn = db.connect()
    conn.executescript("DROP TABLE interview_rounds; ALTER TABLE applications ADD COLUMN interview_prep TEXT;"
                       "ALTER TABLE applications ADD COLUMN prep_before TEXT; PRAGMA user_version = 24;")
    db.update("applications", app_id, {"interview_prep": "Old notes.", "prep_before": db.jdump({"text": "Older.", "at": db.now()})})
    history.attach(conn)
    db.init()
    (rnd,) = tracker.rounds(app_id)
    assert (rnd["prep"], db.jload(rnd["prep_before"])["text"]) == ("Old notes.", "Older.")
    assert "interview_prep" not in [r["name"] for r in db.q("PRAGMA table_info(applications)")]
    assert "Old notes." in TestClient(app).get(f"/applications/{app_id}?tab=interview").text


def test_interview_notes_see_the_invitation_and_keep_advice_as_advice(fake):
    _, _, app_id = _seed()
    tracker.add_event(app_id, "interview_invite", summary="Teams interview with the CIO and a project manager",
                      content="Dear Sara,\r\n\r\n \r\n\r\nFrom us, Mette Holm (CIO) and Pernille Nielsen (IT Project Manager) take part.")
    fake.calls.clear()
    writer.interview_prep(app_id)
    user = fake.calls[-1][1]
    assert "Pernille Nielsen (IT Project Manager)" in user, "the invitation's own text names everyone taking part"
    message = user.split("<message>")[1].split("</message>")[0]
    assert "Dear Sara,\nFrom us" in message, "the email's blank lines are squeezed out"
    assert "never write it as something the candidate already does" in user, "advice stays advice"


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


def test_the_inbox_has_no_open_applications_filter_and_counts_what_it_lists(fake):
    """Removed 2026-12-08: open applications live on the Open applications page, and an employer's post for them is
    set aside when read."""
    def job(title):
        return db.insert("jobs", {"url": f"https://x.example/{title}", "title": title, "company_name": "FinPay",
                                  "status": "new", "parse_status": "parsed", "created_at": db.now()})
    job("Product Owner"), job("Data Engineer")
    c = TestClient(app)
    page = c.get("/jobs").text
    assert "Product Owner" in page and "Data Engineer" in page and 'Inbox<span class="count">2</span>' in page
    assert "inbox-shows" not in page and "Open applications <span" not in page
    assert "No jobs in your inbox match your search." in c.get("/jobs?q=Horsens").text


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
