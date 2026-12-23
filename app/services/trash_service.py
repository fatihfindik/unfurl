"""Undo for deletes (SPEC §6.0/2, D-086).

A delete keeps a JSON copy of the row in DeletedItem for a short time, then deletes the
row for real. Undo builds a new row from the copy. Copies older than KEEP are purged on
every delete and every Undo, so deleted personal data doesn't stay around.
"""

import datetime as dt
import logging

from sqlmodel import Session, SQLModel, col, delete, select

from app.models import Application, DeletedItem, User
from app.models.base import as_utc, utcnow
from app.services.undo_service import UNDO_SECONDS

logger = logging.getLogger(__name__)


class CannotRestore(Exception):
    """The deleted row can't come back (its place is taken, a limit is reached, …)."""


KEEP = dt.timedelta(seconds=UNDO_SECONDS + 60)
# Columns that are never copied back: a restored row gets new ones.
_SKIPPED = ("id", "created_at", "updated_at")


def _to_json(value):
    if isinstance(value, dt.datetime):
        return as_utc(value).isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    return value


def payload_of(row: SQLModel) -> dict:
    """The row's columns as JSON-friendly values (dates as text)."""
    return {
        column.name: _to_json(getattr(row, column.name))
        for column in row.__table__.columns
        if column.name not in _SKIPPED
    }


def row_from(model: type[SQLModel], payload: dict) -> SQLModel:
    """A new row of `model` from a payload (dates read back from text)."""
    values = {}
    for column in model.__table__.columns:
        if column.name in _SKIPPED or column.name not in payload:
            continue
        value = payload[column.name]
        python_type = getattr(column.type, "python_type", None)
        if isinstance(value, str) and python_type is dt.datetime:
            value = dt.datetime.fromisoformat(value)
        elif isinstance(value, str) and python_type is dt.date:
            value = dt.date.fromisoformat(value)
        values[column.name] = value
    return model(**values)


def purge_old(session: Session) -> None:
    """Delete the copies whose Undo time is over (all users; not committed). A deleted
    Canva document's sent PDF stays on the disk while Undo is possible; it goes now
    (D-208). An expired copy can't be restored any more, so its file is never needed
    again, even if this transaction is rolled back."""
    from app.services import sent_pdf_service

    cutoff = utcnow() - KEEP
    # Only the payloads, not the rows: loaded rows would make the bulk delete below
    # compare their times in Python, where SQLite's are naive.
    payloads = session.exec(
        select(DeletedItem.payload).where(
            DeletedItem.created_at < cutoff, DeletedItem.kind == "external_document"
        )
    ).all()
    for path in sent_pdf_service.paths_in(list(payloads)):
        sent_pdf_service.delete_file(path)
    session.exec(delete(DeletedItem).where(DeletedItem.created_at < cutoff))


def purge_applications(session: Session) -> None:
    """Delete for real the applications deleted longer than KEEP ago (D-226; all users,
    not committed). Ids first, compared in SQL (no loaded rows); the database's
    ondelete rules delete or unlink what belongs to them (events, prep, practice,
    notifications go; CV, letter and Canva copies stay, only their job link is cleared).
    In a savepoint: a failure (a lock on Postgres) is logged and tried again later,
    it never breaks the request or job that called it (security review UX2-B, L3)."""
    cutoff = utcnow() - KEEP
    try:
        with session.begin_nested():
            ids = session.exec(
                select(Application.id).where(col(Application.deleted_at) < cutoff)
            ).all()
            if ids:
                session.exec(
                    delete(Application)
                    .where(col(Application.id).in_(ids))
                    .execution_options(synchronize_session=False)
                )
    except Exception:
        logger.exception("Purging deleted applications failed")


# purge_if_due runs at most this often (it is called on every logged-in request).
PURGE_EVERY = dt.timedelta(seconds=30)
_last_purge: dt.datetime | None = None


def purge_if_due(session: Session) -> None:
    """Delete expired copies, committed, at most every PURGE_EVERY. Called on every
    logged-in request, so deleted personal data (a CV's photo, date of birth) is gone
    a few minutes after the delete even if nobody deletes anything else (security
    review M4c, F1; SPEC §10.2)."""
    global _last_purge
    now = utcnow()
    if _last_purge is not None and now - _last_purge < PURGE_EVERY:
        return
    _last_purge = now
    purge_old(session)
    purge_applications(session)
    session.commit()


def remember(session: Session, user: User, kind: str, payload: dict) -> DeletedItem:
    """Keep a copy before a delete (not committed: part of the delete)."""
    purge_old(session)
    item = DeletedItem(user_id=user.id, kind=kind, payload=payload)
    session.add(item)
    session.flush()  # gives it its id, for the Undo token
    return item


def claim(session: Session, item: DeletedItem) -> bool:
    """Delete the copy before it is restored (not committed). Only the first of two
    Undo requests at the same moment deletes a row; the other gets False and restores
    nothing (security review M10, L1). The payload stays readable on `item`."""
    result = session.exec(delete(DeletedItem).where(DeletedItem.id == item.id))
    return result.rowcount == 1


def take(session: Session, user: User, item_id) -> DeletedItem | None:
    """The user's copy `item_id` if it is still there and recent, else None. Taken
    copies are deleted by the caller in the same commit as the restore."""
    purge_old(session)
    if type(item_id) is not int or not 0 < item_id <= 2**31 - 1:
        return None
    item = session.exec(
        select(DeletedItem).where(DeletedItem.id == item_id, DeletedItem.user_id == user.id)
    ).first()
    if item is None or as_utc(item.created_at) < utcnow() - KEEP:
        return None
    return item
