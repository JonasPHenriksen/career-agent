"""Attachments: diplomas and references you send along, kept as uploaded and offered on each application's Send step."""
from __future__ import annotations

from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfReader, PdfWriter

from career_agent import attachments, db, history
from career_agent.web.app import app

from .test_web import _seed


def _pdf(pages: int = 1, user_password: str | None = None) -> bytes:
    w = PdfWriter()
    for _ in range(pages):
        w.add_blank_page(width=595, height=842)
    if user_password is not None:  # "" = protected against changes but opens without a password, like signed diplomas
        w.encrypt(user_password=user_password, owner_password="owner", algorithm="AES-256")
    buf = BytesIO()
    w.write(buf)
    return buf.getvalue()


def _png(w: int = 400, h: int = 300) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (w, h), (200, 30, 30)).save(buf, "PNG")
    return buf.getvalue()


def _application(language: str) -> int:
    _, _, app_id = _seed()
    db.update("applications", app_id, {"language": language})
    return app_id


def test_only_files_it_can_put_in_a_pdf_are_kept(fake):
    with pytest.raises(attachments.AttachmentError, match="Word"):
        attachments.add("Eksamensbevis.docx", b"PK\x03\x04")
    with pytest.raises(attachments.AttachmentError, match="PDF"):
        attachments.add("broken.pdf", b"%PDF-1.7 not really")
    with pytest.raises(attachments.AttachmentError, match="password"):
        attachments.add("locked.pdf", _pdf(user_password="secret"))
    with pytest.raises(attachments.AttachmentError, match="empty"):
        attachments.add("empty.png", b"")
    att_id, created = attachments.add("PB_Diplomingeniør.pdf", _pdf())
    assert created and attachments.get(att_id)["title"] == "PB Diplomingeniør"
    assert attachments.path(attachments.get(att_id)).read_bytes() == _pdf(), "kept exactly as uploaded"
    assert attachments.add("copy.pdf", _pdf()) == (att_id, False), "the same file twice is one attachment"
    signed, created = attachments.add("signed.pdf", _pdf(user_password=""))
    assert created, "a PDF that only restricts changes (as signed diplomas do) opens without a password"


def test_each_letter_gets_the_attachments_in_its_language(fake):
    da, _ = attachments.add("Eksamensbevis.pdf", _pdf())
    en, _ = attachments.add("Diploma ENG.pdf", _pdf(2))
    ref, _ = attachments.add("Reference.png", _png())
    attachments.edit(da, "Eksamensbevis", "da")
    attachments.edit(en, "Diploma", "en")
    assert [r["id"] for r in attachments.for_letter("da")] == [da, ref]
    assert [r["id"] for r in attachments.for_letter("en")] == [en, ref]
    assert [r["id"] for r in attachments.for_letter("de")] == [en, ref], "any other language gets the English ones"
    attachments.move_up(ref)
    assert [r["id"] for r in attachments.for_letter("en")] == [ref, en], "the order you set is the PDF's order"


def test_the_combined_pdf_has_every_page_and_a_bookmark_for_each(fake):
    a, _ = attachments.add("Diploma.pdf", _pdf(2))
    b, _ = attachments.add("Signed.pdf", _pdf(1, user_password=""))
    c, _ = attachments.add("Card from Jens.png", _png(1200, 1600))
    reader = PdfReader(BytesIO(attachments.combined_pdf(attachments.items())))
    assert len(reader.pages) == 4 and not reader.is_encrypted
    assert [o.title for o in reader.outline] == ["Diploma", "Signed", "Card from Jens"]
    width, height = (float(x) for x in reader.pages[3].mediabox[2:])
    assert round(width) == 595 and round(height) == 842, "a photo becomes an A4 page"


def test_the_send_step_offers_them_next_to_the_letter_and_cv(fake):
    app_id = _application("da")
    c = TestClient(app)
    page = c.get(f"/applications/{app_id}?tab=send").text
    assert "Add them once" in page and "export/attachments.pdf" not in page

    files = [("files", ("Eksamensbevis.pdf", _pdf(), "application/pdf")),
             ("files", ("Reference.png", _png(), "image/png")),
             ("files", ("notes.docx", b"PK", "application/octet-stream"))]
    r = c.post("/attachments/upload", files=files, follow_redirects=False)
    assert r.status_code == 303 and "Added+2+attachments" in r.headers["location"] and "notes.docx" in r.headers["location"]
    assert "Eksamensbevis" in c.get("/profile?tab=documents").text

    page = c.get(f"/applications/{app_id}?tab=send").text
    assert f"/applications/{app_id}/export/attachments.pdf" in page and ">Attachments PDF<" in page
    r = c.get(f"/applications/{app_id}/export/attachments.pdf")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert "Sara_Lund_Bilag" in r.headers["content-disposition"], "named like the letter and CV, in the letter's language"
    assert len(PdfReader(BytesIO(r.content)).pages) == 2

    first = attachments.items()[0]
    r = c.get(f"/attachments/{first['id']}/file")
    assert r.content == _pdf() and "Sara_Lund_Eksamensbevis.pdf" in r.headers["content-disposition"]

    r = c.post(f"/attachments/{first['id']}", data={"title": "Diploma", "language": "en"}, follow_redirects=False)
    assert r.status_code == 303 and attachments.get(first["id"])["language"] == "en"
    page = c.get(f"/applications/{app_id}?tab=send").text
    assert "Diploma</a>" not in page and "Reference</a>" in page, "an English-only file isn't offered with a Danish letter"


def test_a_removed_attachment_comes_back_with_undo(fake):
    att_id, _ = attachments.add("Eksamensbevis.pdf", _pdf())
    c = TestClient(app)
    r = c.post(f"/attachments/{att_id}/delete", follow_redirects=False)
    assert r.status_code == 303 and attachments.get(att_id) is None
    op_id = int(r.headers["location"].split("undo=")[1].split("&")[0].split("#")[0])
    history.undo(op_id)
    row = attachments.get(att_id)
    assert row and attachments.path(row).read_bytes() == _pdf(), "the file stayed, so the restored one still opens"
