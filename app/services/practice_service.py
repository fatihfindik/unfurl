"""Mock interview practice (SPEC §5.7b, §6.7; M15c, D-211).

Claude Desktop asks the questions in the chat and saves the session with
save_practice_session: one row, each question with a short summary of the answer,
Claude's feedback and a rating. Claude never changes or deletes a session; at
MAX_PER_APPLICATION saving is refused and the user deletes old ones in the app.

"Save as answer draft" keeps one answer for a likely question in Interview prep (one
record): a new question, or, if a likely question with the same text exists, the
answer goes below its draft, never over it. Undo takes exactly that back.
"""

import datetime as dt
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func
from sqlmodel import Session, col, select

from app.models import Application, InterviewQuestion, PracticeSession, User
from app.models.base import utcnow
from app.models.interview import MAX_ANSWER, MAX_QUESTIONS
from app.models.practice import MAX_ITEMS, MAX_PER_APPLICATION, RATINGS
from app.services import clock, interview_prep_service, trash_service
from app.services.application_service import MAX_ID

RATING_NAMES = {"strong": "Strong", "ok": "OK", "needs_work": "Needs work"}
FULL = (
    f"This application has {MAX_PER_APPLICATION} saved practice sessions already. "
    "Delete older ones in Unfurl first."
)
TOO_LONG = "The answer draft would get too long. Shorten it in Interview prep first."


class Full(Exception):
    pass


class Archived(Exception):
    pass


class TooLong(Exception):
    pass


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=300)
    answer_summary: str = Field(default="", max_length=2000)
    feedback: str = Field(min_length=1, max_length=2000)
    rating: Literal["strong", "ok", "needs_work"]


class PracticeInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    items: list[Item] = Field(min_length=1, max_length=MAX_ITEMS)
    summary: str = Field(default="", max_length=1000)
    language: str = Field(default="", max_length=10)


def count(session: Session, user: User, application: Application) -> int:
    return session.exec(
        select(func.count())
        .select_from(PracticeSession)
        .where(
            PracticeSession.user_id == user.id,
            PracticeSession.application_id == application.id,
        )
    ).one()


