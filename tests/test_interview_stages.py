"""Interview stages, the service (UX1-B, D-218): the default stage, names, the limit,
order, delete with Undo and the clean-up of old deleted stages."""

import datetime as dt

import pytest
from fastapi import HTTPException
from sqlmodel import select

from app.models import Application, ApplicationEvent, InterviewStage
from app.models.base import utcnow
from app.services import application_service as apps
from app.services import stage_service
from app.services.auth_service import create_user
from app.services.stage_service import BadOrder, StageProblem


def names(session, user) -> list[str]:
    return [stage.name for stage in stage_service.stages(session, user)]


def card(session, user, stage, company="Acme", position=0, archived=False) -> Application:
    """A card in Interview, put straight into `stage` (the board code comes in step 2)."""
    job = Application(
        user_id=user.id,
        company=company,
        job_title="Analyst",
        status="interview",
        interview_stage_id=stage.id,
        position=position,
        archived=archived,
    )
    session.add(job)
    session.commit()
    session.refresh(job)
    return job


@pytest.fixture
def other(session):
    return create_user(session, email="other@example.com", password="y" * 12, full_name="O")


# --- The default stage ------------------------------------------------------------------


def test_a_new_account_has_one_interview_stage(session, user):
    assert names(session, user) == ["Interview"]


def test_first_stage_makes_one_if_the_user_has_none(session, user):
    for stage in stage_service.stages(session, user):
        session.delete(stage)
    session.commit()

    stage = stage_service.first_stage(session, user)
    session.commit()

    assert stage.name == "Interview"
    assert names(session, user) == ["Interview"]


def test_reading_the_stages_never_writes(session, user):
    for stage in stage_service.stages(session, user):
        session.delete(stage)
    session.commit()

    assert stage_service.stages(session, user) == []
    assert session.exec(select(InterviewStage)).all() == []


# --- Names and the limit ----------------------------------------------------------------


def test_create_adds_a_stage_at_the_right_end(session, user):
    stage_service.create(session, user, "  Technical   interview ")
    stage_service.create(session, user, "Final")

    assert names(session, user) == ["Interview", "Technical interview", "Final"]
    assert [s.position for s in stage_service.stages(session, user)] == [0, 1, 2]


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("", "Enter a name."),
        ("   ", "Enter a name."),
        ("x" * 31, "Use 30 characters or fewer."),
        ("interview", "A stage with this name exists."),
        ("INTERVİEW", "A stage with this name exists."),  # D-067: İ and i are equal
    ],
)
def test_bad_names_are_refused(session, user, name, message):
    with pytest.raises(StageProblem) as problem:
        stage_service.create(session, user, name)

    assert problem.value.message == message
    assert names(session, user) == ["Interview"]


def test_thirty_characters_is_fine(session, user):
    stage_service.create(session, user, "x" * 30)

    assert names(session, user)[-1] == "x" * 30


def test_at_most_eight_stages(session, user):
    for number in range(2, 9):
        stage_service.create(session, user, f"Round {number}")

    with pytest.raises(StageProblem, match="most stages allowed"):
        stage_service.create(session, user, "Round 9")
    assert len(names(session, user)) == 8


def test_names_are_only_compared_with_your_own_stages(session, user, other):
    stage_service.create(session, user, "HR interview")

    stage_service.create(session, other, "HR interview")  # no clash with another user

    assert names(session, other) == ["Interview", "HR interview"]


def test_rename_keeps_its_own_name_and_refuses_another(session, user):
    hr = stage_service.create(session, user, "HR interview")

    stage_service.rename(session, user, hr, "hr INTERVIEW")  # the same stage: fine
    assert names(session, user) == ["Interview", "hr INTERVIEW"]

    with pytest.raises(StageProblem, match="exists"):
        stage_service.rename(session, user, hr, "Interview")


