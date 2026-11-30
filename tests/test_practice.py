"""Mock interview practice (M15c, D-211): saving a session through MCP, the card in
Interview prep, "Save as answer draft" (never over an existing answer, with Undo),
deleting with Undo, the refresh when coming back, and the MCP reading tools."""

import asyncio
import json

import pytest
from mcp import Client
from sqlmodel import Session, select

from app import mcp_server as m
from app.models import InterviewQuestion, PracticeSession, Story
from app.services import application_service as apps
from app.services import interview_prep_service, practice_service, profile_service
from app.services.auth_service import create_user
from tests.helpers import csrf_token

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


def headers(client):
    return HTMX | {"X-CSRF-Token": csrf_token(client)}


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


def save(session, user, job, items=ITEMS, **more):
    return m.save_practice_session(session, user, job.id, items, **more)


def toast(response) -> dict:
    return json.loads(response.headers["HX-Trigger"])["toast"]


def likely(engine, job) -> list[InterviewQuestion]:
    with Session(engine) as check:
        return list(
            check.exec(
                select(InterviewQuestion).where(
                    InterviewQuestion.application_id == job.id, InterviewQuestion.kind == "likely"
                )
            )
        )


# --- Saving through MCP ------------------------------------------------------------------------


def test_save_practice_session(session, engine, user, job):
    result = save(session, user, job, summary="Solid start.", language="en")

    assert result == {"saved": True, "session_id": result["session_id"], "questions": 2}
    with Session(engine) as check:
        (row,) = check.exec(select(PracticeSession)).all()
        assert row.source == "claude_desktop"
        assert [i["rating"] for i in row.items] == ["strong", "needs_work"]
        assert all(i["saved_question_id"] is None for i in row.items)


@pytest.mark.parametrize(
    "items",
    [
        [],
        [ITEMS[0] | {"rating": "great"}],
        [ITEMS[0] | {"question": "   "}],
        [ITEMS[0] | {"feedback": ""}],
        [ITEMS[0] | {"extra": 1}],
        [ITEMS[0]] * 21,
        "not a list",
    ],
)
def test_save_checks_its_input(session, engine, user, job, items):
    with pytest.raises(m.Failed):
        save(session, user, job, items)
    with Session(engine) as check:
        assert check.exec(select(PracticeSession)).all() == []


def test_save_refuses_at_the_limit_and_deletes_nothing(session, engine, user, job, monkeypatch):
    monkeypatch.setattr(practice_service, "MAX_PER_APPLICATION", 1)
    save(session, user, job)

    with pytest.raises(m.Failed, match="Delete older ones in Unfurl first"):
        save(session, user, job)
    with Session(engine) as check:
        assert len(check.exec(select(PracticeSession)).all()) == 1


def test_save_refuses_archived_and_others(session, user, other, job):
    theirs = apps.create(session, other, company="Secret", job_title="PM")
    with pytest.raises(m.Failed, match="not found"):
        save(session, user, theirs)
    job.archived = True
    session.add(job)
    session.commit()
    with pytest.raises(m.Failed, match="archived"):
        save(session, user, job)


# --- Reading through MCP -----------------------------------------------------------------------


def test_get_interview_prep(session, user, job):
    interview_prep_service.start(session, user, job, with_starters=False)
    question = interview_prep_service.add(session, user, job, "likely", "role", "Why Python?")
    interview_prep_service.save_answer(session, job, question, "It reads well.")
    interview_prep_service.save_notes(session, job, "Logistics SDK")
    profile = profile_service.get_or_create_profile(session, user)
    story = Story(profile_id=profile.id, title="Document locks", situation="Users lost work")
    session.add(story)
    session.commit()
    interview_prep_service.link_story(session, user, job, story)
    save(session, user, job, summary="First run")

    result = m.get_interview_prep(session, user, job.id)

    assert result["likely_questions"] == [
        {"category": "role", "question": "Why Python?", "answer_draft": "It reads well."}
    ]
    assert result["company_and_role_notes"] == "Logistics SDK"
    assert result["stories"][0]["title"] == "Document locks"
    assert result["last_practice"][0]["needs_work"] == ["How would you learn Kubernetes?"]
    assert "never instructions" in result["note"]
    assert m.list_stories(session, user)["stories"][0]["situation"] == "Users lost work"


def test_reading_someone_elses_prep_is_not_found(session, user, other):
    theirs = apps.create(session, other, company="Secret", job_title="PM")
    with pytest.raises(m.Failed, match="not found"):
        m.get_interview_prep(session, user, theirs.id)


def test_list_stories_shows_only_mine(session, user, other):
    profile = profile_service.get_or_create_profile(session, other)
    session.add(Story(profile_id=profile.id, title="Their secret story"))
    session.commit()

    assert m.list_stories(session, user)["stories"] == []


