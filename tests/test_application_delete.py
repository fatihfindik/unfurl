"""Deleting an application (SPEC §12 UX2-B, D-226): a deleted job is hidden at once
everywhere it is shown, while the paths that keep links whole for its Undo still
see it."""

import datetime as dt
import json

import pytest
from fastapi import HTTPException

from app import mcp_server
from app.models import Application, Notification
from app.models.base import utcnow
from app.services import application_service as apps
from app.services import canva_service, notification_service, stage_service, trash_service
from app.services import document_service as docs
from tests.helpers import csrf_token, log_in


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


# --- Delete and Undo (the service) --------------------------------------------------------------


def saved_column(session, user):
    return [card.company for card in apps.column_of(session, user, "saved")]


def test_delete_closes_the_gap_and_undo_puts_it_back_in_place(session, user):
    for name in ("C", "B", "A"):  # new cards go on top: A, B, C
        apps.create(session, user, company=name, job_title="PM")
    middle = next(c for c in apps.column_of(session, user, "saved") if c.company == "B")

    index, stamp = apps.delete_application(session, user, middle)

    assert index == 1 and saved_column(session, user) == ["A", "C"]
    assert [c.position for c in apps.column_of(session, user, "saved")] == [0, 1]

    apps.undo_delete_application(session, user, middle.id, index, stamp)

    assert saved_column(session, user) == ["A", "B", "C"]
    assert [c.position for c in apps.column_of(session, user, "saved")] == [0, 1, 2]


def test_an_archived_job_comes_back_archived(session, user, job):
    apps.archive(session, user, job)

    index, stamp = apps.delete_application(session, user, job)
    back = apps.undo_delete_application(session, user, job.id, index, stamp)

    assert index is None and back.archived and back.deleted_at is None
    assert apps.archived_count(session, user) == 1


def test_a_second_undo_has_nothing_to_undo(session, user, job):
    index, stamp = apps.delete_application(session, user, job)
    apps.undo_delete_application(session, user, job.id, index, stamp)

    with pytest.raises(apps.NothingToUndo):
        apps.undo_delete_application(session, user, job.id, index, stamp)


def test_an_older_delete_token_does_not_undo_a_newer_delete(session, user, job):
    index, old_stamp = apps.delete_application(session, user, job)
    apps.undo_delete_application(session, user, job.id, index, old_stamp)
    apps.delete_application(session, user, job)

    with pytest.raises(apps.NothingToUndo):
        apps.undo_delete_application(session, user, job.id, index, old_stamp)


def test_another_users_job_can_not_be_undeleted(session, user, job):
    from app.services.auth_service import create_user

    other = create_user(session, email="other@example.com", password="x" * 12, full_name="O")
    index, stamp = apps.delete_application(session, user, job)

    with pytest.raises(apps.NothingToUndo):
        apps.undo_delete_application(session, other, job.id, index, stamp)
    session.refresh(job)
    assert job.deleted_at is not None


def test_undo_goes_to_the_first_stage_when_its_stage_is_gone(session, user):
    first = stage_service.first_stage(session, user)
    second = stage_service.create(session, user, "Final")
    card = apps.create(
        session, user, company="Stage Co", job_title="PM", status="interview", stage_id=second.id
    )
    index, stamp = apps.delete_application(session, user, card)
    second.deleted_at = utcnow()  # hidden some other way than a stage delete
    session.add(second)
    session.commit()

    back = apps.undo_delete_application(session, user, card.id, index, stamp)

    assert back.interview_stage_id == first.id


# --- Gone for real -------------------------------------------------------------------------------


def make_old(session, job):
    job.deleted_at = utcnow() - trash_service.KEEP - dt.timedelta(seconds=5)
    session.add(job)
    session.commit()