def test_get_owned_is_404_for_another_user_a_deleted_stage_and_bad_ids(session, user, other):
    theirs = stage_service.stages(session, other)[0]
    mine = stage_service.create(session, user, "Final")
    stage_service.delete(session, user, mine, None)

    for value in (theirs.id, mine.id, "abc", 0, -1, 2**31):
        with pytest.raises(HTTPException) as error:
            stage_service.get_owned(session, user, value)
        assert error.value.status_code == 404


# --- Order --------------------------------------------------------------------------------


def test_reorder_follows_the_list(session, user):
    first = stage_service.stages(session, user)[0]
    hr = stage_service.create(session, user, "HR interview")
    final = stage_service.create(session, user, "Final")

    stage_service.reorder(session, user, [final.id, first.id, hr.id])

    assert names(session, user) == ["Final", "Interview", "HR interview"]


def test_reorder_needs_every_live_stage_exactly_once(session, user, other):
    first = stage_service.stages(session, user)[0]
    hr = stage_service.create(session, user, "HR interview")
    theirs = stage_service.stages(session, other)[0]

    for ids in ([first.id], [first.id, hr.id, hr.id], [first.id, theirs.id], []):
        with pytest.raises(BadOrder):
            stage_service.reorder(session, user, ids)
    assert names(session, user) == ["Interview", "HR interview"]


# --- Delete and Undo ----------------------------------------------------------------------


def test_the_last_stage_cant_be_deleted(session, user):
    only = stage_service.stages(session, user)[0]

    with pytest.raises(StageProblem, match="at least one stage"):
        stage_service.delete(session, user, only, None)


def test_delete_moves_every_card_archived_too_to_the_end_of_the_target(session, user):
    first = stage_service.stages(session, user)[0]
    hr = stage_service.create(session, user, "HR interview")
    staying = card(session, user, first, "Staying", position=0)
    moving_a = card(session, user, hr, "Moving A", position=0)
    moving_b = card(session, user, hr, "Moving B", position=1)
    archived = card(session, user, hr, "Archived", archived=True)

    moved, place, target = stage_service.delete(session, user, hr, first)

    assert target.id == first.id and place == 1
    assert sorted(moved) == sorted([moving_a.id, moving_b.id, archived.id])
    for job in (staying, moving_a, moving_b, archived):
        session.refresh(job)
        assert job.interview_stage_id == first.id
        assert job.status == "interview"
    # The target's own cards first, then the moved ones in their order (D-063).
    assert [staying.position, moving_a.position, moving_b.position] == [0, 1, 2]
    assert names(session, user) == ["Interview"]


def test_delete_needs_another_live_stage_of_the_same_user(session, user, other):
    hr = stage_service.create(session, user, "HR interview")
    theirs = stage_service.stages(session, other)[0]

    with pytest.raises(StageProblem):
        stage_service.delete(session, user, hr, theirs)
    with pytest.raises(StageProblem):
        stage_service.delete(session, user, hr, hr)
    assert names(session, user) == ["Interview", "HR interview"]


def test_undo_brings_the_stage_and_its_cards_back(session, user):
    first = stage_service.stages(session, user)[0]
    hr = stage_service.create(session, user, "HR interview")
    stage_service.create(session, user, "Final")
    staying = card(session, user, first, "Staying")
    moving = card(session, user, hr, "Moving")
    moved, place, target = stage_service.delete(session, user, hr, first)

    stage_service.undo_delete(session, user, hr.id, target.id, moved, place)

    assert names(session, user) == ["Interview", "HR interview", "Final"]
    session.refresh(moving)
    session.refresh(staying)
    assert moving.interview_stage_id == hr.id and moving.position == 0
    assert staying.interview_stage_id == first.id and staying.position == 0


def test_undo_leaves_a_card_that_moved_on_meanwhile(session, user):
    first = stage_service.stages(session, user)[0]
    hr = stage_service.create(session, user, "HR interview")
    job = card(session, user, hr)
    moved, place, target = stage_service.delete(session, user, hr, first)
    job.status, job.interview_stage_id = "offer", None  # the user moved it to Offer
    session.add(job)
    session.commit()

    stage_service.undo_delete(session, user, hr.id, target.id, moved, place)

    session.refresh(job)
    assert job.status == "offer" and job.interview_stage_id is None


