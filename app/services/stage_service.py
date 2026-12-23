"""Interview stages (UX1-B, D-218): add, rename, reorder and delete the user's columns
inside Interview on the board.

A stage is only a column: the rules (locks, Next step, Interview prep) follow the
status, so nothing here touches them. Every query filters by user_id.

Reads never write: `stages()` only reads. Every user gets a stage at sign-up
(auth_service.create_user) and older accounts got one from migration 0028; the write
paths still use `first_stage()`, which makes one if none is there (old or broken data).

A deleted stage keeps its row with `deleted_at` for a short while, so Undo can bring it
back together with its cards. The cards themselves are never deleted: they move to
another stage first. Old deleted rows are removed on the next delete (`_purge`).
"""

import datetime as dt
import re

from fastapi import HTTPException
from sqlmodel import Session, col, select

from app.models import Application, InterviewStage, User
from app.models.base import as_utc, utcnow
from app.models.interview_stage import DEFAULT_STAGE_NAME, MAX_STAGE_NAME, MAX_STAGES

MAX_ID = 2**31 - 1  # a database id (Postgres integer)
# How long a deleted stage is kept for Undo; the Undo token lives 60 seconds
# (undo_service.UNDO_SECONDS), so this is plenty (like trash_service.KEEP).
KEEP_DELETED = dt.timedelta(minutes=10)


# Control characters (e.g. NUL, which Postgres refuses in text) never belong in a name.
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


class StageProblem(Exception):
    """Something the user can fix; `message` is shown in the form or the toast."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class BadOrder(Exception):
    """The new order doesn't list every live stage of the user exactly once."""


# --- Reading ------------------------------------------------------------------------------


def stages(session: Session, user: User) -> list[InterviewStage]:
    """The user's live stages, left to right."""
    return list(
        session.exec(
            select(InterviewStage)
            .where(InterviewStage.user_id == user.id, col(InterviewStage.deleted_at).is_(None))
            .order_by(col(InterviewStage.position), col(InterviewStage.id))
        )
    )


def get_owned(session: Session, user: User, stage_id) -> InterviewStage:
    """A live stage of this user, or 404 (also for another user's stage or a bad id)."""
    text = str(stage_id)
    # Only 0-9: int() would also read "١" (an Arabic one) or " 1" as 1.
    if not (text.isascii() and text.isdigit()):
        raise HTTPException(status_code=404)
    number = int(text)
    if not 0 < number <= MAX_ID:
        raise HTTPException(status_code=404)
    stage = session.exec(
        select(InterviewStage).where(
            InterviewStage.id == number,
            InterviewStage.user_id == user.id,
            col(InterviewStage.deleted_at).is_(None),
        )
    ).first()
    if stage is None:
        raise HTTPException(status_code=404)
    return stage


def name_of(session: Session, user_id: int, stage_id: int | None) -> str | None:
    """The name of one of the user's stages (also a deleted one), or None."""
    if stage_id is None:
        return None
    return session.exec(
        select(InterviewStage.name).where(
            InterviewStage.id == stage_id, InterviewStage.user_id == user_id
        )
    ).first()


# --- The default stage --------------------------------------------------------------------


def add_default(session: Session, user: User) -> InterviewStage:
    """The first stage of a new account, in the caller's transaction (no commit)."""
    stage = InterviewStage(user_id=user.id, name=DEFAULT_STAGE_NAME, position=0)
    session.add(stage)
    return stage


def first_stage(session: Session, user: User) -> InterviewStage:
    """The leftmost live stage; for write paths only. Makes the default stage if the
    user has none (flush, no commit: the caller commits with its own change)."""
    live = stages(session, user)
    if live:
        return live[0]
    stage = add_default(session, user)
    session.flush()
    return stage


# --- Changing stages ----------------------------------------------------------------------


def _clean_name(session: Session, user: User, name: str, except_id: int | None = None) -> str:
    """The name without spaces around it, if it can be used; otherwise StageProblem.
    Names are compared like the search (D-067): "İ" and "i", "Ö" and "o" are equal."""
    # Imported here: application_service imports this module (first_stage).
    from app.services.application_service import search_key

    name = " ".join(_CONTROL.sub(" ", name or "").split())
    if not name:
        raise StageProblem("Enter a name.")
    if len(name) > MAX_STAGE_NAME:
        raise StageProblem(f"Use {MAX_STAGE_NAME} characters or fewer.")
    key = search_key(name)
    for stage in stages(session, user):
        if stage.id != except_id and search_key(stage.name) == key:
            raise StageProblem("A stage with this name exists.")
    return name


def create(session: Session, user: User, name: str) -> InterviewStage:
    """A new stage at the right end of Interview."""
    live = stages(session, user)
    if len(live) >= MAX_STAGES:
        raise StageProblem(
            f"Interview has the most stages allowed ({MAX_STAGES}). Delete one first."
        )
    stage = InterviewStage(
        user_id=user.id, name=_clean_name(session, user, name), position=len(live)
    )
    session.add(stage)
    _purge(session, user)  # also here, so deleted rows never pile up (security review)
    session.commit()
    session.refresh(stage)
    return stage


def rename(session: Session, user: User, stage: InterviewStage, name: str) -> None:
    stage.name = _clean_name(session, user, name, except_id=stage.id)
    stage.updated_at = utcnow()
    session.add(stage)
    session.commit()


