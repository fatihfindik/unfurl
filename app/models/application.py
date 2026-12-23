"""Applications (SPEC §5.5, §5.6): a saved job and what happened to it.

An application sits in one column of the board (`status`) at a place in that column
(`position`). Every change that matters writes an ApplicationEvent; the events are the
timeline, and Undo removes the event it takes back (D-064).

Only the columns M4a uses are here (D-061); next step, interview, notes and
documents come with M4b and M4c. The rules live in app/services/application_service.py.
"""

import datetime as dt

from sqlalchemy import JSON, Column, ForeignKey, Index, Integer, Text
from sqlmodel import Field, SQLModel, col

from app.models.base import created_at_field, datetime_column, updated_at_field, utcnow
from app.models.profile import SHORT_TEXT

# Stored as text, not as database enums (like User.plan, D-025).
STATUSES = ("saved", "applied", "interview", "offer", "rejected", "withdrawn")
# The columns of the board, in order. "withdrawn" has no column yet.
BOARD_STATUSES = ("saved", "applied", "interview", "offer", "rejected")
REMOTE_TYPES = ("onsite", "hybrid", "remote", "unknown")
SOURCES = (
    "linkedin",
    "stepstone",
    "karriere_at",
    "indeed",
    "xing",
    "ams",
    "company_site",
    "other",
    "manual",
)
# The sources a user can filter by ("other" is never set by hand).
FILTER_SOURCES = (
    "linkedin",
    "stepstone",
    "karriere_at",
    "indeed",
    "xing",
    "ams",
    "company_site",
    "manual",
)
EVENT_TYPES = (
    "created",
    "status_changed",
    "archived",
    "restored",
    "note_added",
    "interview_scheduled",
    "next_step_changed",
    "stage_changed",  # moved between two Interview stages (D-218)
)
# The next step's kinds (SPEC §6.13). Only a next step the user set by hand is stored;
# the automatic one is worked out from the status (D-073, next_step_service).
NEXT_ACTION_TYPES = ("apply_by", "follow_up", "interview", "thank_you", "reply_offer", "custom")
INTERVIEW_TYPES = ("video", "phone", "onsite")
MAX_NOTE = 2000  # a note on the timeline
MAX_NOTES = 5000  # the "Notes" field in Details

# Job links are often long (tracking parameters), longer than profile links.
JOB_URL_TEXT = 2000
# The page text the extension will send later is cut at this length (SPEC §5.5).
MAX_DESCRIPTION = 50_000


class Application(SQLModel, table=True):
    __tablename__ = "application"
    __table_args__ = (
        # The board reads one user's cards column by column, in order.
        Index("ix_application_board", "user_id", "archived", "status", "position"),
        # "Already saved" in the extension looks a job up by its canonical link (D-138).
        Index("ix_application_canonical_url", "user_id", "canonical_url"),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", ondelete="CASCADE", index=True)

    company: str = Field(max_length=SHORT_TEXT)
    job_title: str = Field(max_length=SHORT_TEXT)
    location: str | None = Field(default=None, max_length=SHORT_TEXT)
    remote_type: str = Field(default="unknown", max_length=10)  # one of REMOTE_TYPES
    job_url: str | None = Field(default=None, max_length=JOB_URL_TEXT)
    # job_url in one form per job (url_service.canonical_url); not unique on purpose.
    canonical_url: str | None = Field(default=None, max_length=JOB_URL_TEXT)
    source: str = Field(default="manual", max_length=20)  # one of SOURCES
    description_raw: str = Field(default="", sa_column=Column(Text, nullable=False))

    status: str = Field(default="saved", max_length=10)  # one of STATUSES
    # The place in the board column, 0 at the top. Archived cards keep their last
    # number but aren't counted (D-063).
    position: int = Field(default=0)
    applied_at: dt.date | None = Field(default=None)  # UTC date for now (D-061)
    archived: bool = Field(default=False)
    # Deleted by the user (UX2-B, D-226): hidden at once, Undo clears it, and a few
    # minutes later trash_service.purge_old deletes the row for real (its children go
    # with it, the database's ondelete rules). Shown nowhere while set: every query
    # that shows jobs goes through application_service.live().
    deleted_at: dt.datetime | None = Field(
        default=None, sa_column=datetime_column(nullable=True, index=True)
    )
    # Next step set by hand (D-073). next_action_manual with no type means "done,
    # nothing until the status changes". A status change clears all four.
    next_action_type: str | None = Field(default=None, max_length=20)  # NEXT_ACTION_TYPES
    next_action_at: dt.datetime | None = Field(
        default=None, sa_column=datetime_column(nullable=True)
    )
    next_action_note: str | None = Field(default=None, max_length=SHORT_TEXT)
    next_action_manual: bool = Field(default=False)
    # Interview (the modal). A time of 00:00 for the user means "no time given".
    interview_at: dt.datetime | None = Field(default=None, sa_column=datetime_column(nullable=True))
    interview_type: str | None = Field(default=None, max_length=10)  # INTERVIEW_TYPES
    interview_with: str | None = Field(default=None, max_length=SHORT_TEXT)
    # Details (the form on the detail page, D-075).
    posting_closes_at: dt.date | None = Field(default=None)
    contact_name: str | None = Field(default=None, max_length=SHORT_TEXT)
    contact_email: str | None = Field(default=None, max_length=320)
    salary_text: str | None = Field(default=None, max_length=SHORT_TEXT)
    notes: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    # The CV used for this application now (D-080). A CV can be the current one of one
    # application only (unique). use_alter: application and cvdocument point at each
    # other, so this constraint is added after both tables exist.
    # The Interview stage (column) the card is in (D-218). Only set while the status
    # is "interview"; every other status has None.
    interview_stage_id: int | None = Field(
        default=None, foreign_key="interviewstage.id", ondelete="SET NULL", index=True
    )
    cv_id: int | None = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey(
                "cvdocument.id",
                ondelete="SET NULL",
                use_alter=True,
                name="fk_application_cv_id_cvdocument",
            ),
            nullable=True,
            unique=True,
        ),
    )
    # The cover letter used for this application now (D-157): the same rules as cv_id.
    cover_letter_id: int | None = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey(
                "coverletter.id",
                ondelete="SET NULL",
                use_alter=True,
                name="fk_application_cover_letter_id_coverletter",
            ),
            nullable=True,
            unique=True,
        ),
    )
    # The Canva copies used for this application now (D-207): the same rules as cv_id.
    # For one kind, at most one of the Unfurl document and the Canva copy is linked.
    canva_cv_id: int | None = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey(
                "externaldocument.id",
                ondelete="SET NULL",
                use_alter=True,
                name="fk_application_canva_cv_id_externaldocument",
            ),
            nullable=True,
            unique=True,
        ),
    )
    canva_letter_id: int | None = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey(
                "externaldocument.id",
                ondelete="SET NULL",
                use_alter=True,
                name="fk_application_canva_letter_id_externaldocument",
            ),
            nullable=True,
            unique=True,
        ),
    )
    # Interview prep (M14a): the company and role notes (D-177), and when the prep was
    # started, so the starter questions are added only once (D-178).
    interview_notes: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    interview_prep_started_at: dt.datetime | None = Field(
        default=None, sa_column=datetime_column(nullable=True)
    )

    # Hidden from Needs attention until then (D-074).
    snoozed_until: dt.datetime | None = Field(
        default=None, sa_column=datetime_column(nullable=True)
    )

    # "Updated" on cards and in the list: changes on add, status change, archive and
    # restore only. Not updated_at: moving one card renumbers its neighbours, and
    # that must not make them look changed (D-061).
    last_activity_at: dt.datetime = Field(
        default_factory=utcnow, sa_column=datetime_column(nullable=False)
    )

    created_at: dt.datetime = created_at_field()
    updated_at: dt.datetime = updated_at_field()


