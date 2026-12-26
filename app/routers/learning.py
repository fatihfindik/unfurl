"""Learning page (`/learning`): summary cards, the plan and the goals (SPEC §6.10, M10).

The rules are in app/services/learning_service.py; this module only reads the
request, calls the service and turns the results into words for the templates.
"""

import datetime as dt
import json
from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import ValidationError
from sqlmodel import Session
from starlette.datastructures import FormData

from app.db import get_session
from app.models import LearningGoal, LearningTask, User
from app.models.learning import UNIT_LABELS, WEEKDAYS
from app.schemas.learning import (
    GOAL_STATUS_LABELS,
    DoneTaskEditForm,
    GoalEditForm,
    GoalForm,
    TaskEditForm,
    TaskForm,
    check_before,
    check_rest_days,
    check_task_date,
)
from app.schemas.profile import form_errors
from app.security import limiter
from app.services import application_service, clock, undo_service
from app.services import learning_service as learning
from app.services import notification_service as notifications
from app.services.auth_service import require_user
from app.templating import is_htmx, templates

# Every page here needs a logged-in user; without one the visitor goes to /login.
router = APIRouter(dependencies=[Depends(require_user)])

DbSession = Annotated[Session, Depends(get_session)]
RequiredUser = Annotated[User, Depends(require_user)]


async def read_form_data(request: Request) -> FormData:
    """The submitted form. An async dependency, so the routes can stay normal (sync)
    functions that FastAPI runs in a worker thread, next to the database calls."""
    return await request.form()


SubmittedForm = Annotated[FormData, Depends(read_form_data)]