def _number(live: list[InterviewStage]) -> None:
    for position, stage in enumerate(live):
        if stage.position != position:
            stage.position = position
            stage.updated_at = utcnow()


def reorder(session: Session, user: User, ids: list[int]) -> None:
    """Put the stages in the order of `ids`, which must hold every live stage of the
    user exactly once (an old screen or another user's id: BadOrder, nothing changes)."""
    live = {stage.id: stage for stage in stages(session, user)}
    if len(ids) != len(live) or set(ids) != set(live):
        raise BadOrder
    _number([live[stage_id] for stage_id in ids])
    session.commit()


# --- Deleting, with Undo ------------------------------------------------------------------


def cards_in(session: Session, user: User, stage_id: int) -> list[Application]:
    """Every card in a stage, archived ones too, in board order (archived last).
    Deleted ones too (D-226): a stage delete moves them, so their Undo never puts
    them into a hidden column."""
    return list(
        session.exec(
            select(Application)
            .where(
                Application.user_id == user.id,
                Application.status == "interview",
                Application.interview_stage_id == stage_id,
            )
            .order_by(col(Application.archived), col(Application.position), col(Application.id))
        )
    )


def _renumber_cards(cards: list[Application]) -> None:
    """Positions 0, 1, 2… for the cards on the board (archived cards have no place, D-063;
    deleted ones are not on the board, D-226)."""
    on_board = (card for card in cards if not card.archived and card.deleted_at is None)
    for position, card in enumerate(on_board):
        card.position = position


def delete(
    session: Session, user: User, stage: InterviewStage, target: InterviewStage | None
) -> tuple[list[int], int, InterviewStage]:
    """Hide `stage` and move all its cards, archived ones too (so Restore never puts a
    card into a hidden column), to the end of `target`. Returns (moved card ids, the
    stage's old place, target) for the Undo token."""
    live = stages(session, user)
    if len(live) <= 1:
        raise StageProblem("Interview keeps at least one stage.")
    others = [other for other in live if other.id != stage.id]
    if target is None:
        target = others[0]
    if target.id == stage.id or target not in others:
        raise StageProblem("Choose another stage for its jobs.")

    old_place = live.index(stage)
    # Read both columns before changing anything: afterwards (autoflush) the target's
    # query would already see the moved cards and count them twice.
    moving = cards_in(session, user, stage.id)
    staying = cards_in(session, user, target.id)
    for card in moving:
        card.interview_stage_id = target.id
    _renumber_cards(staying + moving)  # the target's own cards first, then these
    stage.deleted_at = utcnow()
    stage.updated_at = utcnow()
    _number(others)
    _purge(session, user)
    session.commit()
    return [card.id for card in moving], old_place, target


def deleted_stamp(stage: InterviewStage) -> str:
    """When the stage was deleted, as text for the Undo token."""
    return as_utc(stage.deleted_at).isoformat() if stage.deleted_at else ""


def undo_delete(
    session: Session,
    user: User,
    stage_id: int,
    target_id: int,
    card_ids: list[int],
    place: int,
    deleted_at: str | None = None,
) -> InterviewStage:
    """Bring a deleted stage back at its old place, with the cards that are still where
    the delete put them. Refused (StageProblem) if it is no longer deleted, the board
    has the most stages, or a live stage has its name now."""
    # Imported here: application_service imports this module (first_stage).
    from app.services.application_service import search_key

    stage = session.exec(
        select(InterviewStage).where(
            InterviewStage.id == stage_id,
            InterviewStage.user_id == user.id,
            col(InterviewStage.deleted_at).is_not(None),
        )
    ).first()
    # Only this delete: if the stage came back and was deleted again, an older token
    # no longer fits (`deleted_at` differs).
    if stage is None or (deleted_at is not None and deleted_stamp(stage) != deleted_at):
        raise StageProblem("Nothing to undo.")
    live = stages(session, user)
    if len(live) >= MAX_STAGES:
        raise StageProblem(
            f"Interview has the most stages allowed ({MAX_STAGES}). Delete one first."
        )
    if any(search_key(other.name) == search_key(stage.name) for other in live):
        raise StageProblem("A stage with this name exists now, so it can't come back.")

    stage.deleted_at = None
    stage.updated_at = utcnow()
    live.insert(min(max(place, 0), len(live)), stage)
    _number(live)

    wanted = set(card_ids)
    left, back = [], []
    for card in cards_in(session, user, target_id):
        (back if card.id in wanted else left).append(card)
    for card in back:
        card.interview_stage_id = stage.id
    _renumber_cards(left)
    _renumber_cards(back)
    session.commit()
    session.refresh(stage)
    return stage


def _purge(session: Session, user: User) -> None:
    """Remove this user's stages deleted longer ago than KEEP_DELETED: their Undo is
    over and no card points to them (the cards moved when the stage was deleted), so
    deleted names don't stay around (D-086)."""
    cutoff = utcnow() - KEEP_DELETED
    old = session.exec(
        select(InterviewStage).where(
            InterviewStage.user_id == user.id,
            col(InterviewStage.deleted_at).is_not(None),
            col(InterviewStage.deleted_at) < cutoff,
        )
    )
    for stage in old:
        session.delete(stage)
