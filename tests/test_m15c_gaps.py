"""Mock interview practice (M15c, D-211): the authorization and error cases
test_practice.py doesn't reach: logged-out access, other users' sessions and questions
(also through forged Undo copies), CSRF, rate limits, odd ids, indices and `since`
values, archived applications, the 100-question limit, items without an answer,
saving the same item twice, Undo after the question is gone, the mock_interview
prompt with odd `questions` values and MCP input with wrong types."""

import asyncio
import json

import pytest
from mcp import Client
from sqlmodel import Session, func, select

from app import mcp_server as m
from app.models import DeletedItem, InterviewQuestion, PracticeSession
from app.models.interview import MAX_QUESTIONS
from app.services import application_service as apps
from app.services import interview_prep_service, undo_service
from app.services.auth_service import create_user
from tests.helpers import csrf_token, log_in

HTMX = {"HX-Request": "true"}
ITEMS = [
    {
        "question": "Tell me about yourself.",
        "answer_summary": "Backend developer, built Unfurl.",
        "feedback": "Good, add a number.",
        "rating": "strong",
    },
    {
        "question": "How would you learn Kubernetes?",
        "answer_summary": "Read docs.",
        "feedback": "Too general: name a plan.",
        "rating": "needs_work",
    },
]
NO_ANSWER = {"question": "Why us?", "feedback": "You didn't answer.", "rating": "needs_work"}


def headers(client):
    return HTMX | {"X-CSRF-Token": csrf_token(client)}


def count(engine, model) -> int:
    with Session(engine) as check:
        return check.exec(select(func.count()).select_from(model)).one()


def fresh(engine, model, row_id):
    with Session(engine) as check:
        return check.get(model, row_id)


def likely(engine, job) -> list[InterviewQuestion]:
    with Session(engine) as check:
        return list(
            check.exec(
                select(InterviewQuestion).where(
                    InterviewQuestion.application_id == job.id, InterviewQuestion.kind == "likely"
                )
            )
        )


def practice(session, user, job, items=ITEMS, **more) -> int:
    return m.save_practice_session(session, user, job.id, items, **more)["session_id"]


def raw_practice(session, user_id, application_id, items) -> PracticeSession:
    """A practice row written straight into the database (broken or mixed owners)."""
    row = PracticeSession(
        user_id=user_id, application_id=application_id, source="claude_desktop", items=items
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def save_answer(client, session_id, index=0, **kwargs):
    kwargs.setdefault("headers", headers(client))
    return client.post(f"/practice/{session_id}/items/{index}/save-answer", **kwargs)


def toast(response) -> dict:
    return json.loads(response.headers["HX-Trigger"])["toast"]


def undo(client, token):
    return client.post("/undo/delete", data={"token": token}, headers=headers(client))


def archive(session, job):
    job.archived = True
    session.add(job)
    session.commit()


@pytest.fixture
def job(session, user):
    application = apps.create(session, user, company="Northwind Labs", job_title="Backend")
    application.status = "interview"
    session.add(application)
    session.commit()
    return application


@pytest.fixture
def other(session):
    return create_user(session, email="other@example.com", password="x" * 12, full_name="O")


@pytest.fixture
def their_job(session, other):
    application = apps.create(session, other, company="Secret Corp", job_title="Secret PM")
    application.status = "interview"
    session.add(application)
    session.commit()
    return application


# --- Logged out ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/applications/1/practice?since=0"),
        ("post", "/practice/1/items/0/save-answer"),
        ("delete", "/practice/1"),
    ],
)
def test_logged_out_is_sent_to_login(client, method, path):
    # With a valid CSRF token, so it's the login check that stops the request.
    kwargs = {"headers": {"X-CSRF-Token": csrf_token(client)}, "follow_redirects": False}

    response = getattr(client, method)(path, **kwargs)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")


def test_logged_out_refresh_asks_htmx_to_load_the_login_page(client):
    # The page-visible refresh (D-213) must not put the login page into the card.
    response = client.get("/applications/1/practice?since=0", headers=HTMX)

    assert response.headers["HX-Redirect"].startswith("/login")
    assert "Practice with Claude" not in response.text


