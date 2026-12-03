"""Interview stages (UX1-B, D-218): the user's own columns inside Interview on the board.

The board has five statuses (SPEC §6.7). Interview can be split into stages, e.g.
"HR interview", "Technical interview", "Final": each stage is one column, in the
user's order (`position`). The rules (document locks, Next step, Interview prep)
follow the status only, so a stage is just a column and changes no rule.

Every user has at least one stage (made at sign-up, by migration 0028 for older
accounts). A deleted stage keeps its row for a while (`deleted_at`), so Undo can
bring it back with its cards; old deleted rows are removed later (stage_service).
The rules live in app/services/stage_service.py.
"""

import datetime as dt

from sqlmodel import Field, SQLModel

from app.models.base import created_at_field, datetime_column, updated_at_field

DEFAULT_STAGE_NAME = "Interview"
MAX_STAGE_NAME = 30
MAX_STAGES = 8  # live stages per user


class InterviewStage(SQLModel, table=True):
    __tablename__ = "interviewstage"

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", ondelete="CASCADE", index=True)
    name: str = Field(max_length=MAX_STAGE_NAME)
    position: int = Field(default=0)  # left to right among the live stages
    # Set when the stage is deleted (soft delete, so Undo can bring it back).
    deleted_at: dt.datetime | None = Field(default=None, sa_column=datetime_column(nullable=True))

    created_at: dt.datetime = created_at_field()
    updated_at: dt.datetime = updated_at_field()
