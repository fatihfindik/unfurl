"""Fit checks (SPEC §5.7, §9.4; M15b, D-210): "Should I apply?".

Phase 1: Claude Desktop reads the job (get_job_posting) and the user's Canva CV, says in
the chat what fits and what is missing, and saves it here with save_fit_analysis. Each
run is a new row; the Apply tab shows the newest and keeps the earlier ones. Claude never
changes or deletes a row (CLAUDE.md); when an application has MAX_PER_APPLICATION, saving
is refused until the user deletes old ones in the app (with Undo).
"""

from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func
from sqlmodel import Session, col, select

from app.models import Application, ApplicationEvent, FitAnalysis, User
from app.models.ai_result import MAX_PER_APPLICATION
from app.services import trash_service
from app.services.application_service import MAX_ID

VERDICT_NAMES = {
    "strong_apply": "Apply",
    "apply": "Apply",
    "stretch": "A stretch",
    "skip": "Skip it",
}
FULL = (
    f"This application has {MAX_PER_APPLICATION} saved fit checks already. "
    "Delete older checks in Unfurl first."
)


class Full(Exception):
    """The application has MAX_PER_APPLICATION fit checks."""


class Archived(Exception):
    """An archived application takes no new results."""


def _clean(value: str) -> str:
    return " ".join(value.split())


class Matched(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    requirement: str = Field(min_length=1, max_length=200)
    evidence: str = Field(default="", max_length=500)


class Missing(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    requirement: str = Field(min_length=1, max_length=200)
    severity: Literal["critical", "moderate", "minor"] = "moderate"
    suggestion: str = Field(default="", max_length=500)


class CheckedDocument(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=120)
    design_id: str = Field(default="", max_length=40)


class FitInput(BaseModel):
    """What save_fit_analysis takes (lengths and list sizes per SPEC §5.7)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    verdict: Literal["strong_apply", "apply", "stretch", "skip"]
    summary: str = Field(min_length=1, max_length=600)
    score: int | None = Field(default=None, ge=0, le=100)
    matched: list[Matched] = Field(default_factory=list, max_length=20)
    missing: list[Missing] = Field(default_factory=list, max_length=20)
    talking_points: list[str] = Field(default_factory=list, max_length=5)
    checked_documents: list[CheckedDocument] = Field(default_factory=list, max_length=4)

    @field_validator("talking_points")
    @classmethod
    def _points(cls, value: list[str]) -> list[str]:
        cleaned = [_clean(point)[:300] for point in value]
        return [point for point in cleaned if point]


def count(session: Session, user: User, application: Application) -> int:
    return session.exec(
        select(func.count())
        .select_from(FitAnalysis)
        .where(FitAnalysis.user_id == user.id, FitAnalysis.application_id == application.id)
    ).one()


def save(
    session: Session,
    user: User,
    application: Application,
    data: FitInput,
    source: str = "claude_desktop",
    model: str | None = None,
) -> FitAnalysis:
    """A new fit check for the user's application (committed), and a timeline line."""
    if application.user_id != user.id:
        raise HTTPException(status_code=404)
    if application.archived:
        raise Archived
    if count(session, user, application) >= MAX_PER_APPLICATION:
        raise Full
    fit = FitAnalysis(
        user_id=user.id,
        application_id=application.id,
        source=source,
        verdict=data.verdict,
        score=data.score,
        summary=data.summary.strip(),
        matched=[item.model_dump() for item in data.matched],
        missing=[item.model_dump() for item in data.missing],
        talking_points=data.talking_points,
        checked_documents=[item.model_dump() for item in data.checked_documents],
        model=model,
    )
    session.add(fit)
    session.add(
        ApplicationEvent(
            application_id=application.id,
            type="fit_analyzed",
            message=f"Fit check saved: {VERDICT_NAMES[data.verdict]}",
        )
    )
    session.commit()
    session.refresh(fit)
    return fit


def history(session: Session, user: User, application: Application) -> list[FitAnalysis]:
    """The application's fit checks, newest first."""
    return list(
        session.exec(
            select(FitAnalysis)
            .where(FitAnalysis.user_id == user.id, FitAnalysis.application_id == application.id)
            .order_by(col(FitAnalysis.created_at).desc(), col(FitAnalysis.id).desc())
        )
    )


def get_owned(session: Session, user: User, fit_id) -> FitAnalysis:
    try:
        number = int(fit_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=404) from None
    if not 0 < number <= MAX_ID:
        raise HTTPException(status_code=404)
    fit = session.exec(
        select(FitAnalysis).where(FitAnalysis.id == number, FitAnalysis.user_id == user.id)
    ).first()
    if fit is None:
        raise HTTPException(status_code=404)
    return fit


def delete(session: Session, user: User, fit: FitAnalysis) -> int:
    """Delete a fit check in the app, with Undo (D-086). Returns the copy's id."""
    item = trash_service.remember(session, user, "fit_analysis", trash_service.payload_of(fit))
    session.delete(fit)
    session.commit()
    return item.id


def restore(session: Session, user: User, payload: dict) -> FitAnalysis:
    """Undo of a delete (not committed): back if the application is still the user's
    and has room (D-210)."""
    if payload.get("user_id") != user.id:
        raise trash_service.CannotRestore
    fit = trash_service.row_from(FitAnalysis, payload)
    application = session.get(Application, fit.application_id)
    if application is None or application.user_id != user.id or application.deleted_at is not None:
        raise trash_service.CannotRestore
    if count(session, user, application) >= MAX_PER_APPLICATION:
        raise trash_service.CannotRestore
    session.add(fit)
    return fit
