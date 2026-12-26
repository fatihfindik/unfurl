"""The order of tasks inside a day (UX3-A, D-227): `sort_order` is the place in the
day, a drop says "before this task", Undo puts the task back."""

import datetime as dt
import json

import pytest

from app.models.base import utcnow
from app.services import clock, undo_service
from app.services import learning_service as learning
from app.services.auth_service import create_user
from tests.helpers import csrf_token

TODAY = dt.date(2026, 12, 3)
TOMORROW = dt.date(2026, 12, 4)


@pytest.fixture(autouse=True)
def now():
    return clock.to_utc(TODAY, dt.time(12, 0))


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


def task(session, user, the_goal, title, day=TODAY, done=False):
    added = learning.add_task(session, user, the_goal, title=title, due_date=day, minutes=30)
    if done:
        learning.set_done(session, user, added, True)
    return added


def titles(session, user, day=TODAY):
    return [t.title for t in learning.day_open_tasks(session, user, day)]


def post(client, url, **data):
    return client.post(
        url, data=data, headers={"HX-Request": "true", "X-CSRF-Token": csrf_token(client)}
    )


def events(response) -> dict:
    return json.loads(response.headers["HX-Trigger"])


def move(client, the_task, day=TODAY, **extra):
    return post(
        client, f"/learning/tasks/{the_task.id}/reschedule", due_date=day.isoformat(), **extra
    )


@pytest.fixture
def three(session, user):
    sql = goal(session, user)
    return [task(session, user, sql, name) for name in ("A", "B", "C")]


# --- service ----------------------------------------------------------------------------


def test_new_tasks_go_to_the_end_of_their_day(session, user, three):
    sql = goal(session, user, "Other")
    learning.move_task(session, user, three[2], TODAY, three[0].id)  # C A B
    task(session, user, sql, "D")

    assert titles(session, user) == ["C", "A", "B", "D"]


def test_move_inside_a_day_to_the_start_the_middle_and_the_end(session, user, three):
    a, b, c = three

    learning.move_task(session, user, c, TODAY, a.id)
    assert titles(session, user) == ["C", "A", "B"]
    learning.move_task(session, user, c, TODAY, b.id)
    assert titles(session, user) == ["A", "C", "B"]
    learning.move_task(session, user, a, TODAY, None)
    assert titles(session, user) == ["C", "B", "A"]


def test_move_to_another_day_before_a_task_numbers_both_days(session, user, three):
    sql = goal(session, user, "Other")
    x = task(session, user, sql, "X", TOMORROW)
    y = task(session, user, sql, "Y", TOMORROW)

    learning.move_task(session, user, three[1], TOMORROW, y.id)

    assert titles(session, user, TODAY) == ["A", "C"]
    assert titles(session, user, TOMORROW) == ["X", "B", "Y"]
    assert [t.sort_order for t in learning.day_open_tasks(session, user, TODAY)] == [0, 1]
    assert [t.sort_order for t in learning.day_open_tasks(session, user, TOMORROW)] == [0, 1, 2]
    assert x.id is not None


def test_a_place_that_is_not_there_means_the_end(session, user, three):
    sql = goal(session, user, "Other")
    elsewhere = task(session, user, sql, "Z", TOMORROW)
    gone = task(session, user, sql, "G", TODAY)
    learning.delete_task(session, user, gone)

    for before in (elsewhere.id, gone.id, 999999):  # another day, deleted, unknown
        learning.move_task(session, user, three[0], TODAY, before)
        assert titles(session, user) == ["B", "C", "A"]
        learning.move_task(session, user, three[0], TODAY, three[1].id)  # back to A B C


def test_done_deleted_archived_and_foreign_tasks_are_not_numbered(session, user, three):
    sql = goal(session, user, "Other")
    done = task(session, user, sql, "Done", TODAY, done=True)
    deleted = task(session, user, sql, "Deleted", TODAY)
    deleted.deleted_at = utcnow()
    session.add(deleted)
    old = goal(session, user, "Old")
    hidden = task(session, user, old, "Hidden", TODAY)
    old.archived_at = utcnow()
    session.add(old)
    other = create_user(session, email="other@example.com", password="y" * 12, full_name="O")
    theirs = task(session, other, goal(session, other, "Theirs"), "Theirs", TODAY)
    session.commit()
    before = {t.id: t.sort_order for t in (done, deleted, hidden, theirs)}

    learning.move_task(session, user, three[2], TODAY, three[0].id)

    assert titles(session, user) == ["C", "A", "B"]
    for t in (done, deleted, hidden, theirs):
        session.refresh(t)
        assert t.sort_order == before[t.id]


