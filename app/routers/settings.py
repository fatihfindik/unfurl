"""Settings (`/settings`, SPEC §6.9). Notifications came with M11b (D-114), Documents
with M13a (D-129), Account and Privacy with M13b (D-130…D-132); the other sections
come with their milestones (D-107, D-124).
The theme is saved here too, with a click and without a page.
"""

import json
import logging
import threading
import time
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from sqlmodel import Session
from starlette.background import BackgroundTask
from starlette.datastructures import FormData

from app.db import get_session
from app.errors import error_response
from app.models import NotificationPreference, User
from app.models.cv import CV_LANGUAGES
from app.models.learning import WEEKDAYS
from app.models.user import DOCUMENT_SOURCES, normalize_email
from app.schemas.cv import LANGUAGE_NAMES
from app.schemas.settings import (
    REMINDER_TIMES,
    SWITCHES,
    parse_notification_settings,
    time_value,
)
from app.security import email_limiter, limiter
from app.services import (
    account_service,
    clock,
    email_service,
    export_service,
    profile_service,
    settings_service,
    token_service,
)
from app.services import learning_service as learning
from app.services.auth_service import (
    FULL_NAME_MAX_LENGTH,
    SESSION_TIMEZONE,
    change_password,
    check_password_with_lockout,
    email_in_use,
    email_is_valid,
    end_session,
    make_email_change_token,
    masked_address,
    password_error,
    require_user,
)
from app.templating import THEMES, set_flash, set_theme_cookie, templates

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(require_user)])

DbSession = Annotated[Session, Depends(get_session)]
RequiredUser = Annotated[User, Depends(require_user)]

