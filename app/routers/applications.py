"""Applications home page (`/`): summary cards and the board (SPEC §6.3, §6.7, M4a).

The rules are in app/services/application_service.py; this module only reads the
request, calls the service and picks a template.
"""

import json
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import ValidationError
from sqlmodel import Session
from starlette.datastructures import FormData

from app.db import get_session
from app.models import (
    Application,
    CoverLetter,
    CVDocument,
    ExternalDocument,
    User,
)
from app.models.application import BOARD_STATUSES, FILTER_SOURCES, MAX_DESCRIPTION
from app.models.interview_stage import MAX_STAGE_NAME, MAX_STAGES
from app.schemas.application import (
    ADD_JOB_STATUSES,
    AddJobForm,
    BoardQuery,
    DetailsForm,
    InterviewForm,
    NextStepForm,
    NoteForm,
)
from app.schemas.profile import form_errors
from app.security import limiter
from app.services import (
    application_service,
    canva_service,
    clock,
    cover_letter_service,
    document_service,
    final_check_service,
    fit_service,
    interview_prep_service,
    next_step_service,
    pdf_service,
    practice_service,
    review_service,
    stage_service,
    undo_service,
)
from app.services.auth_service import require_user
from app.templating import is_htmx, set_flash, templates

# Every page here needs a logged-in user; without one the visitor goes to /login.
router = APIRouter(dependencies=[Depends(require_user)])

DbSession = Annotated[Session, Depends(get_session)]
RequiredUser = Annotated[User, Depends(require_user)]


async def read_form_data(request: Request) -> FormData:
    """The submitted form. An async dependency, so the routes themselves can stay normal
    (sync) functions that FastAPI runs in a worker thread, next to the database calls."""
    return await request.form()


SubmittedForm = Annotated[FormData, Depends(read_form_data)]

# Words shown for stored values (docs/prototype/Applications.dc.html).
STATUS_TITLES = {
    "saved": "Saved",
    "applied": "Applied",
    "interview": "Interview",
    "offer": "Offer",
    "rejected": "Rejected",
}
STATUS_HINTS = {
    "saved": "Jobs you are considering",
    "applied": "Waiting for a reply",
    "interview": "In the interview process",
    "offer": "Offers on the table",
    "rejected": "Closed, keep the learnings",
}
SOURCE_NAMES = {
    "linkedin": "LinkedIn",
    "stepstone": "StepStone",
    "karriere_at": "karriere.at",
    "indeed": "Indeed",
    "xing": "XING",
    "ams": "AMS",
    "company_site": "Company site",
    "other": "Other",
    "manual": "Added by hand",
}
REMOTE_NAMES = {"remote": "Remote", "hybrid": "Hybrid", "onsite": "Onsite"}  # "unknown": nothing


UNDO_URL = "/applications/undo"

# A column shows this many cards, then "Show more" (SPEC §6.7).
COLUMN_LIMIT = 20
PAGE_SIZE = 25  # rows per page in the list view (SPEC §6.7)

TOO_MANY_APPLICATIONS = (
    f"You have reached the limit of {application_service.MAX_APPLICATIONS_PER_USER} jobs."
)


def column_title(session: Session, application: Application) -> str:
    """The name of the card's column: its status, or inside Interview its stage (D-218)."""
    if application.status == "interview":
        name = stage_service.name_of(session, application.user_id, application.interview_stage_id)
        if name:
            return name
    return STATUS_TITLES[application.status]


def board_context(session: Session, user: User, query: BoardQuery) -> dict:
    """What the page needs for the board or the list. Both views share the counts
    per status (column headings, summary cards above the list)."""
    context = {
        "query": query,
        "attention": attention_items(session, user),
        "counts": application_service.counts(session, user),  # summary cards: unfiltered
        "status_titles": STATUS_TITLES,
        "status_hints": STATUS_HINTS,
        "has_applications": application_service.has_any(session, user),
        "source_names": SOURCE_NAMES,
        "remote_names": REMOTE_NAMES,
        "region_url": query.url,  # the region reloads itself with the same choices
        "clear_url": query.without_filters().url,
        "archived_count": application_service.archived_count(session, user),
        "source_choices": [(key, SOURCE_NAMES[key]) for key in FILTER_SOURCES],
        "mode_choices": list(REMOTE_NAMES.items()),
    }
    if query.view == "list":
        return context | list_context(session, user, query)

    columns = []
    for column in application_service.board_columns(session, user, query.filters):
        show_all = column.key in query.more
        columns.append(
            {
                "key": column.key,
                "status": column.status,
                "stage_id": column.stage.id if column.stage else None,
                # An Interview stage has its own name (D-218).
                "title": column.stage.name if column.stage else STATUS_TITLES[column.status],
                "count": len(column.cards),  # with the filters: what the column holds
                "cards": column.cards if show_all else column.cards[:COLUMN_LIMIT],
                # Where "Show more" leads; empty when every card is shown already.
                "more_url": "" if show_all else query.with_more(column.key).url,
            }
        )
    stage_count = sum(1 for column in columns if column.get("status") == "interview")
    return context | {
        "columns": columns,
        "stage_count": stage_count,
        "max_stages": MAX_STAGES,
        "max_stage_name": MAX_STAGE_NAME,
    }


ATTENTION_SHOWN = 3  # the most urgent ones; the rest under "Show all (n)" (SPEC §6.3)


def attention_items(session: Session, user: User) -> list[dict]:
    """Needs attention (D-077): one dict per line, most urgent first."""
    now = clock.now()
    today = clock.local(now).date()
    return [
        {
            "application": item.application,
            "tag": item.tag,
            "text": next_step_service.attention_text(item.step, item.application, today),
        }
        for item in application_service.needs_attention(session, user, now)
    ]


def stage_names(session: Session, user: User) -> dict[int, str]:
    """{stage id: name} when the user has more than one Interview stage, else empty."""
    stages = stage_service.stages(session, user)
    return {stage.id: stage.name for stage in stages} if len(stages) > 1 else {}


