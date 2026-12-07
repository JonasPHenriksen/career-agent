"""Attachments: diplomas, certificates and reference letters you send along when an employer asks for them.

You upload them once (Profile → Documents → Attachments). They're kept exactly as uploaded, in files/attachments in
the data folder, and nothing reads them: they never reach the career database or a model. Each application's Send
step has a download button for each one, in the order you set, next to the letter and CV. Deleting one keeps the
stored file, so History can bring it back (as with documents).
"""
from __future__ import annotations

import hashlib
import re
from io import BytesIO
from pathlib import Path

from . import config, db, exporter, settings

TYPES = (".pdf", ".jpg", ".jpeg", ".png")
MEDIA = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".png": "image/png"}
MAX_BYTES = 20 * 1024 * 1024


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


def _title(filename: str) -> str:
    stem = Path(filename).stem
    return re.sub(r"\s+", " ", stem.replace("_", " ")).strip()[:100] or "Attachment"


def _check(ext: str, data: bytes) -> None:
    """The file opens as what its name says, so an employer can open it too."""
    if ext == ".pdf":
        from pypdf import PdfReader

        try:
            if not data.lstrip()[:5] == b"%PDF-":
                raise ValueError("no PDF header")
            PdfReader(BytesIO(data))
        except Exception as e:  # noqa: BLE001 - whatever pypdf throws, it isn't a PDF that opens
            raise AttachmentError("it couldn't be opened as a PDF.") from e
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
                                     "stored_name": stored, "ext": ext, "sha256": sha,
                                     "position": position, "created_at": db.now()}), True


def rename(att_id: int, title: str) -> None:
    db.update("attachments", att_id, {"title": (title or "").strip()[:100] or "Attachment"})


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


def download_name(row: dict) -> str:
    """Jonas_Henriksen_Diploma.pdf: your name and its title, no spaces or æøå, as upload forms want."""
    return exporter.plain_name(settings.get("profile").get("name") or "", row["title"], ext=row["ext"].lstrip("."))


def file(row: dict) -> tuple[bytes, str, str]:
    """The file exactly as uploaded: (data, file name, media type)."""
    p = path(row)
    if not p.is_file():
        raise AttachmentError(f"the file for “{row['title']}” is missing from the data folder. Upload it again.")
    return p.read_bytes(), download_name(row), MEDIA.get(row["ext"], "application/octet-stream")