def test_undo_is_refused_on_a_name_clash_the_limit_or_a_second_time(session, user):
    first = stage_service.stages(session, user)[0]
    hr = stage_service.create(session, user, "HR interview")
    moved, place, target = stage_service.delete(session, user, hr, first)
    clash = stage_service.create(session, user, "hr interview")

    with pytest.raises(StageProblem, match="name exists"):
        stage_service.undo_delete(session, user, hr.id, target.id, moved, place)

    stage_service.rename(session, user, clash, "Round 2")
    for number in range(3, 8):
        stage_service.create(session, user, f"Round {number}")
    assert len(names(session, user)) == 7
    stage_service.create(session, user, "Round 8")
    with pytest.raises(StageProblem, match="most stages"):
        stage_service.undo_delete(session, user, hr.id, target.id, moved, place)

    stage_service.delete(session, user, clash, first)
    stage_service.undo_delete(session, user, hr.id, target.id, moved, place)
    with pytest.raises(StageProblem, match="Nothing to undo"):
        stage_service.undo_delete(session, user, hr.id, target.id, moved, place)


def test_undo_never_touches_another_users_stage(session, user, other):
    theirs_first = stage_service.stages(session, other)[0]
    theirs = stage_service.create(session, other, "HR interview")
    moved, place, target = stage_service.delete(session, other, theirs, theirs_first)

    with pytest.raises(StageProblem, match="Nothing to undo"):
        stage_service.undo_delete(session, user, theirs.id, target.id, moved, place)


def test_old_deleted_stages_are_removed_on_the_next_delete(session, user):
    first = stage_service.stages(session, user)[0]
    old = stage_service.create(session, user, "Old")
    stage_service.delete(session, user, old, first)
    old.deleted_at = utcnow() - stage_service.KEEP_DELETED - dt.timedelta(seconds=1)
    session.add(old)
    session.commit()
    recent = stage_service.create(session, user, "Recent")

    stage_service.delete(session, user, recent, first)

    remaining = {stage.name for stage in session.exec(select(InterviewStage))}
    assert "Old" not in remaining
    assert "Recent" in remaining  # still within its Undo time


# --- The board: moving cards between stages (step 2) ----------------------------------------


def job(session, user, company="Acme", status="saved", **fields):
    return apps.create(session, user, company=company, job_title="Analyst", status=status, **fields)


def two_stages(session, user):
    first = stage_service.stages(session, user)[0]
    technical = stage_service.create(session, user, "Technical interview")
    return first, technical


def events(session, application) -> list[str]:
    rows = session.exec(
        select(ApplicationEvent).where(ApplicationEvent.application_id == application.id)
    )
    return [event.type for event in rows]


def test_into_interview_without_a_stage_goes_to_the_leftmost(session, user):
    first, _ = two_stages(session, user)
    card_ = job(session, user)

    apps.move(session, user, card_, "interview")

    assert card_.status == "interview" and card_.interview_stage_id == first.id


def test_into_a_named_stage(session, user):
    _, technical = two_stages(session, user)
    card_ = job(session, user, status="applied")

    event = apps.move(session, user, card_, "interview", stage_id=technical.id)

    assert event.type == "status_changed"
    assert card_.interview_stage_id == technical.id


def test_between_stages_the_status_stays_and_a_stage_event_is_written(session, user):
    first, technical = two_stages(session, user)
    card_ = job(session, user, status="interview")
    applied_at, activity = card_.applied_at, card_.last_activity_at

    event = apps.move(session, user, card_, "interview", stage_id=technical.id)

    assert event.type == "stage_changed" and event.message == "Technical interview"
    assert card_.status == "interview" and card_.interview_stage_id == technical.id
    assert card_.applied_at == applied_at
    assert card_.last_activity_at >= activity
    assert events(session, card_) == ["created", "stage_changed"]  # no status_changed


