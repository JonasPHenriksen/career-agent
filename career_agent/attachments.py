"""Attachments: diplomas, certificates and reference letters you send along when an employer asks for them.

You upload them once (Profile → Documents → Attachments). They're kept exactly as uploaded, in files/attachments in
the data folder, and nothing reads them: they never reach the career database or a model. Each application's Send
step offers them one at a time, or together in one PDF picked by the letter's language: an attachment marked for
Danish letters goes with a Danish letter, one marked for English letters with any other, and the rest with every
letter. Deleting one keeps the stored file, so History can bring it back (as with documents).
"""
from __future__ import annotations

import hashlib
import re
from io import BytesIO
from pathlib import Path

from . import config, db, exporter, settings

TYPES = (".pdf", ".jpg", ".jpeg", ".png")
MAX_BYTES = 20 * 1024 * 1024
LANGUAGES = (("", "Every letter"), ("da", "Danish letters"), ("en", "English letters"))
IMAGE_MARGIN_MM = 12


class AttachmentError(ValueError):
    """Something you can fix; the message says what."""


def folder() -> Path:
    return config.FILES_DIR / "attachments"


def path(row: dict) -> Path:
    return folder() / row["stored_name"]


def items() -> list[dict]:
    return db.q("SELECT * FROM attachments ORDER BY position, id")


def get(att_id: int) -> dict | None:
    return db.q1("SELECT * FROM attachments WHERE id = ?", (att_id,))


def letter_language(language: str | None) -> str:
    """Which attachments go with a letter in `language`: the Danish ones for a Danish letter, else the English."""
    return "da" if (language or "")[:2].lower() == "da" else "en"


def for_letter(language: str | None) -> list[dict]:
    want = letter_language(language)
    return [r for r in items() if r["language"] in ("", want)]


def _title(filename: str) -> str:
    stem = Path(filename).stem
    return re.sub(r"\s+", " ", stem.replace("_", " ")).strip()[:100] or "Attachment"


def _readable_pdf(data: bytes):
    """The PDF, unlocked if it's protected without a password to open it (common for signed diplomas)."""
    from pypdf import PdfReader

    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise AttachmentError("it needs a password to open. Save a copy without one and upload that.")
        if not len(reader.pages):
            raise AttachmentError("the PDF has no pages.")
    except AttachmentError:
        raise
    except Exception as e:  # noqa: BLE001 - whatever pypdf throws, the file isn't a PDF it can use
        raise AttachmentError(f"it couldn't be opened as a PDF ({e.__class__.__name__}).") from e
    return reader


def _check(ext: str, data: bytes) -> None:
    if ext == ".pdf":
        _readable_pdf(data)
        return
    from PIL import Image

    try:
        with Image.open(BytesIO(data)) as im:
            im.verify()
    except Exception as e:  # noqa: BLE001
        raise AttachmentError("it couldn't be opened as an image.") from e


def add(filename: str, data: bytes) -> tuple[int, bool]:
    """Keep an uploaded file as it is. (id, False) when the same file is already there."""
    ext = Path(filename).suffix.lower()
    if ext not in TYPES:
        raise AttachmentError("only PDF, JPG and PNG files can be attached. Save a Word file as PDF first.")
    if not data:
        raise AttachmentError("the file is empty.")
    if len(data) > MAX_BYTES:
        raise AttachmentError("the file is larger than 20 MB.")
    _check(ext, data)
    sha = hashlib.sha256(data).hexdigest()
    existing = db.q1("SELECT id FROM attachments WHERE sha256 = ?", (sha,))
    if existing:
        return existing["id"], False
    ext = ".jpg" if ext == ".jpeg" else ext
    stored = f"{sha[:16]}{ext}"
    folder().mkdir(parents=True, exist_ok=True)
    (folder() / stored).write_bytes(data)
    position = (db.scalar("SELECT MAX(position) FROM attachments") or 0) + 1
    return db.insert("attachments", {"title": _title(filename), "filename": Path(filename).name[:200],
                                     "stored_name": stored, "ext": ext, "sha256": sha, "language": "",
                                     "position": position, "created_at": db.now()}), True


def edit(att_id: int, title: str, language: str) -> None:
    db.update("attachments", att_id, {"title": (title or "").strip()[:100] or "Attachment",
                                      "language": language if language in dict(LANGUAGES) else ""})


def move_up(att_id: int) -> None:
    rows = items()
    at = next((i for i, r in enumerate(rows) if r["id"] == att_id), 0)
    if at > 0:
        rows[at - 1], rows[at] = rows[at], rows[at - 1]
    for n, r in enumerate(rows, 1):
        if r["position"] != n:
            db.update("attachments", r["id"], {"position": n})


def delete(att_id: int) -> None:
    db.ex("DELETE FROM attachments WHERE id = ?", (att_id,))  # the file stays, so History can restore it


def _data(row: dict) -> bytes:
    p = path(row)
    if not p.is_file():
        raise AttachmentError(f"the file for “{row['title']}” is missing from the data folder. Upload it again.")
    return p.read_bytes()


def download_name(row: dict) -> str:
    """Jonas_Henriksen_Eksamensbevis.pdf: your name and its title, no spaces or æøå, as upload forms want."""
    return exporter.plain_name(settings.get("profile").get("name") or "", row["title"], ext=row["ext"].lstrip("."))


def file(row: dict) -> tuple[bytes, str, str]:
    """The file exactly as uploaded: (data, file name, media type)."""
    media = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".png": "image/png"}.get(row["ext"], "application/octet-stream")
    return _data(row), download_name(row), media


def image_pdf(data: bytes) -> bytes:
    """A photo or scan on one A4 page, turned to fit and scaled to the margins."""
    from fpdf import FPDF
    from PIL import Image, ImageOps

    with Image.open(BytesIO(data)) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((2480, 2480))  # A4 at 300 dpi is plenty; a phone photo needn't make a 20 MB PDF
        w, h = im.size
        buf = BytesIO()
        im.save(buf, "JPEG", quality=88)
    pdf = FPDF(orientation="L" if w > h else "P", unit="mm", format="A4")
    pdf.set_auto_page_break(False)
    pdf.add_page()
    scale = min((pdf.w - 2 * IMAGE_MARGIN_MM) / w, (pdf.h - 2 * IMAGE_MARGIN_MM) / h)
    pdf.image(BytesIO(buf.getvalue()), x=(pdf.w - w * scale) / 2, y=(pdf.h - h * scale) / 2, w=w * scale, h=h * scale)
    return bytes(pdf.output())


def combined_pdf(rows: list[dict]) -> bytes:
    """The attachments in their order as one PDF, each a bookmark. The single files stay as uploaded; a signed
    PDF's signature doesn't carry over into this one, so download that one on its own where it matters."""
    from pypdf import PdfReader, PdfWriter

    if not rows:
        raise AttachmentError("there are no attachments for this letter's language.")
    writer = PdfWriter()
    for r in rows:
        data = _data(r)
        reader = _readable_pdf(data) if r["ext"] == ".pdf" else PdfReader(BytesIO(image_pdf(data)))
        writer.append(reader, outline_item=r["title"])
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def for_application(app: dict) -> tuple[bytes, str]:
    """The attachments that go with this application's letter, in one PDF, named like its letter and CV."""
    data = combined_pdf(for_letter(app.get("language")))
    return data, exporter.filename("attachments", "pdf", app.get("company_name"), app.get("language"))
