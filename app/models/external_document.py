"""Canva documents (SPEC §5.4c, D-207): CVs and cover letters that live in Canva.

Unfurl never calls Canva. It keeps the link (rebuilt from the design id), a title the
user (or Claude, through MCP) gives, and later the PDF that was sent (D-208, M15a2).

Like Unfurl's own documents there is a master and copies: each user has at most one
master per kind (cv / cover_letter); a copy made for a job points to it with
`parent_id` and to the job with `application_id`. Which copy an application uses now
is Application.canva_cv_id / canva_letter_id. The rules are in
app/services/canva_service.py.
"""

import datetime as dt

from sqlalchemy import Index, column, true
from sqlmodel import Field, SQLModel

from app.models.base import created_at_field, datetime_column, updated_at_field

KINDS = ("cv", "cover_letter")
STATUSES = ("draft", "locked")
TITLE_TEXT = 120
URL_TEXT = 500
DESIGN_ID_TEXT = 40
MAX_PER_USER = 500  # Canva documents per user (D-207)


class ExternalDocument(SQLModel, table=True):
    __tablename__ = "externaldocument"
    __table_args__ = (
        # At most one master per user and kind (a partial index, like CVDocument).
        Index(
            "uq_externaldocument_master_per_kind",
            "user_id",
            "kind",
            unique=True,
            sqlite_where=column("is_master").is_(true()),
            postgresql_where=column("is_master").is_(true()),
        ),
        # The same Canva design is added only once per user (MCP returns the old one).
        Index("uq_externaldocument_user_design", "user_id", "canva_design_id", unique=True),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", ondelete="CASCADE", index=True)

    kind: str = Field(max_length=20)  # one of KINDS
    is_master: bool = Field(default=False)
    # The master this copy was made from. Emptied when the master is deleted.
    parent_id: int | None = Field(
        default=None, foreign_key="externaldocument.id", ondelete="SET NULL"
    )
    # The job this copy was made for (lineage, like CVDocument.application_id, D-080).
    application_id: int | None = Field(
        default=None, foreign_key="application.id", ondelete="SET NULL", index=True
    )

    title: str = Field(max_length=TITLE_TEXT)
    # Always "https://www.canva.com/design/{id}/edit", rebuilt from the id: a share
    # token in the pasted link is never stored (D-207).
    canva_url: str = Field(max_length=URL_TEXT)
    canva_design_id: str = Field(max_length=DESIGN_ID_TEXT)
    language: str | None = Field(default=None, max_length=2)  # one of CV_LANGUAGES

    status: str = Field(default="draft", max_length=10)  # one of STATUSES
    locked_at: dt.datetime | None = Field(default=None, sa_column=datetime_column(nullable=True))

    # The PDF that was sent (M15a2, D-208). pdf_path is inside UPLOAD_DIR/sent and never
    # leaves the server; pdf_name is only the name shown to the user.
    pdf_path: str | None = Field(default=None, max_length=255)
    pdf_name: str | None = Field(default=None, max_length=TITLE_TEXT)
    pdf_size: int | None = Field(default=None)
    pdf_uploaded_at: dt.datetime | None = Field(
        default=None, sa_column=datetime_column(nullable=True)
    )

    created_at: dt.datetime = created_at_field()
    updated_at: dt.datetime = updated_at_field()

    @property
    def is_locked(self) -> bool:
        return self.status == "locked"