def test_purge_deletes_the_job_with_what_belongs_to_it_but_keeps_its_cv(session, user, job):
    from app.models import ApplicationEvent, CVDocument
    from app.models.interview import InterviewQuestion
    from app.services import interview_prep_service as prep

    docs.create_cv(session, user, "Master", "en", "classic")
    cv = docs.create_cv(session, user, "Kranich CV", "en", "classic")
    apps.link_cv(session, user, job, cv)
    prep.add(session, user, job, "likely", "general", "Why us?")
    session.add(
        Notification(
            user_id=user.id,
            application_id=job.id,
            type="follow_up",
            title="t",
            body="b",
            link_url="/",
            dedupe_key="k2",
        )
    )
    session.commit()
    job_id, cv_id = job.id, cv.id
    apps.delete_application(session, user, job)
    make_old(session, job)

    trash_service.purge_applications(session)  # the job is still loaded in this session
    session.commit()
    session.expire_all()

    assert session.get(Application, job_id) is None
    assert (
        session.exec(
            apps.select(ApplicationEvent).where(ApplicationEvent.application_id == job_id)
        ).all()
        == []
    )
    assert (
        session.exec(
            apps.select(InterviewQuestion).where(InterviewQuestion.application_id == job_id)
        ).all()
        == []
    )
    assert (
        session.exec(apps.select(Notification).where(Notification.application_id == job_id)).all()
        == []
    )
    kept = session.get(CVDocument, cv_id)
    assert kept is not None and kept.application_id is None


def test_purge_leaves_recent_deletes_and_live_jobs(session, user, job):
    other = apps.create(session, user, company="Other Co", job_title="PM")
    apps.delete_application(session, user, job)

    trash_service.purge_applications(session)
    session.commit()

    assert session.get(Application, job.id) is not None
    assert session.get(Application, other.id) is not None


def test_undo_after_the_purge_has_nothing_to_undo(session, user, job):
    index, stamp = apps.delete_application(session, user, job)
    job_id = job.id
    make_old(session, job)
    trash_service.purge_applications(session)
    session.commit()

    with pytest.raises(apps.NothingToUndo):
        apps.undo_delete_application(session, user, job_id, index, stamp)


def test_the_scheduler_job_purges(engine, session, user, job):
    from app import scheduler

    apps.delete_application(session, user, job)
    make_old(session, job)
    job_id = job.id

    scheduler.purge_deleted(engine)

    session.expire_all()
    assert session.get(Application, job_id) is None


# --- The endpoints -------------------------------------------------------------------------------


def post(client, url, data=None):
    return client.post(url, data=data or {}, headers={"X-CSRF-Token": csrf_token(client)})


def test_delete_from_the_board_gives_a_toast_with_undo(auth_client, session, user, job):
    response = post(auth_client, f"/applications/{job.id}/delete")

    assert response.status_code == 204
    events = json.loads(response.headers["HX-Trigger"])
    assert events["toast"]["message"] == "Deleted Kranich Health."
    assert events["toast"]["undo_url"] == "/applications/delete/undo"
    assert events["applications-changed"] is True
    session.refresh(job)
    assert job.deleted_at is not None

    undo = post(auth_client, "/applications/delete/undo", {"token": events["toast"]["undo_token"]})

    assert json.loads(undo.headers["HX-Trigger"])["toast"]["message"] == "Undone."
    session.refresh(job)
    assert job.deleted_at is None


def test_delete_from_the_detail_page_opens_the_board_with_the_toast(auth_client, session, job):
    response = post(auth_client, f"/applications/{job.id}/delete", {"from": "detail"})

    assert response.status_code == 204 and response.headers["HX-Redirect"] == "/"
    board = auth_client.get("/").text
    assert "Deleted Kranich Health." in board and "/applications/delete/undo" in board


def test_a_bad_or_foreign_undo_token_has_nothing_to_undo(auth_client, session, user, job):
    from app.services import undo_service

    index, stamp = apps.delete_application(session, user, job)
    stage_token = undo_service.make_stage_token(user, 1, 2, [job.id], 0, stamp)

    for token in ("", "nonsense", stage_token):
        response = post(auth_client, "/applications/delete/undo", {"token": token})
        assert json.loads(response.headers["HX-Trigger"])["toast"]["message"] == "Nothing to undo."
    session.refresh(job)
    assert job.deleted_at is not None


def test_another_users_job_is_a_404_and_stays(client, session, user, job):
    from app.services.auth_service import create_user

    create_user(session, email="other@example.com", password="y" * 12, full_name="O")
    log_in(client, "other@example.com", "y" * 12)

    response = post(client, f"/applications/{job.id}/delete")

    assert response.status_code == 404
    session.refresh(job)
    assert job.deleted_at is None