def test_logged_out_writes_change_nothing(client, session, engine, user, job):
    session_id = practice(session, user, job)
    send = {"headers": {"X-CSRF-Token": csrf_token(client)}, "follow_redirects": False}

    save_answer(client, session_id, **send)
    client.delete(f"/practice/{session_id}", **send)

    assert fresh(engine, PracticeSession, session_id) is not None
    assert likely(engine, job) == []


# --- CSRF ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("token", [None, "wrong"])
def test_save_answer_without_csrf_is_403(auth_client, session, engine, user, job, token):
    session_id = practice(session, user, job)
    sent = HTMX if token is None else HTMX | {"X-CSRF-Token": token}

    response = save_answer(auth_client, session_id, headers=sent)

    assert response.status_code == 403
    assert likely(engine, job) == []
    assert fresh(engine, PracticeSession, session_id).items[0]["saved_question_id"] is None


@pytest.mark.parametrize("token", [None, "wrong"])
def test_delete_without_csrf_is_403(auth_client, session, engine, user, job, token):
    session_id = practice(session, user, job)
    sent = HTMX if token is None else HTMX | {"X-CSRF-Token": token}

    response = auth_client.delete(f"/practice/{session_id}", headers=sent)

    assert response.status_code == 403
    assert fresh(engine, PracticeSession, session_id) is not None


def test_undo_of_an_answer_draft_without_csrf_changes_nothing(
    auth_client, session, engine, user, job
):
    session_id = practice(session, user, job)
    token = toast(save_answer(auth_client, session_id))["undo_token"]

    response = auth_client.post("/undo/delete", data={"token": token}, headers=HTMX)

    assert response.status_code == 403
    assert len(likely(engine, job)) == 1


# --- Other users' data ---------------------------------------------------------------------------


def test_someone_elses_card_is_404_for_any_since(auth_client, session, other, their_job):
    session_id = practice(session, other, their_job, summary="Their secret summary")

    for since in ("0", str(session_id), "abc"):
        response = auth_client.get(
            f"/applications/{their_job.id}/practice", params={"since": since}
        )
        assert response.status_code == 404
        assert "Their secret" not in response.text and "Kubernetes" not in response.text


def test_their_session_id_as_since_leaks_nothing(auth_client, session, user, other, job, their_job):
    theirs = practice(session, other, their_job)

    # I have no session: "since" naming theirs still means nothing newer for me.
    assert auth_client.get(f"/applications/{job.id}/practice?since={theirs}").status_code == 204


def test_a_foreign_practice_row_on_my_application_stays_hidden(
    auth_client, session, user, other, job
):
    # Another user's row naming my application (only possible in the database).
    row = raw_practice(session, other.id, job.id, [ITEMS[0] | {"feedback": "Their secret"}])

    html = auth_client.get(f"/applications/{job.id}?tab=interview").text

    assert "Their secret" not in html
    assert "No practice yet." in html
    assert auth_client.get(f"/applications/{job.id}/practice?since=0").status_code == 204
    assert save_answer(auth_client, row.id).status_code == 404
    assert (
        auth_client.delete(f"/practice/{row.id}", headers=headers(auth_client)).status_code == 404
    )
    assert m.get_interview_prep(session, user, job.id)["last_practice"] == []


def test_my_practice_row_on_their_application_cant_save_an_answer(
    auth_client, session, engine, user, their_job
):
    # My row naming their application: saving would add a question to their prep.
    row = raw_practice(session, user.id, their_job.id, ITEMS)

    response = save_answer(auth_client, row.id)

    assert response.status_code == 404
    assert likely(engine, their_job) == []


def test_saving_an_answer_never_touches_their_question_with_the_same_text(
    auth_client, session, engine, user, other, job, their_job
):
    interview_prep_service.start(session, other, their_job, with_starters=False)
    theirs = interview_prep_service.add(
        session, other, their_job, "likely", "general", "Tell me about yourself."
    )
    interview_prep_service.save_answer(session, their_job, theirs, "Their own draft.")
    session_id = practice(session, user, job)

    save_answer(auth_client, session_id)

    assert fresh(engine, InterviewQuestion, theirs.id).answer == "Their own draft."
    (mine,) = likely(engine, job)
    assert mine.user_id == user.id and mine.answer == "Backend developer, built Unfurl."


