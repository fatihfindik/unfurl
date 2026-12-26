"""The Learning calendar (UX1-C, D-219): tasks per day, and the jobs' next steps
(interviews, follow-ups…) on the days they fall."""

import datetime as dt
import json
import re

import pytest

from app.models.base import utcnow
from app.services import application_service as apps
from app.services import clock
from app.services import learning_service as learning
from app.services.auth_service import create_user
from tests.helpers import csrf_token

TODAY = dt.date(2026, 12, 3)
MONDAY = dt.date(2026, 11, 30)
SUNDAY = dt.date(2026, 12, 6)


def goal(session, user, title="SQL basics"):
    return learning.create_goal(
        session,
        user,
        title=title,
        target_date=None,
        weekly_hours=None,
        resource=None,
        plan_weekly=False,
    )


def task(session, user, the_goal, title, day, done=False):
    added = learning.add_task(session, user, the_goal, title=title, due_date=day, minutes=30)
    if done:
        learning.set_done(session, user, added, True)
    return added


def job(session, user, company, status="saved", **fields):
    application = apps.create(session, user, company=company, job_title="Analyst", status=status)
    for name, value in fields.items():
        setattr(application, name, value)
    session.add(application)
    session.commit()
    session.refresh(application)
    return application


@pytest.fixture
def now():
    """Noon on 3 Dec 2026 in the user's time zone, as UTC."""
    return clock.to_utc(TODAY, dt.time(12, 0))


# --- calendar_days --------------------------------------------------------------------------


def test_every_day_is_there_with_its_tasks_open_first(session, user):
    sql = goal(session, user)
    done = task(session, user, sql, "Joins", TODAY, done=True)
    first = task(session, user, sql, "Window functions", TODAY)
    later = task(session, user, sql, "CTEs", SUNDAY)
    task(session, user, sql, "Outside", SUNDAY + dt.timedelta(days=1))

    days = learning.calendar_days(learning.tasks(session, user), MONDAY, SUNDAY)

    assert list(days) == [MONDAY + dt.timedelta(days=n) for n in range(7)]
    assert days[TODAY] == [first, done]
    assert days[SUNDAY] == [later]
    assert days[MONDAY] == []


def test_archived_goals_and_deleted_tasks_are_not_in_the_tasks(session, user):
    # The calendar uses learning.tasks(), the live tasks (D-200, D-201).
    kept = goal(session, user, "Kept")
    gone = goal(session, user, "Gone")
    seen = task(session, user, kept, "Seen", TODAY)
    task(session, user, gone, "Archived goal", TODAY)
    deleted = task(session, user, kept, "Deleted", TODAY)
    gone.archived_at = utcnow()
    deleted.deleted_at = utcnow()
    session.add_all([gone, deleted])
    session.commit()

    days = learning.calendar_days(learning.tasks(session, user), MONDAY, SUNDAY)

    assert days[TODAY] == [seen]


# --- steps_between ---------------------------------------------------------------------------


def test_a_timed_interview_shows_its_time(session, user, now):
    at = clock.to_utc(dt.date(2026, 12, 4), dt.time(14, 0))
    adyen = job(session, user, "Adyen", status="interview", interview_at=at)

    steps = apps.steps_between(session, user, MONDAY, SUNDAY, now)

    assert [(s.application.id, s.day, s.time, s.step.type) for s in steps] == [
        (adyen.id, dt.date(2026, 12, 4), "14:00", "interview")
    ]


def test_an_all_day_step_has_no_time(session, user, now):
    job(
        session,
        user,
        "Mollie",
        posting_closes_at=dt.date(2026, 12, 7),  # apply by: the day before it closes
    )

    steps = apps.steps_between(session, user, MONDAY, SUNDAY, now)

    assert [(s.day, s.time, s.step.type) for s in steps] == [
        (dt.date(2026, 12, 6), None, "apply_by")
    ]


