"""Interview stage endpoints (UX1-B, D-218): authorization and error cases that
test_interview_stages.py and test_interview_stages_board.py don't cover: logged out,
no CSRF token, odd ids, targets and Undo tokens that aren't the user's own, names made
of whitespace or control characters, and rate limits."""

import json

import pytest
from itsdangerous import URLSafeTimedSerializer

from app.config import get_settings
from app.services import application_service as apps
from app.services import stage_service, undo_service
from app.services.auth_service import create_user
from tests.helpers import csrf_token


def send(client, method, url, **data):
    return client.request(
        method,
        url,
        data=data,
        headers={"HX-Request": "true", "X-CSRF-Token": csrf_token(client)},
    )


def trigger(response) -> dict:
    return json.loads(response.headers["HX-Trigger"])


def toast(response) -> str:
    return trigger(response)["toast"]["message"]


def job(session, user, company, status="saved", **fields):
    return apps.create(session, user, company=company, job_title="Analyst", status=status, **fields)


def names(session, user) -> list[str]:
    return [stage.name for stage in stage_service.stages(session, user)]


@pytest.fixture
def stages(session, user):
    first = stage_service.stages(session, user)[0]
    technical = stage_service.create(session, user, "Technical interview")
    return first, technical


@pytest.fixture
def other(session):
    return create_user(session, email="other@example.com", password="y" * 12, full_name="O")


def stage_token(data: dict, salt: str = "undo-stage") -> str:
    """A token signed with the app's key: what only the server could make. Used to
    check that read_stage_token still checks every field (defence in depth)."""
    secret = get_settings().secret_key.get_secret_value()
    return URLSafeTimedSerializer(secret, salt=salt).dumps(data)


def write_requests(stage_id: int) -> list[tuple[str, str, dict]]:
    """Every POST of the stage endpoints, with a harmless body."""
    return [
        ("POST", "/applications/stages", {"name": "Final round"}),
        ("POST", "/applications/stages/order", {"ids": str(stage_id)}),
        ("POST", f"/applications/stages/{stage_id}/rename", {"name": "Renamed"}),
        ("POST", f"/applications/stages/{stage_id}/delete", {}),
        ("POST", "/applications/stages/undo", {"token": "x"}),
    ]


# --- Logged out and CSRF --------------------------------------------------------------------


def test_logged_out_visitors_cannot_change_stages(client, session, user, stages):
    first, technical = stages

    for method, url, data in write_requests(technical.id):
        response = send(client, method, url, **data)
        assert response.headers.get("HX-Redirect", "").startswith("/login"), url
    assert names(session, user) == ["Interview", "Technical interview"]