VIEW_TITLES = {
    "today": "Today",
    "week": "Next 7 days",
    "all": "All tasks",
    "catchup": "Catch-up",
    "done": "Done",
}
DAY_NAMES = dict(zip(WEEKDAYS, ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"), strict=True))
GOAL_COLORS = 8  # app/templates/learning/_parts.html has one class pair per color (D-096)


def duration_text(minutes: int) -> str:
    """25 -> "25 min", 60 -> "1 h", 90 -> "1.5 h"."""
    if minutes < 60:
        return f"{minutes} min"
    hours = round(minutes / 60, 1)
    return f"{hours:g} h"


def hours_text(minutes: int) -> str:
    """Logged time in hours with at most one decimal: 75 -> "1.3"."""
    return f"{round(minutes / 60, 1):g}"


def day_text(day: dt.date, today: dt.date) -> str:
    """When a task is due: "Today", "Tomorrow", "Yesterday" or "Thu, 19 Nov"."""
    names = {0: "Today", 1: "Tomorrow", -1: "Yesterday"}
    return names.get((day - today).days, day.strftime("%a, %-d %b"))


def rest_days_text(rest_days: list[str]) -> str:
    """The note on the Streak card (D-090)."""
    if not rest_days:
        return "No rest days. Every day counts."
    if set(rest_days) == {"sat", "sun"}:
        return "Weekends are rest days. Your streak is safe."
    names = ", ".join(DAY_NAMES[day] for day in WEEKDAYS if day in rest_days)
    return f"Rest days: {names}. Your streak is safe."


def task_row(task, today: dt.date, goal_info: dict, spent: dict | None = None) -> dict:
    """One task for the templates. `spent`: minutes logged per task; a done task shows
    the time really spent (D-117), an open one its estimate."""
    goal = goal_info.get(task.goal_id, {"title": "Goal", "color": 0})
    minutes = task.estimated_minutes
    if task.done and spent:
        minutes = spent.get(task.id, minutes)
    when = day_text(task.due_date, today)
    if not task.done and task.due_date < today:
        when = f"Was due {when}" if when != "Yesterday" else "Was due yesterday"
    done_when = ""
    if task.done and task.done_at:
        # The Done tab (D-187): "Done 4 Nov", with the year when it isn't this year.
        day = clock.local(task.done_at).date()
        done_when = "Done " + day.strftime("%-d %b" if day.year == today.year else "%-d %b %Y")
    return {
        "id": task.id,
        "title": task.title,
        "done": task.done,
        "due": task.due_date.isoformat(),  # the reschedule form starts with it
        "goal": goal["title"],
        "color": goal["color"],
        "when": when,
        "done_when": done_when,
        "duration": duration_text(minutes),
        "url": task.url,
    }


# --- The calendar view of the plan (UX1-C, D-219) -----------------------------------------
# The Plan card shows the tasks as a list (the tabs) or as a calendar (Month / Week).
# The choices are kept in cookies, like the sidebar (D-216): the server reads them, so
# the page opens the way it was left. Only known values are written or read.

CALENDAR_VIEWS = ("month", "week")
PREFERENCE_SECONDS = 60 * 60 * 24 * 365
# A date in the address outside these years means "today" (a typo, or a game).
FIRST_DAY = dt.date(2000, 1, 1)
LAST_DAY = dt.date(2100, 12, 31)
STEP_ICONS = {"interview": "briefcase"}  # every other next step has the flag
DAY_CHIPS = 3  # a month cell shows this many, then "+n more"


@dataclass(frozen=True)
class PlanChoice:
    view: str  # a tab of VIEW_TITLES, or "calendar"
    cal: str  # "month" or "week"
    day: dt.date  # the chosen day (the month or week around it is shown)
    steps: bool  # show the jobs' next steps ("Job steps")


def plan_choice(request: Request, today: dt.date) -> tuple[PlanChoice, dict[str, str]]:
    """What the plan shows, from the address or else the cookies, and the cookies to
    write for what the address chose (only checked values)."""
    params, cookies = request.query_params, request.cookies
    remember = {}
    raw_view = params.get("view")
    if raw_view is not None:
        view = raw_view if raw_view in VIEW_TITLES or raw_view == "calendar" else "today"
        remember["learning_plan"] = "calendar" if view == "calendar" else "list"
    else:
        view = "calendar" if cookies.get("learning_plan") == "calendar" else "today"
    cal = params.get("cal")
    if cal in CALENDAR_VIEWS:
        remember["learning_calendar"] = cal
    else:
        cal = cookies.get("learning_calendar")
        cal = cal if cal in CALENDAR_VIEWS else "month"
    raw_steps = params.get("steps")
    if raw_steps in ("0", "1"):
        steps = raw_steps == "1"
        remember["learning_steps"] = "on" if steps else "off"
    else:
        steps = cookies.get("learning_steps") != "off"  # on unless turned off
    day = today
    try:
        asked = dt.date.fromisoformat(params.get("date") or "")
        if FIRST_DAY <= asked <= LAST_DAY:
            day = asked
    except ValueError:
        pass
    return PlanChoice(view, cal, day, steps), remember


def remember_choices(response: Response, remember: dict[str, str]) -> Response:
    """Write the plan's cookies. Like the theme cookie, deliberately not Secure: the
    values are fixed, non-personal words read only to draw the page (security review
    UX1-C, W1). A link from another site can change them; that only changes the view."""
    for name, value in remember.items():
        response.set_cookie(
            name, value, max_age=PREFERENCE_SECONDS, path="/", samesite="lax", httponly=True
        )
    return response


def calendar_context(
    session: Session,
    user: User,
    tasks: list[LearningTask],
    goal_info: dict,
    spent: dict,
    today: dt.date,
    choice: PlanChoice,
    goal_query: str,
) -> dict:
    """The Month or Week grid with the tasks (and the jobs' next steps) on each day, and
    the chosen day's tasks below it, as full rows."""
    day = choice.day
    if choice.cal == "month":
        first = day.replace(day=1)
        last = (first + dt.timedelta(days=32)).replace(day=1) - dt.timedelta(days=1)
        start, end = learning.week_of(first)[0], learning.week_of(last)[1]
        title = first.strftime("%B %Y")
        before, after = (first - dt.timedelta(days=1)).replace(day=1), last + dt.timedelta(days=1)
    else:
        start, end = learning.week_of(day)
        first, last = start, end
        title = f"{start.strftime('%-d %b')} – {end.strftime('%-d %b %Y')}"
        before, after = day - dt.timedelta(days=7), day + dt.timedelta(days=7)

    def url(on: dt.date = day, cal: str = choice.cal, steps: bool = choice.steps) -> str:
        on = min(max(on, FIRST_DAY), LAST_DAY)
        choices = f"cal={cal}&date={on.isoformat()}&steps={int(steps)}"
        return f"/learning?view=calendar&{choices}{goal_query}"

    days = learning.calendar_days(tasks, start, end)
    steps_by_day: dict[dt.date, list] = {}
    if choice.steps:
        for item in application_service.steps_between(session, user, start, end, clock.now()):
            steps_by_day.setdefault(item.day, []).append(
                {
                    "company": item.application.company,
                    "label": item.step.label,
                    "time": item.time,
                    "icon": STEP_ICONS.get(item.step.type, "flag"),
                    "url": f"/applications/{item.application.id}",
                }
            )
    cells = []
    for on, day_tasks in days.items():
        chips = [{"kind": "step", **step} for step in steps_by_day.get(on, [])]
        chips += [
            {
                "kind": "task",
                "id": task.id,
                "title": task.title,
                "done": task.done,
                "color": goal_info.get(task.goal_id, {"color": 0})["color"],
            }
            for task in day_tasks
        ]
        cells.append(
            {
                "iso": on.isoformat(),
                "number": on.day,
                "weekday": on.strftime("%a"),
                "short": on.strftime("%-d %b"),
                "label": on.strftime("%A, %-d %B"),
                "in_range": first <= on <= last,
                "today": on == today,
                "selected": on == day,
                "chips": chips,
                "url": url(on),
            }
        )
    panel_tasks = days.get(day, [])
    return {
        "calendar": {
            "cal": choice.cal,
            "title": title,
            "weeks": [cells[i : i + 7] for i in range(0, len(cells), 7)],
            "day_chips": DAY_CHIPS,
            "prev_url": url(before),
            "next_url": url(after),
            "today_url": url(today),
            "month_url": url(cal="month"),
            "week_url": url(cal="week"),
            "steps": choice.steps,
            "steps_url": url(steps=not choice.steps),
            "day_title": day.strftime("%A, %-d %B"),
            "day_steps": steps_by_day.get(day, []),
            "day_rows": [task_row(task, today, goal_info, spent) for task in panel_tasks],
            "url": url(),
        }
    }


def chosen_goal(goals: list[LearningGoal], raw: str) -> int | None:
    """The goal filter (D-188): a goal id of this user, else None ("All goals").
    Anything else (text, a huge number, someone else's id) simply means no filter;
    the templates only ever see this checked value, never the raw one."""
    try:
        number = int(raw)
    except (TypeError, ValueError):
        return None
    if not 0 < number <= learning.MAX_ID:
        return None
    return number if number in {goal.id for goal in goals} else None


def page_context(
    session: Session,
    user: User,
    view: str,
    goal: str = "",
    choice: PlanChoice | None = None,
) -> dict:
    """Everything the page shows. The tasks are read once and split in Python."""
    today = clock.today()
    prefs = learning.preferences(session, user)
    week = learning.this_week(session, user)
    goals = learning.goals(session, user)
    resources = learning.resources_by_goal(session, user)
    tasks = learning.tasks(session, user)
    minutes = learning.minutes_by_goal(session, user)
    task_counts = learning.task_counts(session, user)
    spent = learning.minutes_by_task(session, user)
    goal_filter = chosen_goal(goals, goal)
    # Only the plan is filtered; the summary cards and the Goals card stay whole.
    plan_tasks = [t for t in tasks if t.goal_id == goal_filter] if goal_filter else tasks
    plan = learning.build_plan(plan_tasks, view, today)

    goal_info = {}
    goal_cards = []
    for position, goal in enumerate(goals):
        color = position % GOAL_COLORS
        goal_info[goal.id] = {"title": goal.title, "color": color}
        resource = resources.get(goal.id)
        goal_tasks = [task for task in tasks if task.goal_id == goal.id]
        progress = ""
        if resource is not None and resource.units_total:
            progress = f"{resource.unit_label} {resource.units_done} / {resource.units_total}"
        meta = [f"{hours_text(minutes.get(goal.id, 0))} h logged"]
        done_tasks, total_tasks = task_counts.get(goal.id, (0, 0))
        if total_tasks:
            meta.append(f"{done_tasks}/{total_tasks} tasks")  # done / all (D-204)
        if goal.target_date:
            meta.append(f"target {goal.target_date.strftime('%b %Y')}")
        goal_cards.append(
            {
                "id": goal.id,
                "title": goal.title,
                "color": color,
                "pct": learning.progress_pct(goal, resource, goal_tasks),
                "resource": resource,
                "progress": progress,
                "meta": " · ".join(meta),
                "status": goal.status,  # Paused / Done get a badge (D-119)
            }
        )

    target_minutes = round(week.target_hours * 60)
    counts = {
        "today": plan.today_count,
        "week": plan.week_count,
        "all": plan.all_count,
        "catchup": plan.catchup_count,
        "done": plan.done_count,
    }
    goal_query = f"&goal={goal_filter}" if goal_filter else ""
    context = {
        "view": "calendar" if view == "calendar" else plan.view,
        "goal_filter": goal_filter,
        # Added to every link of the region, so a tab or a reload keeps the filter.
        "goal_query": goal_query,
        "goal_options": [(goal.id, goal.title) for goal in goals],
        "views": [
            (key, f"{title} ({counts[key]})" if key in counts else title)
            for key, title in VIEW_TITLES.items()
        ],
        "groups": [
            # Done rows show the time really spent (D-117); open ones their estimate.
            {
                "label": group.label,
                "rows": [task_row(t, today, goal_info, spent) for t in group.tasks],
            }
            for group in plan.groups
        ],
        "streak": learning.streak(session, user),
        "rest_note": rest_days_text(prefs.rest_days),
        "week_hours": hours_text(week.minutes),
        "week_target": f"{week.target_hours:g}" if target_minutes else "",
        "week_pct": min(100, round(100 * week.minutes / target_minutes)) if target_minutes else 0,
        "tasks_done": week.tasks_done,
        "tasks_total": week.tasks_total,
        "week_range": f"{week.start.strftime('%a, %-d %b')} – {week.end.strftime('%a, %-d %b')}",
        "goal_cards": goal_cards,
        # Hidden goals, listed under "Show archived (n)" with Unarchive (D-201).
        "archived_goals": [
            {
                "id": goal.id,
                "title": goal.title,
                "tasks": task_counts.get(goal.id, (0, 0))[1],
                "hours": hours_text(minutes.get(goal.id, 0)),
            }
            for goal in learning.archived_goals(session, user)
        ],
        "rest_days": prefs.rest_days,  # the rest days modal (D-090)
        "next_reminder": notifications.next_reminder(session, user, clock.now()),  # D-115
    }
    # The region asks for itself again after a change: with the same tab, or the same
    # calendar and day.
    context["region_url"] = f"/learning?view={context['view']}{goal_query}"
    if view == "calendar":
        choice = choice or PlanChoice("calendar", "month", today, True)
        context |= calendar_context(
            session, user, plan_tasks, goal_info, spent, today, choice, goal_query
        )
        context["region_url"] = context["calendar"]["url"]
    return context


@router.get("/learning", response_class=HTMLResponse)
def learning_page(request: Request, session: DbSession, user: RequiredUser, goal: str = ""):
    """The page, or only its region for htmx (a tab, the calendar, a reload after a
    change). The address chooses the plan's view; without one, the cookies do (D-219)."""
    choice, remember = plan_choice(request, clock.today())
    context = page_context(session, user, choice.view, goal, choice)
    if is_htmx(request):
        response = templates.TemplateResponse(request, "learning/_region.html", context)
    else:
        extra = goal_form_context() | {"day_choices": DAY_CHOICES}
        response = templates.TemplateResponse(request, "learning/index.html", context | extra)
    return remember_choices(response, remember)


def page_events(*, toast: str, undo_url: str = "", undo_token: str = "", **more) -> dict:
    """The HX-Trigger header after a change (D-065): a toast, and the region reloads
    itself so the cards, the plan and the goals show the new numbers."""
    events = {
        "toast": {"message": toast, "undo_url": undo_url, "undo_token": undo_token},
        "learning-changed": True,
    } | more
    return {"HX-Trigger": json.dumps(events)}


# --- New goal (D-093) ---------------------------------------------------------------------

UNIT_CHOICES = [(label, f"{label}s") for label in UNIT_LABELS]  # "Week" shown as "Weeks"


def too_many(what: str) -> str:
    """The message when a limit of D-094 is reached ("goals" or "tasks")."""
    limit = learning.MAX_GOALS if what == "goals" else learning.MAX_TASKS
    return f"You have reached the limit of {limit} {what}."


def goal_form_context(values: dict | None = None, errors: dict | None = None) -> dict:
    return {
        "goal_values": values or {"plan_weekly": "yes"},  # the box starts ticked
        "goal_errors": errors or {},
        "unit_choices": UNIT_CHOICES,
    }


def goal_form(request: Request, values=None, errors=None) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "learning/_goal_form.html", goal_form_context(values, errors)
    )


@router.post("/learning/goals", response_class=HTMLResponse)
@limiter.limit("60/minute")
def goal_create(request: Request, session: DbSession, user: RequiredUser, data: SubmittedForm):
    """The "New goal" form in the modal (htmx). Errors come back as the form."""
    values = dict(data)
    try:
        form = GoalForm.model_validate(values)
    except ValidationError as exc:
        return goal_form(request, values, form_errors(exc))
    if errors := form.field_errors():
        return goal_form(request, values, errors)

    try:
        learning.create_goal(
            session,
            user,
            title=form.title,
            target_date=form.target_date,
            weekly_hours=form.weekly_hours,
            resource=form.resource,
            plan_weekly=form.plan_weekly,
        )
    except learning.TooMany:
        # Either the goals are full, or the planned tasks would pass the task limit.
        full = learning.count_rows(session, user, LearningGoal) >= learning.MAX_GOALS
        return goal_form(request, values, {"form": too_many("goals" if full else "tasks")})

    response = goal_form(request)
    response.headers.update(page_events(toast="Goal created.", **{"close-dialog": "new-goal"}))
    return response


# --- Add task -----------------------------------------------------------------------------

DURATION_CHOICES = [("25", "25 min"), ("45", "45 min"), ("60", "1 h"), ("120", "2 h")]


def task_form(request: Request, session: Session, user: User, values: dict, errors=None):
    goals = learning.goals(session, user)
    return templates.TemplateResponse(
        request,
        "learning/_task_form.html",
        {
            "values": values,
            "errors": errors or {},
            "goal_choices": [(str(goal.id), goal.title) for goal in goals],
            "duration_choices": DURATION_CHOICES,
        },
    )


@router.get("/learning/tasks/new", response_class=HTMLResponse)
def task_new(request: Request, session: DbSession, user: RequiredUser, goal: str = ""):
    """The "Add task" form, loaded into the modal when it opens. "+ Add task" on a
    goal card passes that goal; an unknown id simply preselects nothing."""
    values = {"goal_id": goal, "due_date": clock.today().isoformat(), "minutes": "45"}
    return task_form(request, session, user, values)


@router.post("/learning/tasks", response_class=HTMLResponse)
@limiter.limit("60/minute")
def task_create(request: Request, session: DbSession, user: RequiredUser, data: SubmittedForm):
    values = dict(data)
    try:
        form = TaskForm.model_validate(values)
    except ValidationError as exc:
        return task_form(request, session, user, values, form_errors(exc))
    try:
        goal = learning.get_owned(session, user, LearningGoal, form.goal_id)
    except HTTPException:
        return task_form(request, session, user, values, {"goal_id": "Choose a goal."})

    try:
        learning.add_task(
            session, user, goal, title=form.title, due_date=form.due_date, minutes=form.minutes
        )
    except learning.TooMany:
        return task_form(request, session, user, values, {"form": too_many("tasks")})

    response = task_form(request, session, user, {})
    response.headers.update(page_events(toast="Task added.", **{"close-dialog": "add-task"}))
    return response


# --- Completing a task (D-092) ------------------------------------------------------------

UNDO_URL = "/learning/undo"


@router.post("/learning/tasks/{task_id}/done")
@limiter.limit("60/minute")
def task_done(
    request: Request, session: DbSession, user: RequiredUser, task_id: str, data: SubmittedForm
):
    """Tick a task off (done=yes) or back on (done=no). The wanted state is sent, so
    a double click doesn't flip it twice. Toast with Undo; the region reloads."""
    task = learning.get_owned(session, user, LearningTask, task_id)
    done = data.get("done") == "yes"
    learning.set_done(session, user, task, done)
    token = undo_service.make_learning_token(user, task.id, done)
    toast = "Task done." if done else "Task moved back to open."
    return Response(
        status_code=204, headers=page_events(toast=toast, undo_url=UNDO_URL, undo_token=token)
    )


@router.post("/learning/undo")
@limiter.limit("60/minute")
def learning_undo(request: Request, session: DbSession, user: RequiredUser, data: SubmittedForm):
    """Undo of a tick: only if the task is still the user's and still as the action
    left it; otherwise nothing changes ("Nothing to undo.")."""
    found = undo_service.read_learning_token(user, str(data.get("token", "")))
    message = "Nothing to undo."
    if found is not None:
        task_id, done = found
        # Only a live task: not deleted or archived since the tick (D-200, D-201).
        task = session.exec(
            learning.live_tasks_query(user).where(LearningTask.id == task_id)
        ).first()
        if task is not None and task.done == done:
            learning.set_done(session, user, task, not done)
            message = "Undone."
    return Response(status_code=204, headers=page_events(toast=message))


# --- Rest days (D-090) --------------------------------------------------------------------

DAY_CHOICES = [(day, DAY_NAMES[day]) for day in WEEKDAYS]


def rest_days_form(request: Request, chosen: list[str], error: str = "") -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "learning/_rest_days_form.html",
        {"rest_days": chosen, "day_choices": DAY_CHOICES, "rest_error": error},
    )


