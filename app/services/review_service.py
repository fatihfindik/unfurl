"""Reviews of Canva copies (SPEC §5.7a; M15b, D-210): Claude's comments on the CV or
cover letter made for a job, shown as a to-do list in Apply › Prepare documents.

Claude reads the Canva copy through its own Canva connector, says in the chat what to
change, and saves the comments here with save_document_review: one row per run, the
comments inside. The user ticks them off (done / skipped) while editing in Canva. A
copy's open comments are those of its newest review. Claude never changes or deletes a
review (CLAUDE.md); at MAX_PER_DOCUMENT saving is refused.
"""

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func
from sqlmodel import Session, col, select

from app.models import Application, DocumentReview, ExternalDocument, User
from app.models.ai_result import COMMENT_STATUSES, MAX_PER_DOCUMENT
from app.services import application_service, trash_service
from app.services.application_service import MAX_ID

FULL = (
    f"This document has {MAX_PER_DOCUMENT} saved reviews already. "
    "Delete older reviews in Unfurl first."
)


class Full(Exception):
    pass


class NoCopy(Exception):
    """The application uses no Canva copy of that kind."""


class Locked(Exception):
    """The copy was sent: nothing to review any more."""


class Comment(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    where: str = Field(default="", max_length=80)
    text: str = Field(min_length=1, max_length=500)
    suggestion: str = Field(default="", max_length=1000)


class ReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    comments: list[Comment] = Field(min_length=1, max_length=30)
    summary: str = Field(default="", max_length=600)


def _count(session: Session, document: ExternalDocument) -> int:
    return session.exec(
        select(func.count())
        .select_from(DocumentReview)
        .where(DocumentReview.external_document_id == document.id)
    ).one()


def save(
    session: Session,
    user: User,
    application: Application,
    kind: str,
    data: ReviewInput,
    source: str = "claude_desktop",
) -> DocumentReview:
    """A new review of the Canva copy of `kind` the application uses (committed)."""
    if application.user_id != user.id:
        raise HTTPException(status_code=404)
    if application.archived:
        from app.services.fit_service import Archived

        raise Archived
    document = application_service.current_canva(session, user, application, kind)
    if document is None:
        raise NoCopy
    if document.is_locked:
        raise Locked
    if _count(session, document) >= MAX_PER_DOCUMENT:
        raise Full
    review = DocumentReview(
        user_id=user.id,
        application_id=application.id,
        external_document_id=document.id,
        source=source,
        summary=data.summary.strip() or None,
        comments=[
            {
                "id": number,
                "where": " ".join(comment.where.split()),
                "text": comment.text.strip(),
                "suggestion": comment.suggestion.strip(),
                "status": "open",
            }
            for number, comment in enumerate(data.comments, start=1)
        ],
    )
    session.add(review)
    session.commit()
    session.refresh(review)
    return review


def latest(session: Session, user: User, document: ExternalDocument) -> DocumentReview | None:
    return session.exec(
        select(DocumentReview)
        .where(
            DocumentReview.user_id == user.id,
            DocumentReview.external_document_id == document.id,
        )
        .order_by(col(DocumentReview.created_at).desc(), col(DocumentReview.id).desc())
    ).first()


def history(session: Session, user: User, document: ExternalDocument) -> list[DocumentReview]:
    return list(
        session.exec(
            select(DocumentReview)
            .where(
                DocumentReview.user_id == user.id,
                DocumentReview.external_document_id == document.id,
            )
            .order_by(col(DocumentReview.created_at).desc(), col(DocumentReview.id).desc())
        )
    )


def open_count(review: DocumentReview | None) -> int:
    if review is None:
        return 0
    return sum(1 for comment in review.comments if comment.get("status") == "open")


def done_count(review: DocumentReview | None) -> int:
    if review is None:
        return 0
    return sum(1 for comment in review.comments if comment.get("status") != "open")


def get_owned(session: Session, user: User, review_id) -> DocumentReview:
    try:
        number = int(review_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=404) from None
    if not 0 < number <= MAX_ID:
        raise HTTPException(status_code=404)
    review = session.exec(
        select(DocumentReview).where(DocumentReview.id == number, DocumentReview.user_id == user.id)
    ).first()
    if review is None:
        raise HTTPException(status_code=404)
    return review


def set_status(
    session: Session, user: User, review: DocumentReview, comment_id, status: str
) -> DocumentReview:
    """Tick a comment done, skip it, or open it again (committed). Not on a sent copy."""
    if status not in COMMENT_STATUSES:
        raise HTTPException(status_code=422)
    document = session.get(ExternalDocument, review.external_document_id)
    if document is None or document.user_id != user.id:
        raise HTTPException(status_code=404)
    if document.is_locked:
        raise Locked
    try:
        number = int(comment_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=404) from None
    comments = [dict(comment) for comment in review.comments]
    for comment in comments:
        if comment.get("id") == number:
            comment["status"] = status
            break
    else:
        raise HTTPException(status_code=404)
    review.comments = comments  # a new list, so the JSON column is saved
    session.add(review)
    session.commit()
    session.refresh(review)
    return review


def delete(session: Session, user: User, review: DocumentReview) -> int:
    item = trash_service.remember(
        session, user, "document_review", trash_service.payload_of(review)
    )
    session.delete(review)
    session.commit()
    return item.id


def restore(session: Session, user: User, payload: dict) -> DocumentReview:
    """Undo of a delete (not committed): back if its copy is still the user's and has
    room (D-210)."""
    if payload.get("user_id") != user.id:
        raise trash_service.CannotRestore
    review = trash_service.row_from(DocumentReview, payload)
    if not _sound(review):
        raise trash_service.CannotRestore
    document = session.get(ExternalDocument, review.external_document_id)
    if document is None or document.user_id != user.id:
        raise trash_service.CannotRestore
    application = session.get(Application, review.application_id)
    if application is None or application.user_id != user.id or application.deleted_at is not None:
        raise trash_service.CannotRestore
    if _count(session, document) >= MAX_PER_DOCUMENT:
        raise trash_service.CannotRestore
    session.add(review)
    return review


def _sound(review: DocumentReview) -> bool:
    """A restored review has the shape save() writes: a list of comments with an id
    and a known status (a broken copy never reaches the page, test-writer M15b)."""
    comments = review.comments
    if not isinstance(comments, list) or not comments or len(comments) > 30:
        return False
    return (
        all(
            isinstance(c, dict)
            and type(c.get("id")) is int
            and c.get("status") in COMMENT_STATUSES
            and isinstance(c.get("text"), str)
            for c in comments
        )
        and isinstance(review.external_document_id, int)
        and isinstance(review.application_id, int)
    )


def payloads_of(session: Session, document: ExternalDocument) -> list[dict]:
    """The document's reviews as Undo copies: they go into the copy's own Undo payload
    when the copy is deleted, and come back with it (D-210)."""
    return [
        trash_service.payload_of(review)
        for review in session.exec(
            select(DocumentReview).where(DocumentReview.external_document_id == document.id)
        )
    ]


def restore_for(session: Session, user: User, document: ExternalDocument, payloads) -> None:
    """Bring back the reviews of a restored copy, pointing at its new id (not committed)."""
    if not isinstance(payloads, list):
        return
    for payload in payloads[:MAX_PER_DOCUMENT]:
        if not isinstance(payload, dict) or payload.get("user_id") != user.id:
            continue
        review = trash_service.row_from(DocumentReview, payload)
        review.external_document_id = document.id
        if not _sound(review):
            continue
        if review.application_id is not None:
            owner = session.get(Application, review.application_id)
            if owner is None or owner.user_id != user.id:
                continue
        session.add(review)
