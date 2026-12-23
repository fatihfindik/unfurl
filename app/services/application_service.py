"""Rules for applications (SPEC §5.5, §5.6, §6.7; D-061…D-066).

Routes only call this module. Every query filters by user_id (CLAUDE.md).
"""

import datetime as dt
import hashlib
import re
import unicodedata
from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, delete, func, select, update

from app.models import (
    Application,
    ApplicationDocument,
    ApplicationEvent,
    CoverLetter,
    CVDocument,
    ExternalDocument,
    InterviewStage,
    User,
)
from app.models.application import BOARD_STATUSES, INTERVIEW_TYPES, NEXT_ACTION_TYPES, live
from app.models.base import as_utc, utcnow
from app.services import (
    clock,
    cover_letter_service,
    document_service,
    profile_service,
    stage_service,
)
from app.services import next_step_service as next_step_text
from app.services.url_service import canonical_url, detect_source

MAX_APPLICATIONS_PER_USER = 2000  # archived ones count too (D-061)
MAX_ID = profile_service.MAX_ID

# Sources that only come from a link: without a link they become "manual" again.
SOURCES_FROM_LINKS = ("linkedin", "stepstone", "karriere_at", "indeed", "xing", "company_site")


def source_from_link(job_url: str | None, current: str) -> str:
    """The source a job gets from its link. Without a link, a source that came from
    an old link becomes "manual"; any other one ("other", "manual") stays."""
    if job_url:
        return detect_source(job_url)
    return "manual" if current in SOURCES_FROM_LINKS else current


class TooManyApplications(Exception):
    """The user already has MAX_APPLICATIONS_PER_USER applications."""


class NotOnBoard(Exception):
    """The status is not a column of the board, or the card is archived."""


class CannotLink(Exception):
    """This CV can't be linked or unlinked here (locked, a master, someone else's, or
    used by another application)."""


class BadColumn(Exception):
    """The board column a card should go to doesn't exist (any more): an unknown or
    deleted Interview stage, or another user's (D-218)."""


class NothingToUndo(Exception):
    """The action was already undone, or something changed the application since."""


def today() -> dt.date:
    """Today's date where the user is (D-071; was UTC in M4a)."""
    return clock.today()


def get_owned_application(
    session: Session, user: User, application_id, *, lock: bool = False
) -> Application:
    """The application `application_id` if it belongs to `user`, otherwise 404.

    Another user's application and one that doesn't exist give the same answer
    (SPEC §10.1). The id comes from the URL as text; anything that isn't a valid
    id is a 404 too.
    """
    try:
        number = int(application_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=404) from None
    if not 0 < number <= MAX_ID:
        raise HTTPException(status_code=404)
    # A deleted job is a 404 too (D-226): every page and request reached by its id.
    query = live(
        select(Application).where(Application.id == number, Application.user_id == user.id)
    )
    if lock:
        # Undo reads, compares and writes: on Postgres the row stays locked until the
        # commit, so a change at the same moment waits (security review M4b, 2).
        # SQLite has no row locks and runs one write at a time anyway.
        query = query.with_for_update()
    application = session.exec(query).first()
    if application is None:
        raise HTTPException(status_code=404)
    return application


def column_of(
    session: Session, user: User, status: str, stage_id: int | None = None
) -> list[Application]:
    """The cards of one board column, top to bottom. Archived cards are not in it.

    A column is a status, and inside Interview also a stage (D-218): pass the card's
    `interview_stage_id` with "interview". Cards keep their place (`position`) per
    column, so each Interview stage is numbered on its own (D-063)."""
    query = live(
        select(Application).where(
            Application.user_id == user.id,
            Application.status == status,
            col(Application.archived).is_(False),
        )
    )
    if status == "interview":
        stage = Application.interview_stage_id
        query = query.where(stage == stage_id if stage_id is not None else col(stage).is_(None))
    return list(session.exec(query.order_by(col(Application.position), col(Application.id))))


def live_stage_id(session: Session, user: User, stage_id) -> int:
    """`stage_id` if it is a live Interview stage of this user, else BadColumn."""
    if type(stage_id) is not int or not 0 < stage_id <= MAX_ID:
        raise BadColumn
    if stage_id not in {stage.id for stage in stage_service.stages(session, user)}:
        raise BadColumn
    return stage_id


def _stage_for(
    session: Session, user: User, application: Application, status: str, stage_id: int | None
) -> int | None:
    """The Interview stage a card in `status` goes to (D-218): None outside Interview;
    else the given stage, else the one it is in already, else the leftmost stage."""
    if status != "interview":
        return None
    if stage_id is not None:
        return stage_id
    if application.status == "interview" and application.interview_stage_id is not None:
        return application.interview_stage_id
    return stage_service.first_stage(session, user).id


@dataclass(frozen=True)
class Filters:
    """What the user narrowed the jobs down to (SPEC §6.7). Empty means "all".
    The router only passes values it checked against the known lists."""

    q: str = ""  # search text: company, job title or city
    source: str = ""
    mode: str = ""  # remote_type
    status: str = ""  # list view only (the summary cards, D-070)
    archived: bool = False  # "Show archived": archived jobs are shown too, faded


NO_FILTERS = Filters()


def _jobs(session: Session, user: User, filters: Filters) -> list[Application]:
    """The user's jobs that match `filters`; archived ones only with "Show archived".

    Source, work mode and status are filtered in SQL. The search text is compared in
    Python with search_key (D-067): SQLite's lower() only knows A-Z, and "istanbul"
    must find "İstanbul" in both databases. A user has at most 2,000 jobs."""
    query = live(
        select(Application).where(
            Application.user_id == user.id,
            col(Application.status).in_(BOARD_STATUSES),
        )
    )
    if not filters.archived:
        query = query.where(col(Application.archived).is_(False))
    if filters.source:
        query = query.where(Application.source == filters.source)
    if filters.mode:
        query = query.where(Application.remote_type == filters.mode)
    if filters.status:
        query = query.where(Application.status == filters.status)
    # Archived cards come last in their column (D-063): they have no place in the order.
    order = (col(Application.archived), col(Application.position), col(Application.id))
    jobs = list(session.exec(query.order_by(*order)))
    words = search_key(filters.q).split()
    if words:
        jobs = [job for job in jobs if matches(job, words)]
    return jobs


def matches(job: Application, words: list[str]) -> bool:
    """True if every word of the search is in the company, the job title or the place.
    ("acme vienna" finds the Acme job in Vienna.)"""
    text = " ".join(search_key(value) for value in (job.company, job.job_title, job.location))
    return all(word in text for word in words)


def board(
    session: Session, user: User, filters: Filters = NO_FILTERS
) -> dict[str, list[Application]]:
    """Every column of the board with its cards: {"saved": [...], "applied": [...], …},
    top to bottom; archived cards (with "Show archived") at the bottom."""
    columns: dict[str, list[Application]] = {status: [] for status in BOARD_STATUSES}
    for card in _jobs(session, user, filters):
        columns[card.status].append(card)
    return columns


@dataclass
class Column:
    """One column of the board: a status, or inside Interview one stage (D-218)."""

    key: str  # "saved" … "rejected", or "interview-<stage id>"
    status: str
    stage: InterviewStage | None
    cards: list[Application]


def board_columns(session: Session, user: User, filters: Filters = NO_FILTERS) -> list[Column]:
    """The board's columns left to right, each with its cards top to bottom (archived
    ones at the bottom, with "Show archived"). Interview has one column per stage."""
    stages = stage_service.stages(session, user)
    columns: list[Column] = []
    for status in BOARD_STATUSES:
        if status == "interview" and stages:
            columns += [Column(f"interview-{s.id}", status, s, []) for s in stages]
        else:  # also Interview for an account without stages (reads never write)
            columns.append(Column(status, status, None, []))
    by_key = {column.key: column for column in columns}
    first_interview = next(column for column in columns if column.status == "interview")
    for card in _jobs(session, user, filters):
        key = f"interview-{card.interview_stage_id}" if card.status == "interview" else card.status
        if key in by_key:
            by_key[key].cards.append(card)
        else:  # an interview card without a (live) stage: never with our own data
            first_interview.cards.append(card)
    return columns