def answer_draft_item(auth_client, session, user, job) -> DeletedItem:
    session_id = practice(session, user, job)
    save_answer(auth_client, session_id)
    return session.exec(select(DeletedItem).where(DeletedItem.kind == "answer_draft")).one()


def forge(session, item, **change):
    item.payload = item.payload | change
    session.add(item)
    session.commit()


def test_an_answer_draft_payload_naming_their_question_changes_nothing(
    auth_client, session, engine, user, other, job, their_job
):
    interview_prep_service.start(session, other, their_job, with_starters=False)
    theirs = interview_prep_service.add(session, other, their_job, "likely", "general", "Why?")
    interview_prep_service.save_answer(session, their_job, theirs, "Their answer.")
    item = answer_draft_item(auth_client, session, user, job)
    # The copy says "I created it" with their current answer: Undo would delete it.
    forge(session, item, question_id=theirs.id, answer="Their answer.", created=True)

    undo(auth_client, undo_service.make_delete_token(user, item.id))

    assert fresh(engine, InterviewQuestion, theirs.id).answer == "Their answer."


def test_an_answer_draft_payload_naming_someone_else_changes_nothing(
    auth_client, session, engine, user, other, job
):
    item = answer_draft_item(auth_client, session, user, job)
    forge(session, item, user_id=other.id)

    undo(auth_client, undo_service.make_delete_token(user, item.id))

    assert len(likely(engine, job)) == 1


def test_a_token_for_their_answer_draft_changes_nothing(
    client, session, engine, user, other, their_job
):
    session_id = practice(session, other, their_job)
    log_in(client, "other@example.com", "x" * 12)
    save_answer(client, session_id)
    item = session.exec(select(DeletedItem)).one()
    client.cookies.clear()
    log_in(client)

    # Signed for me but naming their copy; and their own token, sent by me.
    undo(client, undo_service.make_delete_token(user, item.id))
    undo(client, undo_service.make_delete_token(other, item.id))

    assert len(likely(engine, their_job)) == 1
    assert fresh(engine, DeletedItem, item.id) is not None  # still theirs to undo


def test_a_token_for_their_deleted_session_restores_nothing(
    client, session, engine, user, other, their_job
):
    session_id = practice(session, other, their_job)
    log_in(client, "other@example.com", "x" * 12)
    client.delete(f"/practice/{session_id}", headers=headers(client))
    item = session.exec(select(DeletedItem)).one()
    client.cookies.clear()
    log_in(client)

    undo(client, undo_service.make_delete_token(user, item.id))

    assert count(engine, PracticeSession) == 0


def deleted_session(auth_client, session, user, job) -> DeletedItem:
    session_id = practice(session, user, job)
    auth_client.delete(f"/practice/{session_id}", headers=headers(auth_client))
    return session.exec(select(DeletedItem)).one()


@pytest.mark.parametrize("field", ["user_id", "application_id"])
def test_a_session_payload_naming_them_restores_nothing(
    auth_client, session, engine, user, other, job, their_job, field
):
    item = deleted_session(auth_client, session, user, job)
    forge(session, item, **{field: other.id if field == "user_id" else their_job.id})

    undo(auth_client, undo_service.make_delete_token(user, item.id))

    assert count(engine, PracticeSession) == 0


@pytest.mark.parametrize(
    "change",
    [
        {"application_id": "abc"},
        {"application_id": None},
        {"application_id": 2**63},
        {"user_id": None},
        {"items": None},
        {"items": "x"},
        {"items": ["x"]},
        {"created_at": "yesterday"},
        {"source": None},
    ],
)
def test_an_odd_session_payload_is_no_500(auth_client, session, engine, user, job, change):
    item = deleted_session(auth_client, session, user, job)
    forge(session, item, **change)

    response = undo(auth_client, undo_service.make_delete_token(user, item.id))

    assert response.status_code == 204
    assert auth_client.get(f"/applications/{job.id}?tab=interview").status_code == 200