def list_context(session: Session, user: User, query: BoardQuery) -> dict:
    """One page of the list view. A page number past the end shows the last page."""
    jobs = application_service.listing(session, user, query.sort, query.filters)
    pages = max(1, -(-len(jobs) // PAGE_SIZE))  # rounded up
    page = min(query.page, pages)
    first = (page - 1) * PAGE_SIZE
    rows = jobs[first : first + PAGE_SIZE]
    return {
        "rows": rows,
        # With more than one Interview stage the status says which (D-218).
        "stage_names": stage_names(session, user),
        "total": len(jobs),
        "first_row": first + 1 if rows else 0,
        "last_row": first + len(rows),
        "page_size": PAGE_SIZE,
        "previous_url": query.with_page(page - 1).url if page > 1 else "",
        "next_url": query.with_page(page + 1).url if page < pages else "",
        # Clicking "Company" sorts A to Z, then Z to A, then back to "last updated".
        "company_sort_url": query.with_sort(
            {"": "company", "company": "-company", "-company": ""}[query.sort]
        ).url,
    }


def add_job_context(values=None, errors=None) -> dict:
    return {
        "values": values or {"status": "saved"},
        "errors": errors or {},
        "remote_choices": list(REMOTE_NAMES.items()),
        "status_choices": [(status, STATUS_TITLES[status]) for status in ADD_JOB_STATUSES],
        "max_description": MAX_DESCRIPTION,
    }


def page_events(*, toast: str, undo_url: str = "", undo_token: str = "", **more) -> dict:
    """The HX-Trigger header that tells the page what just happened (D-065): show a
    toast (with Undo if a token is given) and reload the board with the filters it
    has now. json.dumps writes non-ASCII letters as \\uXXXX, so a company name like
    "Şişecam" is safe in an HTTP header."""
    events = {
        "toast": {"message": toast, "undo_url": undo_url, "undo_token": undo_token},
        "applications-changed": True,  # the board and list reload themselves
        "application-changed": True,  # so does an open detail page (D-076)
    } | more
    return {"HX-Trigger": json.dumps(events)}


def undo_events(
    session: Session,
    user: User,
    application,
    events: list,
    before: dict,
    toast: str,
    created: dict | None = None,
    **more,
) -> dict:
    """The HX-Trigger for an undoable change (D-079): the toast with a token that
    holds what changed, from the note taken before the action."""
    after = application_service.note(session, user, application)
    made = application_service.made_since(session, user, application, before)
    extra = {
        key: made[key]
        for key in ("sent", "locked", "locked_letters", "locked_external")
        if made[key]
    }
    extra |= created or {}
    token = undo_service.make_change_token(
        user,
        application.id,
        sorted({event.id for event in events} | set(made["events"])),
        application_service.newest_event_id(session, application),
        application_service.changes(before, after),
        extra,
    )
    if len(token) > undo_service.TOKEN_MAX_LENGTH:
        # Very long texts (e.g. emoji) can make the token too big for an HTTP header;
        # then the change simply has no Undo (security review M4b, 1).
        return page_events(toast=toast, **more)
    return page_events(toast=toast, undo_url=UNDO_URL, undo_token=token, **more)


@router.get("/", response_class=HTMLResponse)
def applications_home(request: Request, session: DbSession, user: RequiredUser):
    query = BoardQuery.from_params(request.query_params)
    context = board_context(session, user, query)
    if is_htmx(request):
        # The page asks again after a change: only the part that shows the jobs.
        return templates.TemplateResponse(
            request, "applications/_region.html", context | {"oob": True}
        )
    return templates.TemplateResponse(
        request, "applications/index.html", context | add_job_context()
    )


@router.post("/applications", response_class=HTMLResponse)
@limiter.limit("30/minute")
def application_create(
    request: Request, session: DbSession, user: RequiredUser, data: SubmittedForm
):
    """The "Add job" form in the modal (htmx). Errors come back as the form (200).
    A saved job answers with an empty form, a toast and a reloaded board."""
    values = dict(data)
    try:
        form = AddJobForm.model_validate(values)
    except ValidationError as exc:
        return add_job_form(request, values, form_errors(exc))

    try:
        application = application_service.create(
            session,
            user,
            company=form.company,
            job_title=form.job_title,
            location=form.location,
            remote_type=form.remote_type,
            job_url=form.job_url,
            description_raw=form.description_raw,
            status=form.status,
        )
    except application_service.TooManyApplications:
        return add_job_form(request, values, {"form": TOO_MANY_APPLICATIONS})

    response = add_job_form(request, None, None)
    toast = f"{application.company} saved to {STATUS_TITLES[application.status]}."
    created = application_service.events_of(session, application)[-1]
    token = undo_service.make_token(
        user,
        application.id,
        [created.id],
        before=None,
        created=application_service.creation_fingerprint(application),
    )
    response.headers.update(
        page_events(toast=toast, undo_url=UNDO_URL, undo_token=token, **{"close-dialog": "add-job"})
    )
    return response


def add_job_form(request: Request, values: dict | None, errors: dict | None) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "applications/_add_job_form.html", add_job_context(values, errors)
    )


@router.patch("/applications/{application_id}/move")
@limiter.limit("120/minute")  # each move renumbers up to two columns
def application_move(
    request: Request,
    session: DbSession,
    user: RequiredUser,
    application_id: str,
    data: SubmittedForm,
):
    """A card was dropped on the board (D-063): `column` is the column ("applied", or
    "interview-<stage id>" for an Interview stage, D-218; `status` from older pages),
    `after_id` the card above it (empty at the top). The answer has no HTML: the page
    reloads the board itself, so it always shows what is stored."""
    application = application_service.get_owned_application(session, user, application_id)
    column = application_service.parse_column(str(data.get("column") or data.get("status") or ""))
    if column is None:
        raise HTTPException(status_code=422)
    status, stage_id = column
    before = application_service.note(session, user, application)
    try:
        event = application_service.move(
            session, user, application, status, data.get("after_id") or None, stage_id=stage_id
        )
    except (application_service.NotOnBoard, application_service.BadColumn):
        raise HTTPException(status_code=422) from None

    if event is None:  # only the order changed: no toast (D-065)
        return Response(status_code=204, headers={"HX-Trigger": "applications-changed"})
    toast = f"{application.company} moved to {column_title(session, application)}."
    more = {"open-interview": application.id} if application.status == "interview" else {}
    return Response(
        status_code=204,
        headers=undo_events(session, user, application, [event], before, toast, **more),
    )


@router.post("/applications/undo")
@limiter.limit("60/minute")
def application_undo(request: Request, session: DbSession, user: RequiredUser, data: SubmittedForm):
    """Undo in the toast (D-064). The token says what to take back; if that is no
    longer possible (already undone, too old, changed since), nothing changes."""
    note = undo_service.read_token(user, str(data.get("token", "")))
    try:
        if note is None:
            raise application_service.NothingToUndo
        if note["version"] == 2:
            application_service.undo_change(
                session,
                user,
                note["application_id"],
                note["event_ids"],
                note["newest"],
                note["fields"],
                note["extra"],
            )
        else:  # "add", and M4a tokens still within their minute
            application_service.undo(
                session,
                user,
                note["application_id"],
                note["event_ids"],
                note["before"],
                note["created"],
            )
    except application_service.NothingToUndo:
        return Response(status_code=204, headers=page_events(toast="Nothing to undo."))
    return Response(status_code=204, headers=page_events(toast="Undone."))


@router.post("/applications/{application_id}/archive")
@limiter.limit("60/minute")
def application_archive(
    request: Request, session: DbSession, user: RequiredUser, application_id: str
):
    """ "Archive" in the list (D-066): off the board, not deleted. Toast with Undo."""
    application = application_service.get_owned_application(session, user, application_id)
    before = application_service.note(session, user, application)
    try:
        event = application_service.archive(session, user, application)
    except application_service.NotOnBoard:  # archived already (another tab)
        return Response(status_code=204, headers={"HX-Trigger": "applications-changed"})
    toast = f"{application.company} archived."
    return Response(
        status_code=204, headers=undo_events(session, user, application, [event], before, toast)
    )


@router.post("/applications/{application_id}/restore")
@limiter.limit("60/minute")
def application_restore(
    request: Request, session: DbSession, user: RequiredUser, application_id: str
):
    """ "Restore" on an archived card or row: back to the top of its column. Toast with Undo."""
    application = application_service.get_owned_application(session, user, application_id)
    before = application_service.note(session, user, application)
    try:
        event = application_service.restore(session, user, application)
    except application_service.NotOnBoard:  # not archived (restored in another tab)
        return Response(status_code=204, headers={"HX-Trigger": "applications-changed"})
    toast = f"{application.company} restored."
    return Response(
        status_code=204, headers=undo_events(session, user, application, [event], before, toast)
    )


DELETE_UNDO_URL = "/applications/delete/undo"


@router.post("/applications/delete/undo")
@limiter.limit("60/minute")
def application_delete_undo(
    request: Request, session: DbSession, user: RequiredUser, data: SubmittedForm
):
    """Undo of a delete (toast): the job comes back exactly as it was (D-226)."""
    note = undo_service.read_application_delete_token(user, str(data.get("token", "")))
    if note is None:
        return Response(status_code=204, headers=page_events(toast="Nothing to undo."))
    try:
        application_service.undo_delete_application(
            session, user, note["application_id"], note["index"], note["deleted_at"]
        )
    except application_service.NothingToUndo:
        return Response(status_code=204, headers=page_events(toast="Nothing to undo."))
    return Response(status_code=204, headers=page_events(toast="Undone."))


@router.post("/applications/{application_id}/delete")
@limiter.limit("60/minute")
def application_delete(
    request: Request,
    session: DbSession,
    user: RequiredUser,
    application_id: str,
    data: SubmittedForm,
):
    """ "Delete" on a card, a row, the quick view or the detail page (UX2-B, D-226): no
    confirm, a toast with Undo. From the detail page the board opens with the toast."""
    application = application_service.get_owned_application(session, user, application_id)
    company = application.company
    index, stamp = application_service.delete_application(session, user, application)
    token = undo_service.make_application_delete_token(user, application.id, index, stamp)
    toast = f"Deleted {company}."
    if data.get("from") == "detail":
        set_flash(request, toast, DELETE_UNDO_URL, token)
        return Response(status_code=204, headers={"HX-Redirect": "/"})
    return Response(
        status_code=204,
        headers=page_events(toast=toast, undo_url=DELETE_UNDO_URL, undo_token=token),
    )


# --- Detail page (SPEC §6.7, M4b) --------------------------------------------------------


def timeline_text(event, source_name: str) -> str:
    """One line of the timeline, newest first on the page."""
    if event.type == "created":
        where = "Added by hand" if source_name == "Added by hand" else f"Saved from {source_name}"
        if event.to_status and event.to_status != "saved":
            return f"{where} as {STATUS_TITLES.get(event.to_status, event.to_status)}"
        return where
    if event.type == "status_changed":
        before = STATUS_TITLES.get(event.from_status or "", event.from_status)
        after = STATUS_TITLES.get(event.to_status or "", event.to_status)
        return f"Status: {before} → {after}"
    if event.type == "stage_changed":  # between two Interview stages (D-218)
        return f"Moved to {event.message or 'another stage'}"
    if event.type == "note_added":
        return f"Note: {event.message or ''}"
    return {"archived": "Archived", "restored": "Restored"}.get(event.type, event.message or "")


def timeline_context(events, source_name: str, values=None, errors=None) -> dict:
    """What _timeline.html needs: the lines (newest first) and the note form."""
    return {
        "timeline": [
            {
                "text": timeline_text(event, source_name),
                "when": when_text(event.created_at),
                "type": event.type,
            }
            for event in reversed(events)
        ],
        "note_values": values or {},
        "note_errors": errors or {},
    }


def when_text(value) -> str:
    """When an event happened: "Today, 09:12", "Yesterday, 18:40", "Mon, 9 Nov, 10:05"."""
    local = clock.local(value)
    days = (clock.today() - local.date()).days
    day = {0: "Today", 1: "Yesterday"}.get(days, local.strftime("%a, %-d %b"))
    return f"{day}, {local.strftime('%H:%M')}"


def initials(company: str) -> str:
    """ "Kranich Health GmbH" -> "KH": the company avatar."""
    words = [word for word in company.split() if word[:1].isalnum()]
    return "".join(word[0] for word in words[:2]).upper() or "?"


def next_step_context(application) -> dict:
    """What the Next step card needs (_next_step.html)."""
    step = next_step_service.next_step(application, clock.now())
    return {
        "application": application,
        "step": step,
        "step_title": next_step_service.title(step) if step else "No next step",
        "step_reason": (
            next_step_service.reason(step, application)
            if step
            else next_step_service.no_step_reason(application)
        ),
    }


def detail_context(session: Session, user: User, application) -> dict:
    source_name = SOURCE_NAMES.get(application.source, "Other")
    events = application_service.events_of(session, application)
    position, total, before_id, after_id = application_service.neighbours(
        session, user, application
    )
    return (
        next_step_context(application)
        | details_context(application)
        | documents_context(session, user, application)
        | {
            "initials": initials(application.company),
            "status_title": STATUS_TITLES.get(application.status, application.status),
            "saved_when": application.created_at,
            "position": position,
            "total": total,
            "before_url": f"/applications/{before_id}" if before_id else "",
            "after_url": f"/applications/{after_id}" if after_id else "",
            **timeline_context(events, source_name),
            "interview_type_names": next_step_service.INTERVIEW_TYPE_NAMES,
            **status_picker(session, user, application),
        }
    )


def status_picker(session: Session, user: User, application) -> dict:
    """The detail page's status choices (D-076): the statuses, inside Interview one
    choice per stage when there is more than one ("Interview · HR interview", D-218),
    and Archived. The value of a stage is its column name ("interview-12")."""
    stages = stage_service.stages(session, user)
    several = len(stages) > 1  # with one stage the picker looks as before
    choices = []
    for status, title in STATUS_TITLES.items():
        if status == "interview" and several:
            choices += [(f"interview-{s.id}", f"Interview · {s.name}") for s in stages]
        else:
            choices.append((status, title))
    current = application.status
    if application.archived:
        current = "archived"
    elif current == "interview" and several:
        current = f"interview-{application.interview_stage_id}"
    return {"status_choices": [*choices, ("archived", "Archived")], "status_current": current}


def first_tab(application) -> str:
    """The first tab (D-164): Apply while the job is only saved, Progress once it
    was sent or answered. An archived job keeps the status it had, so it opens the
    same tab as before it was archived."""
    return "apply" if application.status == "saved" else "progress"


@router.get("/applications/{application_id}", response_class=HTMLResponse)
def application_detail(
    request: Request,
    session: DbSession,
    user: RequiredUser,
    application_id: str,
    tab: str = "",
):
    """One application: header, the Apply / Progress tab or Job & details (D-164),
    and on the right the next step, the documents and the timeline."""
    application = application_service.get_owned_application(session, user, application_id)
    context = detail_context(session, user, application)
    context["first_tab"] = first_tab(application)
    context["has_prep"] = interview_prep_service.has_tab(application)
    # Any other value (or none) shows the first tab. The Interview prep tab only
    # while it is shown (D-176): a saved job opened with ?tab=interview gets the first.
    if tab == "details" or (tab == "interview" and context["has_prep"]):
        context["tab"] = tab
    else:
        context["tab"] = context["first_tab"]
    if context["tab"] == "interview":
        context |= interview_prep_service.tab_context(session, user, application)
        context |= practice_context(session, user, application)
    if context["tab"] == "progress":
        # "How you applied" (D-167): the steps from the timeline, oldest first.
        source_name = SOURCE_NAMES.get(application.source, "Other")
        context["history"] = [
            {"text": timeline_text(event, source_name), "when": when_text(event.created_at)}
            for event in application_service.history_of(
                application_service.events_of(session, application)
            )
        ]
    if context["tab"] == "apply":
        # Claude's fit check and reviews (M15b, D-210).
        context |= fit_context(session, user, application)
        context |= reviews_context(session, user, application, context)
        # Apply › Final check (D-151): read-only checks of the documents shown above;
        # in Canva mode the Canva copies, their PDFs (D-208) and open comments.
        if context["canva_mode"]:
            open_comments = sum(
                review_service.open_count(context["reviews"][kind]["review"])
                for kind in ("cv", "cover_letter")
            )
            checks = final_check_service.run_canva(
                application,
                context["canva_cv"],
                context["canva_letter"],
                open_comments,
                clock.today(),
            )
        else:
            checks = final_check_service.run(
                application, context["current_cv"], context["current_letter"], clock.today()
            )
        context["checks"] = checks
        context["checks_passed"], context["checks_total"] = final_check_service.summary(checks)
    return templates.TemplateResponse(request, "applications/detail.html", context)


# --- Claude's results (M15b, D-210, D-213) ---------------------------------------------------


def fit_context(session: Session, user: User, application, fresh: bool = False) -> dict:
    fits = fit_service.history(session, user, application)
    return {
        "fit": fits[0] if fits else None,
        "fit_earlier": fits[1:],
        "verdict_names": fit_service.VERDICT_NAMES,
        "fit_fresh": fresh,
    }


def review_context(session: Session, user: User, document, fresh: bool = False) -> dict:
    reviews = review_service.history(session, user, document) if document else []
    return {
        "doc": document,
        "review": reviews[0] if reviews else None,
        "review_earlier": reviews[1:],
        "review_fresh": fresh,
    }


def reviews_context(session: Session, user: User, application, context: dict) -> dict:
    return {
        "reviews": {
            "cv": review_context(session, user, context["canva_cv"]),
            "cover_letter": review_context(session, user, context["canva_letter"]),
        }
    }


# Sent with a new Claude result or a ticked review comment: the final check and the
# timeline ask for themselves again (applications/_apply.html, _timeline.html).
CLAUDE_RESULTS_CHANGED = {"HX-Trigger": "claude-results-changed"}


def newer_than(since: str, newest_id: int | None) -> bool:
    """True when there is a result newer than the one the page shows (D-213)."""
    try:
        seen = int(since)
    except ValueError:
        seen = 0
    return newest_id is not None and newest_id != seen


@router.get("/applications/{application_id}/fit", response_class=HTMLResponse)
def application_fit(
    request: Request, session: DbSession, user: RequiredUser, application_id: str, since: str = "0"
):
    """The fit check card, asked for when the user comes back to the tab (D-213):
    204 (nothing changes on the page) unless Claude saved a newer one meanwhile."""
    application = application_service.get_owned_application(session, user, application_id)
    context = fit_context(session, user, application, fresh=True)
    if not newer_than(since, context["fit"].id if context["fit"] else None):
        return Response(status_code=204)
    context["application"] = application
    # The new check also adds a timeline line: the timeline asks for itself again.
    return templates.TemplateResponse(
        request, "applications/_fit.html", context, headers=CLAUDE_RESULTS_CHANGED
    )


@router.get("/applications/{application_id}/reviews/{kind}", response_class=HTMLResponse)
def application_review(
    request: Request,
    session: DbSession,
    user: RequiredUser,
    application_id: str,
    kind: str,
    since: str = "0",
):
    """One Canva copy's review list, like application_fit (D-213)."""
    if kind not in ("cv", "cover_letter"):
        raise HTTPException(status_code=404)
    application = application_service.get_owned_application(session, user, application_id)
    document = application_service.current_canva(session, user, application, kind)
    if document is None:
        return Response(status_code=204)
    context = review_context(session, user, document, fresh=True)
    if not newer_than(since, context["review"].id if context["review"] else None):
        return Response(status_code=204)
    context |= {"application": application, "kind": kind}
    # New open comments change the final check's count.
    return templates.TemplateResponse(
        request, "applications/_review.html", context, headers=CLAUDE_RESULTS_CHANGED
    )


@router.post("/reviews/{review_id}/comments/{comment_id}", response_class=HTMLResponse)
@limiter.limit("120/minute")
def review_comment(
    request: Request,
    session: DbSession,
    user: RequiredUser,
    review_id: str,
    comment_id: str,
    data: SubmittedForm,
):
    """Tick a comment done, skip it or open it again; answers with the list."""
    review = review_service.get_owned(session, user, review_id)
    document = session.get(ExternalDocument, review.external_document_id)
    if document is None or document.user_id != user.id:
        raise HTTPException(status_code=404)
    # The reviewed job must be the user's; the ticks then follow the job that uses the
    # copy now, if another one does (test-writer M15b).
    reviewed = application_service.get_owned_application(session, user, review.application_id)
    using = application_service.job_using_canva(session, user, document)
    # A deleted job still holds its copy until it is purged, but it isn't shown (D-226).
    application = using if using is not None and using.deleted_at is None else reviewed
    if application.archived:
        raise HTTPException(status_code=409)
    try:
        review_service.set_status(session, user, review, comment_id, str(data.get("status", "")))
    except review_service.Locked:
        raise HTTPException(status_code=409) from None
    context = review_context(session, user, document) | {
        "application": application,
        "kind": document.kind,
    }
    # A ticked comment changes the final check's "still open" count.
    return templates.TemplateResponse(
        request, "applications/_review.html", context, headers=CLAUDE_RESULTS_CHANGED
    )


def deleted_toast(message: str, user: User, copy_id: int) -> dict:
    return page_events(
        toast=message,
        undo_url="/undo/delete",
        undo_token=undo_service.make_delete_token(user, copy_id),
    )


@router.delete("/fit-analyses/{fit_id}")
@limiter.limit("60/minute")
def fit_delete(request: Request, session: DbSession, user: RequiredUser, fit_id: str):
    """Delete an old fit check in the app (Claude never deletes; D-210), with Undo."""
    fit = fit_service.get_owned(session, user, fit_id)
    copy_id = fit_service.delete(session, user, fit)
    return Response(status_code=204, headers=deleted_toast("Fit check deleted.", user, copy_id))


@router.delete("/reviews/{review_id}")
@limiter.limit("60/minute")
def review_delete(request: Request, session: DbSession, user: RequiredUser, review_id: str):
    review = review_service.get_owned(session, user, review_id)
    copy_id = review_service.delete(session, user, review)
    return Response(status_code=204, headers=deleted_toast("Review deleted.", user, copy_id))


# --- Mock interview practice (M15c, D-211) -----------------------------------------------------


def practice_context(session: Session, user: User, application, fresh: bool = False) -> dict:
    rows = practice_service.history(session, user, application)
    return {
        "practice": rows[0] if rows else None,
        "practice_earlier": rows[1:],
        "rating_names": practice_service.RATING_NAMES,
        "practice_counts": practice_service.counts,
        "practice_fresh": fresh,
    }


@router.get("/applications/{application_id}/practice", response_class=HTMLResponse)
def application_practice(
    request: Request, session: DbSession, user: RequiredUser, application_id: str, since: str = "0"
):
    """The practice card, when the user comes back to the tab (D-213)."""
    application = application_service.get_owned_application(session, user, application_id)
    context = practice_context(session, user, application, fresh=True)
    if not newer_than(since, context["practice"].id if context["practice"] else None):
        return Response(status_code=204)
    context["application"] = application
    return templates.TemplateResponse(request, "applications/_practice.html", context)


@router.post("/practice/{session_id}/items/{index}/save-answer")
@limiter.limit("60/minute")
def practice_save_answer(
    request: Request, session: DbSession, user: RequiredUser, session_id: str, index: str
):
    """ "Save as answer draft" (D-211): one likely question in Interview prep. Toast with
    Undo; the tab reloads its parts."""
    row = practice_service.get_owned(session, user, session_id)
    application = application_service.get_owned_application(session, user, row.application_id)
    if application.archived:
        raise HTTPException(status_code=409)
    try:
        question, copy_id = practice_service.save_answer_draft(
            session, user, application, row, index
        )
    except practice_service.TooLong:
        return Response(status_code=204, headers=page_events(toast=practice_service.TOO_LONG))
    except interview_prep_service.TooManyQuestions:
        message = "This interview has the most questions allowed. Delete one first."
        return Response(status_code=204, headers=page_events(toast=message))
    except interview_prep_service.Archived:
        raise HTTPException(status_code=409) from None
    return Response(
        status_code=204, headers=deleted_toast("Saved as an answer draft.", user, copy_id)
    )


@router.delete("/practice/{session_id}")
@limiter.limit("60/minute")
def practice_delete(request: Request, session: DbSession, user: RequiredUser, session_id: str):
    row = practice_service.get_owned(session, user, session_id)
    copy_id = practice_service.delete(session, user, row)
    return Response(status_code=204, headers=deleted_toast("Practice deleted.", user, copy_id))


# --- Document drawer (D-166) ---------------------------------------------------------------

DRAWER_DOCS = ("cv", "cover_letter")


@router.get("/applications/{application_id}/drawer", response_class=HTMLResponse)
@limiter.limit("60/minute")
def application_drawer(
    request: Request,
    session: DbSession,
    user: RequiredUser,
    application_id: str,
    doc: str = "",
):
    """The document drawer's content: a read-only preview of the CV or the cover
    letter used for this job, the same as in the editor and the PDF (D-166). Editing
    happens in the full editor. No such document for this job: 404 (the drawer
    closes, app.js openLoadedDialog)."""
    if doc not in DRAWER_DOCS:
        raise HTTPException(status_code=422)
    application = application_service.get_owned_application(session, user, application_id)
    # documents_context only returns the user's own documents.
    documents = documents_context(session, user, application)
    cv, letter = documents["current_cv"], documents["current_letter"]
    context = {
        "application": application,
        "doc": doc,
        "has_cv": bool(cv),
        "has_letter": bool(letter),
    }
    if doc == "cv":
        if cv is None:
            raise HTTPException(status_code=404)
        context |= {"document": cv, "editor": "/cvs/"} | pdf_service.cv_context(cv)
    else:
        if letter is None:
            raise HTTPException(status_code=404)
        context |= {"document": letter, "editor": "/cover-letters/"} | (
            cover_letter_service.preview_context(session, letter)
        )
    return templates.TemplateResponse(request, "applications/_drawer.html", context)


# --- Quick view on the board (UX2-A, D-225) ---------------------------------------------------

PEEK_EVENTS = 3  # the newest timeline lines shown in the panel


@router.get("/applications/{application_id}/peek", response_class=HTMLResponse)
@limiter.limit("120/minute")  # moving from card to card is quick
def application_peek(request: Request, session: DbSession, user: RequiredUser, application_id: str):
    """The board's quick view panel: the key facts of one job without leaving the
    board. Read only; the same helpers as the detail page, but only the parts the
    panel shows (no neighbours, no status picker, no lists of documents to link)."""
    application = application_service.get_owned_application(session, user, application_id)
    source_name = SOURCE_NAMES.get(application.source, "Other")
    events = application_service.events_of(session, application)
    canva_mode = user.document_source == "canva"
    # The documents in use. documents_context would also load every master and every
    # copy that could be linked, which the panel doesn't show.
    if canva_mode:
        documents = [
            ("CV", application_service.current_canva(session, user, application, "cv")),
            (
                "Letter",
                application_service.current_canva(session, user, application, "cover_letter"),
            ),
        ]
    else:
        cv = session.get(CVDocument, application.cv_id) if application.cv_id else None
        letter = (
            session.get(CoverLetter, application.cover_letter_id)
            if application.cover_letter_id
            else None
        )
        documents = [
            ("CV", cv if cv is not None and cv.user_id == user.id else None),
            ("Letter", letter if letter is not None and letter.user_id == user.id else None),
        ]
    context = (
        next_step_context(application)
        | details_context(application)
        | {
            "status_title": column_title(session, application),
            "interview_line": interview_prep_service.interview_line(application),
            "documents": documents,
            "canva_mode": canva_mode,
            # The newest few, newest first (events_of is oldest first).
            "timeline": timeline_context(events[-PEEK_EVENTS:], source_name)["timeline"],
        }
    )
    return templates.TemplateResponse(request, "applications/_peek.html", context)


PICKER_STATUSES = (*BOARD_STATUSES, "archived")


@router.post("/applications/{application_id}/status")
@limiter.limit("60/minute")
def application_status(
    request: Request,
    session: DbSession,
    user: RequiredUser,
    application_id: str,
    data: SubmittedForm,
):
    """The status picker on the detail page (D-076): works with the keyboard, unlike
    dragging (D-069). Toast with Undo; the page reloads its parts (application-changed)."""
    application = application_service.get_owned_application(session, user, application_id)
    value = str(data.get("status", ""))
    # A status, "archived", or an Interview stage as "interview-<id>" (D-218).
    column = ("archived", None) if value == "archived" else application_service.parse_column(value)
    if column is None or column[0] not in PICKER_STATUSES:
        raise HTTPException(status_code=422)
    status, stage_id = column
    before = application_service.note(session, user, application)
    try:
        events = application_service.set_status(session, user, application, status, stage_id)
    except application_service.BadColumn:
        raise HTTPException(status_code=422) from None
    if not events:  # it already had that status (another tab)
        return Response(status_code=204, headers={"HX-Trigger": "application-changed"})
    if status == "archived":
        toast = f"{application.company} archived."
    else:
        toast = f"{application.company} moved to {column_title(session, application)}."
    # Interview: the modal asks for the date next; the status is already changed, so
    # "Skip" leaves it as it is (SPEC M4b acceptance, D-076).
    more = {"open-interview": application.id} if status == "interview" else {}
    return Response(
        status_code=204,
        headers=undo_events(session, user, application, events, before, toast, **more),
    )


# --- Interview stages (UX1-B, D-218) ------------------------------------------------------
# The user's columns inside Interview: add (the "+" column), rename and delete (the
# stage's ⋯ menu), reorder (drag the heading). Every answer reloads the board.

STAGE_UNDO_URL = "/applications/stages/undo"
# The Undo token lists the moved cards; past this many it would be too long, so a
# delete of a stage this full has no Undo (never in practice: 2,000 jobs at most).
STAGE_UNDO_MAX_CARDS = 200


def stage_form(request: Request, value: str = "", error: str | None = None) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "applications/_stage_form.html",
        {"value": value, "error": error, "max_name": MAX_STAGE_NAME},
    )


