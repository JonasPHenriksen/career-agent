"""Open applications: employers near home, why they're recommended, and the model only on a click."""
from __future__ import annotations

from fastapi.testclient import TestClient

from career_agent import companies, db, jobs, openapps, settings
from career_agent.web.app import app


def _ad(company, title, location, score=None, description="Vi søger en kollega.", **extra):
    cid = companies.upsert(company)
    db.insert("jobs", {"url": f"https://e.example/{company}/{title}".replace(" ", "-"), "title": title, "company_name": company,
                       "company_id": cid, "location": location, "fit_score": score, "status": "new", "parse_status": "parsed",
                       "description": description, "created_at": db.now(), **extra})
    return cid


def test_employers_near_home_come_with_their_reasons_best_first(fake):
    settings.update("profile", {"city": "Horsens"})
    near = _ad("Havbro", "IT-supporter", "Horsens", 62, description="Vi bruger Dynamics 365 Business Central.",
               contact_name="Mette Holm")
    _ad("Havbro", "Lagerarbejder", "Horsens", 20)
    quiet = _ad("Nordvik", "Lagerarbejder", "Horsens", 15)
    far = _ad("Brinkholm", "Udvikler", "Skanderborg", 80)
    _ad("Randstad Danmark", "Developer", "Horsens", 70)
    found = openapps.employers(openapps.KM_NEAR)
    assert [e["id"] for e in found] == [near, quiet], "Skanderborg is beyond 10 km; an agency is no employer"
    first = found[0]
    assert "1 of its ads fitted you at 50+ (best 62: IT-supporter)" in first["reasons"][0]
    assert any("Dynamics 365" in r for r in first["reasons"]) and first["contact"] == "Mette Holm"
    assert far in [e["id"] for e in openapps.employers(openapps.KM_WIDE)]
    openapps.hide(quiet)
    assert [e["id"] for e in openapps.employers(openapps.KM_NEAR)] == [near]
    assert [e["id"] for e in openapps.employers(openapps.KM_WIDE, hidden=True)] == [quiet]


def test_how_well_could_i_fit_asks_the_model_only_on_a_click_and_keeps_the_answer(fake):
    settings.update("profile", {"city": "Horsens"})
    db.insert("facts", {"category": "skill", "title": "Scrum", "created_at": db.now()})
    cid = _ad("Havbro", "ERP-udvikler", "Horsens", 66)
    assert openapps.employers()[0]["fit"] is None and not fake.calls, "the list costs nothing"
    fake.answer = lambda s, u, schema: {"score": 72, "verdict": "good", "summary": "You'd fit their ERP team.",
                                        "roles": ["ERP-udvikler"], "angle": "Your D365 work.", "contact": "HR",
                                        "concerns": []} if schema is openapps.FIT_SCHEMA else None
    c = TestClient(app)
    c.post(f"/open/{cid}/fit", follow_redirects=False)
    assert db.q1("SELECT 1 FROM tasks WHERE kind = 'employer_fit'")
    assert openapps.fit(cid) == {"score": 72, "verdict": "good"}
    system, user, _ = next(call for call in fake.calls if call[2] is openapps.FIT_SCHEMA)
    assert "ERP-udvikler" in user and "City:" not in system, "the employer's roles, never where it is"
    page = c.get("/open").text
    assert "Fit 72" in page and "Your D365 work." in page and "Draft an open application" in page


def test_drafting_an_open_application_happens_only_on_a_click_and_once(fake):
    settings.update("profile", {"city": "Horsens"})
    cid = _ad("Havbro", "ERP-udvikler", "Horsens", 66)
    calls = len(fake.calls)
    app_id = openapps.draft(cid)
    job = db.q1("SELECT j.* FROM jobs j JOIN applications a ON a.job_id = j.id WHERE a.id = ?", (app_id,))
    assert job["title"] == "Uopfordret ansøgning – Havbro" and "OPEN APPLICATION: there is no job ad" in job["description"]
    assert db.q1("SELECT instructions FROM applications WHERE id = ?", (app_id,))["instructions"].startswith("This is an open application")
    assert db.q1("SELECT 1 FROM tasks WHERE kind = 'draft_application'") and len(fake.calls) == calls, "queued, not run here"
    assert openapps.draft(cid) == app_id, "one open application per employer"
    assert "ERP-udvikler" not in [e["name"] for e in openapps.employers()] and jobs.get(job["id"])