def test_logged_out_visitors_get_no_delete_confirmation(client, session, user, stages):
    _, technical = stages

    response = client.get(f"/applications/stages/{technical.id}/delete", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")
    assert "Technical interview" not in response.text


def test_without_the_csrf_token_nothing_changes(auth_client, session, user, stages):
    _, technical = stages

    for method, url, data in write_requests(technical.id):
        response = auth_client.request(method, url, data=data, headers={"HX-Request": "true"})
        assert response.status_code == 403, url
    # A wrong token is the same as none.
    response = auth_client.post(
        f"/applications/stages/{technical.id}/rename",
        data={"name": "Renamed"},
        headers={"HX-Request": "true", "X-CSRF-Token": "not-the-token"},
    )
    assert response.status_code == 403
    assert names(session, user) == ["Interview", "Technical interview"]


# --- Odd ids in the path ----------------------------------------------------------------


@pytest.mark.parametrize("bad_id", ["abc", "0", "-1", str(2**31), str(2**70), "1.5", "%20"])
def test_odd_stage_ids_are_not_found(auth_client, session, user, stages, bad_id):
    assert auth_client.get(f"/applications/stages/{bad_id}/delete").status_code == 404
    for url, data in (
        (f"/applications/stages/{bad_id}/rename", {"name": "Renamed"}),
        (f"/applications/stages/{bad_id}/delete", {}),
    ):
        assert send(auth_client, "POST", url, **data).status_code == 404, url
    assert names(session, user) == ["Interview", "Technical interview"]


def test_a_deleted_stage_is_not_found(auth_client, session, user, stages):
    first, technical = stages
    stage_service.delete(session, user, technical, first)

    assert auth_client.get(f"/applications/stages/{technical.id}/delete").status_code == 404
    assert (
        send(
            auth_client, "POST", f"/applications/stages/{technical.id}/rename", name="Back"
        ).status_code
        == 404
    )
    assert send(auth_client, "POST", f"/applications/stages/{technical.id}/delete").status_code == (
        404
    )
    session.refresh(technical)
    assert technical.name == "Technical interview" and technical.deleted_at is not None


# --- The delete target ------------------------------------------------------------------


def test_another_users_stage_as_target_is_404_and_nothing_moves(
    auth_client, session, user, other, stages
):
    _, technical = stages
    theirs = stage_service.stages(session, other)[0]
    card = job(session, user, "Acme", status="interview", stage_id=technical.id)

    response = send(
        auth_client, "POST", f"/applications/stages/{technical.id}/delete", target=str(theirs.id)
    )

    assert response.status_code == 404
    session.refresh(technical)
    session.refresh(card)
    assert technical.deleted_at is None and card.interview_stage_id == technical.id


@pytest.mark.parametrize("target", ["abc", "-1", "0", str(2**70)])
def test_an_odd_target_is_404(auth_client, session, user, stages, target):
    _, technical = stages

    response = send(
        auth_client, "POST", f"/applications/stages/{technical.id}/delete", target=target
    )

    assert response.status_code == 404
    assert names(session, user) == ["Interview", "Technical interview"]


def test_a_deleted_stage_as_target_is_404(auth_client, session, user, stages):
    first, technical = stages
    gone = stage_service.create(session, user, "Gone")
    stage_service.delete(session, user, gone, first)
    card = job(session, user, "Acme", status="interview", stage_id=technical.id)

    response = send(
        auth_client, "POST", f"/applications/stages/{technical.id}/delete", target=str(gone.id)
    )

    assert response.status_code == 404
    session.refresh(card)
    assert card.interview_stage_id == technical.id
    assert names(session, user) == ["Interview", "Technical interview"]


def test_the_stage_itself_as_target_is_refused(auth_client, session, user, stages):
    _, technical = stages
    card = job(session, user, "Acme", status="interview", stage_id=technical.id)

    response = send(
        auth_client,
        "POST",
        f"/applications/stages/{technical.id}/delete",
        target=str(technical.id),
    )

    assert response.status_code == 204
    events = trigger(response)
    assert events["toast"]["message"] == "Choose another stage for its jobs."
    assert not events["toast"].get("undo_token")
    session.refresh(technical)
    session.refresh(card)
    assert technical.deleted_at is None and card.interview_stage_id == technical.id


def test_deleting_the_last_stage_by_post_is_refused(auth_client, session, user):
    only = stage_service.stages(session, user)[0]
    card = job(session, user, "Acme", status="interview")

    response = send(auth_client, "POST", f"/applications/stages/{only.id}/delete")

    assert response.status_code == 204
    assert toast(response) == "Interview keeps at least one stage."
    session.refresh(card)
    assert names(session, user) == ["Interview"] and card.interview_stage_id == only.id


# --- Undo tokens ------------------------------------------------------------------------


def deleted_with_token(client, session, user, stages):
    """Delete the Technical stage (with one card) through the app; return the card and
    the Undo token from the toast."""
    first, technical = stages
    card = job(session, user, "Acme", status="interview", stage_id=technical.id)
    response = send(
        client, "POST", f"/applications/stages/{technical.id}/delete", target=str(first.id)
    )
    return card, trigger(response)["toast"]["undo_token"]


def test_another_users_stage_token_is_nothing_to_undo(auth_client, session, user, other):
    first = stage_service.stages(session, other)[0]
    theirs = stage_service.create(session, other, "Their round")
    card = job(session, other, "Acme", status="interview", stage_id=theirs.id)
    moved, place, _ = stage_service.delete(session, other, theirs, first)
    stamp = stage_service.deleted_stamp(theirs)
    token = undo_service.make_stage_token(other, theirs.id, first.id, moved, place, stamp)

    response = send(auth_client, "POST", "/applications/stages/undo", token=token)

    assert toast(response) == "Nothing to undo."
    session.refresh(theirs)
    session.refresh(card)
    assert theirs.deleted_at is not None and card.interview_stage_id == first.id


def test_a_tampered_stage_token_is_nothing_to_undo(auth_client, session, user, stages):
    first, technical = stages
    card, token = deleted_with_token(auth_client, session, user, stages)
    # Change the payload and keep the old timestamp and signature. Split from the right:
    # a compressed payload starts with "." itself, so the first part can be empty.
    payload, stamp, signature = token.rsplit(".", 2)
    tampered = payload[:-1] + ("A" if payload[-1] != "A" else "B") + "." + stamp + "." + signature

    response = send(auth_client, "POST", "/applications/stages/undo", token=tampered)

    assert toast(response) == "Nothing to undo."
    session.refresh(technical)
    assert technical.deleted_at is not None


def test_an_expired_stage_token_is_nothing_to_undo(auth_client, session, user, stages, monkeypatch):
    _, technical = stages
    _, token = deleted_with_token(auth_client, session, user, stages)
    # Any age is past a negative max age: the token reads as too old.
    monkeypatch.setattr(undo_service, "UNDO_SECONDS", -1)

    response = send(auth_client, "POST", "/applications/stages/undo", token=token)

    assert toast(response) == "Nothing to undo."
    session.refresh(technical)
    assert technical.deleted_at is not None


def test_a_very_long_token_is_nothing_to_undo(auth_client):
    response = send(auth_client, "POST", "/applications/stages/undo", token="a" * 5000)

    assert toast(response) == "Nothing to undo."


@pytest.mark.parametrize("salt", ["undo", "undo-delete", "undo-learning"])
def test_tokens_of_other_undo_kinds_are_nothing_to_undo(auth_client, session, user, stages, salt):
    first, technical = stages
    moved, place, _ = stage_service.delete(session, user, technical, first)
    # The same fields, signed for another Undo: the salt keeps them apart.
    data = {"u": user.id, "s": technical.id, "t": first.id, "c": moved, "p": place}

    response = send(auth_client, "POST", "/applications/stages/undo", token=stage_token(data, salt))

    assert toast(response) == "Nothing to undo."
    session.refresh(technical)
    assert technical.deleted_at is not None


def test_a_move_token_is_nothing_to_undo_here(auth_client, session, user, stages):
    first, technical = stages
    card = job(session, user, "Acme", status="interview")
    moved = send(
        auth_client, "PATCH", f"/applications/{card.id}/move", column=f"interview-{technical.id}"
    )

    response = send(
        auth_client,
        "POST",
        "/applications/stages/undo",
        token=trigger(moved)["toast"]["undo_token"],
    )

    assert toast(response) == "Nothing to undo."
    session.refresh(card)
    assert card.interview_stage_id == technical.id


def test_a_stage_token_does_nothing_at_the_other_undo_urls(auth_client, session, user, stages):
    _, technical = stages
    card, token = deleted_with_token(auth_client, session, user, stages)

    for url in ("/applications/undo", "/undo/delete"):
        response = send(auth_client, "POST", url, token=token)
        assert response.status_code in (204, 200, 409, 404), url
    session.refresh(technical)
    session.refresh(card)
    assert technical.deleted_at is not None and card.interview_stage_id != technical.id


@pytest.mark.parametrize(
    "change",
    [
        {"s": "1"},  # not a number
        {"s": 0},
        {"s": 2**31},
        {"t": -1},
        {"p": -1},
        {"p": 100},
        {"p": True},  # a bool is an int in Python
        {"c": "1,2"},
        {"c": [0]},
        {"c": [True]},
        {"u": None},
    ],
)
def test_signed_tokens_with_odd_fields_are_nothing_to_undo(
    auth_client, session, user, stages, change
):
    first, technical = stages
    moved, place, _ = stage_service.delete(session, user, technical, first)
    data = {"u": user.id, "s": technical.id, "t": first.id, "c": moved, "p": place} | change

    response = send(auth_client, "POST", "/applications/stages/undo", token=stage_token(data))

    assert toast(response) == "Nothing to undo."
    session.refresh(technical)
    assert technical.deleted_at is not None


def test_a_signed_token_never_brings_back_another_users_stage_or_cards(
    auth_client, session, user, other
):
    # Even a token with my user id can only act on my own rows (every query filters
    # by user_id): their deleted stage and their card stay where they are.
    first = stage_service.stages(session, other)[0]
    theirs = stage_service.create(session, other, "Their round")
    card = job(session, other, "Acme", status="interview", stage_id=theirs.id)
    moved, place, _ = stage_service.delete(session, other, theirs, first)
    data = {"u": user.id, "s": theirs.id, "t": first.id, "c": moved, "p": place}

    response = send(auth_client, "POST", "/applications/stages/undo", token=stage_token(data))

    assert toast(response) == "Nothing to undo."
    session.refresh(theirs)
    session.refresh(card)
    assert theirs.deleted_at is not None and card.interview_stage_id == first.id


def test_undo_with_another_users_card_ids_leaves_those_cards(auth_client, session, user, other):
    mine_first = stage_service.stages(session, user)[0]
    mine = stage_service.create(session, user, "Mine")
    their_card = job(session, other, "Theirs", status="interview")
    their_stage = their_card.interview_stage_id
    moved, place, _ = stage_service.delete(session, user, mine, mine_first)
    stamp = stage_service.deleted_stamp(mine)
    data = {"u": user.id, "s": mine.id, "t": their_stage, "c": [their_card.id], "p": place}
    data["d"] = stamp

    response = send(auth_client, "POST", "/applications/stages/undo", token=stage_token(data))

    assert toast(response) == "Undone."  # my stage comes back…
    session.refresh(their_card)
    assert their_card.interview_stage_id == their_stage  # …their card does not move
    assert names(session, user) == ["Interview", "Mine"]


# --- Names ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "\t\n\r",
        "\x0b\x0c",
        "\x1c\x1d\x1e\x1f",  # separators: str.split() counts them as whitespace
        "  ",  # no-break space, em space
        "  ",  # line and paragraph separators
    ],
)
def test_whitespace_only_names_are_refused(auth_client, session, user, stages, name):
    _, technical = stages

    added = send(auth_client, "POST", "/applications/stages", name=name)
    renamed = send(auth_client, "POST", f"/applications/stages/{technical.id}/rename", name=name)

    assert "Enter a name." in added.text
    assert toast(renamed) == "Enter a name."
    assert names(session, user) == ["Interview", "Technical interview"]