def test_steps_outside_the_range_or_without_a_date_are_left_out(session, user, now):
    job(session, user, "Later", status="interview", interview_at=clock.to_utc(dt.date(2027, 1, 5)))
    job(session, user, "No date yet", status="interview")
    job(session, user, "Offer", status="offer")  # reply to the offer: no date

    assert apps.steps_between(session, user, MONDAY, SUNDAY, now) == []


def test_archived_jobs_and_other_users_are_left_out(session, user, now):
    at = clock.to_utc(TODAY, dt.time(10, 0))
    archived = job(session, user, "Archived", status="interview", interview_at=at)
    apps.archive(session, user, archived)
    other = create_user(session, email="other@example.com", password="y" * 12, full_name="O")
    job(session, other, "Theirs", status="interview", interview_at=at)

    assert apps.steps_between(session, user, MONDAY, SUNDAY, now) == []


def test_a_snoozed_job_is_still_on_the_calendar(session, user, now):
    at = clock.to_utc(TODAY, dt.time(16, 0))
    job(
        session,
        user,
        "Snoozed",
        status="interview",
        interview_at=at,
        snoozed_until=now + dt.timedelta(days=3),
    )

    assert [
        s.application.company for s in apps.steps_between(session, user, MONDAY, SUNDAY, now)
    ] == ["Snoozed"]


def test_steps_are_sorted_by_day_then_time(session, user, now):
    # Later today than `now` (noon): an interview that has passed becomes a thank-you.
    job(session, user, "B", status="interview", interview_at=clock.to_utc(TODAY, dt.time(15, 0)))
    job(session, user, "A", status="interview", interview_at=clock.to_utc(TODAY, dt.time(13, 30)))
    job(session, user, "C", posting_closes_at=dt.date(2026, 12, 4))  # apply by 3 Dec, all day

    order = [s.application.company for s in apps.steps_between(session, user, MONDAY, SUNDAY, now)]

    assert order == ["A", "B", "C"]


def test_a_passed_interview_shows_the_thank_you_note_instead(session, user, now):
    job(
        session, user, "Adyen", status="interview", interview_at=clock.to_utc(TODAY, dt.time(9, 30))
    )

    steps = apps.steps_between(session, user, MONDAY, SUNDAY, now)

    assert [(s.day, s.time, s.step.type) for s in steps] == [(TODAY, None, "thank_you")]


# --- The page (step 2) ------------------------------------------------------------------------


def calendar(client, **params):
    query = "&".join(f"{key}={value}" for key, value in params.items())
    return client.get(f"/learning?view=calendar&{query}")


def cookie(response, name) -> str | None:
    found = re.search(rf"{name}=([^;]*)", "; ".join(response.headers.get_list("set-cookie")))
    return found.group(1) if found else None


def test_the_plan_card_offers_list_and_calendar(auth_client, session, user):
    goal(session, user)

    html = auth_client.get("/learning").text

    assert 'data-tooltip="List"' in html and 'data-tooltip="Calendar"' in html
    assert "data-calendar" not in html  # the list is the default


def test_month_view_draws_the_month_and_remembers_it(auth_client, session, user):
    sql = goal(session, user)
    task(session, user, sql, "Window functions", TODAY)

    response = calendar(auth_client, cal="month", date="2026-12-03")

    html = response.text
    assert "December 2026" in html
    # Monday 30 Nov to Sunday 3 Jan: five weeks of cells.
    assert html.count('role="gridcell"') == 35
    assert 'data-day="2026-11-30"' in html and 'data-day="2027-01-03"' in html
    assert "Window functions" in html
    assert "Thursday, 3 December" in html  # the chosen day's panel
    assert cookie(response, "learning_plan") == "calendar"
    assert cookie(response, "learning_calendar") == "month"


def test_week_view_shows_monday_to_sunday(auth_client, session, user):
    sql = goal(session, user)
    task(session, user, sql, "CTEs", SUNDAY)
    task(session, user, sql, "Monday after", SUNDAY + dt.timedelta(days=1))

    html = calendar(auth_client, cal="week", date="2026-12-03").text

    assert "30 Nov – 6 Dec 2026" in html
    assert html.count('<section data-day="') == 7
    assert "CTEs" in html and "Monday after" not in html