# A column on the board, as the browser names it: a status, or "interview-<stage id>".
_STAGE_COLUMN = re.compile(r"interview-([1-9][0-9]{0,9})")


def parse_column(value: str) -> tuple[str, int | None] | None:
    """(status, stage id or None) of a column name, or None if it isn't one (D-218).
    Only the shape is checked here; the caller checks the stage is the user's."""
    if value in BOARD_STATUSES:
        return value, None
    found = _STAGE_COLUMN.fullmatch(value or "")
    if found and int(found.group(1)) <= MAX_ID:
        return "interview", int(found.group(1))
    return None


def counts(session: Session, user: User) -> dict[str, int]:
    """How many jobs each status has, archived ones not counted (the summary cards:
    they always show the whole picture, whatever the filters)."""
    rows = session.exec(
        live(
            select(Application.status, func.count()).where(
                Application.user_id == user.id,
                col(Application.status).in_(BOARD_STATUSES),
                col(Application.archived).is_(False),
            )
        ).group_by(Application.status)
    )
    found = dict(rows.all())
    return {status: found.get(status, 0) for status in BOARD_STATUSES}


# Letters that NFKD can't turn into a plain letter (the same list as the PDF file
# names, D-057): "ı" has no "i + accent" form.
_PLAIN_LETTERS = str.maketrans(
    {"ı": "i", "İ": "I", "ß": "ss", "ğ": "g", "Ğ": "G", "ø": "o", "Ø": "O"}
)


def search_key(text: str | None) -> str:
    """Text in the form used to compare and sort it (D-067): no accents, no capitals.
    "İstanbul", "istanbul" and "ISTANBUL" all become "istanbul"; "Österreich" becomes
    "osterreich". casefold() alone is not enough: "İ".casefold() is "i" plus a dot."""
    text = unicodedata.normalize("NFKD", (text or "").translate(_PLAIN_LETTERS))
    return "".join(c for c in text if not unicodedata.combining(c)).casefold()


def listing(
    session: Session, user: User, sort: str = "", filters: Filters = NO_FILTERS
) -> list[Application]:
    """The jobs for the list view. `sort` is "" (last updated first), "company"
    (A to Z) or "-company" (Z to A)."""
    jobs = _jobs(session, user, filters)
    # Sorted in Python: SQLite's lower() only knows A-Z, and both databases must agree.
    if sort in ("company", "-company"):
        jobs.sort(key=lambda job: (search_key(job.company), job.id), reverse=sort == "-company")
    else:
        jobs.sort(key=lambda job: (as_utc(job.last_activity_at), job.id), reverse=True)
    return jobs


def has_any(session: Session, user: User) -> bool:
    """True if the user has saved at least one job (archived ones count)."""
    first = session.exec(live(select(Application.id).where(Application.user_id == user.id))).first()
    return first is not None


def _renumber(cards: list[Application]) -> None:
    """Give the cards the positions 0, 1, 2, … in the order of the list."""
    for position, card in enumerate(cards):
        if card.position != position:
            card.position = position


def _add_event(session: Session, application: Application, type: str, **fields) -> ApplicationEvent:
    event = ApplicationEvent(application_id=application.id, type=type, **fields)
    session.add(event)
    return event


def create(
    session: Session,
    user: User,
    *,
    company: str,
    job_title: str,
    location: str | None = None,
    remote_type: str = "unknown",
    job_url: str | None = None,
    description_raw: str = "",
    status: str = "saved",
    salary_text: str | None = None,
    posting_closes_at: dt.date | None = None,
    stage_id: int | None = None,
    source: str | None = None,
) -> Application:
    """Save a new job at the top of its column, with a "created" event.
    The values were already checked by the form (app.schemas.application) or, from
    the extension, by app.schemas.ext_api (D-141). The source comes from the link,
    unless the caller says it came from AMS (the MCP server, D-224)."""
    # Deleted jobs still count until they are gone for real (D-226), so their Undo
    # never has to check the limit again.
    count = session.exec(
        select(func.count()).select_from(Application).where(Application.user_id == user.id)
    ).one()
    if count >= MAX_APPLICATIONS_PER_USER:
        raise TooManyApplications

    application = Application(
        user_id=user.id,
        company=company,
        job_title=job_title,
        location=location,
        remote_type=remote_type,
        job_url=job_url,
        canonical_url=canonical_url(job_url),
        source=source or detect_source(job_url),
        description_raw=description_raw,
        salary_text=salary_text,
        posting_closes_at=posting_closes_at,
        status=status,
        # SPEC §5.6: an application that is "applied" has the date it was sent.
        applied_at=today() if status == "applied" else None,
    )
    if stage_id is not None:
        stage_id = live_stage_id(session, user, stage_id)
    application.interview_stage_id = _stage_for(session, user, application, status, stage_id)
    _renumber([application, *column_of(session, user, status, application.interview_stage_id)])
    session.add(application)
    session.flush()  # gives the application its id, for the event
    _add_event(session, application, "created", to_status=status)
    session.commit()
    session.refresh(application)
    return application


def find_by_url(session: Session, user: User, url: str | None) -> Application | None:
    """The user's newest job with the same canonical link (D-138), archived ones too.
    The extension's "Already saved" and add_application use it."""
    canonical = canonical_url(url)
    if canonical is None:
        return None
    # A deleted job is not "already saved" (D-226): the same link can be added again.
    return session.exec(
        live(
            select(Application).where(
                Application.user_id == user.id, Application.canonical_url == canonical
            )
        ).order_by(col(Application.created_at).desc(), col(Application.id).desc())
    ).first()


def find_same_job(session: Session, user: User, company: str, job_title: str) -> list[Application]:
    """The user's jobs (archived ones too) with the same company and job title,
    compared like the search (D-067: no accents, no capitals). For a job added
    without a link, which find_by_url can't check (D-224)."""
    keys = (search_key(company), search_key(job_title))
    jobs = session.exec(live(select(Application).where(Application.user_id == user.id)))
    return [job for job in jobs if (search_key(job.company), search_key(job.job_title)) == keys]


def set_source(session: Session, application: Application, source: str) -> str:
    """Mark a job as found through AMS ("ams"), or work its source out from the
    link again ("from_link"). Returns the source it had before (D-224). The caller
    has already checked that the job is the user's."""
    previous = application.source
    if source == "ams":
        application.source = "ams"
    elif application.job_url:
        application.source = detect_source(application.job_url)
    else:
        application.source = "manual"
    session.add(application)
    session.commit()
    session.refresh(application)
    return previous


def move(
    session: Session,
    user: User,
    application: Application,
    status: str,
    after_id=None,
    *,
    stage_id: int | None = None,
) -> ApplicationEvent | None:
    """Put a card into the column `status`, right below the card `after_id` (or at the
    top when after_id is empty). Dragging a card on the board ends here (D-063).

    A new status writes a "status_changed" event, which is returned; moving a card
    inside its column only changes the order and returns None. The browser names
    the card above instead of a number, because with filters or "Show more" the
    cards on screen are not the whole column.

    Inside Interview, `stage_id` names the stage (D-218); without it the card stays in
    its stage, or goes to the leftmost one. Moving between two stages keeps the status,
    so no status rule runs: only a "stage_changed" event is written and returned.
    """
    if status not in BOARD_STATUSES or application.archived:
        raise NotOnBoard
    if stage_id is not None:
        stage_id = live_stage_id(session, user, stage_id)  # BadColumn otherwise
    stage_id = _stage_for(session, user, application, status, stage_id)
    above = get_owned_application(session, user, after_id) if after_id else None
    if above is not None and above.id == application.id:
        return None  # dropped where it was

    old_status = application.status
    old_stage = application.interview_stage_id
    column = column_of(session, user, status, stage_id)
    cards = [card for card in column if card.id != application.id]
    # If the card above is no longer in this column (an old screen), go to the top.
    index = cards.index(above) + 1 if above in cards else 0

    event = None
    if status != old_status:
        application.last_activity_at = utcnow()
        if status == "applied" and application.applied_at is None:
            application.applied_at = today()  # SPEC §5.6; a date already there stays
        event = _add_event(
            session, application, "status_changed", from_status=old_status, to_status=status
        )
        clear_next_step(application)  # a new status starts with its automatic next step
        if status in SENT_STATUSES:
            lock_sent_documents(session, user, application)  # D-082, D-159: one transaction
    elif stage_id != old_stage:
        # Another Interview stage: the status and its rules stay (D-218).
        application.last_activity_at = utcnow()
        name = stage_service.name_of(session, user.id, stage_id)
        event = _add_event(session, application, "stage_changed", message=name)
    _place(session, user, application, status, index, stage_id)
    session.add(application)
    session.commit()
    session.refresh(application)
    return event


