"""Canva documents (SPEC §5.4c, §6.5, D-207): add, edit and delete, and the Documents
page in Canva mode. The rules are in app/services/canva_service.py.

The forms open in a modal that loads them (app.js data-dialog-load). A saved form
reloads the Documents page with a toast; a form with errors comes back into the modal.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import ValidationError
from sqlmodel import Session
from starlette.datastructures import FormData

from app.db import get_session
from app.models import Application, ExternalDocument, User
from app.models.external_document import KINDS
from app.schemas.profile import form_errors
from app.security import limiter, read_limited_form
from app.services import application_service, canva_service, undo_service
from app.services.auth_service import require_user
from app.templating import is_htmx, set_flash, templates

router = APIRouter(dependencies=[Depends(require_user)])

DbSession = Annotated[Session, Depends(get_session)]
RequiredUser = Annotated[User, Depends(require_user)]


async def read_form_data(request: Request) -> FormData:
    return await read_limited_form(request, 10)


SubmittedForm = Annotated[FormData, Depends(read_form_data)]


def short(title: str) -> str:
    return title if len(title) <= 60 else title[:57] + "…"


def reload_documents(request: Request, message: str, undo_token: str = "") -> Response:
    """Back to the Documents page, which shows the toast (a one-time flash)."""
    set_flash(request, message, "/undo/delete" if undo_token else "", undo_token)
    if is_htmx(request):
        return Response(status_code=200, headers={"HX-Redirect": "/documents"})
    return Response(status_code=303, headers={"Location": "/documents"})


# --- The Documents page in Canva mode -------------------------------------------------------


def status_of(document: ExternalDocument) -> tuple[str, str]:
    """(label, colour) of a copy's badge."""
    if document.is_locked:
        return "Sent · locked", "muted"
    if document.pdf_path:
        return "PDF added", "green"
    return "Draft", "blue"


def documents_context(session: Session, user: User, kind_filter: str) -> dict:
    documents = canva_service.list_documents(session, user)
    copies = [d for d in documents if not d.is_master]
    if kind_filter in KINDS:
        copies = [d for d in copies if d.kind == kind_filter]
    application_ids = {d.application_id for d in documents if d.application_id}
    applications = {
        a.id: a
        for a in canva_service.applications_to_pick(session, user)
        if a.id in application_ids
    }
    # Archived jobs aren't in the picker but still name their copies.
    for application_id in application_ids - set(applications):
        application = canva_service.owned_application(session, user, application_id)
        if application is not None:
            applications[application_id] = application
    return {
        "masters": {d.kind: d for d in documents if d.is_master},
        "copies": copies,
        "applications": applications,
        "kind_filter": kind_filter if kind_filter in KINDS else "all",
        "kind_names": canva_service.KIND_NAMES,
        "kind_words": canva_service.KIND_WORDS,
        "status_of": status_of,
    }


def documents_page(request: Request, session: Session, user: User, kind: str) -> HTMLResponse:
    """Called by the /documents route when the user's documents live in Canva."""
    context = documents_context(session, user, kind)
    return templates.TemplateResponse(request, "canva/documents.html", context)


# --- Add ------------------------------------------------------------------------------------


def form_context(
    session: Session,
    user: User,
    *,
    document: ExternalDocument | None = None,
    values: dict | None = None,
    errors: dict | None = None,
) -> dict:
    return {
        "document": document,
        "values": values or {},
        "errors": errors or {},
        "kind_names": canva_service.KIND_NAMES,
        "application_choices": [("", "Not linked to a job")]
        + [
            (str(a.id), f"{a.company} · {a.job_title}")
            for a in canva_service.applications_to_pick(session, user)
        ],
    }


def form_response(request: Request, context: dict) -> HTMLResponse:
    return templates.TemplateResponse(request, "canva/_form.html", context)


@router.get("/canva/new", response_class=HTMLResponse)
def new_form(
    request: Request,
    session: DbSession,
    user: RequiredUser,
    kind: str = "cv",
    role: str = "",
    application_id: str = "",
):
    """The "Add Canva document" form, loaded into its modal. kind/role/application_id
    only preselect fields (a missing master suggests "Master")."""
    kind = kind if kind in KINDS else "cv"
    if role not in canva_service.ROLES:
        role = "copy" if canva_service.master_of(session, user, kind) else "master"
    application = canva_service.owned_application(session, user, application_id)
    values = {
        "kind": kind,
        "role": role,
        "application_id": str(application.id) if application else "",
        # Opened from an application: the new copy is linked to it and its page opens.
        "from_application": str(application.id) if application and role == "copy" else "",
        "title": f"{canva_service.KIND_NAMES[kind]} · {application.company}" if application else "",
    }
    return form_response(request, form_context(session, user, values=values))