@pytest.mark.parametrize("cal, days", [("month", 35), ("week", 7)])
def test_every_day_has_the_link_a_click_on_the_day_follows(auth_client, session, user, cal, days):
    # app.js follows data-day-link when a day is clicked anywhere (manual test, UX1-C).
    html = calendar(auth_client, cal=cal, date="2026-12-03").text

    assert html.count("data-day-link") == days


def test_the_cookies_open_the_calendar_next_time(auth_client, session, user):
    goal(session, user)
    auth_client.cookies.set("learning_plan", "calendar")
    auth_client.cookies.set("learning_calendar", "week")

    html = auth_client.get("/learning").text

    assert "data-calendar" in html
    assert html.count('<section data-day="') == 7


def test_the_list_tab_switches_back_and_is_remembered(auth_client, session, user):
    goal(session, user)

    response = auth_client.get("/learning?view=today")

    assert cookie(response, "learning_plan") == "list"
    assert "data-calendar" not in response.text


@pytest.mark.parametrize("value", ["CALENDAR", "", '"><script>x</script>'])
def test_odd_cookie_values_mean_the_defaults(auth_client, session, user, value):
    goal(session, user)
    auth_client.cookies.set("learning_plan", value)
    auth_client.cookies.set("learning_calendar", value)

    html = auth_client.get("/learning").text

    assert "data-calendar" not in html and "<script>x</script>" not in html


@pytest.mark.parametrize("value", ["yesterday", "1999-12-31", "2101-01-01", "2026-02-30"])
def test_an_odd_date_means_today(auth_client, session, user, value):
    goal(session, user)

    response = calendar(auth_client, cal="week", date=value)

    assert response.status_code == 200
    today = clock.today()
    assert f'data-day="{today.isoformat()}"' in response.text


def test_odd_params_write_no_cookie(auth_client, session, user):
    goal(session, user)

    response = auth_client.get("/learning?view=calendar&cal=year&steps=maybe")

    assert cookie(response, "learning_calendar") is None
    assert cookie(response, "learning_steps") is None


def test_the_goal_filter_narrows_the_calendar(auth_client, session, user):
    sql = goal(session, user, "SQL")
    ml = goal(session, user, "ML")
    task(session, user, sql, "Joins", TODAY)
    task(session, user, ml, "Backprop", TODAY)

    html = calendar(auth_client, cal="week", date="2026-12-03", goal=sql.id).text

    assert "Joins" in html and "Backprop" not in html


def test_job_steps_show_and_hide(auth_client, session, user, monkeypatch):
    # The page asks the clock which step comes next: after 14:00 on the day it is
    # "Send thank-you note", not the interview. So "now" is that morning.
    monkeypatch.setattr(clock, "now", lambda: clock.to_utc(dt.date(2026, 12, 4), dt.time(8, 0)))
    goal(session, user)
    at = clock.to_utc(dt.date(2026, 12, 4), dt.time(14, 0))
    job(session, user, "Adyen", status="interview", interview_at=at)

    shown = calendar(auth_client, cal="week", date="2026-12-04", steps=1)
    hidden = calendar(auth_client, cal="week", date="2026-12-04", steps=0)

    assert "Adyen · Interview" in shown.text and "14:00" in shown.text
    # The chip opens the job; it is a link, so a click on it doesn't choose the day.
    adyen = re.search(r'<a href="(/applications/\d+)" title="14:00 · Adyen', shown.text)
    assert adyen is not None
    # One line, cut with "…" when it doesn't fit, also in the wide Week chips.
    assert '<span class="min-w-0 truncate">Adyen</span>' in shown.text
    assert "Adyen" not in hidden.text
    assert cookie(hidden, "learning_steps") == "off"


