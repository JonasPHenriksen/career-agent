"""Attachments: diplomas and references you send along, kept as uploaded, each its own button on the Send step."""
from __future__ import annotations

from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfWriter

from career_agent import attachments, db, history
from career_agent.web.app import app

from .test_web import _seed


def _pdf(pages: int = 1) -> bytes:
    w = PdfWriter()
    for _ in range(pages):
        w.add_blank_page(width=595, height=842)
    buf = BytesIO()
    w.write(buf)
    return buf.getvalue()


def _png() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (400, 300), (200, 30, 30)).save(buf, "PNG")
    return buf.getvalue()


def test_only_files_that_open_are_kept(fake):
    with pytest.raises(attachments.AttachmentError, match="Word"):
        attachments.add("Eksamensbevis.docx", b"PK\x03\x04")
    with pytest.raises(attachments.AttachmentError, match="PDF"):
        attachments.add("broken.pdf", b"%PDF-1.7 not really")
    with pytest.raises(attachments.AttachmentError, match="image"):
        attachments.add("photo.jpg", b"not a photo")
    with pytest.raises(attachments.AttachmentError, match="empty"):
        attachments.add("empty.png", b"")
    att_id, created = attachments.add("PB_Diplomingeniør.pdf", _pdf())
    assert created and attachments.get(att_id)["title"] == "PB Diplomingeniør"
    assert attachments.path(attachments.get(att_id)).read_bytes() == _pdf(), "kept exactly as uploaded"
    assert attachments.add("copy.pdf", _pdf()) == (att_id, False), "the same file twice is one attachment"


def test_each_attachment_is_its_own_button_on_the_send_step(fake):
    _, _, app_id = _seed()
    c = TestClient(app)
    page = c.get(f"/applications/{app_id}?tab=send").text
    assert "Add them once" in page and 'class="btn attachment"' not in page

    files = [("files", ("Diploma.pdf", _pdf(), "application/pdf")),
             ("files", ("Reference Trendhim.png", _png(), "image/png")),
             ("files", ("notes.docx", b"PK", "application/octet-stream"))]
    r = c.post("/attachments/upload", files=files, follow_redirects=False)
    assert r.status_code == 303 and "Added+2+attachments" in r.headers["location"] and "notes.docx" in r.headers["location"]
    assert "Reference Trendhim" in c.get("/profile?tab=documents").text

    diploma, reference = attachments.items()
    page = c.get(f"/applications/{app_id}?tab=send").text
    assert page.count('class="btn attachment"') == 2
    assert page.index(f"/attachments/{diploma['id']}/file") < page.index(f"/attachments/{reference['id']}/file")
    assert "export/attachments.pdf" not in page, "no combined PDF: one file per button"

    r = c.get(f"/attachments/{diploma['id']}/file")
    assert r.content == _pdf() and r.headers["content-type"] == "application/pdf"
    assert "Sara_Lund_Diploma.pdf" in r.headers["content-disposition"]
    r = c.get(f"/attachments/{reference['id']}/file")
    assert r.content == _png() and r.headers["content-type"] == "image/png", "a photo stays a photo"

    c.post(f"/attachments/{reference['id']}", data={"title": "Reference from Trendhim"})
    c.post(f"/attachments/{reference['id']}/up")
    page = c.get(f"/applications/{app_id}?tab=send").text
    assert "<span>Reference from Trendhim</span>" in page, "the name you give it is the button's"
    assert page.index(f"/attachments/{reference['id']}/file") < page.index(f"/attachments/{diploma['id']}/file")


def test_a_migration_can_drop_a_column_the_history_triggers_name(fake):
    """A live database's connection has History's triggers on before it migrates (attachments.language, 2026-12-07)."""
    conn = db.connect()
    conn.execute("ALTER TABLE attachments ADD COLUMN language TEXT NOT NULL DEFAULT ''")
    for col in ("interview_prep", "prep_before"):  # what migration 25 moves to interview_rounds, as it was then
        conn.execute(f"ALTER TABLE applications ADD COLUMN {col} TEXT")
    conn.execute("PRAGMA user_version = 23")
    history.attach(conn)  # as when the app starts on yesterday's database: the triggers name the column
    db.init()
    assert "language" not in [r["name"] for r in db.q("PRAGMA table_info(attachments)")]
    att_id, _ = attachments.add("Diploma.pdf", _pdf())
    assert db.q1("SELECT 1 FROM changes WHERE tbl = 'attachments' AND row_key = ?", (att_id,)), "and History records again"


def test_a_removed_attachment_comes_back_with_undo(fake):
    att_id, _ = attachments.add("Eksamensbevis.pdf", _pdf())
    c = TestClient(app)
    r = c.post(f"/attachments/{att_id}/delete", follow_redirects=False)
    assert r.status_code == 303 and attachments.get(att_id) is None
    op_id = int(r.headers["location"].split("undo=")[1].split("&")[0].split("#")[0])
    history.undo(op_id)
    row = attachments.get(att_id)
    assert row and attachments.path(row).read_bytes() == _pdf(), "the file stayed, so the restored one still opens"