@router.post("/applications/stages", response_class=HTMLResponse)
@limiter.limit("60/minute")
def stage_create(request: Request, session: DbSession, user: RequiredUser, data: SubmittedForm):
    """The "Add an interview stage" form (htmx). Errors come back as the form (200); a
    new stage answers with an empty form, a toast and a reloaded board."""
    name = str(data.get("name", ""))[:200]  # longer is refused by the length rule anyway
    try:
        stage = stage_service.create(session, user, name)
    except stage_service.StageProblem as problem:
        return stage_form(request, name, problem.message)
    response = stage_form(request)
    response.headers.update(
        page_events(toast=f"{stage.name} added.", **{"close-dialog": "add-stage"})
    )
    return response


@router.post("/applications/stages/order")
@limiter.limit("60/minute")
def stage_order(request: Request, session: DbSession, user: RequiredUser, data: SubmittedForm):
    """A stage heading was dragged: `ids` are all live stages, left to right. A list
    that doesn't match (an old screen, another user's id) is 422 and changes nothing."""
    raw = data.getlist("ids")
    # Plain text only: a multipart form could send a file here (security review UX1-B, 1).
    if not 0 < len(raw) <= MAX_STAGES or not all(isinstance(value, str) for value in raw):
        raise HTTPException(status_code=422)
    try:
        ids = [int(value) for value in raw]
        stage_service.reorder(session, user, ids)
    except (ValueError, stage_service.BadOrder):
        raise HTTPException(status_code=422) from None
    return Response(
        status_code=204, headers={"HX-Trigger": json.dumps({"applications-changed": True})}
    )