@router.post("/learning/rest-days", response_class=HTMLResponse)
@limiter.limit("60/minute")
def rest_days_save(request: Request, session: DbSession, user: RequiredUser, data: SubmittedForm):
    chosen = [str(day) for day in data.getlist("rest_days")]
    try:
        days = check_rest_days(chosen)
    except ValueError as exc:
        return rest_days_form(request, [d for d in chosen if d in WEEKDAYS], str(exc))
    learning.set_rest_days(session, user, days)
    response = rest_days_form(request, days)
    response.headers.update(page_events(toast="Rest days saved.", **{"close-dialog": "rest-days"}))
    return response


# --- Reschedule and delete (D-095) --------------------------------------------------------

DELETE_UNDO_URL = "/undo/delete"  # app/routers/undo.py, shared with profile rows and CVs


@router.post("/learning/tasks/{task_id}/reschedule")
@limiter.limit("60/minute")
def task_reschedule(
    request: Request, session: DbSession, user: RequiredUser, task_id: str, data: SubmittedForm
):
    """A new date for an open task (the small form in the task's menu). Problems are
    said in the toast; nothing changes then."""
    task = learning.get_owned(session, user, LearningTask, task_id)
    if task.done:
        return Response(status_code=204, headers=page_events(toast="A done task keeps its date."))
    try:
        due_date = check_task_date(data.get("due_date") or None)
    except ValueError as exc:
        return Response(status_code=204, headers=page_events(toast=str(exc)))
    try:
        before = check_before(data.get("before"))
    except ValueError as exc:
        return Response(status_code=204, headers=page_events(toast=str(exc)))
    old = task.due_date
    if due_date == old and "before" not in data:
        # The menu's Reschedule to the same day: nothing to do.
        return Response(
            status_code=204, headers={"HX-Trigger": json.dumps({"learning-changed": True})}
        )
    # Where the task is now, for Undo and to see if a drop changed anything (UX3-A, D-227).
    old_after = learning.task_after(session, user, task)
    learning.move_task(session, user, task, due_date, before)
    new_after = learning.task_after(session, user, task)
    if due_date == old and new_after == old_after:  # dropped back where it was
        return Response(
            status_code=204, headers={"HX-Trigger": json.dumps({"learning-changed": True})}
        )
    toast = "Order saved." if due_date == old else f"Moved to {day_text(due_date, clock.today())}."
    # Undo (UX1-C, D-219): from the menu's Reschedule and from dragging on the calendar.
    token = undo_service.make_reschedule_token(
        user, task.id, old.isoformat(), due_date.isoformat(), old_after, new_after
    )
    return Response(
        status_code=204,
        headers=page_events(toast=toast, undo_url=RESCHEDULE_UNDO_URL, undo_token=token),
    )


