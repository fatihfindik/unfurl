"""The PDFs that were sent with an application (M15a2, D-208, SPEC §10.1, §10.2).

A Canva copy can change in Canva after the job was sent, so the PDF the user really
sent is the record of what the company got. The file is checked and stored, never
read or changed:
- Only PDFs: the name ends in .pdf and the content starts with "%PDF-". The server
  never parses it, so a broken or hostile PDF can't do anything here.
- At most MAX_BYTES each, MAX_FILES and MAX_TOTAL per user (files waiting for Undo
  count too).
- The file gets a random name inside UPLOAD_DIR/sent; the user's file name is only
  shown (display_name), never used as a path.
- It is only ever given to its owner, as a download (attachment, nosniff).
"""

import re
import secrets
from pathlib import Path

from sqlmodel import Session, select

from app.models import DeletedItem, ExternalDocument
from app.services import photo_service

FOLDER = "sent"
MAX_BYTES = 10 * 1024 * 1024  # 10 MB (D-208)
# The form around the file adds a little; a bigger request can't hold a valid PDF and
# is turned away before it is read (like the profile photo).
MAX_REQUEST_BYTES = MAX_BYTES + 64 * 1024
MAX_FILES = 300
MAX_TOTAL = 500 * 1024 * 1024
NAME_TEXT = 120

WRONG_TYPE = "Use a PDF file."
TOO_BIG = "The PDF must be 10 MB or smaller."
UNREADABLE = "We couldn't read this file."
NO_ROOM = "You have used all the space for sent PDFs. Remove some old ones first."

_PATH = re.compile(r"sent/[0-9a-f]{32}\.pdf")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class PdfError(Exception):
    """The upload can't be used; `str(error)` is the message for the user."""


def folder() -> Path:
    return photo_service.upload_root() / FOLDER


def check(data: bytes, filename: str) -> None:
    """Raise PdfError unless `data` looks like a PDF of an allowed size."""
    if not filename.lower().endswith(".pdf"):
        raise PdfError(WRONG_TYPE)
    if len(data) > MAX_BYTES:
        raise PdfError(TOO_BIG)
    if not data.startswith(b"%PDF-"):
        raise PdfError(WRONG_TYPE)


def display_name(filename: str) -> str:
    """The name shown to the user: no folders, no control characters, ends in .pdf."""
    name = _CONTROL.sub("", filename.replace("\\", "/").rsplit("/", 1)[-1]).strip()
    if not name.lower().endswith(".pdf"):
        name = (name or "document") + ".pdf"
    if len(name) > NAME_TEXT:
        name = name[: NAME_TEXT - 4].rstrip() + ".pdf"
    return name


def save(data: bytes) -> str:
    """Store a checked PDF under a random name. Returns its path inside UPLOAD_DIR,
    e.g. "sent/3f9c…e1.pdf"."""
    target = folder()
    target.mkdir(parents=True, exist_ok=True)
    relative = f"{FOLDER}/{secrets.token_hex(16)}.pdf"
    (photo_service.upload_root() / relative).write_bytes(data)
    return relative


def file_of(relative: str | None) -> Path | None:
    """The stored file, or None if it is missing or the path is not one we made (a
    broken or changed database value can't point anywhere else on the disk)."""
    if not relative or not _PATH.fullmatch(relative):
        return None
    path = (photo_service.upload_root() / relative).resolve()
    if path.parent != folder().resolve() or not path.is_file():
        return None
    return path


def delete_file(relative: str | None) -> None:
    """Remove a stored PDF; nothing happens if it is already gone."""
    path = file_of(relative)
    if path is not None:
        path.unlink(missing_ok=True)


def _waiting(session: Session, user_id: int) -> list[dict]:
    """Payloads of deleted Canva documents that still wait for Undo."""
    items = session.exec(
        select(DeletedItem).where(
            DeletedItem.user_id == user_id, DeletedItem.kind == "external_document"
        )
    )
    return [item.payload for item in items if isinstance(item.payload, dict)]


def usage(session: Session, user_id: int) -> tuple[int, int]:
    """(files, bytes) the user's sent PDFs take, those waiting for Undo included."""
    rows = session.exec(
        select(ExternalDocument.pdf_size).where(
            ExternalDocument.user_id == user_id, ExternalDocument.pdf_path.is_not(None)
        )
    ).all()
    sizes = [size or 0 for size in rows]
    sizes += [
        payload.get("pdf_size") or 0
        for payload in _waiting(session, user_id)
        if payload.get("pdf_path")
    ]
    return len(sizes), sum(size for size in sizes if isinstance(size, int))


def check_room(session: Session, user_id: int, new_bytes: int, replacing: int = 0) -> None:
    """Raise PdfError when one more PDF of `new_bytes` doesn't fit (`replacing`: the
    size of the PDF it replaces)."""
    files, total = usage(session, user_id)
    if replacing:
        files -= 1
        total -= replacing
    if files + 1 > MAX_FILES or total + new_bytes > MAX_TOTAL:
        raise PdfError(NO_ROOM)


def paths_of_user(session: Session, user_id: int) -> list[str]:
    """Every PDF of the user, kept or waiting for Undo: what deleting the account
    must remove from the disk."""
    paths = session.exec(
        select(ExternalDocument.pdf_path).where(
            ExternalDocument.user_id == user_id, ExternalDocument.pdf_path.is_not(None)
        )
    ).all()
    waiting = [p.get("pdf_path") for p in _waiting(session, user_id)]
    return [path for path in [*paths, *waiting] if isinstance(path, str)]


def paths_in(payloads: list) -> list[str]:
    """The PDFs in payloads of deleted Canva documents (for the trash purge)."""
    return [
        payload["pdf_path"]
        for payload in payloads
        if isinstance(payload, dict) and isinstance(payload.get("pdf_path"), str)
    ]