@router.post("/applications/stages/{stage_id}/rename")
@limiter.limit("60/minute")
def stage_rename(
    request: Request, session: DbSession, user: RequiredUser, stage_id: str, data: SubmittedForm
):
    """The name typed in the stage's heading. Problems are said in the toast; the board
    reloads either way, so the heading shows the stored name."""
    stage = stage_service.get_owned(session, user, stage_id)
    old_name = stage.name
    try:
        stage_service.rename(session, user, stage, str(data.get("name", ""))[:200])
    except stage_service.StageProblem as problem:
        return Response(status_code=204, headers=page_events(toast=problem.message))
    if stage.name == old_name:
        return Response(
            status_code=204, headers={"HX-Trigger": json.dumps({"applications-changed": True})}
        )
    return Response(status_code=204, headers=page_events(toast=f"Renamed to {stage.name}."))


@router.get("/applications/stages/{stage_id}/delete", response_class=HTMLResponse)
def stage_delete_confirm(request: Request, session: DbSession, user: RequiredUser, stage_id: str):
    """The delete confirmation, loaded into its modal: where its jobs should go."""
    stage = stage_service.get_owned(session, user, stage_id)
    others = [other for other in stage_service.stages(session, user) if other.id != stage.id]
    if not others:  # the modal closes and the toast says why (app.js, openLoadedDialog)
        return Response(
            status_code=204, headers=page_events(toast="Interview keeps at least one stage.")
        )
    return templates.TemplateResponse(
        request,
        "applications/_stage_delete.html",
        {
            "stage": stage,
            "others": others,
            # Deleted cards move too but aren't counted: the user can't see them (D-226).
            "card_count": sum(
                card.deleted_at is None for card in stage_service.cards_in(session, user, stage.id)
            ),
        },
    )