def save(
    session: Session,
    user: User,
    application: Application,
    data: PracticeInput,
    source: str = "claude_desktop",
) -> PracticeSession:
    if application.user_id != user.id:
        raise HTTPException(status_code=404)
    if application.archived:
        raise Archived
    if count(session, user, application) >= MAX_PER_APPLICATION:
        raise Full
    row = PracticeSession(
        user_id=user.id,
        application_id=application.id,
        source=source,
        language=data.language,
        summary=data.summary,
        items=[item.model_dump() | {"saved_question_id": None} for item in data.items],
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def history(session: Session, user: User, application: Application) -> list[PracticeSession]:
    """The application's practice sessions, newest first."""
    return list(
        session.exec(
            select(PracticeSession)
            .where(
                PracticeSession.user_id == user.id,
                PracticeSession.application_id == application.id,
            )
            .order_by(col(PracticeSession.created_at).desc(), col(PracticeSession.id).desc())
        )
    )


def counts(row: PracticeSession) -> dict[str, int]:
    """{rating: how many}, for the session's badges."""
    found = {rating: 0 for rating in RATINGS}
    for item in row.items:
        if item.get("rating") in found:
            found[item["rating"]] += 1
    return found


def get_owned(session: Session, user: User, session_id) -> PracticeSession:
    try:
        number = int(session_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=404) from None
    if not 0 < number <= MAX_ID:
        raise HTTPException(status_code=404)
    row = session.exec(
        select(PracticeSession).where(
            PracticeSession.id == number, PracticeSession.user_id == user.id
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=404)
    return row


# --- "Save as answer draft" -------------------------------------------------------------------


def _same(a: str, b: str) -> bool:
    return " ".join(a.split()).casefold() == " ".join(b.split()).casefold()


def save_answer_draft(
    session: Session, user: User, application: Application, row: PracticeSession, index
) -> tuple[InterviewQuestion, int]:
    """Keep the answer of item `index` as an answer draft, in one transaction with its
    Undo copy (security review M15c, E3). Returns the question and the copy's id. An
    item kept already is refused (E1)."""
    try:
        number = int(index)
    except (TypeError, ValueError):
        raise HTTPException(status_code=404) from None
    if not 0 <= number < len(row.items) or not isinstance(row.items[number], dict):
        raise HTTPException(status_code=404)
    item = row.items[number]
    if item.get("saved_question_id") is not None:
        raise HTTPException(status_code=409)
    question_text = interview_prep_service.clean_question(str(item.get("question") or "")[:300])
    answer = str(item.get("answer_summary") or "").strip()
    if not answer:
        raise HTTPException(status_code=409)
    if application.archived:
        raise interview_prep_service.Archived

    likely = interview_prep_service.questions_of(session, user, application)["likely"]
    existing = next((q for q in likely if _same(q.text, question_text)), None)
    day = clock.today().strftime("%-d %b %Y")
    if existing is None:
        if interview_prep_service.count_questions(session, user, application) >= MAX_QUESTIONS:
            raise interview_prep_service.TooManyQuestions
        question = InterviewQuestion(
            user_id=user.id,
            application_id=application.id,
            kind="likely",
            category="general",
            text=question_text,
            answer=answer[:MAX_ANSWER],
            position=interview_prep_service.next_position(session, user, application, "likely"),
        )
        session.add(question)
        if application.interview_prep_started_at is None:
            application.interview_prep_started_at = utcnow()
            session.add(application)
        session.flush()
        undo = {"created": True, "text": question.text, "category": question.category}
    else:
        before = existing.answer or ""
        added = f"From practice on {day}:\n{answer}"
        combined = f"{before}\n\n{added}" if before else added
        if len(combined) > MAX_ANSWER:
            raise TooLong
        existing.answer = combined
        session.add(existing)
        question = existing
        undo = {"created": False, "before": before or None}
    items = [dict(entry) for entry in row.items]
    items[number]["saved_question_id"] = question.id
    row.items = items
    session.add(row)
    copy = trash_service.remember(
        session,
        user,
        "answer_draft",
        undo
        | {
            "question_id": question.id,
            "answer": question.answer,
            "session_id": row.id,
            "index": number,
            "user_id": user.id,
            "application_id": application.id,
        },
    )
    session.commit()
    session.refresh(question)
    return question, copy.id


def undo_answer_draft(session: Session, user: User, payload: dict) -> None:
    """Take back "Save as answer draft" (not committed), only if the draft is still
    what it made: a new question goes, an added answer comes off again, and the item
    can be kept again (security review M15c, E2)."""
    if not isinstance(payload, dict) or payload.get("user_id") != user.id:
        raise trash_service.CannotRestore
    question_id = payload.get("question_id")
    if type(question_id) is not int:
        raise trash_service.CannotRestore
    question = session.get(InterviewQuestion, question_id)
    if question is None or question.user_id != user.id:
        raise trash_service.CannotRestore
    application = session.get(Application, question.application_id)
    if (
        application is None
        or application.user_id != user.id
        or application.archived
        or application.deleted_at is not None
    ):
        raise trash_service.CannotRestore
    if question.answer != payload.get("answer"):
        raise trash_service.CannotRestore  # changed since: keep the user's edit
    if payload.get("created") is True:
        if question.text != payload.get("text") or question.category != payload.get("category"):
            raise trash_service.CannotRestore
        session.delete(question)
    else:
        before = payload.get("before")
        question.answer = before if isinstance(before, str) else None
        session.add(question)
    row_id, index = payload.get("session_id"), payload.get("index")
    row = session.get(PracticeSession, row_id) if type(row_id) is int else None
    if row is not None and row.user_id == user.id and type(index) is int:
        if 0 <= index < len(row.items) and isinstance(row.items[index], dict):
            if row.items[index].get("saved_question_id") == question_id:
                items = [dict(entry) for entry in row.items]
                items[index]["saved_question_id"] = None
                row.items = items
                session.add(row)


# --- Deleting with Undo -------------------------------------------------------------------------


def delete(session: Session, user: User, row: PracticeSession) -> int:
    item = trash_service.remember(session, user, "practice_session", trash_service.payload_of(row))
    session.delete(row)
    session.commit()
    return item.id


def restore(session: Session, user: User, payload: dict) -> PracticeSession:
    if not isinstance(payload, dict) or payload.get("user_id") != user.id:
        raise trash_service.CannotRestore
    row = trash_service.row_from(PracticeSession, payload)
    if not isinstance(row.items, list) or not all(isinstance(i, dict) for i in row.items):
        raise trash_service.CannotRestore
    if type(row.application_id) is not int:
        raise trash_service.CannotRestore
    application = session.get(Application, row.application_id)
    if application is None or application.user_id != user.id or application.deleted_at is not None:
        raise trash_service.CannotRestore
    if count(session, user, application) >= MAX_PER_APPLICATION:
        raise trash_service.CannotRestore
    session.add(row)
    return row


def summary_for_claude(row: PracticeSession) -> dict:
    """A short look back for the next session (get_interview_prep)."""
    return {
        "saved_at": clock.local(row.created_at).date().isoformat()
        if isinstance(row.created_at, dt.datetime)
        else None,
        "summary": (row.summary or "")[:1000],
        "needs_work": [
            item.get("question") for item in row.items if item.get("rating") == "needs_work"
        ][:10],
    }