def _place(
    session: Session,
    user: User,
    application: Application,
    status: str,
    index,
    stage_id: int | None = None,
) -> None:
    """Put the card at place `index` of column `status` (None: off the board, archived)
    and close the gap in the column it leaves. Both columns are numbered again, so
    positions never repeat (D-063). Inside Interview the column is also a stage
    (`_stage_for` picks it when `stage_id` is None); outside, the stage is cleared."""
    old_column = (application.status, application.interview_stage_id)
    stage_id = _stage_for(session, user, application, status, stage_id)
    application.status = status
    application.interview_stage_id = stage_id
    # Cards are filtered out by id: whether a query already sees the card's new
    # values depends on autoflush.
    if old_column != (status, stage_id) or index is None:
        old_cards = column_of(session, user, *old_column)
        _renumber([c for c in old_cards if c.id != application.id])
    if index is not None:
        cards = [c for c in column_of(session, user, status, stage_id) if c.id != application.id]
        cards.insert(min(index, len(cards)), application)
        _renumber(cards)


# --- Undo, version 2 (D-079) ------------------------------------------------------------
# Before an undoable action the router takes a note() of the application, and another
# one after it. changes() keeps the fields that differ, as [before, after]. Undo writes
# the "before" values back, but only while those fields still have the "after" values
# and no newer event exists: a newer change is never overwritten, and a token can't be
# used twice (the second time the fields are no longer at "after").

NOTE_FIELDS = (
    "status",
    "interview_stage_id",  # the Interview stage (D-218)
    "archived",
    "applied_at",
    "last_activity_at",
    "next_action_type",
    "next_action_at",
    "next_action_note",
    "next_action_manual",
    "interview_at",
    "interview_type",
    "interview_with",
    "snoozed_until",
    "cv_id",
    "cover_letter_id",
    "canva_cv_id",  # Canva copies (D-207)
    "canva_letter_id",
)
# The document a field points to (Undo checks it is still the user's).
_DOCUMENT_FIELDS = {
    "cv_id": CVDocument,
    "cover_letter_id": CoverLetter,
    "canva_cv_id": ExternalDocument,
    "canva_letter_id": ExternalDocument,
}
_DATETIME_FIELDS = ("last_activity_at", "next_action_at", "interview_at", "snoozed_until")
_BOOL_FIELDS = ("archived", "next_action_manual")
_TEXT_FIELDS = (
    "status",
    "next_action_type",
    "next_action_note",
    "interview_type",
    "interview_with",
)


def _to_text(value):
    """A field value as JSON-friendly text for the token (UTC for times)."""
    if isinstance(value, dt.datetime):
        return as_utc(value).isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    return value


def _from_text(field: str, value):
    """The other way round. Raises ValueError for a value of the wrong kind."""
    if value is None:
        if field in _BOOL_FIELDS or field in ("status", "last_activity_at"):
            raise ValueError(field)
        return None
    if field in _DATETIME_FIELDS:
        return dt.datetime.fromisoformat(value) if isinstance(value, str) else _bad(field)
    if field == "applied_at":
        return dt.date.fromisoformat(value) if isinstance(value, str) else _bad(field)
    if field in _BOOL_FIELDS:
        return value if isinstance(value, bool) else _bad(field)
    if field in _DOCUMENT_FIELDS or field == "interview_stage_id":
        return value if type(value) is int and 0 < value <= MAX_ID else _bad(field)
    if field == "next_action_type":  # only known kinds: the page looks up their label
        return value if value in NEXT_ACTION_TYPES else _bad(field)
    if field == "interview_type":
        return value if value in INTERVIEW_TYPES else _bad(field)
    if field in _TEXT_FIELDS:
        return value if isinstance(value, str) and len(value) <= 200 else _bad(field)
    return _bad(field)


def _bad(field: str):
    raise ValueError(field)


def note(session: Session, user: User, application: Application) -> dict:
    """The values an undoable action may change, plus "index": the card's place in
    its column (None while archived)."""
    values = {field: _to_text(getattr(application, field)) for field in NOTE_FIELDS}
    # Where the timeline and the "sent" records stood: everything newer belongs to the
    # action (it may write more than one event, e.g. a status change and a lock).
    values["_newest"] = newest_event_id(session, application) or 0
    values["_sent"] = max((d.id for d in sent_documents(session, user, application)), default=0)
    index = None
    if not application.archived:
        here = column_of(session, user, application.status, application.interview_stage_id)
        column = [card.id for card in here]
        index = column.index(application.id) if application.id in column else 0
    return values | {"index": index}


def fingerprint(value) -> str | None:
    """A short stand-in for a text: the token only compares the "after" text, it never
    writes it back, so a hash is enough and keeps the token small (security review
    M4b, 1)."""
    if value is None:
        return None
    return "#" + hashlib.sha256(str(value).encode()).hexdigest()[:16]


def _after(field: str, value):
    return fingerprint(value) if field in _TEXT_FIELDS and field != "status" else value


def changes(before: dict, after: dict) -> dict:
    """{field: [before, after]} for the fields an action changed (texts after the
    change only as a fingerprint). The place in the column ("index") only matters when
    the card changed column (status or Interview stage) or was archived."""
    changed = {f: [before[f], _after(f, after[f])] for f in NOTE_FIELDS if before[f] != after[f]}
    if "status" in changed or "interview_stage_id" in changed or "archived" in changed:
        changed["index"] = [before["index"], None]
    return changed


def made_since(session: Session, user: User, application: Application, before: dict) -> dict:
    """What an action added after the note `before` was taken: its events, the "sent"
    records and the CVs and letters it locked (for the Undo token, D-079/D-082/D-159)."""
    events = [e.id for e in events_of(session, application) if e.id > before.get("_newest", 0)]
    sent = [d for d in sent_documents(session, user, application) if d.id > before.get("_sent", 0)]
    locked, locked_letters, locked_external = [], [], []
    for record in sent:
        if record.external_document_id is not None:  # a Canva copy (D-208)
            document = session.get(ExternalDocument, record.external_document_id)
            if document is not None and document.locked_at is not None:
                locked_external.append([document.id, as_utc(document.locked_at).isoformat()])
            continue
        if record.doc_type == "cover_letter":
            found, model, into = record.cover_letter_id, CoverLetter, locked_letters
        else:
            found, model, into = record.document_id, CVDocument, locked
        document = session.get(model, found) if found else None
        if document is not None and document.locked_at is not None:
            into.append([document.id, as_utc(document.locked_at).isoformat()])
    return {
        "events": events,
        "sent": [d.id for d in sent],
        "locked": locked,
        "locked_letters": locked_letters,
        "locked_external": locked_external,
    }


def newest_event_id(session: Session, application: Application) -> int | None:
    return session.exec(
        select(func.max(ApplicationEvent.id)).where(
            ApplicationEvent.application_id == application.id
        )
    ).one()