@router.post("/applications/stages/{stage_id}/delete")
@limiter.limit("60/minute")
def stage_delete(
    request: Request, session: DbSession, user: RequiredUser, stage_id: str, data: SubmittedForm
):
    """Delete a stage; its jobs (archived ones too) move to the chosen stage. Toast with
    Undo, which brings the stage and those jobs back."""
    stage = stage_service.get_owned(session, user, stage_id)
    target = stage_service.get_owned(session, user, data["target"]) if data.get("target") else None
    name = stage.name
    try:
        moved, place, target = stage_service.delete(session, user, stage, target)
    except stage_service.StageProblem as problem:
        return Response(
            status_code=204,
            headers=page_events(toast=problem.message, **{"close-dialog": "delete-stage"}),
        )
    toast = f"{name} deleted."
    if moved:
        jobs = "1 job" if len(moved) == 1 else f"{len(moved)} jobs"
        toast = f"{name} deleted. {jobs} moved to {target.name}."
    token = ""
    if len(moved) <= STAGE_UNDO_MAX_CARDS:
        stamp = stage_service.deleted_stamp(stage)
        token = undo_service.make_stage_token(user, stage.id, target.id, moved, place, stamp)
    headers = page_events(
        toast=toast,
        undo_url=STAGE_UNDO_URL if token else "",
        undo_token=token,
        **{"close-dialog": "delete-stage"},
    )
    return Response(status_code=204, headers=headers)


