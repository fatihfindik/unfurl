"""Canva documents (SPEC §5.4c, D-207): the rules for the Documents page in Canva mode.

Unfurl never reads a design. A Canva document here is a link, a title and (from M15a2)
the PDF that was sent. Only links to a Canva design are accepted, and the stored link is
rebuilt from the design id, so a share token in a pasted link is never kept. The one
request Unfurl makes to Canva: a canva.link short link (Share › Copy link) is opened once
to read where it redirects, which gives the design id (D-223).

Like Unfurl's own documents, each user has at most one master per kind; a copy for a job
points to the master (`parent_id`) and to the job (`application_id`). Deleting keeps a
copy for Undo (D-086); a locked copy (sent, M15a2) can't be changed or deleted.
"""

import http.client
import logging
import re
import ssl
import threading
import time
from collections import deque

from fastapi import HTTPException
from pydantic import BaseModel, field_validator
from sqlalchemy import func
from sqlalchemy import update as sql_update
from sqlmodel import Session, col, select

from app.models import Application, ExternalDocument, User
from app.models.application import live
from app.models.base import as_utc, utcnow
from app.models.external_document import KINDS, MAX_PER_USER, TITLE_TEXT
from app.services import sent_pdf_service, trash_service
from app.services.application_service import MAX_ID

KIND_NAMES = {"cv": "CV", "cover_letter": "Cover letter"}
# The same inside a sentence ("your master CV", "your master cover letter").
KIND_WORDS = {"cv": "CV", "cover_letter": "cover letter"}
ROLES = ("master", "copy")