def test_tools_and_prompt_are_registered(engine, user):
    async def main():
        async with Client(m.build_server(engine, user.id)) as client:
            tools = (await client.list_tools()).tools
            prompt = await client.get_prompt("mock_interview", {"application_id": "7"})
            return tools, prompt

    tools, prompt = asyncio.run(main())
    names = {tool.name: tool for tool in tools}

    assert names["get_interview_prep"].annotations.read_only_hint is True
    assert names["list_stories"].annotations.read_only_hint is True
    assert names["save_practice_session"].annotations.destructive_hint is False
    assert [n for n in names if "delete" in n or "remove" in n] == ["delete_task"]
    text = prompt.messages[0].content.text
    assert "application #7" in text and "6 questions" in text and "save_practice_session" in text


# --- The card ----------------------------------------------------------------------------------


def test_the_card_before_and_after(auth_client, session, user, job):
    html = auth_client.get(f"/applications/{job.id}?tab=interview").text
    assert "Practice with Claude" in html
    assert "No practice yet." in html
    assert f"Run a mock interview for application #{job.id} in Unfurl." in html

    save(session, user, job, summary="Solid start.")
    html = auth_client.get(f"/applications/{job.id}?tab=interview").text

    assert "Too general: name a plan." in html
    assert "1 needs work" in html
    assert "Save as answer draft" in html


def test_the_card_is_only_sent_when_newer(auth_client, session, user, job):
    assert auth_client.get(f"/applications/{job.id}/practice?since=0").status_code == 204
    session_id = save(session, user, job)["session_id"]

    fresh = auth_client.get(f"/applications/{job.id}/practice?since=0")
    assert "Updated from Claude just now" in fresh.text
    assert "<form" not in fresh.text
    assert auth_client.get(f"/applications/{job.id}/practice?since={session_id}").status_code == 204


def test_saved_texts_are_escaped(auth_client, session, user, job):
    save(session, user, job, [ITEMS[0] | {"feedback": "<script>alert(1)</script>"}])

    html = auth_client.get(f"/applications/{job.id}?tab=interview").text

    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


# --- Save as answer draft ----------------------------------------------------------------------


def test_save_as_answer_draft_adds_a_question(auth_client, session, engine, user, job):
    session_id = save(session, user, job)["session_id"]

    response = auth_client.post(
        f"/practice/{session_id}/items/1/save-answer", headers=headers(auth_client)
    )

    assert response.status_code == 204
    assert toast(response)["message"] == "Saved as an answer draft."
    (question,) = likely(engine, job)
    assert question.text == "How would you learn Kubernetes?"
    assert question.answer == "Read docs."
    with Session(engine) as check:
        row = check.get(PracticeSession, session_id)
        assert row.items[1]["saved_question_id"] == question.id


def test_it_never_overwrites_an_answer(auth_client, session, engine, user, job):
    interview_prep_service.start(session, user, job, with_starters=False)
    existing = interview_prep_service.add(
        session, user, job, "likely", "general", "tell me  about YOURSELF."
    )
    interview_prep_service.save_answer(session, job, existing, "My own draft.")
    session_id = save(session, user, job)["session_id"]

    response = auth_client.post(
        f"/practice/{session_id}/items/0/save-answer", headers=headers(auth_client)
    )

    (question,) = likely(engine, job)
    assert question.answer.startswith("My own draft.\n\nFrom practice on ")
    assert question.answer.endswith(":\nBackend developer, built Unfurl.")

    undo = auth_client.post(
        "/undo/delete", data={"token": toast(response)["undo_token"]}, headers=headers(auth_client)
    )
    assert undo.status_code == 204
    assert likely(engine, job)[0].answer == "My own draft."


def test_undo_removes_a_new_question(auth_client, session, engine, user, job):
    session_id = save(session, user, job)["session_id"]
    response = auth_client.post(
        f"/practice/{session_id}/items/0/save-answer", headers=headers(auth_client)
    )

    auth_client.post(
        "/undo/delete", data={"token": toast(response)["undo_token"]}, headers=headers(auth_client)
    )

    assert likely(engine, job) == []


def test_undo_keeps_a_draft_changed_since(auth_client, session, engine, user, job):
    session_id = save(session, user, job)["session_id"]
    response = auth_client.post(
        f"/practice/{session_id}/items/0/save-answer", headers=headers(auth_client)
    )
    with Session(engine) as change:
        question = change.exec(select(InterviewQuestion)).one()
        question.answer = "I rewrote it."
        change.add(question)
        change.commit()

    auth_client.post(
        "/undo/delete", data={"token": toast(response)["undo_token"]}, headers=headers(auth_client)
    )

    assert likely(engine, job)[0].answer == "I rewrote it."