def test_the_day_panel_has_full_task_rows(auth_client, session, user):
    sql = goal(session, user)
    added = task(session, user, sql, "Window functions", TODAY)

    html = calendar(auth_client, cal="month", date="2026-12-03").text

    assert f'hx-post="/learning/tasks/{added.id}/reschedule"' in html
    assert f'data-dialog-url="/learning/tasks/{added.id}/edit"' in html


def test_task_titles_are_escaped_in_the_calendar(auth_client, session, user):
    sql = goal(session, user)
    task(session, user, sql, "<b>bold</b>", TODAY)

    html = calendar(auth_client, cal="week", date="2026-12-03").text

    assert "<b>bold</b>" not in html and "&lt;b&gt;bold&lt;/b&gt;" in html


def test_the_region_reloads_the_same_calendar(auth_client, session, user):
    goal(session, user)

    html = calendar(auth_client, cal="week", date="2026-12-03", steps=1).text

    assert 'hx-get="/learning?view=calendar&amp;cal=week&amp;date=2026-12-03&amp;steps=1"' in html


# --- Drag to reschedule, with Undo (step 3) -----------------------------------------------------


def post(client, url, **data):
    return client.post(
        url, data=data, headers={"HX-Request": "true", "X-CSRF-Token": csrf_token(client)}
    )


def events(response) -> dict:
    return json.loads(response.headers["HX-Trigger"])


def test_open_tasks_can_be_dragged_done_ones_and_steps_cannot(auth_client, session, user):
    sql = goal(session, user)
    open_task = task(session, user, sql, "Open", TODAY)
    done_task = task(session, user, sql, "Done", TODAY, done=True)
    job(session, user, "Adyen", status="interview", interview_at=clock.to_utc(TODAY, dt.time(14)))

    html = calendar(auth_client, cal="week", date="2026-12-03").text

    assert f'data-task="{open_task.id}" data-draggable' in html
    assert f'data-task="{done_task.id}" data-draggable' not in html
    assert 'data-day-list="2026-12-03"' in html
    assert html.count("data-draggable") == 1


def test_reschedule_has_undo(auth_client, session, user):
    sql = goal(session, user)
    moved = task(session, user, sql, "Joins", TODAY)

    response = post(auth_client, f"/learning/tasks/{moved.id}/reschedule", due_date="2026-12-05")

    toast = events(response)["toast"]
    assert toast["undo_url"] == "/learning/reschedule/undo"
    session.refresh(moved)
    assert moved.due_date == dt.date(2026, 12, 5)

    undone = post(auth_client, "/learning/reschedule/undo", token=toast["undo_token"])

    assert events(undone)["toast"]["message"] == "Undone."
    session.refresh(moved)
    assert moved.due_date == TODAY
    again = post(auth_client, "/learning/reschedule/undo", token=toast["undo_token"])
    assert events(again)["toast"]["message"] == "Nothing to undo."


def test_dropping_on_the_same_day_changes_nothing_and_says_nothing(auth_client, session, user):
    sql = goal(session, user)
    same = task(session, user, sql, "Joins", TODAY)

    response = post(
        auth_client, f"/learning/tasks/{same.id}/reschedule", due_date=TODAY.isoformat()
    )

    assert "toast" not in events(response)


@pytest.mark.parametrize("change", ["moved again", "done", "deleted"])
def test_undo_leaves_a_task_that_changed_meanwhile(auth_client, session, user, change):
    sql = goal(session, user)
    moved = task(session, user, sql, "Joins", TODAY)
    response = post(auth_client, f"/learning/tasks/{moved.id}/reschedule", due_date="2026-12-05")
    if change == "moved again":
        moved.due_date = dt.date(2026, 12, 6)
    elif change == "done":
        moved.done, moved.done_at = True, utcnow()
    else:
        moved.deleted_at = utcnow()
    session.add(moved)
    session.commit()

    undone = post(
        auth_client, "/learning/reschedule/undo", token=events(response)["toast"]["undo_token"]
    )

    assert events(undone)["toast"]["message"] == "Nothing to undo."
    session.refresh(moved)
    assert moved.due_date != TODAY