def test_delete_without_the_csrf_token_is_refused(auth_client, session, job):
    response = auth_client.post(f"/applications/{job.id}/delete")

    assert response.status_code == 403
    session.refresh(job)
    assert job.deleted_at is None


def test_an_older_archive_undo_of_a_deleted_job_has_nothing_to_undo(auth_client, session, job):
    archived = post(auth_client, f"/applications/{job.id}/archive")
    archive_token = json.loads(archived.headers["HX-Trigger"])["toast"]["undo_token"]
    post(auth_client, f"/applications/{job.id}/delete")

    undo = post(auth_client, "/applications/undo", {"token": archive_token})

    assert undo.status_code == 204
    assert json.loads(undo.headers["HX-Trigger"])["toast"]["message"] == "Nothing to undo."
    session.refresh(job)
    assert job.deleted_at is not None and job.archived


# --- The buttons ---------------------------------------------------------------------------------


def test_every_place_has_a_delete_button(auth_client, session, user, job):
    delete = f'hx-post="/applications/{job.id}/delete"'
    hidden = '<span class="sr-only">Delete Kranich Health</span>'

    board = auth_client.get("/").text
    listing = auth_client.get("/?view=list").text
    panel = auth_client.get(f"/applications/{job.id}/peek").text
    detail = auth_client.get(f"/applications/{job.id}").text

    for html in (board, listing, panel, detail):
        assert delete in html and hidden in html and 'data-tooltip="Delete"' in html
    assert "data-peek-leaving" in panel.split(delete)[0].rsplit("<button", 1)[1]
    assert """hx-vals='{"from": "detail"}'""" in detail


def test_an_archived_card_has_restore_and_delete(auth_client, session, user, job):
    apps.archive(session, user, job)

    board = auth_client.get("/?archived=1").text

    assert f'hx-post="/applications/{job.id}/restore"' in board
    assert f'hx-post="/applications/{job.id}/delete"' in board


def test_logged_out_delete_goes_to_login(client, session, job):
    response = client.post(
        f"/applications/{job.id}/delete",
        headers={"X-CSRF-Token": csrf_token(client)},
        follow_redirects=False,
    )

    assert response.status_code in (303, 401) or "/login" in response.headers.get("location", "")
    session.refresh(job)
    assert job.deleted_at is None


@pytest.mark.parametrize("odd_id", ["0", "-1", "abc", "99999999999"])
def test_odd_ids_are_a_404(auth_client, odd_id):
    assert post(auth_client, f"/applications/{odd_id}/delete").status_code == 404


def test_purge_keeps_locked_documents_as_they_were(session, user, job):
    # Security review UX2-B, L4: a sent CV stays locked with its content; only its job
    # link is cleared, and the record of what was sent (ApplicationDocument) goes.
    from app.models import ApplicationDocument, CVDocument

    docs.create_cv(session, user, "Master", "en", "classic")
    cv = docs.create_cv(session, user, "Kranich CV", "en", "classic")
    apps.link_cv(session, user, job, cv)
    apps.set_status(session, user, job, "applied")  # locks the linked CV
    session.refresh(cv)
    assert cv.is_locked
    cv_id, content, locked_at, job_id = cv.id, cv.content, cv.locked_at, job.id
    apps.delete_application(session, user, job)
    make_old(session, job)

    trash_service.purge_applications(session)
    session.commit()
    session.expire_all()

    kept = session.get(CVDocument, cv_id)
    assert kept.is_locked and kept.content == content and kept.locked_at == locked_at
    assert kept.application_id is None
    sent = apps.select(ApplicationDocument).where(ApplicationDocument.application_id == job_id)
    assert session.exec(sent).all() == []


def test_a_failing_purge_does_not_break_the_caller(session, user, job, monkeypatch, caplog):
    apps.delete_application(session, user, job)
    make_old(session, job)

    def broken(*args, **kwargs):
        raise RuntimeError("lock timeout")

    real_exec = session.exec
    monkeypatch.setattr(
        session,
        "exec",
        lambda statement, *a, **k: (
            broken()
            if "DELETE FROM application" in str(statement)
            else real_exec(statement, *a, **k)
        ),
    )

    trash_service.purge_applications(session)  # does not raise

    assert "Purging deleted applications failed" in caplog.text
