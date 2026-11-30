"""What Claude worked out for an application (SPEC §5.7, §5.7a; M15b, D-210).

Phase 1 (D-206): Claude runs in the user's Claude Desktop app and saves its results
here through the local MCP server; Unfurl never calls an AI itself (D-150). Phase 2
will save the same rows from the in-app assistant: `source` tells them apart.

Each run is one row: a fit check, or a review of one Canva copy with its comments
inside (JSON). Rows are only added, never changed by Claude; the user ticks comments
and deletes old rows in the app.
"""

import datetime as dt

from sqlalchemy import JSON, Column, Text
from sqlmodel import Field, SQLModel

from app.models.base import created_at_field, updated_at_field

SOURCES = ("claude_desktop", "assistant")
VERDICTS = ("strong_apply", "apply", "stretch", "skip")
SEVERITIES = ("critical", "moderate", "minor")
COMMENT_STATUSES = ("open", "done", "skipped")
MAX_PER_APPLICATION = 50  # fit checks per application (D-210)
MAX_PER_DOCUMENT = 50  # reviews per Canva copy (D-210)


class FitAnalysis(SQLModel, table=True):
    __tablename__ = "fitanalysis"

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", ondelete="CASCADE", index=True)
    application_id: int = Field(foreign_key="application.id", ondelete="CASCADE", index=True)
    source: str = Field(max_length=20)  # one of SOURCES
    verdict: str = Field(max_length=20)  # one of VERDICTS
    score: int | None = Field(default=None)  # 0-100
    summary: str = Field(default="", sa_column=Column(Text, nullable=False, default=""))
    # [{requirement, evidence}], [{requirement, severity, suggestion}], [text],
    # [{title, design_id}]: checked by app/services/fit_service.py before saving.
    matched: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    missing: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    talking_points: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    checked_documents: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    model: str | None = Field(default=None, max_length=100)

    created_at: dt.datetime = created_at_field()
    updated_at: dt.datetime = updated_at_field()


class DocumentReview(SQLModel, table=True):
    __tablename__ = "documentreview"

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", ondelete="CASCADE", index=True)
    application_id: int = Field(foreign_key="application.id", ondelete="CASCADE", index=True)
    # The Canva copy reviewed. Deleting the copy deletes its reviews; they travel in
    # its Undo copy and come back with it (D-210).
    external_document_id: int = Field(
        foreign_key="externaldocument.id", ondelete="CASCADE", index=True
    )
    source: str = Field(max_length=20)
    summary: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    # [{id, where, text, suggestion, status}], status one of COMMENT_STATUSES.
    comments: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))

    created_at: dt.datetime = created_at_field()
    updated_at: dt.datetime = updated_at_field()
