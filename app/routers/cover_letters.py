"""Cover letters: new letter, editor with live preview, versions, delete (SPEC §6.6,
M8a). Plan: docs/plans/M8a.md.

The rules for masters, versions and locks are in app/services/cover_letter_service.py
and lineage.py; the routes here only read forms, call the service and pick the
template. The list is on the Documents page (app/routers/cvs.py, ?tab=letters).
"""

import json
import logging
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import ValidationError
from sqlmodel import Session, select
from starlette.datastructures import FormData

# go_to and action_message are the same for CVs and letters.
from app import master_unlock
from app.db import get_session
from app.models import Application, CoverLetter, User
from app.models.application import live
from app.models.cv import CV_LANGUAGES
from app.routers.cvs import action_message, go_to
from app.schemas.cover_letter import LETTER_FIELDS, CoverLetterForm, NewCoverLetterForm
from app.schemas.cv import LANGUAGE_NAMES
from app.schemas.profile import form_errors
from app.security import limiter, read_limited_form
from app.services import application_service, pdf_service, undo_service
from app.services import cover_letter_service as letters
from app.services.auth_service import require_user
from app.templating import set_flash, templates

router = APIRouter(dependencies=[Depends(require_user)])
logger = logging.getLogger("unfurl.cover_letters")

DbSession = Annotated[Session, Depends(get_session)]
RequiredUser = Annotated[User, Depends(require_user)]
TOO_MANY_LETTERS = (
    f"You can have up to {letters.MAX_LETTERS_PER_USER} cover letters. Delete one to add another."
)
# A form has 14 fields (13 + unlock); anything far beyond is not from our page.
MAX_FORM_FIELDS = 50


async def read_form_data(request: Request) -> FormData:
    return await read_limited_form(request, MAX_FORM_FIELDS)


SubmittedForm = Annotated[FormData, Depends(read_form_data)]


def new_letter_context(user: User, values=None, errors=None) -> dict:
    return {
        # A new letter starts in the language picked in Settings › Documents (D-129).
        "values": values or {"language": user.default_doc_language},
        "errors": errors or {},
        "language_choices": [(code, LANGUAGE_NAMES[code]) for code in CV_LANGUAGES],
    }


def with_plain_text(context: dict) -> dict:
    """The preview plus the text for "Copy text" (D-162), from the same paragraphs."""
    letter = context["letter"]
    return context | {"plain_text": letters.plain_text(letter, context["paragraphs"])}


def editor_context(
    session: Session,
    letter: CoverLetter,
    *,
    master_unlocked: bool,
    errors=None,
    master=None,
) -> dict:
    return with_plain_text(letters.preview_context(session, letter)) | {
        "master": master,  # for the band "Copy based on …"
        "errors": errors or {},
        "language_names": LANGUAGE_NAMES,
        "master_unlocked": master_unlocked,
        # Never when locked; a master only after "Edit master" (D-048).
        "editable": not letter.is_locked and (not letter.is_master or master_unlocked),
    }


# --- New letter ---------------------------------------------------------------------


@router.post("/cover-letters", response_class=HTMLResponse)
def letter_create(request: Request, session: DbSession, user: RequiredUser, data: SubmittedForm):
    """The "New cover letter" form in the modal (htmx). Errors come back as the form;
    a new letter opens right away."""
    values = {"title": data.get("title"), "language": data.get("language")}
    try:
        form = NewCoverLetterForm.model_validate(values)
    except ValidationError as exc:
        return new_letter_form(request, user, values, form_errors(exc))
    try:
        letter = letters.create_letter(session, user, form.title, form.language)
    except letters.TooManyDocuments:
        return new_letter_form(request, user, values, {"form": TOO_MANY_LETTERS})
    return go_to(request, f"/cover-letters/{letter.id}")


def new_letter_form(request: Request, user: User, values: dict, errors: dict) -> HTMLResponse:
    context = new_letter_context(user, values, errors)
    return templates.TemplateResponse(request, "cover_letters/_new_letter_form.html", context)


# --- Editor -------------------------------------------------------------------------