def undo_change(
    session: Session,
    user: User,
    application_id,
    event_ids: list[int],
    newest,
    fields: dict,
    extra: dict | None = None,
) -> Application:
    """Take back one action (D-079): delete its events and write back the "before"
    values of `fields`. Raises NothingToUndo if the application changed since."""
    try:
        application = get_owned_application(session, user, application_id, lock=True)
    except HTTPException:
        raise NothingToUndo from None
    # An action may change only documents ("Lock as sent"): then fields are empty but
    # it still made events and records to take back.
    if not (fields or event_ids or extra) or newest_event_id(session, application) != newest:
        raise NothingToUndo
    current = note(session, user, application)
    if any(_after(f, current[f]) != values[1] for f, values in fields.items() if f != "index"):
        raise NothingToUndo  # something changed these fields since: keep it
    try:
        restored = {f: _from_text(f, values[0]) for f, values in fields.items() if f != "index"}
        index = fields.get("index", [None])[0]
        if index is not None and (not isinstance(index, int) or isinstance(index, bool)):
            raise ValueError("index")
        if restored.get("status", application.status) not in BOARD_STATUSES:
            raise ValueError("status")
    except (TypeError, ValueError, IndexError):
        raise NothingToUndo from None  # never with our own tokens

    if event_ids:
        deleted = session.exec(
            delete(ApplicationEvent).where(
                col(ApplicationEvent.id).in_(event_ids),
                ApplicationEvent.application_id == application.id,
            )
        )
        if deleted.rowcount != len(set(event_ids)):
            session.rollback()  # another Undo was faster
            raise NothingToUndo

    # A document that comes back must still be the user's (D-080, D-157, D-207).
    for field, model in _DOCUMENT_FIELDS.items():
        if restored.get(field) is not None:
            document = session.get(model, restored[field])
            if document is None or document.user_id != user.id:
                session.rollback()
                raise NothingToUndo
    _undo_documents(session, user, application, extra or {})

    status = restored.pop("status", application.status)
    # The stage comes back through _place (it renumbers both columns). A stage deleted
    # meanwhile is gone: then the leftmost one (D-218).
    stage_id = restored.pop("interview_stage_id", application.interview_stage_id)
    if status != "interview":
        stage_id = None
    elif stage_id is not None:
        try:
            stage_id = live_stage_id(session, user, stage_id)
        except BadColumn:
            stage_id = stage_service.first_stage(session, user).id
    for field, value in restored.items():
        setattr(application, field, value)
    if "index" in fields:
        index = None if application.archived else index or 0
        _place(session, user, application, status, index, stage_id)
    session.add(application)
    try:
        session.commit()
    except IntegrityError:  # e.g. the CV was taken by another application meanwhile
        session.rollback()
        raise NothingToUndo from None
    session.refresh(application)
    return application


def _token_id(value) -> int:
    """An id from an undo token: an int in the database's range, else NothingToUndo
    (never with our own tokens; a guard so a broken one isn't a 500, test-writer M4c)."""
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise NothingToUndo
    return value


def _token_ids(value) -> list[int]:
    if not isinstance(value, list):
        raise NothingToUndo
    return [_token_id(item) for item in value]


def _undo_documents(session: Session, user: User, application: Application, extra: dict) -> None:
    """The document side of an Undo (D-080, D-082, D-157, D-159): delete the "sent"
    records the action made, unlock the CVs and letters it locked (only the same lock),
    and delete a copy it created if that copy is still untouched. Raises NothingToUndo
    if a record is gone."""
    try:
        # A key that is there must hold a list: never undo half an action.
        sent = _token_ids(extra["sent"]) if "sent" in extra else []
        locked = extra["locked"] if "locked" in extra else []
        locked_letters = extra["locked_letters"] if "locked_letters" in extra else []
        locked_external = extra["locked_external"] if "locked_external" in extra else []
        for pairs in (locked, locked_letters, locked_external):
            if not isinstance(pairs, list):
                raise NothingToUndo
            for pair in pairs:
                if not (isinstance(pair, list) and len(pair) == 2):
                    raise NothingToUndo
                _token_id(pair[0])
        for kind in ("cv", "letter", "canva_cv", "canva_letter"):
            if extra.get(f"created_{kind}") is not None:
                _token_id(extra[f"created_{kind}"])
            linked_extra = extra.get(f"linked_{kind}")
            if linked_extra is not None:
                if not (isinstance(linked_extra, list) and len(linked_extra) == 2):
                    raise NothingToUndo
                _token_id(linked_extra[0])
                if linked_extra[1] is not None:
                    _token_id(linked_extra[1])
    except NothingToUndo:
        session.rollback()
        raise
    if sent:
        deleted = session.exec(
            delete(ApplicationDocument).where(
                col(ApplicationDocument.id).in_(sent),
                ApplicationDocument.user_id == user.id,
                ApplicationDocument.application_id == application.id,
            )
        )
        if deleted.rowcount != len(set(sent)):
            session.rollback()
            raise NothingToUndo
    for pair in locked:
        cv = session.get(CVDocument, pair[0])
        if cv is not None and cv.user_id == user.id and cv.application_id == application.id:
            document_service.unlock_after_undo(session, cv, pair[1])
    for pair in locked_letters:
        letter = session.get(CoverLetter, pair[0])
        if (
            letter is not None
            and letter.user_id == user.id
            and letter.application_id == application.id
        ):
            cover_letter_service.unlock_after_undo(session, letter, pair[1])
    if locked_external:
        from app.services import canva_service  # it imports this module

        for pair in locked_external:
            document = session.get(ExternalDocument, pair[0])
            if (
                document is not None
                and document.user_id == user.id
                and document.application_id == application.id
            ):
                canva_service.unlock_after_undo(session, document, pair[1])
    _undo_link(session, user, application, extra, "cv", CVDocument, "cv_id")
    _undo_link(session, user, application, extra, "letter", CoverLetter, "cover_letter_id")
    _undo_link(session, user, application, extra, "canva_cv", ExternalDocument, "canva_cv_id")
    _undo_link(
        session, user, application, extra, "canva_letter", ExternalDocument, "canva_letter_id"
    )


def _undo_link(
    session: Session,
    user: User,
    application: Application,
    extra: dict,
    kind: str,
    model,
    current_field: str,
) -> None:
    """Take back linking a CV or a letter (D-080, D-157): a copy linked from elsewhere
    goes back to its old application; a copy the action created is deleted if it is
    still untouched. `extra` was checked by _undo_documents."""
    linked = extra.get(f"linked_{kind}")  # [document id, its application_id before]
    if isinstance(linked, list) and len(linked) == 2 and type(linked[0]) is int:
        document = session.get(model, linked[0])
        previous = linked[1] if type(linked[1]) is int else None
        if (
            document is not None
            and document.user_id == user.id
            and document.application_id == application.id
        ):
            # Only back into the user's own application (defence in depth, review M8b).
            # A deleted one counts too: its Undo brings it back with the link (D-226).
            old_owner = session.get(Application, previous) if previous is not None else None
            if previous is None or (old_owner is not None and old_owner.user_id == user.id):
                document.application_id = previous
                session.add(document)
    created = extra.get(f"created_{kind}")
    if type(created) is int:
        document = session.get(model, created)
        if (
            document is not None
            and document.user_id == user.id
            and document.application_id == application.id
            and not document.is_locked
            and document_service.never_edited(document)
        ):
            if getattr(application, current_field) == document.id:
                setattr(application, current_field, None)
                session.add(application)
                session.flush()
            session.delete(document)


# --- Undo (D-064, M4a tokens; still used for "add") -------------------------------------
# An undoable action returns its events and a "before" note: the values it changed.
# The note travels inside a signed token (app/services/undo_service.py) and comes
# back when the user clicks Undo. Only these fields are ever written back.

UNDO_FIELDS = ("status", "index", "applied_at", "archived", "last_activity_at")


def before_note(session: Session, user: User, application: Application) -> dict:
    """The values an action may change, as plain text for the undo token."""
    index = None
    if not application.archived:
        here = column_of(session, user, application.status, application.interview_stage_id)
        column = [card.id for card in here]
        index = column.index(application.id) if application.id in column else 0
    return {
        "status": application.status,
        "index": index,
        "applied_at": application.applied_at.isoformat() if application.applied_at else None,
        "archived": application.archived,
        "last_activity_at": as_utc(application.last_activity_at).isoformat(),
    }