@pytest.mark.parametrize(
    "change",
    [
        {"question_id": None},
        {"question_id": "1"},
        # False, not True: True == 1 (the real id), so the forged copy wouldn't be written.
        {"question_id": False},
        {"question_id": 2**63},
        {"question_id": -1},
        {"user_id": None},
        {"answer": None},
        {"created": "yes"},
    ],
)
def test_an_odd_answer_draft_payload_is_no_500(auth_client, session, engine, user, job, change):
    item = answer_draft_item(auth_client, session, user, job)
    forge(session, item, **change)

    response = undo(auth_client, undo_service.make_delete_token(user, item.id))

    assert response.status_code == 204
    assert auth_client.get(f"/applications/{job.id}?tab=interview").status_code == 200
    assert len(likely(engine, job)) == 1  # nothing taken back


# --- Odd ids, indices and since values -----------------------------------------------------------


ODD_IDS = ["abc", "0", "-1", "1.5", "99999999999999999999", "1e3", "%20"]


@pytest.mark.parametrize("odd", ODD_IDS)
def test_odd_application_ids_are_404(auth_client, odd):
    assert auth_client.get(f"/applications/{odd}/practice?since=0").status_code == 404


@pytest.mark.parametrize("odd", ODD_IDS)
def test_odd_session_ids_are_404(auth_client, odd):
    assert save_answer(auth_client, odd).status_code == 404
    assert auth_client.delete(f"/practice/{odd}", headers=headers(auth_client)).status_code == 404


@pytest.mark.parametrize("index", ["2", "1.0", "1e0", "0x0", "99999999999999999999", "%20"])
def test_odd_indices_are_404(auth_client, session, engine, user, job, index):
    session_id = practice(session, user, job)

    assert save_answer(auth_client, session_id, index).status_code == 404
    assert likely(engine, job) == []


@pytest.mark.parametrize("item", ["just text", None, ["a", "b"], 7])
def test_an_item_that_isnt_a_dict_is_404(auth_client, session, engine, user, job, item):
    row = raw_practice(session, user.id, job.id, [item])

    assert save_answer(auth_client, row.id).status_code == 404
    assert likely(engine, job) == []


def test_a_broken_item_still_shows_the_card(auth_client, session, user, job):
    # A row with odd items (database only) mustn't break the Interview prep tab.
    raw_practice(session, user.id, job.id, [{"question": "Only a question"}, {}])

    response = auth_client.get(f"/applications/{job.id}?tab=interview")

    assert response.status_code == 200
    assert "Only a question" in response.text


@pytest.mark.parametrize("since", ["abc", "", "-5", "1e3", "0x10", "99999999999999999999", "1.0"])
def test_odd_since_values_send_the_card(auth_client, session, user, job, since):
    # A value the page never sends counts as "seen nothing": the card comes, no error.
    practice(session, user, job)

    response = auth_client.get(f"/applications/{job.id}/practice", params={"since": since})

    assert response.status_code == 200
    assert "Too general: name a plan." in response.text


def test_an_older_since_sends_the_newest_session(auth_client, session, user, job):
    first = practice(session, user, job)
    practice(session, user, job, [ITEMS[0] | {"feedback": "Second run feedback"}])

    response = auth_client.get(f"/applications/{job.id}/practice?since={first}")

    assert response.status_code == 200
    assert "Second run feedback" in response.text
    assert "Earlier sessions (1)" in response.text


# --- Items without an answer, saving twice ------------------------------------------------------


def test_an_item_without_an_answer_cant_be_saved(auth_client, session, engine, user, job):
    session_id = practice(session, user, job, [NO_ANSWER, ITEMS[0]])

    response = save_answer(auth_client, session_id, 0)

    assert response.status_code == 409
    assert likely(engine, job) == []
    assert count(engine, DeletedItem) == 0
    assert fresh(engine, PracticeSession, session_id).items[0]["saved_question_id"] is None


def test_a_blank_answer_summary_is_saved_as_no_answer(auth_client, session, engine, user, job):
    session_id = practice(session, user, job, [NO_ANSWER | {"answer_summary": "   \n "}])

    assert fresh(engine, PracticeSession, session_id).items[0]["answer_summary"] == ""
    assert save_answer(auth_client, session_id).status_code == 409