def test_a_reschedule_token_of_another_user_or_kind_does_nothing(auth_client, session, user):
    from app.services import undo_service

    sql = goal(session, user)
    moved = task(session, user, sql, "Joins", dt.date(2026, 12, 5))
    other = create_user(session, email="other@example.com", password="y" * 12, full_name="O")
    theirs = undo_service.make_reschedule_token(other, moved.id, "2026-12-03", "2026-12-05")
    tick = undo_service.make_learning_token(user, moved.id, False)

    for token in (theirs, tick, "nonsense"):
        undone = post(auth_client, "/learning/reschedule/undo", token=token)
        assert events(undone)["toast"]["message"] == "Nothing to undo."
    session.refresh(moved)
    assert moved.due_date == dt.date(2026, 12, 5)


# --- the order inside a day (UX3-A, D-227) ---------------------------------------------------


def test_the_week_shows_job_steps_then_open_tasks_in_order_then_done_ones(
    auth_client, session, user
):
    sql = goal(session, user)
    a, b, c = (task(session, user, sql, name, TODAY) for name in ("Alpha", "Bravo", "Charlie"))
    task(session, user, sql, "Finished", TODAY, done=True)
    learning.move_task(session, user, c, TODAY, a.id)  # Charlie Alpha Bravo
    job(session, user, "Adyen", status="interview", interview_at=clock.to_utc(TODAY, dt.time(14)))

    html = calendar(auth_client, cal="week", date="2026-12-03").text
    day = html.split('data-day-list="2026-12-03"')[1].split("</section>")[0]

    order = [day.index(word) for word in ("Adyen", ">Charlie<", ">Alpha<", ">Bravo<", "Finished")]
    assert order == sorted(order)
    assert day.count("data-draggable") == 3  # only the open tasks can be dragged
    assert b.id is not None


def test_the_page_tells_how_to_reorder(auth_client):
    assert "or up and down to reorder" in calendar(auth_client, cal="week").text


# --- compact task chips (UX3-B, D-228) -------------------------------------------------------

LONG = "Read the whole chapter on indexes and write down every question that is still open"


def _chip(html: str, day: str, title: str) -> str:
    """The first task chip with this title inside one day's list."""
    cell = html.split(f'data-day-list="{day}"')[1].split("</section>")[0].split("</div>")[0]
    return cell.split("<span data-task=")[1].split("\n    </span>")[0]


def test_a_week_task_chip_is_cut_to_three_lines_and_keeps_the_full_title(
    auth_client, session, user
):
    task(session, user, goal(session, user), LONG, TODAY)

    html = calendar(auth_client, cal="week", date="2026-12-03").text
    chip = _chip(html, "2026-12-03", LONG)

    assert 'class="min-w-0 line-clamp-3 break-words">' + LONG + "</span>" in chip
    assert f'title="{LONG}"' in chip  # the tooltip still has the whole title
    assert "data-draggable" in chip  # still the drag handle
    assert "items-start" in chip  # the dot sits at the first line


def test_a_month_task_chip_stays_one_line(auth_client, session, user):
    task(session, user, goal(session, user), LONG, TODAY)

    html = calendar(auth_client, cal="month", date="2026-12-03").text
    chip = _chip(html, "2026-12-03", LONG)

    assert '<span class="truncate">' + LONG + "</span>" in chip
    assert "line-clamp" not in chip
    assert "items-center" in chip


def test_a_done_week_task_chip_is_still_struck_through_and_not_draggable(
    auth_client, session, user
):
    task(session, user, goal(session, user), LONG, TODAY, done=True)

    html = calendar(auth_client, cal="week", date="2026-12-03").text
    chip = _chip(html, "2026-12-03", LONG)

    assert "line-through" in chip
    assert "line-clamp-3" in chip
    assert "data-draggable" not in chip