@router.get("/cover-letters/{letter_id}", response_class=HTMLResponse)
def letter_editor(
    request: Request, session: DbSession, user: RequiredUser, letter_id: str, unlock: str = ""
):
    letter = letters.get_owned_letter(session, user, letter_id)
    # Only the value the session gave out unlocks a master (D-169).
    unlocked = letter.is_master and master_unlock.is_unlocked(request, "letter", letter.id, unlock)
    master = None
    if letter.parent_id is not None:
        master = letters.get_owned_letter(session, user, letter.parent_id)
    context = editor_context(session, letter, master_unlocked=unlocked, master=master)
    context["unlock_value"] = unlock if unlocked else ""  # sent back with every save
    # The application this copy was made for (D-162, like CVs in D-084): from the
    # letter itself, never from the address, so a link can't put another job's name
    # on this page.
    context["application"] = linked_application(session, user, letter)
    # The version picker: the master and the copies of the same application (or, for
    # copies of no application, every copy under the master).
    versions = letters.versions_in_lineage(session, user, letter)
    if not letter.is_master:
        versions = [v for v in versions if v.is_master or v.application_id == letter.application_id]
    context["versions"] = versions
    return templates.TemplateResponse(request, "cover_letters/editor.html", context)


@router.post("/cover-letters/{letter_id}", response_class=HTMLResponse)
def letter_save(
    request: Request, session: DbSession, user: RequiredUser, letter_id: str, data: SubmittedForm
):
    """Autosave from the editor form (htmx, 500 ms after the last change). Answers with
    the new preview. A field with a problem keeps its saved value and its message is
    shown; the other fields are saved (like the CV editor)."""
    letter = letters.get_owned_letter(session, user, letter_id)
    unlocked = master_unlock.is_unlocked(request, "letter", letter.id, data.get("unlock"))
    values = {name: data.get(name) for name in LETTER_FIELDS}
    errors = {}
    try:
        form = CoverLetterForm.model_validate(values)
    except ValidationError as exc:
        errors = form_errors(exc)
        for name in errors:
            if name in values:
                values[name] = getattr(letter, name)
        try:
            form = CoverLetterForm.model_validate(values)
        except ValidationError:
            # Still wrong with the saved values: not a request from our page.
            context = editor_context(session, letter, master_unlocked=unlocked, errors=errors)
            context["nothing_saved"] = True
            return templates.TemplateResponse(request, "cover_letters/_preview.html", context)
    try:
        letters.update_letter(session, letter, form, master_unlocked=unlocked)
    except (letters.DocumentLocked, letters.MasterNotUnlocked):
        # The page shows these read-only, so only an old tab or a hand-made request.
        raise HTTPException(status_code=409) from None
    context = editor_context(session, letter, master_unlocked=unlocked, errors=errors)
    return templates.TemplateResponse(request, "cover_letters/_preview.html", context)


# --- Versions, refresh, delete ------------------------------------------------------


@router.post("/cover-letters/{letter_id}/versions", response_class=HTMLResponse)
def letter_new_version(request: Request, session: DbSession, user: RequiredUser, letter_id: str):
    """Save as new version (draft) and Duplicate as new version (locked copy)."""
    letter = letters.get_owned_letter(session, user, letter_id)
    try:
        new = letters.save_as_new_version(session, user, letter)
    except letters.TooManyDocuments:
        return action_message(request, TOO_MANY_LETTERS)
    except letters.NothingChanged:
        return action_message(
            request,
            "Nothing changed since this version. Make a change first, "
            "then save it as a new version.",
        )
    # A new draft of the letter an application uses becomes the one it uses (D-157).
    # Not for a job that was sent: then the sent letter stays, and a new draft can't
    # be locked later as if it had been sent (security review M4c, E1).
    application = linked_application(session, user, letter)
    if (
        application is not None
        and application.cover_letter_id == letter.id
        and application.status not in application_service.SENT_STATUSES
    ):
        application.cover_letter_id = new.id
        session.add(application)
        session.commit()
    return go_to(request, f"/cover-letters/{new.id}")


@router.post("/cover-letters/{letter_id}/duplicate", response_class=HTMLResponse)
def letter_duplicate(request: Request, session: DbSession, user: RequiredUser, letter_id: str):
    """ "Duplicate" (D-162): a copy for another application, linked to none."""
    letter = letters.get_owned_letter(session, user, letter_id)
    try:
        new = letters.duplicate(session, user, letter)
    except letters.TooManyDocuments:
        return action_message(request, TOO_MANY_LETTERS)
    return go_to(request, f"/cover-letters/{new.id}")