RESCHEDULE_UNDO_URL = "/learning/reschedule/undo"


@router.post("/learning/reschedule/undo")
@limiter.limit("60/minute")
def reschedule_undo(request: Request, session: DbSession, user: RequiredUser, data: SubmittedForm):
    """Undo of "Moved to …": the old date comes back while the task is still live, open
    and on the new date; otherwise nothing changes."""
    found = undo_service.read_reschedule_token(user, str(data.get("token", "")))
    message = "Nothing to undo."
    if found is not None:
        task_id, old, new, old_after, new_after = found
        task = session.exec(
            learning.live_tasks_query(user).where(LearningTask.id == task_id)
        ).first()
        try:
            old_day, new_day = dt.date.fromisoformat(old), dt.date.fromisoformat(new)
        except ValueError:
            task = None
        # Only while the task is still where the move put it: a later move of it (even
        # inside the same day) must not be written over.
        placed = task is not None and (
            new_after is None or learning.task_after(session, user, task) == new_after
        )
        if task is not None and not task.done and task.due_date == new_day and placed:
            if old_after is None:  # a token from before UX3-A: the end of the old day
                learning.reschedule(session, user, task, old_day)
            else:
                learning.move_task(session, user, task, old_day, old_after or None)
            message = "Undone."
    return Response(status_code=204, headers=page_events(toast=message))