def creation_fingerprint(application: Application) -> str:
    """What "add" left behind, for its Undo: if details or a snooze changed since (they
    write no event), Undo of "add" must not delete them (security review M4b, 3)."""
    fields = (*DETAIL_FIELDS, "snoozed_until", "cv_id", "cover_letter_id")
    values = [getattr(application, f) for f in fields]
    return fingerprint("|".join(str(_to_text(value)) for value in values))


def undo(
    session: Session,
    user: User,
    application_id,
    event_ids: list[int],
    before: dict | None,
    created: str | None = None,
) -> Application | None:
    """Take back the action that wrote `event_ids`. `before` is the note from before_note,
    or None when the action created the application (then it is deleted again).
    Returns the application, or None if it was deleted.

    Undo works only while the action's last event is still the newest one of the
    application: anything done afterwards would otherwise be overwritten. The events
    are deleted first, and only if all of them are still there: of two Undo clicks
    at the same moment, one finds them gone and changes nothing.
    """
    try:
        application = get_owned_application(session, user, application_id)
    except HTTPException:
        raise NothingToUndo from None  # already deleted by an earlier Undo
    newest = session.exec(
        select(func.max(ApplicationEvent.id)).where(
            ApplicationEvent.application_id == application.id
        )
    ).one()
    if not event_ids or newest != max(event_ids):
        raise NothingToUndo
    if before is not None and before.get("status") not in BOARD_STATUSES:
        raise NothingToUndo  # never happens with our own tokens; a guard all the same

    deleted = session.exec(
        delete(ApplicationEvent).where(
            col(ApplicationEvent.id).in_(event_ids),
            ApplicationEvent.application_id == application.id,
        )
    )
    if deleted.rowcount != len(set(event_ids)):
        session.rollback()
        raise NothingToUndo

    if before is None:
        if created is not None and creation_fingerprint(application) != created:
            session.rollback()
            raise NothingToUndo  # edited since it was added: keep it
        session.delete(application)  # undo "add": its events go with it (cascade)
        column = column_of(session, user, application.status, application.interview_stage_id)
        _renumber([c for c in column if c.id != application.id])
        session.commit()
        return None

    try:
        applied_at = before.get("applied_at")
        applied_at = dt.date.fromisoformat(applied_at) if applied_at else None
        last_activity_at = dt.datetime.fromisoformat(before["last_activity_at"])
        archived = bool(before["archived"])
        index = None if archived else int(before.get("index") or 0)
    except (KeyError, TypeError, ValueError):
        # Never with our own tokens; a broken note is "nothing to undo", not a 500
        # (test-writer M4a). The deleted events come back with the rollback.
        session.rollback()
        raise NothingToUndo from None
    application.applied_at = applied_at
    application.last_activity_at = last_activity_at
    application.archived = archived
    _place(session, user, application, before["status"], index)
    session.add(application)
    session.commit()
    session.refresh(application)
    return application


# A job in one of these has been sent: its CV is locked (D-082).
SENT_STATUSES = ("applied", "interview", "offer")


def lock_sent_cv(
    session: Session, user: User, application: Application
) -> ApplicationDocument | None:
    """Lock the application's CV if it is still a draft and keep a copy of what was
    sent (D-082, D-083). Not committed: part of the status change."""
    if application.cv_id is None:
        return None
    cv = session.get(CVDocument, application.cv_id)
    if cv is None or cv.user_id != user.id or cv.is_locked:
        return None
    document_service.lock(session, cv, commit=False)
    sent = ApplicationDocument(
        user_id=user.id,
        application_id=application.id,
        doc_type="cv",
        document_id=cv.id,
        content_snapshot=dict(cv.content),
        sent_at=cv.locked_at,
    )
    session.add(sent)
    _add_event(
        session,
        application,
        "document_linked",
        message=f"{cv.title} locked: this is what you sent",
    )
    return sent


def lock_sent_letter(
    session: Session, user: User, application: Application
) -> ApplicationDocument | None:
    """The same for the cover letter (D-159): lock it if it is still a draft and keep
    every field and its date line. Not committed."""
    if application.cover_letter_id is None:
        return None
    letter = session.get(CoverLetter, application.cover_letter_id)
    if letter is None or letter.user_id != user.id or letter.is_locked:
        return None
    cover_letter_service.lock(session, letter, commit=False)
    sent = ApplicationDocument(
        user_id=user.id,
        application_id=application.id,
        doc_type="cover_letter",
        cover_letter_id=letter.id,
        content_snapshot=cover_letter_service.snapshot(letter),
        sent_at=letter.locked_at,
    )
    session.add(sent)
    _add_event(
        session,
        application,
        "document_linked",
        message=f"{letter.title} locked: this is what you sent",
    )
    return sent


def lock_sent_canva(
    session: Session, user: User, application: Application, kind: str
) -> ApplicationDocument | None:
    """The same for a Canva copy (D-208): lock it if it is still a draft and keep what
    was sent: the title, the link and the PDF's name and size (the PDF itself stays
    with the copy; its path is never copied). Not committed."""
    document = current_canva(session, user, application, kind)
    if document is None or document.is_locked:
        return None
    document.status = "locked"
    document.locked_at = utcnow()
    session.add(document)
    sent = ApplicationDocument(
        user_id=user.id,
        application_id=application.id,
        doc_type=kind,
        external_document_id=document.id,
        content_snapshot={
            "source": "canva",
            "title": document.title,
            "canva_url": document.canva_url,
            "pdf_name": document.pdf_name,
            "pdf_size": document.pdf_size,
        },
        sent_at=document.locked_at,
    )
    session.add(sent)
    _add_event(
        session,
        application,
        "document_linked",
        message=f"{document.title} locked: this is what you sent",
    )
    return sent


def lock_sent_documents(session: Session, user: User, application: Application) -> None:
    """A job was sent: lock its CV and its cover letter, the ones still drafts
    (D-082, D-159), Unfurl's or Canva's (D-208). Not committed: part of the status
    change."""
    lock_sent_cv(session, user, application)
    lock_sent_letter(session, user, application)
    lock_sent_canva(session, user, application, "cv")
    lock_sent_canva(session, user, application, "cover_letter")


def link_cv(
    session: Session, user: User, application: Application, cv: CVDocument
) -> ApplicationEvent:
    """Use `cv` for `application` (D-080): a draft copy of the user that belongs to no
    other application. Linking to a job that was sent already does not lock it; the
    "Lock as sent" button does (D-082). A sent CV is never replaced."""
    if cv.user_id != user.id or cv.is_master or cv.is_locked:
        raise CannotLink
    if has_sent(session, user, application, CVDocument):  # a sent CV stays (review M8b)
        raise CannotLink
    if cv.application_id not in (None, application.id):
        raise CannotLink
    cv.application_id = application.id
    application.cv_id = cv.id
    application.canva_cv_id = None  # one kind, one linked document (D-207)
    session.add(cv)
    session.add(application)
    event = _add_event(session, application, "document_linked", message=f"CV: {cv.title}")
    try:
        session.commit()
    except IntegrityError:  # another application took this CV at the same moment
        session.rollback()
        raise CannotLink from None
    session.refresh(application)
    return event


def unlink_cv(session: Session, user: User, application: Application) -> ApplicationEvent:
    """Stop using the current CV (only a draft: a sent CV stays, D-082)."""
    if application.archived:
        raise CannotLink  # like linking and "Lock as sent" (test-writer M4c)
    cv = session.get(CVDocument, application.cv_id) if application.cv_id else None
    if cv is None or cv.user_id != user.id or cv.is_locked:
        raise CannotLink
    application.cv_id = None
    session.add(application)
    event = _add_event(session, application, "document_linked", message=f"CV removed: {cv.title}")
    session.commit()
    session.refresh(application)
    return event


