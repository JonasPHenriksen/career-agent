from __future__ import annotations

from career_agent import companies, db, history, openapps


def _job(n: int, company: str, cid: int) -> int:
    return db.insert("jobs", {"url": f"https://x.example/{n}", "title": f"Udvikler {n}", "company_name": company,
                              "company_id": cid, "status": "new", "parse_status": "parsed", "created_at": db.now()})


def test_one_employer_written_with_a_legal_ending_or_a_recruiter_is_one_company(fake):
    arla = companies.upsert("Arla Foods amba")
    assert companies.upsert("Arla Foods") == arla and companies.upsert("ARLA FOODS A.M.B.A.") == arla
    ao = companies.upsert("Brdr. A&O Johansen A/S")
    assert companies.upsert("Brdr. A&O Johansen A/S (via Krüger Search)") == ao
    assert companies.upsert("Bizbrains (rekrutteret af Skandinavisk Computer Rekruttering A/S)") != ao
    assert companies.upsert("Bizbrains") == companies.upsert("Bizbrains (rekrutteret af SCR)")
    assert companies.upsert("Arla") != arla, "a shorter name is not matched by itself: that takes a merge"


def test_merged_companies_become_one_and_every_name_still_finds_it(fake):
    lego = companies.upsert("LEGO Koncernen")
    other = companies.upsert("LEGO Group (1001 LEGO System A/S)")
    third = companies.upsert("1001 LEGO System A/S")
    assert len({lego, other, third}) == 3
    for n, (name, cid) in enumerate([("LEGO Koncernen", lego), ("LEGO Koncernen", lego),
                                     ("LEGO Group (1001 LEGO System A/S)", other), ("1001 LEGO System A/S", third)]):
        _job(n, name, cid)
    job = _job(9, "LEGO Group (1001 LEGO System A/S)", other)
    app_id = db.insert("applications", {"job_id": job, "status": "applied", "applied_at": db.now(),
                                        "created_at": db.now(), "updated_at": db.now()})
    db.insert("events", {"application_id": app_id, "company_id": other, "type": "applied", "occurred_at": db.now(),
                         "created_at": db.now()})
    db.update("companies", lego, {"notes": "Met them at a fair.", "size": "very_large", "size_by": "model"})
    db.update("companies", other, {"user_rating": 4, "website": "https://www.lego.com", "size": "large",
                                   "size_by": "you", "notes": "Slow to answer."})
    db.update("companies", third, {"blocked": 1})
    openapps.hide(third)

    with history.op("Duplicate companies merged") as o:
        companies.merge(lego, [other, third])
    assert not db.q("SELECT 1 FROM companies WHERE id IN (?, ?)", (other, third))
    assert {r["company_id"] for r in db.q("SELECT company_id FROM jobs")} == {lego}
    assert db.q1("SELECT company_id FROM events")["company_id"] == lego
    c = db.q1("SELECT * FROM companies WHERE id = ?", (lego,))
    assert c["name"] == "LEGO Koncernen", "the spelling its ads use most"
    assert c["notes"] == "Met them at a fair.\n\nSlow to answer." and c["user_rating"] == 4 and c["blocked"] == 1
    assert c["website"] == "https://www.lego.com" and (c["size"], c["size_by"]) == ("large", "you"), "your size wins"
    assert db.q1("SELECT status FROM open_targets WHERE company_id = ?", (lego,))["status"] == "hidden"
    assert companies.metrics(lego)["applications"] == 1 and companies.metrics(lego)["jobs_seen"] == 5
    for name in ("LEGO Group (1001 LEGO System A/S)", "1001 LEGO System A/S", "1001 LEGO System",
                 "LEGO Group (1001 LEGO System A/S) (via Moment)"):
        assert companies.upsert(name) == lego, name

    history.undo(o.id)
    assert db.q1("SELECT name FROM companies WHERE id = ?", (other,))["name"] == "LEGO Group (1001 LEGO System A/S)"
    assert db.q1("SELECT company_id FROM events")["company_id"] == other
    assert db.q1("SELECT notes FROM companies WHERE id = ?", (lego,))["notes"] == "Met them at a fair."