class ApplicationEvent(SQLModel, table=True):
    """One line of an application's timeline. Read only through an application that
    was already checked to belong to the user, never by id alone."""

    __tablename__ = "applicationevent"

    id: int | None = Field(default=None, primary_key=True)
    application_id: int = Field(foreign_key="application.id", ondelete="CASCADE", index=True)
    type: str = Field(max_length=30)  # one of EVENT_TYPES
    from_status: str | None = Field(default=None, max_length=10)
    to_status: str | None = Field(default=None, max_length=10)
    message: str | None = Field(default=None, sa_column=Column(Text, nullable=True))  # a note: long

    created_at: dt.datetime = created_at_field()
    updated_at: dt.datetime = updated_at_field()


def live(query):
    """`query` without deleted applications (UX2-B, D-226). Every query that SHOWS jobs
    uses it, so a deleted job is gone at once everywhere. Queries that keep links
    whole for an Undo (a restored CV going back to its job, a unique Canva link)
    leave it out on purpose and say so in a comment. It lives here, next to the
    model, so every service can import it without import cycles."""
    return query.where(col(Application.deleted_at).is_(None))


DOC_TYPES = ("cv", "cover_letter")


class ApplicationDocument(SQLModel, table=True):
    """What was sent with an application (SPEC §5.4b, D-083): "what exactly did I send
    to this company?". The content is a full copy, so it stays even if the document
    changes or is deleted later."""

    __tablename__ = "applicationdocument"

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", ondelete="CASCADE", index=True)
    application_id: int = Field(foreign_key="application.id", ondelete="CASCADE", index=True)
    doc_type: str = Field(max_length=20)  # one of DOC_TYPES
    # The locked document: a CV in document_id, a cover letter in cover_letter_id
    # (D-159), the one that fits doc_type. Both become empty if it is ever deleted.
    document_id: int | None = Field(
        default=None, foreign_key="cvdocument.id", ondelete="SET NULL", index=True
    )
    cover_letter_id: int | None = Field(
        default=None, foreign_key="coverletter.id", ondelete="SET NULL", index=True
    )
    # A locked Canva copy (D-208). At most one of the three document columns is set.
    external_document_id: int | None = Field(
        default=None, foreign_key="externaldocument.id", ondelete="SET NULL", index=True
    )
    content_snapshot: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    sent_at: dt.datetime = Field(default_factory=utcnow, sa_column=datetime_column(nullable=False))

    created_at: dt.datetime = created_at_field()
    updated_at: dt.datetime = updated_at_field()