def test_the_calendar_and_the_lists_show_the_same_order(session, user, three):
    learning.move_task(session, user, three[2], TODAY, three[0].id)

    days = learning.calendar_days(learning.tasks(session, user), TODAY, TODAY)
    assert [t.title for t in days[TODAY]] == ["C", "A", "B"]
    assert [t.title for t in learning.tasks(session, user)] == ["C", "A", "B"]


def test_reschedule_edit_and_untick_put_a_task_at_the_end_of_the_day(session, user, three):
    sql = goal(session, user, "Other")
    first = task(session, user, sql, "First", TOMORROW)
    task(session, user, sql, "Second", TOMORROW)

    learning.reschedule(session, user, first, TODAY)
    assert titles(session, user) == ["A", "B", "C", "First"]
    learning.update_task(session, user, three[0], title="A", due_date=TOMORROW, minutes=30)
    assert titles(session, user, TOMORROW) == ["Second", "A"]
    learning.set_done(session, user, three[1], True)
    learning.set_done(session, user, three[1], False)
    assert titles(session, user) == ["C", "First", "B"]


# --- the route and Undo -------------------------------------------------------------------


def test_a_drop_before_a_task_orders_the_day_and_says_so(auth_client, session, user, three):
    response = move(auth_client, three[2], before=three[0].id)

    assert events(response)["toast"]["message"] == "Order saved."
    assert titles(session, user) == ["C", "A", "B"]


def test_a_drop_at_the_end_needs_an_empty_before(auth_client, session, user, three):
    response = move(auth_client, three[0], before="")

    assert events(response)["toast"]["message"] == "Order saved."
    assert titles(session, user) == ["B", "C", "A"]


def test_a_drop_on_another_day_takes_the_place_and_says_where(auth_client, session, user, three):
    sql = goal(session, user, "Other")
    x = task(session, user, sql, "X", TOMORROW)

    response = move(auth_client, three[0], TOMORROW, before=x.id)

    assert events(response)["toast"]["message"].startswith("Moved to")
    assert titles(session, user, TOMORROW) == ["A", "X"]
    assert titles(session, user) == ["B", "C"]


def test_the_menu_reschedule_without_before_goes_to_the_end(auth_client, session, user, three):
    sql = goal(session, user, "Other")
    task(session, user, sql, "X", TOMORROW)

    move(auth_client, three[0], TOMORROW)

    assert titles(session, user, TOMORROW) == ["X", "A"]


def test_dropping_back_where_it_was_says_nothing_and_gives_no_undo(
    auth_client, session, user, three
):
    response = move(auth_client, three[1], before=three[2].id)  # B is already before C

    assert "toast" not in events(response)
    assert titles(session, user) == ["A", "B", "C"]


@pytest.mark.parametrize("before", ["-1", "0", "abc", "1.5", "99999999999", "١٢"])
def test_a_bad_before_is_said_in_a_toast_and_changes_nothing(
    auth_client, session, user, three, before
):
    response = move(auth_client, three[2], before=before)

    assert events(response)["toast"]["message"] == "That place isn't valid."
    assert titles(session, user) == ["A", "B", "C"]


def test_a_done_task_cannot_be_placed(auth_client, session, user, three):
    sql = goal(session, user, "Other")
    done = task(session, user, sql, "Done", TODAY, done=True)

    response = move(auth_client, done, before=three[0].id)

    assert events(response)["toast"]["message"] == "A done task keeps its date."


def test_another_users_task_is_a_404_and_nothing_changes(auth_client, session, user, three):
    other = create_user(session, email="other@example.com", password="y" * 12, full_name="O")
    theirs = task(session, other, goal(session, other, "Theirs"), "Theirs")

    response = move(auth_client, theirs, TOMORROW, before=three[0].id)

    assert response.status_code == 404
    session.refresh(theirs)
    assert theirs.due_date == TODAY


def test_before_may_not_be_another_users_task(auth_client, session, user, three):
    other = create_user(session, email="other@example.com", password="y" * 12, full_name="O")
    theirs = task(session, other, goal(session, other, "Theirs"), "Theirs")

    move(auth_client, three[0], before=theirs.id)

    assert titles(session, user) == ["B", "C", "A"]  # the end, theirs untouched
    session.refresh(theirs)
    assert theirs.sort_order == 0