# https://www.canva.com/design/DAGxyz12345/… : only this host, over https. The id is
# what Canva puts after /design/ (letters, digits, - and _).
_DESIGN_LINK = re.compile(r"^https://www\.canva\.com/design/([A-Za-z0-9_-]{6,40})(?:[/?#].*)?$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

BAD_LINK = "Paste the link of a Canva design (canva.link/… or canva.com/design/…)."
SHORT_LINK_FAILED = (
    "Couldn't open this short link. Open it in your browser and paste the address "
    "from the address bar."
)
TOO_MANY = f"You can keep up to {MAX_PER_USER} Canva documents. Delete one to add another."


class DuplicateDesign(Exception):
    """The user already added this Canva design."""

    def __init__(self, existing: ExternalDocument):
        self.existing = existing


class MasterExists(Exception):
    """The user already has a master of this kind."""


class TooMany(Exception):
    """The user has MAX_PER_USER Canva documents."""


class DocumentLocked(Exception):
    """A sent (locked) copy never changes (D-208)."""


def design_id_of(link: str) -> str | None:
    """The design id in a Canva link, or None if it isn't one."""
    match = _DESIGN_LINK.match(link.strip())
    return match.group(1) if match else None


def canva_url(design_id: str) -> str:
    """The link Unfurl stores and shows: always the editor link, nothing else."""
    return f"https://www.canva.com/design/{design_id}/edit"


# --- Short links (D-223) ----------------------------------------------------------------

# https://canva.link/<code>, optionally with a trailing / or a ?query (both dropped).
# Scheme and host in any case; the code itself is ASCII letters and digits (re.ASCII:
# without it IGNORECASE would also let e.g. the Kelvin sign "K" through).
_SHORT_LINK = re.compile(
    r"^https://canva\.link/([A-Za-z0-9]{4,64})/?(?:\?.*)?$", re.IGNORECASE | re.ASCII
)
_SHORT_HOST = "canva.link"
_REDIRECTS = {301, 302, 303, 307, 308}
SHORT_LINK_TIMEOUT = 5  # seconds, per socket operation
# At most this many expansions per user per minute (besides the routes' per-IP limit).
MAX_EXPANSIONS = 10
_EXPANSION_WINDOW = 60.0

log = logging.getLogger(__name__)

# Recent expansion times per user. In memory: this only brakes requests to Canva, it
# guards no account, so a restart forgetting it is fine.
_expansions: dict[int, deque[float]] = {}  # at most MAX_EXPANSIONS times each
_expansions_lock = threading.Lock()


def is_short_link(link: str) -> bool:
    return _SHORT_LINK.match(link.strip()) is not None


def _open_connection() -> http.client.HTTPSConnection:
    """The connection to canva.link. Tests replace this function (tests/conftest.py)."""
    return http.client.HTTPSConnection(
        _SHORT_HOST, timeout=SHORT_LINK_TIMEOUT, context=ssl.create_default_context()
    )


def _may_expand(user_id: int) -> bool:
    """True (and counted) if this user may expand another short link now."""
    now = time.monotonic()
    with _expansions_lock:
        recent = _expansions.setdefault(user_id, deque(maxlen=MAX_EXPANSIONS))
        while recent and now - recent[0] > _EXPANSION_WINDOW:
            recent.popleft()
        if len(recent) >= MAX_EXPANSIONS:
            return False
        recent.append(now)
        return True


def reset_expansions() -> None:
    """Forget the expansion counts (tests)."""
    with _expansions_lock:
        _expansions.clear()


def expand_short_link(link: str, user_id: int) -> str:
    """A canva.link short link → the design's editor link (rebuilt from the id).

    Anything that isn't a short link comes back unchanged, and so does a short link that
    can't be expanded: the form then shows SHORT_LINK_FAILED. The request URL is built
    from the code, so it can only go to canva.link; one GET, redirects not followed, body
    not read. Never log the code or the redirect: like a share link, they open the design.
    """
    if len(link) > 2000:
        return link
    match = _SHORT_LINK.match(link.strip())
    if match is None:
        return link
    if not _may_expand(user_id):
        log.warning("canva short link: too many expansions")
        return link
    connection = _open_connection()
    try:
        connection.request(
            "GET", f"/{match.group(1)}", headers={"User-Agent": "Unfurl-link-check/1.0"}
        )
        response = connection.getresponse()
        location = response.getheader("Location") or ""
        status = response.status
    except (OSError, http.client.HTTPException, ValueError) as exc:
        # OSError covers DNS errors, timeouts, refused connections and ssl.SSLError.
        log.warning("canva short link: %s", type(exc).__name__)
        return link
    finally:
        connection.close()
    design_id = design_id_of(location) if status in _REDIRECTS else None
    if design_id is None:
        log.warning("canva short link: unexpected answer %s", status)
        return link
    return canva_url(design_id)


class CanvaDocumentForm(BaseModel):
    """The "Add Canva document" and "Edit" forms."""

    link: str
    title: str

    @field_validator("link")
    @classmethod
    def _link(cls, value: str) -> str:
        if len(value) > 2000:
            raise ValueError(BAD_LINK)
        if is_short_link(value):  # still short: expand_short_link() couldn't open it
            raise ValueError(SHORT_LINK_FAILED)
        if design_id_of(value) is None:
            raise ValueError(BAD_LINK)
        return value.strip()

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        value = _CONTROL.sub(" ", value).strip()
        if not value:
            raise ValueError("Give it a title.")
        if len(value) > TITLE_TEXT:
            raise ValueError(f"At most {TITLE_TEXT} characters.")
        return value

    @property
    def design_id(self) -> str:
        return design_id_of(self.link) or ""


# --- Reading ------------------------------------------------------------------------------


def get_owned(session: Session, user: User, document_id) -> ExternalDocument:
    """The user's Canva document, otherwise 404 (also for bad ids)."""
    try:
        number = int(document_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=404) from None
    if not 0 < number <= MAX_ID:
        raise HTTPException(status_code=404)
    document = session.exec(
        select(ExternalDocument).where(
            ExternalDocument.id == number, ExternalDocument.user_id == user.id
        )
    ).first()
    if document is None:
        raise HTTPException(status_code=404)
    return document


def list_documents(session: Session, user: User) -> list[ExternalDocument]:
    """All Canva documents of the user, newest change first."""
    return list(
        session.exec(
            select(ExternalDocument)
            .where(ExternalDocument.user_id == user.id)
            .order_by(col(ExternalDocument.updated_at).desc(), col(ExternalDocument.id).desc())
        )
    )


def master_of(session: Session, user: User, kind: str) -> ExternalDocument | None:
    return session.exec(
        select(ExternalDocument).where(
            ExternalDocument.user_id == user.id,
            ExternalDocument.kind == kind,
            ExternalDocument.is_master == True,  # noqa: E712 (SQL, not Python)
        )
    ).first()


def by_design(session: Session, user: User, design_id: str) -> ExternalDocument | None:
    return session.exec(
        select(ExternalDocument).where(
            ExternalDocument.user_id == user.id, ExternalDocument.canva_design_id == design_id
        )
    ).first()


def applications_to_pick(session: Session, user: User) -> list[Application]:
    """The jobs a copy can be made for: not archived or deleted, recently changed first."""
    return list(
        session.exec(
            live(
                select(Application).where(
                    Application.user_id == user.id,
                    Application.archived == False,  # noqa: E712
                )
            )
            .order_by(col(Application.last_activity_at).desc())
            .limit(200)
        )
    )


def owned_application(session: Session, user: User, application_id) -> Application | None:
    """The user's application `application_id`, or None (bad id, someone else's,
    deleted: D-226)."""
    try:
        number = int(application_id)
    except (TypeError, ValueError):
        return None
    if not 0 < number <= MAX_ID:
        return None
    application = session.get(Application, number)
    if application is None or application.user_id != user.id or application.deleted_at is not None:
        return None
    return application


# --- Changing ------------------------------------------------------------------------------


def _check_room(session: Session, user: User) -> None:
    count = session.exec(
        select(func.count())
        .select_from(ExternalDocument)
        .where(ExternalDocument.user_id == user.id)
    ).one()
    if count >= MAX_PER_USER:
        raise TooMany


def create(
    session: Session,
    user: User,
    *,
    kind: str,
    is_master: bool,
    form: CanvaDocumentForm,
    application: Application | None = None,
) -> ExternalDocument:
    """Add a Canva document (committed). A copy points to the kind's master, if there is
    one, and to the job it was made for."""
    if kind not in KINDS:
        raise ValueError(kind)
    existing = by_design(session, user, form.design_id)
    if existing is not None:
        raise DuplicateDesign(existing)
    if is_master and master_of(session, user, kind) is not None:
        raise MasterExists
    _check_room(session, user)
    master = None if is_master else master_of(session, user, kind)
    document = ExternalDocument(
        user_id=user.id,
        kind=kind,
        is_master=is_master,
        parent_id=master.id if master else None,
        application_id=None if is_master or application is None else application.id,
        title=form.title,
        canva_design_id=form.design_id,
        canva_url=canva_url(form.design_id),
    )
    session.add(document)
    session.commit()
    session.refresh(document)
    return document


def update(
    session: Session, user: User, document: ExternalDocument, form: CanvaDocumentForm
) -> ExternalDocument:
    """Change the title and the link (committed). Never a locked copy."""
    if document.is_locked:
        raise DocumentLocked
    existing = by_design(session, user, form.design_id)
    if existing is not None and existing.id != document.id:
        raise DuplicateDesign(existing)
    document.title = form.title
    document.canva_design_id = form.design_id
    document.canva_url = canva_url(form.design_id)
    session.add(document)
    session.commit()
    session.refresh(document)
    return document


def delete(session: Session, user: User, document: ExternalDocument) -> int:
    """Delete from Unfurl (not from Canva), keeping a copy for Undo (D-086). Returns the
    copy's id for the Undo token. A locked copy can never be deleted."""
    if document.is_locked:
        raise DocumentLocked
    payload = trash_service.payload_of(document)
    # The job that uses it now, so Undo can link it back (like CVs, D-086).
    column = Application.canva_cv_id if document.kind == "cv" else Application.canva_letter_id
    used_by = session.exec(
        select(Application.id).where(Application.user_id == user.id, column == document.id)
    ).first()
    payload["_used_by"] = used_by
    # Its reviews go with it and come back with Undo (D-210).
    from app.services import review_service

    payload["_reviews"] = review_service.payloads_of(session, document)
    item = trash_service.remember(session, user, "external_document", payload)
    session.delete(document)
    session.commit()
    return item.id


def set_pdf(
    session: Session, document: ExternalDocument, relative: str, name: str, size: int
) -> str | None:
    """Keep the PDF of a draft copy (committed). Returns the path of the PDF it replaces,
    which the caller deletes after this commit (D-208). Never on a locked copy."""
    old = document.pdf_path
    _write_if_draft(
        session,
        document,
        pdf_path=relative,
        pdf_name=name,
        pdf_size=size,
        pdf_uploaded_at=utcnow(),
    )
    return old


def remove_pdf(session: Session, document: ExternalDocument) -> str | None:
    """Forget the PDF of a draft copy (committed); returns its path for deleting."""
    old = document.pdf_path
    _write_if_draft(
        session, document, pdf_path=None, pdf_name=None, pdf_size=None, pdf_uploaded_at=None
    )
    return old


def _write_if_draft(session: Session, document: ExternalDocument, **values) -> None:
    """Change the copy only while it is still a draft, checked in the same UPDATE: a
    request that locks it at the same moment (Applied, "Lock as sent") wins, and this
    one gets DocumentLocked (security review M15a2, L1). Committed."""
    if document.is_locked:
        raise DocumentLocked
    result = session.exec(
        sql_update(ExternalDocument)
        .where(ExternalDocument.id == document.id, ExternalDocument.status == "draft")
        .values(updated_at=utcnow(), **values)
    )
    if result.rowcount != 1:
        session.rollback()
        raise DocumentLocked
    session.commit()
    session.refresh(document)


def unlock_after_undo(session: Session, document: ExternalDocument, locked_at) -> bool:
    """Undo of the action that locked this copy (D-159 exception): back to draft, only
    if the lock is the one that action made (same locked_at). Not committed."""
    if not document.is_locked or document.locked_at is None:
        return False
    if as_utc(document.locked_at).isoformat() != locked_at:
        return False
    document.status = "draft"
    document.locked_at = None
    session.add(document)
    return True


def restore(session: Session, user: User, payload: dict) -> ExternalDocument:
    """Undo of a delete: the document comes back as a new row, if that still fits
    (not committed: the Undo route commits)."""
    if payload.get("user_id") != user.id:
        raise trash_service.CannotRestore
    document = trash_service.row_from(ExternalDocument, payload)
    if document.kind not in KINDS or document.is_locked:
        raise trash_service.CannotRestore
    # The link is always rebuilt from the id, also here (security review M15a1, L2).
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,40}", document.canva_design_id or ""):
        raise trash_service.CannotRestore
    document.canva_url = canva_url(document.canva_design_id)
    # Its sent PDF waited on the disk for this Undo (D-208); only a path we made counts.
    if sent_pdf_service.file_of(document.pdf_path) is None:
        document.pdf_path = document.pdf_name = document.pdf_size = None
        document.pdf_uploaded_at = None
    if by_design(session, user, document.canva_design_id) is not None:
        raise trash_service.CannotRestore
    if document.is_master and master_of(session, user, document.kind) is not None:
        raise trash_service.CannotRestore
    try:
        _check_room(session, user)
    except TooMany:
        raise trash_service.CannotRestore from None
    if document.parent_id is not None:
        parent = session.get(ExternalDocument, document.parent_id)
        if parent is None or parent.user_id != user.id:
            document.parent_id = None
    if document.application_id is not None:
        if owned_application(session, user, document.application_id) is None:
            document.application_id = None
    session.add(document)
    session.flush()
    from app.services import review_service

    review_service.restore_for(session, user, document, payload.get("_reviews"))
    application = owned_application(session, user, payload.get("_used_by"))
    # Only into an empty place of a job that wasn't sent meanwhile; and one kind has
    # one linked document, Unfurl's or Canva's (D-207).
    if application is not None and application.status == "saved" and not application.archived:
        if document.kind == "cv" and application.canva_cv_id is None and application.cv_id is None:
            application.canva_cv_id = document.id
        elif (
            document.kind == "cover_letter"
            and application.canva_letter_id is None
            and application.cover_letter_id is None
        ):
            application.canva_letter_id = document.id
        session.add(application)
    return document