@router.post("/applications/stages/undo")
@limiter.limit("60/minute")
def stage_undo(request: Request, session: DbSession, user: RequiredUser, data: SubmittedForm):
    """Undo of a stage delete (toast). Refused with a reason if it can't come back."""
    note = undo_service.read_stage_token(user, str(data.get("token", "")))
    if note is None:
        return Response(status_code=204, headers=page_events(toast="Nothing to undo."))
    try:
        stage_service.undo_delete(
            session,
            user,
            note["stage_id"],
            note["target_id"],
            note["card_ids"],
            note["place"],
            note["deleted_at"],
        )
    except stage_service.StageProblem as problem:
        return Response(status_code=204, headers=page_events(toast=problem.message))
    return Response(status_code=204, headers=page_events(toast="Undone."))


# --- Interview modal (D-076) -------------------------------------------------------------


def interview_form(request: Request, application, values: dict, errors: dict) -> HTMLResponse:
    context = {
        "application": application,
        "values": values,
        "errors": errors,
        "type_choices": list(next_step_service.INTERVIEW_TYPE_NAMES.items()),
    }
    return templates.TemplateResponse(request, "applications/_interview_form.html", context)


@router.get("/applications/{application_id}/interview", response_class=HTMLResponse)
def interview_form_page(
    request: Request, session: DbSession, user: RequiredUser, application_id: str
):
    """The modal's form, filled with what is known (an earlier interview date)."""
    application = application_service.get_owned_application(session, user, application_id)
    values = {
        "interview_type": application.interview_type or "",
        "interview_with": application.interview_with or "",
    }
    if application.interview_at:
        local = clock.local(application.interview_at)
        values["date"] = local.date().isoformat()
        if not clock.is_start_of_day(application.interview_at):
            values["time"] = local.strftime("%H:%M")
    return interview_form(request, application, values, {})


@router.post("/applications/{application_id}/interview", response_class=HTMLResponse)
@limiter.limit("60/minute")
def interview_save(
    request: Request,
    session: DbSession,
    user: RequiredUser,
    application_id: str,
    data: SubmittedForm,
):
    """ "Save interview": errors come back in the form (200); saved, the modal closes
    with a toast and Undo, and the page reloads its parts."""
    application = application_service.get_owned_application(session, user, application_id)
    values = dict(data)
    try:
        form = InterviewForm.model_validate(values)
    except ValidationError as exc:
        return interview_form(request, application, values, form_errors(exc))

    before = application_service.note(session, user, application)
    at = clock.to_utc(form.date, form.time)
    events = application_service.set_interview(
        session,
        user,
        application,
        at=at,
        interview_type=form.interview_type,
        interview_with=form.interview_with,
    )
    toast = f"Interview saved for {next_step_service.when_text(at)}."
    response = interview_form(request, application, {}, {})
    response.headers.update(
        undo_events(
            session, user, application, events, before, toast, **{"close-dialog": "interview"}
        )
    )
    return response


# --- Next step: Change and Done (D-073) ----------------------------------------------------


@router.get("/applications/{application_id}/next-step", response_class=HTMLResponse)
def next_step_card(request: Request, session: DbSession, user: RequiredUser, application_id: str):
    """The Next step card ("Cancel" in the form comes back here)."""
    application = application_service.get_owned_application(session, user, application_id)
    return templates.TemplateResponse(
        request, "applications/_next_step.html", next_step_context(application)
    )


def next_step_form(request: Request, application, values: dict, errors: dict) -> HTMLResponse:
    context = {
        "application": application,
        "values": values,
        "errors": errors,
        "type_choices": list(next_step_service.LABELS.items()),
    }
    return templates.TemplateResponse(request, "applications/_next_step_form.html", context)


@router.get("/applications/{application_id}/next-step/edit", response_class=HTMLResponse)
def next_step_edit(request: Request, session: DbSession, user: RequiredUser, application_id: str):
    """ "Change": the form in place of the card, filled with the current next step."""
    application = application_service.get_owned_application(session, user, application_id)
    step = next_step_service.next_step(application, clock.now())
    values = {"next_action_type": step.type if step else "custom", "note": ""}
    if step and step.at:
        values["date"] = clock.local(step.at).date().isoformat()
        if not step.all_day:
            values["time"] = clock.local(step.at).strftime("%H:%M")
    if step and step.type == "custom":
        values["note"] = step.note or ""
    return next_step_form(request, application, values, {})


@router.post("/applications/{application_id}/next-step", response_class=HTMLResponse)
@limiter.limit("60/minute")
def next_step_save(
    request: Request,
    session: DbSession,
    user: RequiredUser,
    application_id: str,
    data: SubmittedForm,
):
    application = application_service.get_owned_application(session, user, application_id)
    if application.archived:
        raise HTTPException(status_code=409)  # archived jobs have no next step
    values = dict(data)
    try:
        form = NextStepForm.model_validate(values)
    except ValidationError as exc:
        return next_step_form(request, application, values, form_errors(exc))

    before = application_service.note(session, user, application)
    event = application_service.change_next_step(
        session,
        user,
        application,
        next_action_type=form.next_action_type,
        at=clock.to_utc(form.date, form.time),
        note=form.note,
    )
    response = templates.TemplateResponse(
        request, "applications/_next_step.html", next_step_context(application)
    )
    response.headers.update(
        undo_events(session, user, application, [event], before, "Next step saved.")
    )
    return response


@router.post("/applications/{application_id}/next-step/done")
@limiter.limit("60/minute")
def next_step_done(request: Request, session: DbSession, user: RequiredUser, application_id: str):
    """ "Done": finish the current step (D-073). Toast with Undo."""
    application = application_service.get_owned_application(session, user, application_id)
    before = application_service.note(session, user, application)
    try:
        event = application_service.finish_next_step(session, user, application)
    except application_service.NoNextStep:
        return Response(status_code=204, headers={"HX-Trigger": "application-changed"})
    return Response(
        status_code=204,
        headers=undo_events(session, user, application, [event], before, f"{event.message}."),
    )


# --- Notes on the timeline -------------------------------------------------------------------