# --- Editing a task (#39, D-116, D-117) ---------------------------------------------------

CHANGED_MEANWHILE = "This task changed in the meantime. Check the values and save again."


def task_edit_form(
    request: Request, session: Session, user: User, task: LearningTask, values=None, errors=None
) -> HTMLResponse:
    if values is None:  # first opened: the saved values
        values = {"title": task.title}
        if task.done:
            spent = learning.minutes_by_task(session, user).get(task.id)
            values["spent_minutes"] = str(spent or task.estimated_minutes)
        else:
            values |= {
                "due_date": task.due_date.isoformat(),
                "minutes": str(task.estimated_minutes),
            }
    return templates.TemplateResponse(
        request,
        "learning/_task_edit_form.html",
        {"task_id": task.id, "done": task.done, "values": values, "errors": errors or {}},
    )


@router.get("/learning/tasks/{task_id}/edit", response_class=HTMLResponse)
def task_edit(request: Request, session: DbSession, user: RequiredUser, task_id: str):
    """The "Edit task" form, loaded into its modal (app.js data-dialog-load)."""
    task = learning.get_owned(session, user, LearningTask, task_id)
    return task_edit_form(request, session, user, task)


@router.post("/learning/tasks/{task_id}", response_class=HTMLResponse)
@limiter.limit("60/minute")
def task_update(
    request: Request, session: DbSession, user: RequiredUser, task_id: str, data: SubmittedForm
):
    task = learning.get_owned(session, user, LearningTask, task_id)
    values = dict(data)
    # The form fits the task as it is now: ticked or unticked in another tab since the
    # form opened, nothing is saved and the right form comes back.
    if values.get("kind") != ("done" if task.done else "open"):
        return task_edit_form(request, session, user, task, errors={"form": CHANGED_MEANWHILE})

    try:
        if task.done:
            done_form = DoneTaskEditForm.model_validate(values)
        else:
            open_form = TaskEditForm.model_validate(values, context={"saved": task.due_date})
    except ValidationError as exc:
        return task_edit_form(request, session, user, task, values, form_errors(exc))

    if task.done:
        learning.update_done_task(
            session, user, task, title=done_form.title, spent_minutes=done_form.spent_minutes
        )
    else:
        learning.update_task(
            session,
            user,
            task,
            title=open_form.title,
            due_date=open_form.due_date,
            minutes=open_form.minutes,
        )
    response = task_edit_form(request, session, user, task)
    response.headers.update(page_events(toast="Task updated.", **{"close-dialog": "edit-task"}))
    return response