@router.post("/cover-letters/{letter_id}/refresh", response_class=HTMLResponse)
def letter_refresh(
    request: Request, session: DbSession, user: RequiredUser, letter_id: str, data: SubmittedForm
):
    """Refresh the sender lines from the profile, after the confirmation modal
    (D-154). A master only when it was unlocked (D-048); a locked letter never."""
    letter = letters.get_owned_letter(session, user, letter_id)
    sent = data.get("unlock")
    unlocked = master_unlock.is_unlocked(request, "letter", letter.id, sent)
    try:
        letters.refresh_sender(session, user, letter, master_unlocked=unlocked)
    except (letters.DocumentLocked, letters.MasterNotUnlocked):
        raise HTTPException(status_code=409) from None
    suffix = f"?unlock={quote(sent)}" if unlocked else ""
    return go_to(request, f"/cover-letters/{letter.id}{suffix}")


@router.post("/cover-letters/{letter_id}/edit-master", response_class=HTMLResponse)
@limiter.limit("30/minute")
def letter_edit_master(request: Request, session: DbSession, user: RequiredUser, letter_id: str):
    """ "Edit master" in the confirmation dialog (D-048, D-169): the editor opens again
    with the value that unlocks this master. Only a master; a copy is edited anyway."""
    letter = letters.get_owned_letter(session, user, letter_id)
    if not letter.is_master:
        raise HTTPException(status_code=409)
    value = master_unlock.unlock(request, "letter", letter.id)
    return go_to(request, f"/cover-letters/{letter.id}?unlock={quote(value)}")


@router.delete("/cover-letters/{letter_id}", response_class=HTMLResponse)
@limiter.limit("60/minute")
def letter_delete(request: Request, session: DbSession, user: RequiredUser, letter_id: str):
    """Delete right away, with Undo in the toast (D-086). Locked letters never; a
    master only when it has no copies (D-047). Opens the letters tab with the toast."""
    letter = letters.get_owned_letter(session, user, letter_id)
    try:
        copy_id = letters.delete_letter(session, letter, user)
    except letters.DocumentLocked:
        raise HTTPException(status_code=409) from None
    except letters.MasterHasCopies as exc:
        word = "copy" if exc.copies == 1 else "copies"
        message = f"This master has {exc.copies} {word}. Delete the {word} first."
        toast = {"toast": {"message": message, "undo_url": "", "undo_token": ""}}
        return Response(status_code=204, headers={"HX-Trigger": json.dumps(toast)})
    title = letter.title if len(letter.title) <= 60 else letter.title[:57] + "…"
    set_flash(
        request,
        f'"{title}" deleted.',
        "/undo/delete",
        undo_service.make_delete_token(user, copy_id),
    )
    return go_to(request, "/documents?tab=letters")


# --- PDF (D-161) --------------------------------------------------------------------


def linked_application(session: Session, user: User, letter: CoverLetter):
    """The user's application this letter was made for, or None (also when it was
    deleted, D-226)."""
    if letter.application_id is None:
        return None
    return session.exec(
        live(
            select(Application).where(
                Application.id == letter.application_id, Application.user_id == user.id
            )
        )
    ).first()


@router.get("/cover-letters/{letter_id}/pdf")
@limiter.limit("20/minute")  # making a PDF takes CPU time
def letter_pdf(request: Request, session: DbSession, user: RequiredUser, letter_id: str):
    """Download the letter as PDF. Locked copies too: that is the letter that was sent,
    with the date it was sent (D-160)."""
    letter = letters.get_owned_letter(session, user, letter_id)
    try:
        pdf = pdf_service.render_letter_pdf(letters.preview_context(session, letter))
    except pdf_service.PDFError as exc:
        # Only the kind of error goes to the log, never the letter's text.
        logger.warning("Cover letter PDF failed (letter %s): %s", letter.id, exc)
        context = {
            "editor_url": f"/cover-letters/{letter.id}",
            "title": letter.title,
            "what": "cover letter",
        }
        return templates.TemplateResponse(request, "cvs/pdf_error.html", context, status_code=503)
    company = getattr(linked_application(session, user, letter), "company", None)
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": pdf_service.attachment(
                *pdf_service.letter_filename(letter, company)
            ),
            "Cache-Control": "private, no-store",
        },
    )