@router.post("/applications/{application_id}/notes", response_class=HTMLResponse)
@limiter.limit("30/minute")
def note_add(
    request: Request,
    session: DbSession,
    user: RequiredUser,
    application_id: str,
    data: SubmittedForm,
):
    """ "Add" under the timeline: the timeline comes back with the note on top (or the
    form with its error). No Undo: a note changes nothing else."""
    application = application_service.get_owned_application(session, user, application_id)
    source_name = SOURCE_NAMES.get(application.source, "Other")
    values = dict(data)
    try:
        form = NoteForm.model_validate(values)
    except ValidationError as exc:
        events = application_service.events_of(session, application)
        context = {"application": application} | timeline_context(
            events, source_name, values, form_errors(exc)
        )
        return templates.TemplateResponse(request, "applications/_timeline.html", context)

    try:
        application_service.add_note(session, user, application, form.text)
    except application_service.TooManyNotes:
        events = application_service.events_of(session, application)
        limit = application_service.MAX_NOTES_PER_APPLICATION
        context = {"application": application} | timeline_context(
            events, source_name, values, {"text": f"This job has {limit} notes already."}
        )
        return templates.TemplateResponse(request, "applications/_timeline.html", context)
    events = application_service.events_of(session, application)
    context = {"application": application} | timeline_context(events, source_name)
    response = templates.TemplateResponse(request, "applications/_timeline.html", context)
    response.headers["HX-Trigger"] = json.dumps(
        {"toast": {"message": "Note added.", "undo_url": "", "undo_token": ""}}
    )
    return response


# --- Details form (D-075) -------------------------------------------------------------------


def details_context(application) -> dict:
    """What _details.html needs."""
    return {
        "application": application,
        "source_name": SOURCE_NAMES.get(application.source, "Other"),
        "remote_name": REMOTE_NAMES.get(application.remote_type),
        "closes_text": (
            next_step_service.day_text(clock.to_utc(application.posting_closes_at))
            if application.posting_closes_at
            else ""
        ),
    }


def details_form(request: Request, application, values: dict, errors: dict) -> HTMLResponse:
    context = {
        "application": application,
        "values": values,
        "errors": errors,
        "remote_choices": list(REMOTE_NAMES.items()),
    }
    return templates.TemplateResponse(request, "applications/_details_form.html", context)


@router.get("/applications/{application_id}/details", response_class=HTMLResponse)
def details_card(request: Request, session: DbSession, user: RequiredUser, application_id: str):
    """The Details card ("Cancel" in the form comes back here)."""
    application = application_service.get_owned_application(session, user, application_id)
    return templates.TemplateResponse(
        request, "applications/_details.html", details_context(application)
    )


@router.get("/applications/{application_id}/details/edit", response_class=HTMLResponse)
def details_edit(request: Request, session: DbSession, user: RequiredUser, application_id: str):
    application = application_service.get_owned_application(session, user, application_id)
    values = {field: getattr(application, field) for field in application_service.DETAIL_FIELDS}
    if application.remote_type == "unknown":
        values["remote_type"] = ""
    if application.posting_closes_at:
        values["posting_closes_at"] = application.posting_closes_at.isoformat()
    return details_form(request, application, values, {})


@router.post("/applications/{application_id}/details", response_class=HTMLResponse)
@limiter.limit("60/minute")
def details_save(
    request: Request,
    session: DbSession,
    user: RequiredUser,
    application_id: str,
    data: SubmittedForm,
):
    """ "Save" in the Details form: the card comes back and the page reloads its header
    (company and title may have changed). No Undo: the form can be edited again."""
    application = application_service.get_owned_application(session, user, application_id)
    values = dict(data)
    try:
        form = DetailsForm.model_validate(values)
    except ValidationError as exc:
        return details_form(request, application, values, form_errors(exc))
    application_service.update_details(session, user, application, form.model_dump())
    response = templates.TemplateResponse(
        request, "applications/_details.html", details_context(application)
    )
    response.headers["HX-Trigger"] = json.dumps(
        {
            "toast": {"message": "Details saved.", "undo_url": "", "undo_token": ""},
            "application-changed": True,
            "applications-changed": True,
        }
    )
    return response


# --- Snooze (D-074) --------------------------------------------------------------------------


@router.post("/applications/{application_id}/snooze")
@limiter.limit("60/minute")
def application_snooze(
    request: Request, session: DbSession, user: RequiredUser, application_id: str
):
    """ "Snooze" in Needs attention: hidden for 3 days. Toast with Undo (no event, so
    the token holds only snoozed_until, D-079)."""
    application = application_service.get_owned_application(session, user, application_id)
    before = application_service.note(session, user, application)
    try:
        application_service.snooze(session, user, application, clock.now())
    except application_service.NotOnBoard:
        return Response(status_code=204, headers={"HX-Trigger": "applications-changed"})
    toast = f"{application.company} snoozed for {application_service.SNOOZE_DAYS} days."
    return Response(
        status_code=204, headers=undo_events(session, user, application, [], before, toast)
    )


# --- Documents card (D-080, D-082) ----------------------------------------------------------

LANGUAGE_LABELS = {"en": "EN", "de": "DE", "tr": "TR"}


def documents_context(session: Session, user: User, application) -> dict:
    """What _documents.html needs: the CV in use, the masters to copy from, the drafts
    that may be linked, and what was sent."""
    cv = session.get(CVDocument, application.cv_id) if application.cv_id else None
    if cv is not None and cv.user_id != user.id:
        cv = None  # never show someone else's document
    cvs = document_service.list_cvs(session, user)
    letter = (
        session.get(CoverLetter, application.cover_letter_id)
        if application.cover_letter_id
        else None
    )
    if letter is not None and letter.user_id != user.id:
        letter = None
    return {
        "application": application,
        "current_cv": cv,
        "masters": [doc for doc in cvs if doc.is_master],
        "linkable": [
            doc
            for doc in document_service.copies_for_linking(session, user, application)
            if cv is None or doc.id != cv.id
        ],
        # The cover letter part works the same way (D-157).
        "current_letter": letter,
        "letter_masters": [
            doc for doc in cover_letter_service.list_letters(session, user) if doc.is_master
        ],
        "linkable_letters": [
            doc
            for doc in cover_letter_service.copies_for_linking(session, user, application)
            if letter is None or doc.id != letter.id
        ],
        "sent_documents": application_service.sent_documents(session, user, application),
        "language_labels": LANGUAGE_LABELS,
        # Canva mode (D-207): the Canva copies in use and the ones that may be linked.
        "canva_mode": user.document_source == "canva",
        "canva_cv": application_service.current_canva(session, user, application, "cv"),
        "canva_letter": application_service.current_canva(
            session, user, application, "cover_letter"
        ),
        "canva_cv_choices": application_service.canva_copies_for_linking(
            session, user, application, "cv"
        ),
        "canva_letter_choices": application_service.canva_copies_for_linking(
            session, user, application, "cover_letter"
        ),
        "canva_masters": {
            kind: canva_service.master_of(session, user, kind) for kind in ("cv", "cover_letter")
        },
        "can_send": can_send(application, cv),
        "can_send_letter": can_send(application, letter),
    }


def can_send(application, document) -> bool:
    """ "Lock as sent" is offered for a draft linked after the job was sent (D-082)."""
    return (
        document is not None
        and not document.is_locked
        and application.status in application_service.SENT_STATUSES
        and not application.archived
    )


def copy_title(application, kind: str = "CV") -> str:
    """ "Kranich Health · CV", the company cut to fit the 200-character title."""
    suffix = f" · {kind}"
    return f"{application.company[: 200 - len(suffix)]}{suffix}"


@router.post("/applications/{application_id}/cv")
@limiter.limit("60/minute")
def application_cv(
    request: Request,
    session: DbSession,
    user: RequiredUser,
    application_id: str,
    data: SubmittedForm,
):
    """Use a CV for this application (D-080): `master` = make a new copy of that
    master, `cv` = an existing draft copy. Toast with Undo."""
    application = application_service.get_owned_application(session, user, application_id)
    # A sent CV stays (D-082); checked before a copy is made, so none is left over.
    if application.archived or application_service.has_sent(session, user, application, CVDocument):
        raise HTTPException(status_code=409)
    before = application_service.note(session, user, application)
    created = None
    if data.get("master"):
        master = document_service.get_owned_cv(session, user, data.get("master"))
        if not master.is_master:
            raise HTTPException(status_code=422)
        try:
            cv = document_service.copy_for_application(
                session, user, master, application, copy_title(application)
            )
        except document_service.TooManyDocuments:
            return Response(
                status_code=204,
                headers=page_events(toast="You have reached the limit of CVs."),
            )
        created = {"created_cv": cv.id}
    else:
        cv = document_service.get_owned_cv(session, user, data.get("cv"))
        # Undo gives the copy back its old application (security review M4c, E2).
        created = {"linked_cv": [cv.id, cv.application_id]}
    try:
        event = application_service.link_cv(session, user, application, cv)
    except application_service.CannotLink:
        raise HTTPException(status_code=409) from None
    toast = f"{cv.title} is used for {application.company}."
    return Response(
        status_code=204,
        headers=undo_events(session, user, application, [event], before, toast, created),
    )