def test_between_stages_no_document_is_locked_again(session, user, monkeypatch):
    first, technical = two_stages(session, user)
    card_ = job(session, user, status="interview")
    calls = []
    monkeypatch.setattr(apps, "lock_sent_documents", lambda *args: calls.append(args))

    apps.move(session, user, card_, "interview", stage_id=technical.id)

    assert calls == []


def test_leaving_interview_clears_the_stage(session, user):
    _, technical = two_stages(session, user)
    card_ = job(session, user, status="interview", stage_id=technical.id)

    apps.move(session, user, card_, "offer")

    assert card_.interview_stage_id is None


def test_positions_are_numbered_per_stage(session, user):
    first, technical = two_stages(session, user)
    a = job(session, user, "A", status="interview")
    b = job(session, user, "B", status="interview")
    c = job(session, user, "C", status="interview", stage_id=technical.id)

    apps.move(session, user, b, "interview", stage_id=technical.id, after_id=c.id)

    assert [x.id for x in apps.column_of(session, user, "interview", first.id)] == [a.id]
    assert [x.id for x in apps.column_of(session, user, "interview", technical.id)] == [c.id, b.id]
    for x in (a, b, c):
        session.refresh(x)
    assert (a.position, c.position, b.position) == (0, 0, 1)


def test_a_dead_or_foreign_stage_is_refused(session, user, other):
    first, technical = two_stages(session, user)
    theirs = stage_service.stages(session, other)[0]
    card_ = job(session, user)
    stage_service.delete(session, user, technical, first)

    for bad in (technical.id, theirs.id, 0, 2**31):
        with pytest.raises(apps.BadColumn):
            apps.move(session, user, card_, "interview", stage_id=bad)
        with pytest.raises(apps.BadColumn):
            job(session, user, "New", status="interview", stage_id=bad)
    session.refresh(card_)
    assert card_.status == "saved"


def test_archive_and_restore_keep_the_stage(session, user):
    _, technical = two_stages(session, user)
    card_ = job(session, user, status="interview", stage_id=technical.id)

    apps.archive(session, user, card_)
    assert card_.interview_stage_id == technical.id
    apps.restore(session, user, card_)
    assert card_.interview_stage_id == technical.id and card_.position == 0


def undo_last(session, user, card_, before):
    """What the router does: note before, act, note after, then Undo with the change."""
    after = apps.note(session, user, card_)
    fields = apps.changes(before, after)
    newest = apps.newest_event_id(session, card_)
    made = apps.made_since(session, user, card_, before)
    return fields, newest, made["events"]


def test_undo_takes_a_card_back_to_its_stage_and_place(session, user):
    first, technical = two_stages(session, user)
    a = job(session, user, "A", status="interview")
    b = job(session, user, "B", status="interview")  # top: B, A
    before = apps.note(session, user, b)
    apps.move(session, user, b, "interview", stage_id=technical.id)
    fields, newest, event_ids = undo_last(session, user, b, before)
    assert "index" in fields  # the stage changed, so the place is kept for Undo

    apps.undo_change(session, user, b.id, event_ids, newest, fields)

    session.refresh(a)
    session.refresh(b)
    assert b.interview_stage_id == first.id
    assert [x.id for x in apps.column_of(session, user, "interview", first.id)] == [b.id, a.id]
    assert (b.position, a.position) == (0, 1)
    assert apps.column_of(session, user, "interview", technical.id) == []


def test_undo_into_a_deleted_stage_goes_to_the_leftmost(session, user):
    first, technical = two_stages(session, user)
    final = stage_service.create(session, user, "Final")
    card_ = job(session, user, status="interview", stage_id=technical.id)
    before = apps.note(session, user, card_)
    apps.move(session, user, card_, "offer")
    fields, newest, event_ids = undo_last(session, user, card_, before)
    stage_service.delete(session, user, technical, final)

    apps.undo_change(session, user, card_.id, event_ids, newest, fields)

    session.refresh(card_)
    assert card_.status == "interview" and card_.interview_stage_id == first.id
