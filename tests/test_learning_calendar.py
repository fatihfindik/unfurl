"""The Learning calendar (UX1-C, D-219): tasks per day, and the jobs' next steps
(interviews, follow-ups…) on the days they fall."""

import datetime as dt

import pytest

from app.models.base import utcnow
from app.services import application_service as apps
from app.services import clock
from app.services import learning_service as learning
from app.services.auth_service import create_user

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