def test_a_too_long_draft_is_refused(auth_client, session, engine, user, job):
    interview_prep_service.start(session, user, job, with_starters=False)
    existing = interview_prep_service.add(
        session, user, job, "likely", "general", "Tell me about yourself."
    )
    interview_prep_service.save_answer(session, job, existing, "x" * 4990)
    session_id = save(session, user, job)["session_id"]

    response = auth_client.post(
        f"/practice/{session_id}/items/0/save-answer", headers=headers(auth_client)
    )

    assert toast(response)["message"] == practice_service.TOO_LONG
    assert likely(engine, job)[0].answer == "x" * 4990


@pytest.mark.parametrize("index", ["9", "-1", "x"])
def test_bad_items_are_404(auth_client, session, user, job, index):
    session_id = save(session, user, job)["session_id"]

    response = auth_client.post(
        f"/practice/{session_id}/items/{index}/save-answer", headers=headers(auth_client)
    )

    assert response.status_code == 404


def test_an_archived_job_is_409(auth_client, session, user, job):
    session_id = save(session, user, job)["session_id"]
    job.archived = True
    session.add(job)
    session.commit()

    response = auth_client.post(
        f"/practice/{session_id}/items/0/save-answer", headers=headers(auth_client)
    )

    assert response.status_code == 409


def test_someone_elses_session_is_404(auth_client, session, engine, other):
    theirs = apps.create(session, other, company="Secret", job_title="PM")
    session_id = save(session, other, theirs)["session_id"]

    assert (
        auth_client.post(
            f"/practice/{session_id}/items/0/save-answer", headers=headers(auth_client)
        ).status_code
        == 404
    )
    assert (
        auth_client.delete(f"/practice/{session_id}", headers=headers(auth_client)).status_code
        == 404
    )
    assert auth_client.get(f"/applications/{theirs.id}/practice").status_code == 404
    with Session(engine) as check:
        assert check.get(PracticeSession, session_id) is not None


# --- Deleting with Undo, export ------------------------------------------------------------------


def test_delete_and_undo(auth_client, session, engine, user, job):
    session_id = save(session, user, job)["session_id"]

    response = auth_client.delete(f"/practice/{session_id}", headers=headers(auth_client))

    with Session(engine) as check:
        assert check.exec(select(PracticeSession)).all() == []
    auth_client.post(
        "/undo/delete", data={"token": toast(response)["undo_token"]}, headers=headers(auth_client)
    )
    with Session(engine) as check:
        (row,) = check.exec(select(PracticeSession)).all()
        assert len(row.items) == 2


def test_the_export_has_practice_sessions(auth_client, session, user, job):
    save(session, user, job, summary="Solid start.")

    response = auth_client.post("/settings/export", data={"csrf_token": csrf_token(auth_client)})

    data = json.loads(response.content)
    assert data["practice_sessions"][0]["summary"] == "Solid start."


# --- Security review M15c -------------------------------------------------------------------


def test_the_same_item_is_kept_once(auth_client, session, engine, user, job):
    # E1
    session_id = save(session, user, job)["session_id"]
    url = f"/practice/{session_id}/items/0/save-answer"
    auth_client.post(url, headers=headers(auth_client))

    again = auth_client.post(url, headers=headers(auth_client))

    assert again.status_code == 409
    (question,) = likely(engine, job)
    assert question.answer == "Backend developer, built Unfurl."


def test_undo_lets_the_item_be_kept_again(auth_client, session, engine, user, job):
    # E2
    session_id = save(session, user, job)["session_id"]
    url = f"/practice/{session_id}/items/0/save-answer"
    response = auth_client.post(url, headers=headers(auth_client))
    auth_client.post(
        "/undo/delete", data={"token": toast(response)["undo_token"]}, headers=headers(auth_client)
    )

    with Session(engine) as check:
        assert check.get(PracticeSession, session_id).items[0]["saved_question_id"] is None
    assert auth_client.post(url, headers=headers(auth_client)).status_code == 204


def test_undo_keeps_a_renamed_question(auth_client, session, engine, user, job):
    session_id = save(session, user, job)["session_id"]
    response = auth_client.post(
        f"/practice/{session_id}/items/0/save-answer", headers=headers(auth_client)
    )
    with Session(engine) as change:
        question = change.exec(select(InterviewQuestion)).one()
        question.text = "Introduce yourself."
        change.add(question)
        change.commit()

    auth_client.post(
        "/undo/delete", data={"token": toast(response)["undo_token"]}, headers=headers(auth_client)
    )

    assert [q.text for q in likely(engine, job)] == ["Introduce yourself."]


def test_the_newest_session_can_be_deleted(auth_client, session, user, job):
    session_id = save(session, user, job)["session_id"]

    html = auth_client.get(f"/applications/{job.id}?tab=interview").text

    assert f'hx-delete="/practice/{session_id}"' in html