@router.delete("/applications/{application_id}/cv")
@limiter.limit("60/minute")
def application_cv_unlink(
    request: Request, session: DbSession, user: RequiredUser, application_id: str
):
    """Stop using the current CV (drafts only; a sent CV stays, D-082)."""
    application = application_service.get_owned_application(session, user, application_id)
    before = application_service.note(session, user, application)
    try:
        event = application_service.unlink_cv(session, user, application)
    except application_service.CannotLink:
        raise HTTPException(status_code=409) from None
    return Response(
        status_code=204,
        headers=undo_events(session, user, application, [event], before, "CV removed."),
    )


# --- Canva copies (D-207) ------------------------------------------------------------------
# /applications/{id}/canva-cv and /canva-letter: the same as the CV and letter routes
# above, for a Canva copy the user added on the Documents page.

CANVA_KINDS = {"cv": "cv", "letter": "cover_letter"}


@router.post("/applications/{application_id}/canva-{kind}")
@limiter.limit("60/minute")
def application_canva_link(
    request: Request,
    session: DbSession,
    user: RequiredUser,
    application_id: str,
    kind: str,
    data: SubmittedForm,
):
    """Use a Canva copy for this application. Toast with Undo."""
    if kind not in CANVA_KINDS:
        raise HTTPException(status_code=404)
    application = application_service.get_owned_application(session, user, application_id)
    document = canva_service.get_owned(session, user, data.get("document"))
    if document.kind != CANVA_KINDS[kind]:
        raise HTTPException(status_code=422)
    before = application_service.note(session, user, application)
    created = {f"linked_canva_{kind}": [document.id, document.application_id]}
    try:
        event = application_service.link_canva(session, user, application, document)
    except application_service.CannotLink:
        raise HTTPException(status_code=409) from None
    toast = f"{document.title} is used for {application.company}."
    return Response(
        status_code=204,
        headers=undo_events(session, user, application, [event], before, toast, created),
    )


@router.post("/applications/{application_id}/canva-{kind}/send")
@limiter.limit("60/minute")
def application_canva_send(
    request: Request, session: DbSession, user: RequiredUser, application_id: str, kind: str
):
    """ "Lock as sent" for a Canva copy linked after the job was sent (D-208)."""
    if kind not in CANVA_KINDS:
        raise HTTPException(status_code=404)
    application = application_service.get_owned_application(session, user, application_id)
    before = application_service.note(session, user, application)
    try:
        event = application_service.send_canva(session, user, application, CANVA_KINDS[kind])
    except application_service.CannotLink:
        raise HTTPException(status_code=409) from None
    message = "CV locked as sent." if kind == "cv" else "Cover letter locked as sent."
    return Response(
        status_code=204,
        headers=undo_events(session, user, application, [event], before, message),
    )


@router.delete("/applications/{application_id}/canva-{kind}")
@limiter.limit("60/minute")
def application_canva_unlink(
    request: Request, session: DbSession, user: RequiredUser, application_id: str, kind: str
):
    """Stop using the Canva copy (drafts only; a sent copy stays)."""
    if kind not in CANVA_KINDS:
        raise HTTPException(status_code=404)
    application = application_service.get_owned_application(session, user, application_id)
    before = application_service.note(session, user, application)
    try:
        event = application_service.unlink_canva(session, user, application, CANVA_KINDS[kind])
    except application_service.CannotLink:
        raise HTTPException(status_code=409) from None
    message = "CV removed." if kind == "cv" else "Cover letter removed."
    return Response(
        status_code=204,
        headers=undo_events(session, user, application, [event], before, message),
    )


@router.post("/applications/{application_id}/cover-letter")
@limiter.limit("60/minute")
def application_letter(
    request: Request,
    session: DbSession,
    user: RequiredUser,
    application_id: str,
    data: SubmittedForm,
):
    """Use a cover letter for this application (D-157), like application_cv: `master` =
    a new copy of that master, with the job's details in its empty fields (D-158),
    `letter` = an existing draft copy. Toast with Undo."""
    application = application_service.get_owned_application(session, user, application_id)
    # A sent letter stays (D-159); checked before a copy is made, so none is left over.
    if application.archived or application_service.has_sent(
        session, user, application, CoverLetter
    ):
        raise HTTPException(status_code=409)
    before = application_service.note(session, user, application)
    if data.get("master"):
        master = cover_letter_service.get_owned_letter(session, user, data.get("master"))
        if not master.is_master:
            raise HTTPException(status_code=422)
        try:
            letter = cover_letter_service.copy_for_application(
                session, user, master, application, copy_title(application, "Cover letter")
            )
        except cover_letter_service.TooManyDocuments:
            return Response(
                status_code=204,
                headers=page_events(toast="You have reached the limit of cover letters."),
            )
        created = {"created_letter": letter.id}
    else:
        letter = cover_letter_service.get_owned_letter(session, user, data.get("letter"))
        if letter.is_master:
            raise HTTPException(status_code=422)
        # Undo gives the copy back its old application (like CVs, security review M4c E2).
        created = {"linked_letter": [letter.id, letter.application_id]}
    try:
        event = application_service.link_letter(session, user, application, letter)
    except application_service.CannotLink:
        raise HTTPException(status_code=409) from None
    toast = f"{letter.title} is used for {application.company}."
    return Response(
        status_code=204,
        headers=undo_events(session, user, application, [event], before, toast, created),
    )


@router.delete("/applications/{application_id}/cover-letter")
@limiter.limit("60/minute")
def application_letter_unlink(
    request: Request, session: DbSession, user: RequiredUser, application_id: str
):
    """Stop using the current cover letter (drafts only; a sent one stays, D-159)."""
    application = application_service.get_owned_application(session, user, application_id)
    before = application_service.note(session, user, application)
    try:
        event = application_service.unlink_letter(session, user, application)
    except application_service.CannotLink:
        raise HTTPException(status_code=409) from None
    return Response(
        status_code=204,
        headers=undo_events(session, user, application, [event], before, "Cover letter removed."),
    )


@router.post("/applications/{application_id}/cv/send")
@limiter.limit("60/minute")
def application_cv_send(
    request: Request, session: DbSession, user: RequiredUser, application_id: str
):
    """ "Lock as sent" (D-082): the CV was linked after the job was sent."""
    application = application_service.get_owned_application(session, user, application_id)
    before = application_service.note(session, user, application)
    try:
        event = application_service.send_cv(session, user, application)
    except application_service.CannotLink:
        raise HTTPException(status_code=409) from None
    return Response(
        status_code=204,
        headers=undo_events(
            session, user, application, [event], before, "CV locked: this is what you sent."
        ),
    )


@router.post("/applications/{application_id}/cover-letter/send")
@limiter.limit("60/minute")
def application_letter_send(
    request: Request, session: DbSession, user: RequiredUser, application_id: str
):
    """ "Lock as sent" for the cover letter (D-159): linked after the job was sent."""
    application = application_service.get_owned_application(session, user, application_id)
    before = application_service.note(session, user, application)
    try:
        event = application_service.send_letter(session, user, application)
    except application_service.CannotLink:
        raise HTTPException(status_code=409) from None
    return Response(
        status_code=204,
        headers=undo_events(
            session,
            user,
            application,
            [event],
            before,
            "Cover letter locked: this is what you sent.",
        ),
    )
