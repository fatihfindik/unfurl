"""Deleting an application (SPEC §12 UX2-B, D-226): a deleted job is hidden at once
everywhere it is shown, while the paths that keep links whole for its Undo still
see it."""

import pytest
from fastapi import HTTPException

from app import mcp_server
from app.models import Application, Notification
from app.models.base import utcnow
from app.services import application_service as apps
from app.services import canva_service, notification_service, stage_service, trash_service
from app.services import document_service as docs


@pytest.fixture
def job(session, user) -> Application:
    return apps.create(
        session,
        user,
        company="Kranich Health",
        job_title="Senior PM",
        job_url="https://example.com/jobs/1",
    )


def soft_delete(session, job: Application) -> None:
    # What the delete does to the row (the service comes in the next step).
    job.deleted_at = utcnow()
    session.add(job)
    session.commit()


# --- Hidden where jobs are shown ----------------------------------------------------------------


def test_a_deleted_job_is_hidden_everywhere_it_is_shown(auth_client, session, user, job):
    other = apps.create(session, user, company="Other Co", job_title="PM")
    archived = apps.create(session, user, company="Old Co", job_title="PM")
    apps.archive(session, user, archived)
    session.add(
        Notification(
            user_id=user.id,
            application_id=job.id,
            type="follow_up",
            title="Follow up with Kranich Health",
            body="b",
            link_url=f"/applications/{job.id}",
            dedupe_key="k1",
        )
    )
    session.commit()
    soft_delete(session, job)
    soft_delete(session, archived)

    board = apps.board(session, user)
    assert [card.id for card in board["saved"]] == [other.id]
    assert apps.counts(session, user)["saved"] == 1
    assert apps.archived_count(session, user) == 0
    assert apps.has_any(session, user)  # Other Co is still there
    assert apps.find_by_url(session, user, "https://example.com/jobs/1") is None
    assert apps.find_same_job(session, user, "Kranich Health", "Senior PM") == []
    assert all(
        item.application.id != job.id for item in apps.needs_attention(session, user, utcnow())
    )
    with pytest.raises(HTTPException):
        apps.get_owned_application(session, user, job.id)

    assert notification_service.unread_count(session, user) == 0
    assert notification_service.latest(session, user) == []

    assert job.id not in {a.id for a in canva_service.applications_to_pick(session, user)}
    assert canva_service.owned_application(session, user, job.id) is None

    listed = mcp_server.list_applications(session, user, include_archived=True)
    assert "Kranich Health" not in str(listed) and "Old Co" not in str(listed)
    with pytest.raises(mcp_server.Failed):
        mcp_server.get_application(session, user, job.id)

    assert "Kranich Health" not in auth_client.get("/").text
    assert "Kranich Health" not in auth_client.get("/?view=list").text
    assert auth_client.get(f"/applications/{job.id}").status_code == 404
    assert auth_client.get(f"/applications/{job.id}/peek").status_code == 404


def test_the_same_link_can_be_saved_again(session, user, job):
    soft_delete(session, job)

    again = apps.create(
        session,
        user,
        company="Kranich Health",
        job_title="PM",
        job_url="https://example.com/jobs/1",
    )

    assert apps.find_by_url(session, user, "https://example.com/jobs/1").id == again.id


def test_a_deleted_cv_copy_does_not_name_its_deleted_job(auth_client, session, user, job):
    docs.create_cv(session, user, "Master", "en", "classic")  # the first one is the master
    cv = docs.create_cv(session, user, "Kranich CV", "en", "classic")
    apps.link_cv(session, user, job, cv)
    soft_delete(session, job)

    page = auth_client.get(f"/cvs/{cv.id}")

    assert page.status_code == 200
    assert f'href="/applications/{job.id}"' not in page.text


# --- Links stay whole for the Undo -------------------------------------------------------------


def test_a_cv_deleted_and_restored_meanwhile_keeps_its_job(session, user, job):
    # Delete the job, then its CV, then take both back: the link is still there.
    docs.create_cv(session, user, "Master", "en", "classic")  # the first one is the master
    cv = docs.create_cv(session, user, "Kranich CV", "en", "classic")
    apps.link_cv(session, user, job, cv)
    soft_delete(session, job)

    copy_id = docs.delete_cv(session, cv, user)
    item = trash_service.take(session, user, copy_id)
    restored = docs.restore_cv(session, user, item.payload)
    session.commit()

    assert restored.application_id == job.id


def test_a_stage_delete_moves_deleted_cards_but_does_not_count_them(auth_client, session, user):
    first = stage_service.first_stage(session, user)
    second = stage_service.create(session, user, "Final")
    live = apps.create(
        session, user, company="Live Co", job_title="PM", status="interview", stage_id=second.id
    )
    gone = apps.create(
        session, user, company="Gone Co", job_title="PM", status="interview", stage_id=second.id
    )
    soft_delete(session, gone)

    stage_service.delete(session, user, second, first)
    session.refresh(gone)
    session.refresh(live)

    assert gone.interview_stage_id == first.id  # its Undo won't land in a hidden column
    assert live.position == 0


def test_deleted_jobs_count_toward_the_limit_until_they_are_gone(session, user, job, monkeypatch):
    monkeypatch.setattr(apps, "MAX_APPLICATIONS_PER_USER", 1)
    soft_delete(session, job)

    with pytest.raises(apps.TooManyApplications):
        apps.create(session, user, company="New Co", job_title="PM")