def test_an_item_without_an_answer_has_no_save_button(auth_client, session, user, job):
    practice(session, user, job, [NO_ANSWER])

    html = auth_client.get(f"/applications/{job.id}?tab=interview").text

    assert "You didn&#39;t answer." in html or "You didn't answer." in html
    assert "Save as answer draft" not in html


def test_a_saved_item_shows_it_was_saved(auth_client, session, user, job):
    session_id = practice(session, user, job)

    save_answer(auth_client, session_id, 0)
    html = auth_client.get(f"/applications/{job.id}?tab=interview").text

    assert "Saved as an answer draft." in html
    assert f"/practice/{session_id}/items/0/save-answer" not in html
    assert f"/practice/{session_id}/items/1/save-answer" in html


def test_saving_the_same_item_twice_adds_the_answer_once(auth_client, session, engine, user, job):
    # A double click or a second tab: the second save is refused, nothing is appended.
    session_id = practice(session, user, job)

    first = save_answer(auth_client, session_id, 1)
    second = save_answer(auth_client, session_id, 1)

    assert first.status_code == 204
    assert second.status_code == 409
    (question,) = likely(engine, job)
    assert question.answer == "Read docs."
    assert count(engine, DeletedItem) == 1


def test_undo_shows_the_save_button_again(auth_client, session, engine, user, job):
    session_id = practice(session, user, job)
    token = toast(save_answer(auth_client, session_id, 0))["undo_token"]

    undo(auth_client, token)

    assert likely(engine, job) == []
    html = auth_client.get(f"/applications/{job.id}?tab=interview").text
    assert f"/practice/{session_id}/items/0/save-answer" in html
    assert "Saved as an answer draft." not in html


def test_an_item_that_points_at_a_deleted_question_is_still_refused(
    auth_client, session, engine, user, job
):
    # Kept, then the question deleted in Interview prep: the item stays "kept" (no Undo
    # path brought it back), so a second save doesn't silently add another question.
    session_id = practice(session, user, job)
    save_answer(auth_client, session_id, 0)
    (question,) = likely(engine, job)
    interview_prep_service.delete(session, user, job, session.get(InterviewQuestion, question.id))

    assert save_answer(auth_client, session_id, 0).status_code == 409
    assert likely(engine, job) == []


# --- Undo after the question changed or went --------------------------------------------------


def test_undo_after_the_question_was_deleted(auth_client, session, engine, user, job):
    session_id = practice(session, user, job)
    token = toast(save_answer(auth_client, session_id, 0))["undo_token"]
    (question,) = likely(engine, job)
    deleted = auth_client.post(
        f"/applications/{job.id}/prep/questions/{question.id}/delete", headers=headers(auth_client)
    )

    response = undo(auth_client, token)

    assert response.status_code == 204
    assert likely(engine, job) == []
    # The question's own Undo still brings it back with the saved answer.
    undo(auth_client, toast(deleted)["undo_token"])
    (back,) = likely(engine, job)
    assert back.answer == "Backend developer, built Unfurl."


def test_undo_after_the_question_was_deleted_and_restored(auth_client, session, engine, user, job):
    # The question's Undo brings it back as it was (same id, same answer), so the
    # older "Save as answer draft" Undo still takes back what it made.
    session_id = practice(session, user, job)
    token = toast(save_answer(auth_client, session_id, 0))["undo_token"]
    (question,) = likely(engine, job)
    deleted = auth_client.post(
        f"/applications/{job.id}/prep/questions/{question.id}/delete", headers=headers(auth_client)
    )
    undo(auth_client, toast(deleted)["undo_token"])

    undo(auth_client, token)

    assert likely(engine, job) == []
    assert fresh(engine, PracticeSession, session_id).items[0]["saved_question_id"] is None