@router.post("/canva", response_class=HTMLResponse)
@limiter.limit("60/minute")
def create(request: Request, session: DbSession, user: RequiredUser, data: SubmittedForm):
    values = {key: str(value) for key, value in data.items() if key != "csrf_token"}
    errors: dict[str, str] = {}
    kind, role = values.get("kind", ""), values.get("role", "")
    if kind not in KINDS:
        errors["kind"] = "Choose CV or cover letter."
    if role not in canva_service.ROLES:
        errors["role"] = "Choose master or job copy."
    application = None
    if role == "copy" and values.get("application_id"):
        application = canva_service.owned_application(session, user, values["application_id"])
        if application is None or application.archived:
            errors["application_id"] = "Choose one of your applications."
    try:
        form = canva_service.CanvaDocumentForm.model_validate(values)
    except ValidationError as exc:
        errors = form_errors(exc) | errors
    if errors:
        return form_response(request, form_context(session, user, values=values, errors=errors))

    try:
        document = canva_service.create(
            session, user, kind=kind, is_master=role == "master", form=form, application=application
        )
    except canva_service.DuplicateDesign as exc:
        message = f'This design is already in Unfurl as "{short(exc.existing.title)}".'
        errors = {"link": message}
    except canva_service.MasterExists:
        errors = {"role": f"You already have a master {canva_service.KIND_WORDS[kind]}."}
    except canva_service.TooMany:
        errors = {"form": canva_service.TOO_MANY}
    if errors:
        return form_response(request, form_context(session, user, values=values, errors=errors))
    if application is not None and values.get("from_application") == str(application.id):
        return link_and_open(request, session, user, application, document)
    return reload_documents(request, f'"{short(document.title)}" added.')


def link_and_open(
    request: Request, session: Session, user: User, application: Application, document
) -> Response:
    """A copy added from an application's page: use it there if no document of its kind
    is linked yet, and open that page again with a toast."""
    message = f'"{short(document.title)}" added. Pick it under Documents to use it.'
    if application_service.place_is_free(application, document.kind):
        try:
            application_service.link_canva(session, user, application, document)
            message = f'"{short(document.title)}" is used for {application.company}.'
        except application_service.CannotLink:
            pass
    set_flash(request, message)
    url = f"/applications/{application.id}"
    if is_htmx(request):
        return Response(status_code=200, headers={"HX-Redirect": url})
    return Response(status_code=303, headers={"Location": url})


# --- Edit -----------------------------------------------------------------------------------


@router.get("/canva/{document_id}/edit", response_class=HTMLResponse)
def edit_form(request: Request, session: DbSession, user: RequiredUser, document_id: str):
    document = canva_service.get_owned(session, user, document_id)
    if document.is_locked:
        raise HTTPException(status_code=409)
    values = {"link": document.canva_url, "title": document.title}
    return form_response(request, form_context(session, user, document=document, values=values))


@router.post("/canva/{document_id}", response_class=HTMLResponse)
@limiter.limit("60/minute")
def update(
    request: Request, session: DbSession, user: RequiredUser, document_id: str, data: SubmittedForm
):
    document = canva_service.get_owned(session, user, document_id)
    values = {key: str(value) for key, value in data.items() if key != "csrf_token"}
    context = form_context(session, user, document=document, values=values)
    try:
        form = canva_service.CanvaDocumentForm.model_validate(values)
        canva_service.update(session, user, document, form)
    except ValidationError as exc:
        return form_response(request, context | {"errors": form_errors(exc)})
    except canva_service.DuplicateDesign as exc:
        message = f'This design is already in Unfurl as "{short(exc.existing.title)}".'
        return form_response(request, context | {"errors": {"link": message}})
    except canva_service.DocumentLocked:
        raise HTTPException(status_code=409) from None
    return reload_documents(request, "Saved.")


# --- Delete ---------------------------------------------------------------------------------


@router.delete("/canva/{document_id}", response_class=HTMLResponse)
@limiter.limit("60/minute")
def delete(request: Request, session: DbSession, user: RequiredUser, document_id: str):
    """Delete from Unfurl right away, with Undo in the toast (D-086). The design in Canva
    stays. A sent (locked) copy can't be deleted."""
    document = canva_service.get_owned(session, user, document_id)
    title = document.title
    try:
        copy_id = canva_service.delete(session, user, document)
    except canva_service.DocumentLocked:
        raise HTTPException(status_code=409) from None
    token = undo_service.make_delete_token(user, copy_id)
    return reload_documents(request, f'"{short(title)}" removed from Unfurl.', token)