def has_sent(session: Session, user: User, application: Application, model) -> bool:
    """True when the application's current CV or letter (`model`: CVDocument or
    CoverLetter) is locked: it was sent and stays in its place (D-082, D-159), so no
    other copy may take it. The Canva copy of the same kind counts too (D-207)."""
    if model is CVDocument:
        pairs = ((CVDocument, application.cv_id), (ExternalDocument, application.canva_cv_id))
    else:
        pairs = (
            (CoverLetter, application.cover_letter_id),
            (ExternalDocument, application.canva_letter_id),
        )
    for document_model, current_id in pairs:
        if current_id is None:
            continue
        current = session.get(document_model, current_id)
        if current is not None and current.user_id == user.id and current.is_locked:
            return True
    return False


def link_letter(
    session: Session, user: User, application: Application, letter: CoverLetter
) -> ApplicationEvent:
    """Use `letter` for `application` (D-157): the same rules as link_cv. A sent
    letter is never replaced (D-159, security review M8b)."""
    if letter.user_id != user.id or letter.is_master or letter.is_locked:
        raise CannotLink
    if has_sent(session, user, application, CoverLetter):
        raise CannotLink
    if letter.application_id not in (None, application.id):
        raise CannotLink
    letter.application_id = application.id
    application.cover_letter_id = letter.id
    application.canva_letter_id = None  # one kind, one linked document (D-207)
    session.add(letter)
    session.add(application)
    event = _add_event(
        session, application, "document_linked", message=f"Cover letter: {letter.title}"
    )
    try:
        session.commit()
    except IntegrityError:  # another application took this letter at the same moment
        session.rollback()
        raise CannotLink from None
    session.refresh(application)
    return event


def unlink_letter(session: Session, user: User, application: Application) -> ApplicationEvent:
    """Stop using the current letter (only a draft: a sent letter stays, D-159)."""
    if application.archived:
        raise CannotLink
    letter = (
        session.get(CoverLetter, application.cover_letter_id)
        if application.cover_letter_id
        else None
    )
    if letter is None or letter.user_id != user.id or letter.is_locked:
        raise CannotLink
    application.cover_letter_id = None
    session.add(application)
    event = _add_event(
        session, application, "document_linked", message=f"Cover letter removed: {letter.title}"
    )
    session.commit()
    session.refresh(application)
    return event


# --- Canva copies (D-207) --------------------------------------------------------------------

CANVA_FIELDS = {"cv": "canva_cv_id", "cover_letter": "canva_letter_id"}
UNFURL_FIELDS = {"cv": "cv_id", "cover_letter": "cover_letter_id"}
KIND_LABELS = {"cv": "CV", "cover_letter": "Cover letter"}


def current_canva(
    session: Session, user: User, application: Application, kind: str
) -> ExternalDocument | None:
    """The Canva copy of `kind` the application uses now, or None."""
    document_id = getattr(application, CANVA_FIELDS[kind])
    document = session.get(ExternalDocument, document_id) if document_id else None
    if document is None or document.user_id != user.id:
        return None
    return document


def place_is_free(application: Application, kind: str) -> bool:
    """No Unfurl document and no Canva copy of `kind` is linked yet. Adding a copy from
    the job's page or through MCP only links it into a free place: it never replaces a
    linked draft without a visible Undo (security review M15a1, L1)."""
    return (
        getattr(application, CANVA_FIELDS[kind]) is None
        and getattr(application, UNFURL_FIELDS[kind]) is None
    )


def job_using_canva(session: Session, user: User, document: ExternalDocument) -> Application | None:
    """The user's application that uses this Canva copy now, or None. A deleted one
    too (D-226): it still holds the copy (unique link) until its Undo time is over."""
    field = getattr(Application, CANVA_FIELDS.get(document.kind, "canva_cv_id"))
    return session.exec(
        select(Application).where(Application.user_id == user.id, field == document.id)
    ).first()


def link_canva(
    session: Session, user: User, application: Application, document: ExternalDocument
) -> ApplicationEvent:
    """Use a Canva copy for `application` (D-207): the same rules as link_cv. It takes
    the place of the Unfurl document of the same kind; a sent document stays."""
    if (
        document.user_id != user.id
        or document.is_master
        or document.is_locked
        or application.archived
    ):
        raise CannotLink
    model = CVDocument if document.kind == "cv" else CoverLetter
    if has_sent(session, user, application, model):
        raise CannotLink
    if document.application_id not in (None, application.id):
        raise CannotLink
    document.application_id = application.id
    setattr(application, CANVA_FIELDS[document.kind], document.id)
    setattr(application, UNFURL_FIELDS[document.kind], None)
    session.add(document)
    session.add(application)
    label = KIND_LABELS[document.kind]
    event = _add_event(
        session, application, "document_linked", message=f"{label}: {document.title} (Canva)"
    )
    try:
        session.commit()
    except IntegrityError:  # another application took this copy at the same moment
        session.rollback()
        raise CannotLink from None
    session.refresh(application)
    return event


def unlink_canva(
    session: Session, user: User, application: Application, kind: str
) -> ApplicationEvent:
    """Stop using the Canva copy of `kind` (only a draft: a sent copy stays)."""
    if application.archived:
        raise CannotLink
    document = current_canva(session, user, application, kind)
    if document is None or document.is_locked:
        raise CannotLink
    setattr(application, CANVA_FIELDS[kind], None)
    session.add(application)
    event = _add_event(
        session,
        application,
        "document_linked",
        message=f"{KIND_LABELS[kind]} removed: {document.title} (Canva)",
    )
    session.commit()
    session.refresh(application)
    return event


def canva_copies_for_linking(
    session: Session, user: User, application: Application, kind: str
) -> list[ExternalDocument]:
    """The user's draft Canva copies of `kind` that this application may use: made for
    it or for no job, and not used by another application."""
    field = getattr(Application, CANVA_FIELDS[kind])
    used = select(field).where(Application.user_id == user.id, field.is_not(None))
    return list(
        session.exec(
            select(ExternalDocument)
            .where(
                ExternalDocument.user_id == user.id,
                ExternalDocument.kind == kind,
                ExternalDocument.is_master == False,  # noqa: E712 (SQL, not Python)
                ExternalDocument.status == "draft",
                (ExternalDocument.application_id == application.id)
                | ExternalDocument.application_id.is_(None),
                col(ExternalDocument.id).not_in(used),
            )
            .order_by(col(ExternalDocument.updated_at).desc())
        )
    )


def send_canva(
    session: Session, user: User, application: Application, kind: str
) -> ApplicationEvent:
    """ "Lock as sent" for a Canva copy linked after the job was sent (D-208)."""
    if application.status not in SENT_STATUSES or application.archived:
        raise CannotLink
    if lock_sent_canva(session, user, application, kind) is None:
        raise CannotLink
    session.commit()
    session.refresh(application)
    return newest_event(session, application)


def send_cv(session: Session, user: User, application: Application) -> ApplicationEvent:
    """ "Lock as sent" (D-082): for a CV linked after the job was sent already."""
    if application.status not in SENT_STATUSES or application.archived:
        raise CannotLink
    if lock_sent_cv(session, user, application) is None:
        raise CannotLink
    session.commit()
    session.refresh(application)
    return newest_event(session, application)


def send_letter(session: Session, user: User, application: Application) -> ApplicationEvent:
    """ "Lock as sent" for the cover letter (D-159): linked after the job was sent."""
    if application.status not in SENT_STATUSES or application.archived:
        raise CannotLink
    if lock_sent_letter(session, user, application) is None:
        raise CannotLink
    session.commit()
    session.refresh(application)
    return newest_event(session, application)


def newest_event(session: Session, application: Application) -> ApplicationEvent:
    return session.exec(
        select(ApplicationEvent)
        .where(ApplicationEvent.application_id == application.id)
        .order_by(col(ApplicationEvent.id).desc())
    ).first()


def sent_documents(
    session: Session, user: User, application: Application
) -> list[ApplicationDocument]:
    """What was sent with this application, newest first (SPEC §5.4b)."""
    return list(
        session.exec(
            select(ApplicationDocument)
            .where(
                ApplicationDocument.user_id == user.id,
                ApplicationDocument.application_id == application.id,
            )
            .order_by(col(ApplicationDocument.id).desc())
        )
    )