def test_an_employers_own_open_application_post_goes_into_the_fit_check_and_the_letter(fake, monkeypatch):
    """2026-12-08: such posts are set aside from the job list, and used here with the rest known about the employer."""
    from career_agent import fetch

    settings.update("profile", {"city": "Horsens"})
    cid = _ad("Havbro", "ERP-udvikler", "Horsens", 66)
    _ad("Havbro", "Søg uopfordret", "Horsens", status="filtered", description="Søg uopfordret hos Havbro.",
        contact_email="job@havbro.example", apply_method="email")
    read = []

    class Read:
        text = "Vi hører gerne fra udviklere. Skriv kort, hvad du kan, og send CV til Mette Holm. " * 10

    monkeypatch.setattr(fetch, "read_ad", lambda url: read.append(url) or Read())
    block = openapps.employer_block(cid)
    advertised, posts = block.split("Its own posts inviting open applications")
    assert "ERP-udvikler" in advertised and "Søg uopfordret" not in advertised, "a post isn't a job it advertised"
    assert "Søg uopfordret hos Havbro." in posts and not read, "listing the employer reads no page"

    app_id = openapps.draft(cid)
    assert read == ["https://e.example/Havbro/Søg-uopfordret"], "a post the app never read is read when you draft"
    job = db.q1("SELECT j.* FROM jobs j JOIN applications a ON a.job_id = j.id WHERE a.id = ?", (app_id,))
    assert "send CV til Mette Holm" in job["description"] and job["contact_email"] == "job@havbro.example"
    assert job["apply_url"] == "https://e.example/Havbro/Søg-uopfordret" and job["apply_method"] == "email"
    assert "follow what it asks" in db.q1("SELECT instructions FROM applications WHERE id = ?", (app_id,))["instructions"]
    openapps.refresh_posts(cid)
    assert len(read) == 1, "read once: its whole text is kept"


def test_every_employer_ever_seen_near_home_is_listed_not_just_this_half_year(fake):
    settings.update("profile", {"city": "Horsens"})
    old = _ad("Havbro", "Udvikler", "Horsens", 70)
    db.ex("UPDATE jobs SET created_at = ? WHERE company_id = ?", (db.days_ago(400), old))
    known = companies.upsert("Nordvik", location="Hedensted")  # met once, its ad since gone from the database
    found = {e["id"]: e for e in openapps.employers(openapps.KM_WIDE)}
    assert old in found and found[old]["last_ad"] == db.days_ago(400)[:10] and found[old]["n_recent"] == 0
    assert known in found and found[known]["n_ads"] == 0
    assert "Jobs it advertised earlier:" in openapps.employer_block(old), "older ads still tell the model what it hires for"
    page = TestClient(app).get("/open?km=25").text
    assert "no ads seen" in page and f"the last {db.days_ago(400)[:10]}" in page


def test_an_employer_you_add_by_hand_is_listed_and_its_career_page_checked_daily_if_allowed(fake, monkeypatch):
    from career_agent import robots

    settings.update("profile", {"city": "Horsens"})
    monkeypatch.setattr(robots, "allowed", lambda url: "closed" not in url)
    c = TestClient(app)
    r = c.post("/open/add", data={"name": "Havbro", "town": "8700 Horsens", "url": "havbro.example/job",
                                  "note": "Laver styringer til vindmøller", "daily": "1"}, follow_redirects=False)
    assert "km=10" in r.headers["location"]
    e = openapps.employers()[0]
    assert e["name"] == "Havbro" and e["reasons"][0] == "added by you: Laver styringer til vindmøller"
    src = db.q1("SELECT * FROM sources WHERE kind = 'career'")
    assert src["url"] == "https://havbro.example/job" and src["interval_minutes"] == 1440 and src["enabled"]
    assert "Laver styringer til vindmøller" in openapps.employer_block(e["id"]), "the note helps the fit check"

    out = openapps.add("Brinkholm", "Aarhus", url="https://closed.example/jobs", daily=True)
    assert out["source"] is None and "robots" in out["why_not"]
    assert out["id"] in [x["id"] for x in openapps.employers(openapps.KM_WIDE)], "added yourself: shown however far"
    assert out["id"] not in [x["id"] for x in openapps.employers(openapps.KM_NEAR)]

    for bad in ({"name": "Nordvik", "town": "Atlantis"}, {"name": "", "town": "Horsens"}):
        try:
            openapps.add(**bad)
            raise AssertionError(f"{bad} must be refused")
        except ValueError:
            pass
    blocked = companies.upsert("Kragelund")
    db.update("companies", blocked, {"blocked": 1})
    r = c.post("/open/add", data={"name": "Kragelund", "town": "Horsens"}, follow_redirects=False)
    assert "err=" in r.headers["location"] and not db.q1("SELECT 1 FROM open_targets WHERE company_id = ?", (blocked,))