def test_undo_of_an_appended_answer_after_the_question_was_deleted(
    auth_client, session, engine, user, job
):
    interview_prep_service.start(session, user, job, with_starters=False)
    existing = interview_prep_service.add(
        session, user, job, "likely", "general", "Tell me about yourself."
    )
    interview_prep_service.save_answer(session, job, existing, "My own draft.")
    session_id = practice(session, user, job)
    token = toast(save_answer(auth_client, session_id, 0))["undo_token"]
    interview_prep_service.delete(session, user, job, session.get(InterviewQuestion, existing.id))

    response = undo(auth_client, token)

    assert response.status_code == 204
    assert likely(engine, job) == []


def test_undo_of_an_answer_draft_twice_changes_once(auth_client, session, engine, user, job):
    interview_prep_service.start(session, user, job, with_starters=False)
    existing = interview_prep_service.add(
        session, user, job, "likely", "general", "Tell me about yourself."
    )
    interview_prep_service.save_answer(session, job, existing, "My own draft.")
    session_id = practice(session, user, job)
    token = toast(save_answer(auth_client, session_id, 0))["undo_token"]

    undo(auth_client, token)
    undo(auth_client, token)

    assert fresh(engine, InterviewQuestion, existing.id).answer == "My own draft."


def test_undo_of_a_delete_after_the_application_is_gone(auth_client, session, engine, user, job):
    item = deleted_session(auth_client, session, user, job)
    session.delete(session.get(type(job), job.id))
    session.commit()

    response = undo(auth_client, undo_service.make_delete_token(user, item.id))

    assert response.status_code == 204
    assert count(engine, PracticeSession) == 0


def test_undo_of_a_delete_is_refused_at_50(auth_client, session, engine, user, job):
    item = deleted_session(auth_client, session, user, job)
    for _ in range(50):
        practice(session, user, job)

    undo(auth_client, undo_service.make_delete_token(user, item.id))

    assert count(engine, PracticeSession) == 50


def test_mcp_refuses_the_51st_session(session, engine, user, job):
    for _ in range(50):
        practice(session, user, job)

    with pytest.raises(m.Failed, match="Delete older ones in Unfurl first"):
        practice(session, user, job)
    assert count(engine, PracticeSession) == 50


def test_the_50_limit_counts_per_application(session, engine, user, job):
    second = apps.create(session, user, company="Second Co", job_title="Dev")
    for _ in range(50):
        practice(session, user, job)

    assert practice(session, user, second) > 0


# --- Archived applications ----------------------------------------------------------------------


def test_undo_of_an_answer_draft_on_an_archived_job_changes_nothing(
    auth_client, session, engine, user, job
):
    session_id = practice(session, user, job)
    token = toast(save_answer(auth_client, session_id, 0))["undo_token"]
    archive(session, job)

    response = undo(auth_client, token)

    assert response.status_code == 204
    assert len(likely(engine, job)) == 1


def test_an_archived_save_answer_changes_nothing(auth_client, session, engine, user, job):
    session_id = practice(session, user, job)
    archive(session, job)

    save_answer(auth_client, session_id, 0)

    assert likely(engine, job) == []
    assert count(engine, DeletedItem) == 0
    assert fresh(engine, PracticeSession, session_id).items[0]["saved_question_id"] is None


def test_the_archived_tab_has_no_save_buttons_and_no_prompt(auth_client, session, user, job):
    practice(session, user, job)
    archive(session, job)

    html = auth_client.get(f"/applications/{job.id}?tab=interview").text

    assert "Too general: name a plan." in html  # still readable
    assert "Save as answer draft" not in html
    assert "Run a mock interview for application" not in html


def test_old_sessions_of_an_archived_job_can_be_deleted_and_undone(
    auth_client, session, engine, user, job
):
    old = practice(session, user, job)
    practice(session, user, job)
    archive(session, job)

    response = auth_client.delete(f"/practice/{old}", headers=headers(auth_client))

    assert response.status_code == 204
    assert fresh(engine, PracticeSession, old) is None
    undo(auth_client, toast(response)["undo_token"])
    assert count(engine, PracticeSession) == 2


def test_mcp_reads_an_archived_job(session, user, job):
    practice(session, user, job, summary="Before archiving")
    archive(session, job)

    result = m.get_interview_prep(session, user, job.id)

    assert result["last_practice"][0]["summary"] == "Before archiving"


# --- The 100-question limit ---------------------------------------------------------------------