DAY_CHOICES = list(zip(WEEKDAYS, ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"), strict=True))
TIME_CHOICES = [(time_value(value), time_value(value)) for value in REMINDER_TIMES]
SAVED = "Settings saved."
FormText = Annotated[str, Form()]

# What check_password_with_lockout's answers mean on the page (D-131, D-132).
PASSWORD_CHECK_ERRORS = {
    "wrong": "That's not your current password.",
    "locked": "Too many wrong passwords. Try again later.",
}


async def read_form_data(request: Request) -> FormData:
    """The submitted form (an async dependency, so the route can stay a sync function)."""
    return await request.form()


SubmittedForm = Annotated[FormData, Depends(read_form_data)]


def form_context(
    user: User,
    prefs: NotificationPreference,
    values: dict | None = None,
    errors: dict | None = None,
) -> dict:
    """What settings/_notifications.html needs. `values` are the sent ones after an
    error, so nothing the user changed is lost."""
    zone = settings_service.user_zone(user)
    form = values or {
        "switches": {name: getattr(prefs, name) for name in SWITCHES},
        "study_reminder_time": time_value(prefs.study_reminder_time),
        "rest_days": prefs.rest_days,
        "timezone": zone,
    }
    return {
        "form": form,
        "errors": errors or {},
        "time_choices": TIME_CHOICES,
        "day_choices": DAY_CHOICES,
        "zone_choices": settings_service.zone_choices(zone),
    }


LANGUAGE_CHOICES = [(code, LANGUAGE_NAMES[code]) for code in CV_LANGUAGES]


DOCUMENT_SOURCE_CHOICES = (
    ("unfurl", "Unfurl editor", "Write CVs and letters here, from your profile."),
    ("canva", "Canva", "Keep them in Canva; Unfurl tracks the links and the PDFs you send."),
)


def documents_context(
    user: User,
    value: str | None = None,
    error: str | None = None,
    source: str | None = None,
    source_error: str | None = None,
) -> dict:
    """What settings/_documents.html needs."""
    return {
        "doc_language": value or user.default_doc_language,
        "doc_language_error": error,
        "language_choices": LANGUAGE_CHOICES,
        "doc_source": source or user.document_source,
        "doc_source_error": source_error,
        "doc_source_choices": DOCUMENT_SOURCE_CHOICES,
    }


def toast(message: str) -> dict:
    return {
        "HX-Trigger": json.dumps({"toast": {"message": message, "undo_url": "", "undo_token": ""}})
    }


def account_context(user: User, name: str | None = None, errors: dict | None = None) -> dict:
    """What settings/_account.html needs (D-132)."""
    return {
        "account_name": user.full_name if name is None else name,
        "account_email": user.email,
        "account_errors": errors or {},
        "name_max_length": FULL_NAME_MAX_LENGTH,
    }


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, session: DbSession, user: RequiredUser):
    prefs = learning.preferences(session, user)
    context = form_context(user, prefs) | documents_context(user) | account_context(user)
    context["extension_tokens"] = token_service.active_tokens(session, user)
    return templates.TemplateResponse(request, "settings/index.html", context)


# --- Browser extension (D-140) ----------------------------------------------------------------


@router.post("/settings/extension/tokens/{token_id}/revoke", response_class=HTMLResponse)
@limiter.limit("30/minute")
def revoke_extension_token(request: Request, session: DbSession, user: RequiredUser, token_id: int):
    """Sign one extension out. Another user's token is a 404, like one that doesn't exist."""
    if not 0 < token_id <= profile_service.MAX_ID:
        raise HTTPException(status_code=404)
    token = token_service.get_owned_token(session, user, token_id)
    if token is None:
        raise HTTPException(status_code=404)
    token_service.revoke(session, token)
    context = {"extension_tokens": token_service.active_tokens(session, user)}
    return templates.TemplateResponse(
        request, "settings/_extension.html", context, headers=toast("Extension signed out.")
    )


# --- Account: name and password (D-132) -------------------------------------------------------


@router.post("/settings/account/name", response_class=HTMLResponse)
@limiter.limit("30/minute")
def save_name(request: Request, session: DbSession, user: RequiredUser, full_name: FormText = ""):
    full_name = full_name.strip()
    error = None
    if not full_name:
        error = "Enter your full name."
    elif len(full_name) > FULL_NAME_MAX_LENGTH:
        error = f"Name must be at most {FULL_NAME_MAX_LENGTH} characters."
    if error:
        context = account_context(user, full_name, {"full_name": error})
        return templates.TemplateResponse(request, "settings/_account_name.html", context)
    user.full_name = full_name
    session.add(user)
    session.commit()
    return templates.TemplateResponse(
        request, "settings/_account_name.html", account_context(user), headers=toast("Name saved.")
    )


@router.post("/settings/account/password", response_class=HTMLResponse)
@limiter.limit("10/minute")
def save_password(
    request: Request,
    session: DbSession,
    user: RequiredUser,
    background_tasks: BackgroundTasks,
    current_password: FormText = "",
    new_password: FormText = "",
    repeat_password: FormText = "",
):
    """Change the password: the current one is checked like at sign in (lockout), the
    other devices are signed out, this one stays (D-132)."""
    errors = {}
    if error := password_error(new_password):
        errors["new_password"] = error
    elif new_password != repeat_password:
        errors["repeat_password"] = "The passwords don't match."
    if not errors:
        check = check_password_with_lockout(request, user, current_password)
        if check != "ok":
            errors["current_password"] = PASSWORD_CHECK_ERRORS[check]
    if not errors and not change_password(session, request, user, new_password):
        errors["current_password"] = "Your password changed in the meantime. Reload the page."
    if errors:
        context = account_context(user, errors=errors)
        return templates.TemplateResponse(request, "settings/_account_password.html", context)

    if user.is_verified:  # never to an address that might not be theirs (D-112)
        email = email_service.render_email(
            "password_changed", to=user.email, full_name=user.full_name
        )
        background_tasks.add_task(email_service.send_email, email)
    return templates.TemplateResponse(
        request,
        "settings/_account_password.html",
        account_context(user),
        headers=toast("Password changed. You were signed out on other devices."),
    )


@router.post("/settings/documents", response_class=HTMLResponse)
@limiter.limit("30/minute")
def save_documents(
    request: Request,
    session: DbSession,
    user: RequiredUser,
    default_doc_language: Annotated[str, Form()] = "",
    document_source: Annotated[str, Form()] = "",
):
    """Settings › Documents: where CVs and letters live (D-207) and the language a new
    CV starts in (D-129). An old form without the source keeps the saved one."""
    source = document_source or user.document_source
    language_error = None
    source_error = None
    if default_doc_language not in CV_LANGUAGES:
        language_error = "Choose one of the languages."
    if source not in DOCUMENT_SOURCES:
        source_error = "Choose where your documents live."
    if language_error or source_error:
        context = documents_context(user, error=language_error, source_error=source_error)
        return templates.TemplateResponse(request, "settings/_documents.html", context)
    user.default_doc_language = default_doc_language
    user.document_source = source
    session.add(user)
    session.commit()
    response = templates.TemplateResponse(
        request, "settings/_documents.html", documents_context(user)
    )
    response.headers.update(toast(SAVED))
    return response


@router.post("/settings/notifications", response_class=HTMLResponse)
@limiter.limit("30/minute")
def save_notifications(
    request: Request, session: DbSession, user: RequiredUser, data: SubmittedForm
):
    parsed, errors = parse_notification_settings(data)
    if parsed is None:
        sent = {
            "switches": {name: data.get(name) == "yes" for name in SWITCHES},
            "study_reminder_time": str(data.get("study_reminder_time", "")),
            "rest_days": [day for day in data.getlist("rest_days") if day in WEEKDAYS],
            "timezone": str(data.get("timezone", "")),
        }
        return templates.TemplateResponse(
            request, "settings/_notifications.html", form_context(user, None, sent, errors)
        )

    old_zone = settings_service.user_zone(user)
    prefs = settings_service.save_notifications(session, user, parsed)
    request.session[SESSION_TIMEZONE] = user.timezone
    if parsed.timezone != old_zone:
        # Times on the page were shown in the old zone: load the page again, and show
        # the toast there (D-114).
        set_flash(request, SAVED)
        return Response(status_code=200, headers={"HX-Refresh": "true"})
    clock.set_timezone(user.timezone)
    response = templates.TemplateResponse(
        request, "settings/_notifications.html", form_context(user, prefs)
    )
    response.headers.update(toast(SAVED))
    return response


@router.post("/settings/theme")
@limiter.limit("30/minute")
def save_theme(
    request: Request, session: DbSession, user: RequiredUser, theme: Annotated[str, Form()] = ""
):
    """The theme picker (D-068): save the choice with the account, so it is the same on
    every device. The cookie is written too, for the pages without a login."""
    if theme not in THEMES:
        raise HTTPException(status_code=422)
    user.theme = theme
    session.add(user)
    session.commit()
    response = Response(status_code=204)
    set_theme_cookie(response, theme)
    return response


# --- Account: change the email address (#56, D-134) -------------------------------------------


@router.post("/settings/account/email", response_class=HTMLResponse)
@limiter.limit("5/hour")
def ask_email_change(
    request: Request,
    session: DbSession,
    user: RequiredUser,
    background_tasks: BackgroundTasks,
    new_email: FormText = "",
    password: FormText = "",
):
    """Send a confirmation link to the new address; nothing changes until it is
    opened. The checks run in this order so a session can't probe which addresses
    have an account, and a stranger's email quota is only used by a valid request."""
    new_email = normalize_email(new_email)
    errors = {}
    if not email_is_valid(new_email):
        errors["new_email"] = "Enter a valid email address."
    elif new_email == user.email:
        errors["new_email"] = "This is already your email."
    else:
        check = check_password_with_lockout(request, user, password)
        if check != "ok":
            errors["password"] = PASSWORD_CHECK_ERRORS[check]
        elif email_in_use(session, new_email):
            errors["new_email"] = "An account with this email already exists."
        elif not email_limiter.allow(new_email):
            errors["new_email"] = "Please wait a few minutes before asking for another email."
    if errors:
        context = account_context(user, errors=errors) | {"email_value": new_email}
        return templates.TemplateResponse(request, "settings/_account_email.html", context)

    # No name and nothing the user wrote: this can go to any address (D-028).
    confirm = email_service.render_email(
        "email_change_confirm",
        to=new_email,
        path="/confirm-email?token=" + make_email_change_token(user, new_email),
    )
    background_tasks.add_task(email_service.send_email, confirm)
    if user.is_verified:
        notice = email_service.render_email(
            "email_change_requested",
            to=user.email,
            full_name=user.full_name,
            new_email=masked_address(new_email),
        )
        background_tasks.add_task(email_service.send_email, notice)
    return templates.TemplateResponse(
        request,
        "settings/_account_email.html",
        account_context(user),
        headers=toast(f"We sent a link to {new_email}. Your email changes when you open it."),
    )


# --- Privacy: export my data (D-130) -----------------------------------------------------------

# One export per user at a time, and at most EXPORTS_AT_ONCE for everyone (security
# review M13b, M1). A user's entry older than EXPORT_STALE_SECONDS counts as
# finished: a download that never started doesn't block the next one for ever.
# Each piece sent refreshes it, so a long export keeps its place.
EXPORTS_AT_ONCE = 2
EXPORT_STALE_SECONDS = 10 * 60
_exports_running: dict[int, float] = {}
_exports_lock = threading.Lock()


def _start_export(user_id: int) -> bool:
    with _exports_lock:
        now = time.monotonic()
        for other, started in list(_exports_running.items()):
            if now - started >= EXPORT_STALE_SECONDS:
                del _exports_running[other]
        if user_id in _exports_running or len(_exports_running) >= EXPORTS_AT_ONCE:
            return False
        _exports_running[user_id] = now
        return True


def _still_exporting(user_id: int) -> None:
    with _exports_lock:
        if user_id in _exports_running:
            _exports_running[user_id] = time.monotonic()


def _end_export(user_id: int) -> None:
    with _exports_lock:
        _exports_running.pop(user_id, None)


@router.post("/settings/export")
@limiter.limit("5/hour")
def export_data(request: Request, session: DbSession, user: RequiredUser):
    """Download everything as JSON. A form post, not a link: browsers and link
    previews don't start it by themselves. The file is streamed and read with short
    database sessions of its own (the route's one closes when the answer starts)."""
    if not _start_export(user.id):
        return error_response(
            request, 429, detail="An export is already running. Please wait a moment."
        )
    user_id, engine = user.id, session.get_bind()

    def pieces():
        try:
            for piece in export_service.stream(engine, user_id):
                _still_exporting(user_id)
                yield piece
        except Exception as exc:
            # The file stops without its closing "}": broken on purpose, so it can't
            # pass as complete. Only the kind of error is logged (it can quote data).
            logger.error("Export for user %s failed: %s", user_id, type(exc).__name__)
        finally:
            _end_export(user_id)

    return StreamingResponse(
        pieces(),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{export_service.file_name()}"'},
        # Also frees the slot when the body was never read (the client went away).
        background=BackgroundTask(_end_export, user_id),
    )


# --- Privacy: delete my account (D-131) --------------------------------------------------------


@router.post("/settings/delete-account", response_class=HTMLResponse)
@limiter.limit("5/hour")
def delete_account(
    request: Request,
    session: DbSession,
    user: RequiredUser,
    background_tasks: BackgroundTasks,
    password: FormText = "",
):
    """Delete the account and everything in it, after the password (login lockout).
    The answer leaves the page: HX-Redirect for htmx (the modal sends it), else 303."""
    check = check_password_with_lockout(request, user, password)
    if check != "ok":
        context = {"delete_error": PASSWORD_CHECK_ERRORS[check]}
        return templates.TemplateResponse(request, "settings/_delete_account_form.html", context)

    gone = account_service.delete_account(session, user)
    end_session(request)
    if gone is not None and gone.verified:  # never to an unverified address (D-131)
        email = email_service.render_email(
            "account_deleted", to=gone.email, full_name=gone.full_name
        )
        background_tasks.add_task(email_service.send_email, email)
    target = "/login?deleted=1"
    if request.headers.get("HX-Request") == "true":
        return Response(status_code=200, headers={"HX-Redirect": target})
    return Response(status_code=303, headers={"location": target})
