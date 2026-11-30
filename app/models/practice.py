"""Mock interview practice (SPEC §5.7b; M15c, D-211).

Claude Desktop runs the practice interview in the chat (typed or by voice) and saves
it here through the local MCP server: one row per session, the questions with a short
summary of the user's answer, Claude's feedback and a rating inside (JSON). The user
reads them in Interview prep and can keep an answer as a draft for a likely question.
"""

import datetime as dt

from sqlalchemy import JSON, Column, Text
from sqlmodel import Field, SQLModel

from app.models.base import created_at_field, updated_at_field

RATINGS = ("strong", "ok", "needs_work")
MAX_PER_APPLICATION = 50  # practice sessions per application (D-211)
MAX_ITEMS = 20  # questions per session


class PracticeSession(SQLModel, table=True):
    __tablename__ = "practicesession"

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", ondelete="CASCADE", index=True)
    application_id: int = Field(foreign_key="application.id", ondelete="CASCADE", index=True)
    source: str = Field(max_length=20)  # claude_desktop / assistant
    language: str = Field(default="", max_length=10)
    summary: str = Field(default="", sa_column=Column(Text, nullable=False, default=""))
    # [{question, answer_summary, feedback, rating, saved_question_id}]
    items: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))

    created_at: dt.datetime = created_at_field()
    updated_at: dt.datetime = updated_at_field()