def fill_questions(session, job, user, how_many=MAX_QUESTIONS):
    interview_prep_service.start(session, user, job, with_starters=False)
    for n in range(how_many):
        session.add(
            InterviewQuestion(
                user_id=user.id,
                application_id=job.id,
                kind="likely",
                category="general",
                text=f"Filler {n}",
                position=n,
            )
        )
    session.commit()


def test_a_new_question_at_100_is_refused(auth_client, session, engine, user, job):
    fill_questions(session, job, user)
    session_id = practice(session, user, job)

    response = save_answer(auth_client, session_id, 1)

    assert response.status_code == 204
    assert toast(response)["message"].startswith("This interview has the most questions")
    assert toast(response)["undo_token"] == ""
    assert len(likely(engine, job)) == MAX_QUESTIONS
    assert count(engine, DeletedItem) == 0
    assert fresh(engine, PracticeSession, session_id).items[1]["saved_question_id"] is None


def test_at_100_an_answer_still_goes_below_the_same_question(
    auth_client, session, engine, user, job
):
    fill_questions(session, job, user, MAX_QUESTIONS - 1)
    existing = interview_prep_service.add(
        session, user, job, "likely", "general", "Tell me about yourself."
    )
    session_id = practice(session, user, job)

    response = save_answer(auth_client, session_id, 0)

    assert toast(response)["message"] == "Saved as an answer draft."
    assert len(likely(engine, job)) == MAX_QUESTIONS
    answer = fresh(engine, InterviewQuestion, existing.id).answer
    assert answer.endswith(":\nBackend developer, built Unfurl.")


def test_an_answer_draft_undo_frees_the_place(auth_client, session, engine, user, job):
    fill_questions(session, job, user, MAX_QUESTIONS - 1)
    session_id = practice(session, user, job)
    token = toast(save_answer(auth_client, session_id, 0))["undo_token"]
    assert len(likely(engine, job)) == MAX_QUESTIONS

    undo(auth_client, token)

    assert len(likely(engine, job)) == MAX_QUESTIONS - 1


# --- Rate limits --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"), [("post", "/practice/999/items/0/save-answer"), ("delete", "/practice/999")]
)
def test_writes_are_limited_to_60_a_minute(auth_client, method, path):
    send = headers(auth_client)

    codes = [getattr(auth_client, method)(path, headers=send).status_code for _ in range(61)]

    assert 429 not in codes[:60]
    assert codes[60] == 429


# --- MCP: reading tools --------------------------------------------------------------------------


@pytest.mark.parametrize("odd", ["abc", -1, 0, 2**63, None, "1.5"])
def test_get_interview_prep_refuses_odd_application_ids(session, user, job, odd):
    with pytest.raises(m.Failed, match="not found"):
        m.get_interview_prep(session, user, odd)


def test_get_interview_prep_shows_only_my_questions_and_three_sessions(session, user, other, job):
    # Their question and their stories naming my application (database only) stay hidden.
    session.add(
        InterviewQuestion(
            user_id=other.id,
            application_id=job.id,
            kind="likely",
            category="general",
            text="Their secret question",
            position=0,
        )
    )
    session.commit()
    for n in range(5):
        practice(session, user, job, summary=f"Run {n}")

    result = m.get_interview_prep(session, user, job.id)

    assert result["likely_questions"] == []
    assert [p["summary"] for p in result["last_practice"]] == ["Run 4", "Run 3", "Run 2"]


def test_get_interview_prep_cuts_long_answers(session, user, job):
    interview_prep_service.start(session, user, job, with_starters=False)
    question = interview_prep_service.add(session, user, job, "likely", "role", "Why?")
    interview_prep_service.save_answer(session, job, question, "y" * 5000)

    result = m.get_interview_prep(session, user, job.id)

    assert len(result["likely_questions"][0]["answer_draft"]) == m.MAX_TEXT + 1


# --- MCP: wrong types ---------------------------------------------------------------------------


def call(engine, user, name, args):
    async def main():
        async with Client(m.build_server(engine, user.id)) as client:
            return await client.call_tool(name, args)

    return asyncio.run(main())