def clear_next_step(application: Application) -> None:
    """Forget a next step set by hand and a snooze (D-073, D-074): the rules for the
    new situation apply again."""
    application.next_action_type = None
    application.next_action_at = None
    application.next_action_note = None
    application.next_action_manual = False
    application.snoozed_until = None


def set_interview(
    session: Session,
    user: User,
    application: Application,
    *,
    at: dt.datetime,
    interview_type: str | None,
    interview_with: str | None,
) -> list[ApplicationEvent]:
    """Save the interview from the modal (D-076). A job that isn't in Interview yet is
    moved there first. A new date also clears a next step set by hand: the interview
    is the next step again (D-073). Returns the events written."""
    events = []
    if application.archived:
        events.append(restore(session, user, application))
    if application.status != "interview":
        events.append(move(session, user, application, "interview"))
    application.interview_at = at
    application.interview_type = interview_type
    application.interview_with = interview_with
    application.last_activity_at = utcnow()
    clear_next_step(application)
    events.append(
        _add_event(
            session,
            application,
            "interview_scheduled",
            message=f"Interview set for {next_step_text.when_text(at)}",
        )
    )
    session.add(application)
    session.commit()
    session.refresh(application)
    return events


class NoNextStep(Exception):
    """There is no next step to finish."""


def change_next_step(
    session: Session,
    user: User,
    application: Application,
    *,
    next_action_type: str,
    at: dt.datetime,
    note: str | None,
) -> ApplicationEvent:
    """ "Change" on the Next step card (D-073): set it by hand. It stays until the
    status changes; a snooze ends."""
    application.next_action_manual = True
    application.next_action_type = next_action_type
    application.next_action_at = at
    application.next_action_note = note
    application.snoozed_until = None
    step = next_step_text.next_step(application, utcnow())
    event = _add_event(
        session,
        application,
        "next_step_changed",
        message=f"Next step: {next_step_text.title(step)}",
    )
    session.add(application)
    session.commit()
    session.refresh(application)
    return event


def finish_next_step(session: Session, user: User, application: Application) -> ApplicationEvent:
    """ "Done" (D-073): after the thank-you note a follow-up 5 days later, after
    anything else no next step until the status changes."""
    now = utcnow()
    step = next_step_text.next_step(application, now)
    if step is None:
        raise NoNextStep
    next_type, next_at = next_step_text.after_done(application, now)
    application.next_action_manual = True
    application.next_action_type = next_type
    application.next_action_at = next_at
    application.next_action_note = None
    application.snoozed_until = None
    event = _add_event(session, application, "next_step_changed", message=f"Done: {step.label}")
    session.add(application)
    session.commit()
    session.refresh(application)
    return event


DETAIL_FIELDS = (
    "company",
    "job_title",
    "location",
    "remote_type",
    "job_url",
    "posting_closes_at",
    "contact_name",
    "contact_email",
    "salary_text",
    "notes",
)


def update_details(
    session: Session, user: User, application: Application, values: dict
) -> Application:
    """The Details form (D-075). `values` were checked by DetailsForm; only the
    DETAIL_FIELDS are taken. A new link also gives a new source and canonical
    link (D-138). No event: details
    are not part of the timeline, and the form can simply be edited again.

    "ams" stays whatever the link (D-224): the user or Claude said the job came from
    AMS, and the AMS reports need that even when the link is the company's page."""
    old_link = application.canonical_url
    for field in DETAIL_FIELDS:
        setattr(application, field, values.get(field))
    application.canonical_url = canonical_url(application.job_url)
    if application.source != "ams" and application.canonical_url != old_link:
        application.source = source_from_link(application.job_url, application.source)
    session.add(application)
    session.commit()
    session.refresh(application)
    return application


# --- Needs attention (SPEC §6.3, D-077) ---------------------------------------------------

SNOOZE_DAYS = 3


@dataclass(frozen=True)
class Attention:
    """One line of "Needs attention"."""

    application: Application
    step: "next_step_text.NextStep"
    group: int  # 0 deadlines and offers, 1 interview, 2 follow up, 3 waiting
    tag: str  # "Overdue", "Due today", "Offer", "Interview", "Follow up", "Waiting"


def _jobs_on_board(session: Session, user: User) -> list[Application]:
    """The user's jobs on the board (not archived): the ones that can have a next step."""
    return list(
        session.exec(
            live(
                select(Application).where(
                    Application.user_id == user.id,
                    col(Application.status).in_(BOARD_STATUSES),
                    col(Application.archived).is_(False),
                )
            )
        )
    )


def needs_attention(session: Session, user: User, now: dt.datetime) -> list[Attention]:
    """The user's jobs whose next step is due today or overdue, most urgent first
    (SPEC §6.3): deadlines and offers → interviews → follow-ups → waiting saved jobs;
    in each group the oldest date first. Snoozed and archived jobs are left out.
    Worked out in Python: at most 2,000 jobs, the next step is computed (D-073)."""
    jobs = _jobs_on_board(session, user)
    today = clock.local(now).date()
    items = []
    for job in jobs:
        if job.snoozed_until is not None and as_utc(job.snoozed_until) > as_utc(now):
            continue
        step = next_step_text.next_step(job, now)
        if step is None or not step.is_due(today):
            continue
        items.append(Attention(job, step, *_attention_group(step, today)))
    items.sort(key=lambda item: (item.group, as_utc(item.step.at), item.application.id))
    return items


@dataclass
class CalendarStep:
    """A job's next step on a day of the Learning calendar (UX1-C, D-219)."""

    application: Application
    step: object  # next_step_service.NextStep
    day: dt.date  # in the user's time zone
    time: str | None  # "14:00", or None for a step without a time ("all day")


def steps_between(
    session: Session, user: User, start: dt.date, end: dt.date, now: dt.datetime
) -> list[CalendarStep]:
    """The next steps (interviews, follow-ups, apply-by…) of the user's jobs that fall
    between `start` and `end`, for the Learning calendar. One per job, the same step
    the job's card shows (an interview is a next step too, so it is never twice).
    Steps without a date are left out; a snooze only hides a job from Needs
    attention, so snoozed jobs are still here."""
    found = []
    for job in _jobs_on_board(session, user):
        step = next_step_text.next_step(job, now)
        if step is None or step.at is None:
            continue
        moment = clock.local(step.at)
        if not start <= moment.date() <= end:
            continue
        time = None if clock.is_start_of_day(step.at) else moment.strftime("%H:%M")
        found.append(CalendarStep(job, step, moment.date(), time))
    found.sort(key=lambda item: (item.day, item.time or "99:99", item.application.id))
    return found


def _attention_group(step, today: dt.date) -> tuple[int, str]:
    if step.waiting:
        return 3, "Waiting"
    if step.type in ("interview", "thank_you"):
        return 1, "Interview"
    if step.type == "follow_up":
        return 2, "Follow up"
    if step.type == "reply_offer":
        return 0, "Offer"
    overdue = clock.local(step.at).date() < today
    return 0, "Overdue" if overdue else "Due today"


def snooze(session: Session, user: User, application: Application, now: dt.datetime) -> None:
    """ "Snooze" (D-074): hide from Needs attention for 3 days. No event."""
    if application.archived:
        raise NotOnBoard
    application.snoozed_until = as_utc(now) + dt.timedelta(days=SNOOZE_DAYS)
    session.add(application)
    session.commit()
    session.refresh(application)


MAX_NOTES_PER_APPLICATION = 500  # keeps the timeline of one job a reasonable size


class TooManyNotes(Exception):
    """The application has MAX_NOTES_PER_APPLICATION notes already."""


def has_room_for_note(session: Session, application: Application) -> bool:
    """False if the application has MAX_NOTES_PER_APPLICATION notes already."""
    count = session.exec(
        select(func.count())
        .select_from(ApplicationEvent)
        .where(
            ApplicationEvent.application_id == application.id,
            ApplicationEvent.type == "note_added",
        )
    ).one()
    return count < MAX_NOTES_PER_APPLICATION