@router.post("/learning/tasks/{task_id}/delete")
@limiter.limit("60/minute")
def task_delete(request: Request, session: DbSession, user: RequiredUser, task_id: str):
    task = learning.get_owned(session, user, LearningTask, task_id)
    copy_id = learning.delete_task(session, user, task)
    token = undo_service.make_delete_token(user, copy_id)
    return Response(
        status_code=204,
        headers=page_events(toast="Task deleted.", undo_url=DELETE_UNDO_URL, undo_token=token),
    )


# --- Editing a goal (#39, D-118, D-119) ---------------------------------------------------


def goal_edit_form(request: Request, goal: LearningGoal, values=None, errors=None) -> HTMLResponse:
    if values is None:  # first opened: the saved values
        hours = goal.weekly_hours_target
        values = {
            "title": goal.title,
            "target_date": goal.target_date.isoformat() if goal.target_date else "",
            "weekly_hours": f"{hours:g}" if hours else "",
            "status": goal.status,
        }
    return templates.TemplateResponse(
        request,
        "learning/_goal_edit_form.html",
        {
            "goal_id": goal.id,
            "values": values,
            "errors": errors or {},
            "status_choices": list(GOAL_STATUS_LABELS.items()),
        },
    )


@router.get("/learning/goals/{goal_id}/edit", response_class=HTMLResponse)
def goal_edit(request: Request, session: DbSession, user: RequiredUser, goal_id: str):
    """The "Edit goal" form, loaded into its modal (app.js data-dialog-load)."""
    goal = learning.get_owned(session, user, LearningGoal, goal_id)
    return goal_edit_form(request, goal)