# Control characters that are not whitespace (NUL, BEL, DEL, ESC) are removed from a
# name, so a name of only those is empty (found by test-writer; Postgres refuses NUL
# in text, which would have been a 500).
@pytest.mark.parametrize("name", ["\x00", "\x07\x7f", "\x1b"])
def test_control_character_only_names_are_refused(auth_client, session, user, name):
    response = send(auth_client, "POST", "/applications/stages", name=name)

    assert response.status_code == 200
    assert "HX-Trigger" not in response.headers  # no "added" toast
    assert names(session, user) == ["Interview"]


def test_spaces_inside_a_name_are_tidied(auth_client, session, user):
    send(auth_client, "POST", "/applications/stages", name="  Final \t\n round  ")

    assert names(session, user) == ["Interview", "Final round"]


@pytest.mark.parametrize(
    "name", ["TECHNİCAL İNTERVİEW", "Téchnical Intèrview", "technical interview"]
)
def test_a_rename_to_another_stages_name_in_any_case_or_accent_is_refused(
    auth_client, session, user, stages, name
):
    first, _ = stages

    response = send(auth_client, "POST", f"/applications/stages/{first.id}/rename", name=name)

    assert toast(response) == "A stage with this name exists."
    session.refresh(first)
    assert first.name == "Interview"


