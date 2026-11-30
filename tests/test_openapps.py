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