@router.post("/learning/goals/{goal_id}", response_class=HTMLResponse)
@limiter.limit("60/minute")
def goal_update(
    request: Request, session: DbSession, user: RequiredUser, goal_id: str, data: SubmittedForm
):
    goal = learning.get_owned(session, user, LearningGoal, goal_id)
    values = dict(data)
    try:
        form = GoalEditForm.model_validate(values, context={"saved": goal.target_date})
    except ValidationError as exc:
        return goal_edit_form(request, goal, values, form_errors(exc))
    learning.update_goal(
        session,
        user,
        goal,
        title=form.title,
        target_date=form.target_date,
        weekly_hours=form.weekly_hours,
        status=form.status,
    )
    response = goal_edit_form(request, goal)
    response.headers.update(page_events(toast="Goal updated.", **{"close-dialog": "edit-goal"}))
    return response


@router.post("/learning/goals/{goal_id}/unarchive")
@limiter.limit("60/minute")
def goal_unarchive(request: Request, session: DbSession, user: RequiredUser, goal_id: str):
    """Bring an archived goal back (D-201). Only the user's own goal (else 404); a goal
    that isn't archived just gets a toast."""
    goal = learning.get_owned(session, user, LearningGoal, goal_id, live=False)
    if goal.archived_at is None:
        return Response(status_code=204, headers=page_events(toast="This goal isn't archived."))
    learning.unarchive_goal(session, user, goal)
    return Response(status_code=204, headers=page_events(toast="Goal unarchived."))


@router.get("/learning/goals/{goal_id}/delete", response_class=HTMLResponse)
def goal_delete_confirm(request: Request, session: DbSession, user: RequiredUser, goal_id: str):
    """The confirmation, loaded into its modal (app.js data-dialog-load)."""
    goal = learning.get_owned(session, user, LearningGoal, goal_id)
    task_count = learning.goal_task_count(session, user, goal)
    return templates.TemplateResponse(
        request, "learning/_goal_delete.html", {"goal": goal, "task_count": task_count}
    )


@router.post("/learning/goals/{goal_id}/delete")
@limiter.limit("60/minute")
def goal_delete(request: Request, session: DbSession, user: RequiredUser, goal_id: str):
    goal = learning.get_owned(session, user, LearningGoal, goal_id)
    copy_id = learning.delete_goal(session, user, goal)
    token = undo_service.make_delete_token(user, copy_id)
    headers = page_events(
        toast="Goal deleted.",
        undo_url=DELETE_UNDO_URL,
        undo_token=token,
        **{"close-dialog": "delete-goal"},
    )
    return Response(status_code=204, headers=headers)