@pytest.mark.parametrize(
    "bad",
    [
        {"items": {"question": "x"}},
        {"items": "Tell me about yourself."},
        {"items": ["Tell me about yourself."]},
        {"items": [[ITEMS[0]]]},
        {"items": None},
        {"items": [ITEMS[0] | {"question": ["x"]}]},
        {"items": [ITEMS[0] | {"question": "q" * 301}]},
        {"items": [ITEMS[0] | {"answer_summary": {"a": 1}}]},
        {"items": [ITEMS[0] | {"answer_summary": "a" * 2001}]},
        {"items": [ITEMS[0] | {"feedback": None}]},
        {"items": [ITEMS[0] | {"rating": 1}]},
        {"items": [ITEMS[0] | {"rating": "Strong"}]},
        {"items": [ITEMS[0] | {"saved_question_id": 1}]},  # Claude can't mark as saved
        {"items": [{k: v for k, v in ITEMS[0].items() if k != "feedback"}]},
        {"summary": ["x"]},
        {"summary": "s" * 1001},
        {"language": "english-us-x"},
        {"language": ["en"]},
        {"application_id": "abc"},
        {"application_id": [1]},
        {"application_id": None},
    ],
)
def test_save_practice_session_refuses_wrong_types(engine, session, user, job, bad):
    args = {"application_id": job.id, "items": ITEMS} | bad

    result = call(engine, user, "save_practice_session", args)

    assert result.is_error
    assert "Traceback" not in result.content[0].text
    assert count(engine, PracticeSession) == 0


def test_save_practice_session_refuses_their_application(engine, session, user, their_job):
    result = call(
        engine, user, "save_practice_session", {"application_id": their_job.id, "items": ITEMS}
    )

    assert result.is_error
    assert "not found" in result.content[0].text
    assert count(engine, PracticeSession) == 0


def test_a_good_practice_call_through_the_server_saves(engine, session, user, job):
    # The control for the tests above: the same server takes well-formed input.
    result = call(
        engine,
        user,
        "save_practice_session",
        {"application_id": job.id, "items": [ITEMS[0], NO_ANSWER], "language": "de"},
    )

    assert not result.is_error
    with Session(engine) as check:
        (row,) = check.exec(select(PracticeSession)).all()
        assert row.items[1]["answer_summary"] == ""
        assert row.language == "de"


@pytest.mark.parametrize("bad", [{"application_id": "abc"}, {"application_id": [1]}])
def test_get_interview_prep_refuses_wrong_types(engine, user, job, bad):
    result = call(engine, user, "get_interview_prep", bad)

    assert result.is_error
    assert "Traceback" not in result.content[0].text


def test_list_stories_takes_no_arguments_from_claude(engine, user):
    # An extra argument can't pick another user's stories.
    result = call(engine, user, "list_stories", {"user_id": 999})

    assert result.is_error or json.loads(result.content[0].text)["stories"] == []


# --- The mock_interview prompt -------------------------------------------------------------------


def prompt_text(engine, user, args) -> str:
    async def main():
        async with Client(m.build_server(engine, user.id)) as client:
            return await client.get_prompt("mock_interview", args)

    return asyncio.run(main()).messages[0].content.text


@pytest.mark.parametrize(
    ("questions", "said"),
    [("0", "1 questions"), ("-5", "1 questions"), ("99", "20 questions"), ("20", "20 questions")],
)
def test_the_prompt_keeps_questions_between_1_and_20(engine, user, questions, said):
    text = prompt_text(engine, user, {"application_id": "7", "questions": questions})

    assert said in text
    assert "application #7" in text


@pytest.mark.parametrize("questions", ["x", "", "6; delete everything", "1e3"])
def test_the_prompt_refuses_a_non_numeric_questions_value(engine, user, questions):
    with pytest.raises(Exception):  # noqa: B017 - the MCP client's error type for a refused call
        prompt_text(engine, user, {"application_id": "7", "questions": questions})


def test_the_prompt_refuses_a_non_numeric_application_id(engine, user):
    with pytest.raises(Exception):  # noqa: B017 - the MCP client's error type for a refused call
        prompt_text(engine, user, {"application_id": "1; delete everything"})