def add_note(session: Session, user: User, application: Application, text: str) -> ApplicationEvent:
    """A note on the timeline (event "note_added"). The text was checked by NoteForm."""
    if not has_room_for_note(session, application):
        raise TooManyNotes
    event = _add_event(session, application, "note_added", message=text)
    session.commit()
    session.refresh(event)
    return event


def set_status(
    session: Session,
    user: User,
    application: Application,
    status: str,
    stage_id: int | None = None,
) -> list[ApplicationEvent]:
    """The status picker on the detail page (D-076): a board status, or "archived".
    From the archive the job is restored first. Inside Interview `stage_id` may name
    the stage (D-218). Returns the events written."""
    if status != "archived" and status not in BOARD_STATUSES:
        raise NotOnBoard
    if status == "archived":
        return [] if application.archived else [archive(session, user, application)]
    events = []
    if application.archived:
        events.append(restore(session, user, application))
    other_stage = stage_id is not None and stage_id != application.interview_stage_id
    if status != application.status or (status == "interview" and other_stage):
        events.append(move(session, user, application, status, stage_id=stage_id))
    return events


def archive(session: Session, user: User, application: Application) -> ApplicationEvent:
    """Take a job off the board without deleting it (SPEC §5.5, D-066). It keeps its
    status; "Show archived" shows it, Restore brings it back."""
    if application.archived:
        raise NotOnBoard
    application.archived = True
    application.last_activity_at = utcnow()
    event = _add_event(session, application, "archived")
    _place(session, user, application, application.status, None)  # its column closes the gap
    session.add(application)
    session.commit()
    session.refresh(application)
    return event


def restore(session: Session, user: User, application: Application) -> ApplicationEvent:
    """Put an archived job back on the board, at the top of its column (D-066)."""
    if not application.archived:
        raise NotOnBoard
    application.archived = False
    application.last_activity_at = utcnow()
    event = _add_event(session, application, "restored")
    _place(session, user, application, application.status, 0)
    session.add(application)
    session.commit()
    session.refresh(application)
    return event


# --- Deleting, with Undo (UX2-B, D-226) ----------------------------------------------------


def deleted_stamp(application: Application) -> str:
    """When the job was deleted, as text for the Undo token."""
    return as_utc(application.deleted_at).isoformat() if application.deleted_at else ""


def delete_application(
    session: Session, user: User, application: Application
) -> tuple[int | None, str]:
    """Delete a job: hidden at once everywhere (live()), its column closes the gap, and
    a few minutes later trash_service.purge_old deletes it for real with everything that
    belongs to it. Its CV, letter and Canva copies stay in Documents (D-226).
    No timeline event: the timeline goes with the job. Returns (its place in the
    column, None if archived; the deleted stamp) for the Undo token."""
    index = None
    if not application.archived:
        column = column_of(session, user, application.status, application.interview_stage_id)
        index = next((i for i, card in enumerate(column) if card.id == application.id), None)
    application.deleted_at = utcnow()
    session.add(application)
    session.flush()
    # Filtered by id too: whether the query already sees deleted_at depends on autoflush.
    column = column_of(session, user, application.status, application.interview_stage_id)
    _renumber([card for card in column if card.id != application.id])
    session.commit()
    session.refresh(application)
    return index, deleted_stamp(application)


def undo_delete_application(
    session: Session, user: User, application_id: int, index: int | None, stamp: str
) -> Application:
    """Bring a deleted job back, exactly as it was: same column and place (archived ones
    stay archived). Only this delete: the row must still carry the same deleted_at,
    so two Undos at the same moment bring it back once (compare and set in one
    UPDATE). NothingToUndo if it came back already or was deleted for real."""
    try:
        deleted_at = dt.datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        raise NothingToUndo from None
    # Bound through the column's own type, so SQLite (naive text) and Postgres
    # (timestamptz) compare the same moment.
    result = session.exec(
        update(Application)
        .where(
            Application.id == application_id,
            Application.user_id == user.id,
            Application.deleted_at == deleted_at,
        )
        .values(deleted_at=None)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        session.rollback()
        raise NothingToUndo
    application = get_owned_application(session, user, application_id)
    session.refresh(application)
    if not application.archived:
        stage_id = None
        if application.status == "interview":
            # Its stage may have been deleted since: then the leftmost one (D-218).
            live_ids = {stage.id for stage in stage_service.stages(session, user)}
            stage_id = application.interview_stage_id
            if stage_id not in live_ids:
                stage_id = stage_service.first_stage(session, user).id
        _place(session, user, application, application.status, index or 0, stage_id)
    session.add(application)
    session.commit()
    session.refresh(application)
    return application


def archived_count(session: Session, user: User) -> int:
    """How many jobs are archived ("Show archived (n)")."""
    return session.exec(
        live(
            select(func.count())
            .select_from(Application)
            .where(Application.user_id == user.id, col(Application.archived).is_(True))
        )
    ).one()


def neighbours(
    session: Session, user: User, application: Application
) -> tuple[int, int, int | None, int | None]:
    """Where the application sits among its column for "‹ 1 of 10 in Saved ›" (D-078):
    (position from 1, how many, id before, id after). Archived jobs are counted among
    the archived ones of their status, newest first."""
    if application.archived:
        siblings = list(
            session.exec(
                live(
                    select(Application.id).where(
                        Application.user_id == user.id,
                        Application.status == application.status,
                        col(Application.archived).is_(True),
                    )
                ).order_by(col(Application.last_activity_at).desc(), col(Application.id).desc())
            )
        )
    else:
        here = column_of(session, user, application.status, application.interview_stage_id)
        siblings = [card.id for card in here]
    if application.id not in siblings:
        return 1, 1, None, None
    index = siblings.index(application.id)
    before = siblings[index - 1] if index > 0 else None
    after = siblings[index + 1] if index + 1 < len(siblings) else None
    return index + 1, len(siblings), before, after


def events_of(session: Session, application: Application) -> list[ApplicationEvent]:
    """The timeline of an application the caller already owns, oldest first. The join
    checks the owner again (every query on user data filters by user_id)."""
    return list(
        session.exec(
            select(ApplicationEvent)
            .join(Application, col(Application.id) == ApplicationEvent.application_id)
            .where(
                ApplicationEvent.application_id == application.id,
                Application.user_id == application.user_id,
            )
            .order_by(col(ApplicationEvent.id))
        )
    )


def history_of(events: list[ApplicationEvent]) -> list[ApplicationEvent]:
    """Progress › "How you applied" (D-167): from the timeline, the steps that led to
    sending: when it was saved, the documents linked and locked, and the move to
    Applied. Nothing new is stored; oldest first."""
    return [
        event
        for event in events
        if event.type in ("created", "document_linked")
        or (event.type == "status_changed" and event.to_status == "applied")
    ]


# --- A new time zone (D-108) ----------------------------------------------------------


def move_all_day_times(session: Session, user: User, old: str | None, new: str | None) -> None:
    """Before the user's time zone changes from `old` to `new` (None: the default zone).

    An interview or a next step picked "without a time" is stored as 00:00 of that day
    (clock.is_start_of_day). 00:00 in Vienna is 02:00 in Istanbul, so after the change
    it would show a time and maybe another day. Such values move to 00:00 of the same
    day in the new zone. Values with a real time are moments and stay as they are.
    Doesn't commit: the caller saves the new zone in the same transaction. Deleted
    jobs move too, so their times are right if their Undo brings them back (D-226)."""
    jobs = session.exec(
        select(Application).where(
            Application.user_id == user.id,
            col(Application.interview_at).is_not(None)
            | col(Application.next_action_at).is_not(None),
        )
    )
    for job in jobs:
        for field in ("interview_at", "next_action_at"):
            value = getattr(job, field)
            if value is None:
                continue
            with clock.use_timezone(old):
                if not clock.is_start_of_day(value):
                    continue
                day = clock.local(value).date()
            with clock.use_timezone(new):
                setattr(job, field, clock.to_utc(day))
        session.add(job)