def test_a_name_used_by_a_deleted_stage_is_free_again(auth_client, session, user, stages):
    first, technical = stages
    stage_service.delete(session, user, technical, first)

    response = send(auth_client, "POST", "/applications/stages", name="Technical interview")

    assert toast(response) == "Technical interview added."


def test_a_missing_name_field_is_enter_a_name(auth_client, session, user, stages):
    _, technical = stages

    added = send(auth_client, "POST", "/applications/stages")
    renamed = send(auth_client, "POST", f"/applications/stages/{technical.id}/rename")

    assert "Enter a name." in added.text
    assert toast(renamed) == "Enter a name."
    assert names(session, user) == ["Interview", "Technical interview"]


def test_a_ninth_stage_is_refused_by_the_endpoint(auth_client, session, user):
    for number in range(2, 9):
        stage_service.create(session, user, f"Round {number}")

    response = send(auth_client, "POST", "/applications/stages", name="Round 9")

    assert response.status_code == 200
    assert "most stages allowed" in response.text
    assert len(names(session, user)) == 8


# --- Order ------------------------------------------------------------------------------


def order(client, ids):
    return client.post(
        "/applications/stages/order",
        data={"ids": [str(i) for i in ids]},
        headers={"HX-Request": "true", "X-CSRF-Token": csrf_token(client)},
    )


def test_an_order_with_a_deleted_or_odd_id_is_422(auth_client, session, user, stages):
    first, technical = stages
    gone = stage_service.create(session, user, "Gone")
    stage_service.delete(session, user, gone, first)

    for ids in (
        [technical.id, gone.id],
        [technical.id, first.id, gone.id],
        [technical.id, -first.id],
        [technical.id, 2**70],
        [technical.id, f"{first.id}.0"],
        [technical.id, ""],
    ):
        assert order(auth_client, ids).status_code == 422, ids
    assert names(session, user) == ["Interview", "Technical interview"]