def test_logged_out_goes_to_login_and_csrf_is_needed(client, auth_client, session, user, three):
    response = auth_client.post(
        f"/learning/tasks/{three[0].id}/reschedule",
        data={"due_date": TODAY.isoformat(), "before": three[2].id},
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 403
    assert titles(session, user) == ["A", "B", "C"]
    client.cookies.clear()
    anonymous = client.post(
        f"/learning/tasks/{three[0].id}/reschedule",
        data={"due_date": TODAY.isoformat()},
        follow_redirects=False,
    )
    assert anonymous.status_code in (303, 401, 403)


def test_the_goal_filter_does_not_change_where_a_task_lands(auth_client, session, user):
    # Two goals share the day. The screen shows one goal's tasks only, but a drop is
    # "before this task", so the hidden ones keep their places.
    sql, german = goal(session, user), goal(session, user, "German")
    a1 = task(session, user, sql, "a1")
    task(session, user, german, "g1")
    a2 = task(session, user, sql, "a2")
    task(session, user, german, "g2")
    a3 = task(session, user, sql, "a3")

    move(auth_client, a3, before=a2.id)  # the filtered screen: a1 a3 a2

    assert titles(session, user) == ["a1", "g1", "a3", "a2", "g2"]
    assert a1.id is not None


def test_undo_puts_the_task_back_in_its_place(auth_client, session, user, three):
    response = move(auth_client, three[2], before=three[0].id)  # C A B
    token = events(response)["toast"]["undo_token"]

    undone = post(auth_client, "/learning/reschedule/undo", token=token)

    assert events(undone)["toast"]["message"] == "Undone."
    assert titles(session, user) == ["A", "B", "C"]
    again = post(auth_client, "/learning/reschedule/undo", token=token)
    assert events(again)["toast"]["message"] == "Nothing to undo."


def test_undo_of_a_move_to_another_day_restores_day_and_place(auth_client, session, user, three):
    sql = goal(session, user, "Other")
    x = task(session, user, sql, "X", TOMORROW)
    response = move(auth_client, three[1], TOMORROW, before=x.id)  # B X
    assert titles(session, user, TOMORROW) == ["B", "X"]

    post(
        auth_client,
        "/learning/reschedule/undo",
        token=events(response)["toast"]["undo_token"],
    )

    assert titles(session, user) == ["A", "B", "C"]
    assert titles(session, user, TOMORROW) == ["X"]


def test_undo_does_not_write_over_a_later_placement(auth_client, session, user, three):
    first = move(auth_client, three[2], before=three[0].id)  # C A B
    move(auth_client, three[2], before=three[1].id)  # A C B: C was placed again

    undone = post(
        auth_client, "/learning/reschedule/undo", token=events(first)["toast"]["undo_token"]
    )

    assert events(undone)["toast"]["message"] == "Nothing to undo."
    assert titles(session, user) == ["A", "C", "B"]


def test_an_old_token_without_places_still_undoes_to_the_end_of_the_old_day(
    auth_client, session, user, three
):
    sql = goal(session, user, "Other")
    moved = task(session, user, sql, "M", TOMORROW)
    token = undo_service.make_reschedule_token(user, moved.id, TODAY.isoformat(), "2026-12-04")

    undone = post(auth_client, "/learning/reschedule/undo", token=token)

    assert events(undone)["toast"]["message"] == "Undone."
    assert titles(session, user) == ["A", "B", "C", "M"]


def test_tampered_or_foreign_tokens_do_nothing(auth_client, session, user, three):
    other = create_user(session, email="other@example.com", password="y" * 12, full_name="O")
    a = three[0]
    bad = [
        undo_service.make_reschedule_token(other, a.id, "2026-12-03", "2026-12-03", 0, 0),
        undo_service.make_reschedule_token(user, a.id, "2026-12-03", "2026-12-03", -1, 0),
        undo_service.make_reschedule_token(user, a.id, "2026-12-03", "2026-12-03", 0, 2**31),
        undo_service.make_reschedule_token(user, a.id, "2026-12-03", "2026-12-03", True, 0),
        undo_service.make_learning_token(user, a.id, False),
        "nonsense",
    ]
    for token in bad:
        undone = post(auth_client, "/learning/reschedule/undo", token=token)
        assert events(undone)["toast"]["message"] == "Nothing to undo."
    assert titles(session, user) == ["A", "B", "C"]