def test_an_order_for_another_user_never_moves_their_stages(auth_client, session, user, other):
    theirs = [stage_service.stages(session, other)[0], stage_service.create(session, other, "B")]

    response = order(auth_client, [theirs[1].id, theirs[0].id])

    assert response.status_code == 422
    assert names(session, other) == ["Interview", "B"]


# --- Moving cards -----------------------------------------------------------------------


def test_another_users_card_cannot_be_moved_into_my_stage(
    auth_client, session, user, other, stages
):
    _, technical = stages
    theirs = job(session, other, "Theirs", status="applied")

    response = send(
        auth_client, "PATCH", f"/applications/{theirs.id}/move", column=f"interview-{technical.id}"
    )

    assert response.status_code == 404
    session.refresh(theirs)
    assert (theirs.status, theirs.interview_stage_id) == ("applied", None)


def test_an_archived_card_cannot_be_moved_into_a_stage(auth_client, session, user, stages):
    first, technical = stages
    card = job(session, user, "Acme", status="interview")
    apps.archive(session, user, card)

    response = send(
        auth_client, "PATCH", f"/applications/{card.id}/move", column=f"interview-{technical.id}"
    )

    assert response.status_code == 422
    session.refresh(card)
    assert card.archived and card.interview_stage_id == first.id


def test_column_wins_over_the_old_status_field(auth_client, session, user, stages):
    _, technical = stages
    card = job(session, user, "Acme")

    send(
        auth_client,
        "PATCH",
        f"/applications/{card.id}/move",
        column=f"interview-{technical.id}",
        status="offer",
    )

    session.refresh(card)
    assert (card.status, card.interview_stage_id) == ("interview", technical.id)


def test_a_bad_column_is_422_even_with_a_good_status(auth_client, session, user, stages):
    card = job(session, user, "Acme")

    response = send(
        auth_client, "PATCH", f"/applications/{card.id}/move", column="interview-x", status="offer"
    )

    assert response.status_code == 422
    session.refresh(card)
    assert card.status == "saved"


# --- Rate limits ------------------------------------------------------------------------


def test_the_stage_endpoints_are_rate_limited(auth_client, session, user, stages):
    first, technical = stages
    headers = {"HX-Request": "true", "X-CSRF-Token": csrf_token(auth_client)}

    def many(url, data, count=61):
        return [auth_client.post(url, data=data, headers=headers) for _ in range(count)]

    # Same name: nothing changes, but every request counts.
    renames = many(f"/applications/stages/{technical.id}/rename", {"name": "Technical interview"})
    orders = many("/applications/stages/order", {"ids": [str(first.id), str(technical.id)]})
    undos = many("/applications/stages/undo", {"token": "x"})
    adds = many("/applications/stages", {"name": "Interview"})  # refused: the name exists

    for name, answers in (("rename", renames), ("order", orders), ("undo", undos)):
        assert answers[-2].status_code == 204, name
        assert answers[-1].status_code == 429, name
    assert adds[-2].status_code == 200 and adds[-1].status_code == 429


def test_an_older_token_cant_undo_a_later_delete_of_the_same_stage(auth_client, session, user):
    # Security review UX1-B, 2: delete, undo, delete again: the first token is spent.
    first = stage_service.stages(session, user)[0]
    hr = stage_service.create(session, user, "HR interview")
    deleted = send(
        auth_client, "POST", f"/applications/stages/{hr.id}/delete", target=str(first.id)
    )
    old_token = json.loads(deleted.headers["HX-Trigger"])["toast"]["undo_token"]
    assert (
        toast(send(auth_client, "POST", "/applications/stages/undo", token=old_token)) == "Undone."
    )
    send(auth_client, "POST", f"/applications/stages/{hr.id}/delete", target=str(first.id))

    again = send(auth_client, "POST", "/applications/stages/undo", token=old_token)

    assert toast(again) == "Nothing to undo."
    session.refresh(hr)
    assert hr.deleted_at is not None


def test_a_file_in_the_order_form_is_422(auth_client, session, user):
    first = stage_service.stages(session, user)[0]

    response = auth_client.post(
        "/applications/stages/order",
        files={"ids": ("ids.txt", str(first.id).encode())},
        headers={"HX-Request": "true", "X-CSRF-Token": csrf_token(auth_client)},
    )

    assert response.status_code == 422
