"""Interview stages on the board page (UX1-B step 3, D-218): one column per stage, the
"Interview · n stages" label, dragging a card into a stage, and "Show more"."""

import json
import re

import pytest

from app.services import application_service as apps
from app.services import stage_service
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


def job(session, user, company, status="saved", **fields):
    return apps.create(session, user, company=company, job_title="Analyst", status=status, **fields)


def section(html: str, key: str) -> str:
    return re.search(rf'<section[^>]*data-column="{key}".*?</section>', html, re.S).group(0)


@pytest.fixture
def stages(session, user):
    first = stage_service.stages(session, user)[0]
    technical = stage_service.create(session, user, "Technical interview")
    return first, technical


# --- Drawing the board ----------------------------------------------------------------------


def test_one_stage_looks_like_before(auth_client, session, user):
    job(session, user, "Acme", status="interview")

    html = auth_client.get("/").text

    assert "stages</span>" not in html  # no group label with a single stage
    stage = stage_service.stages(session, user)[0]
    assert "Acme" in section(html, f"interview-{stage.id}")


def test_each_stage_is_a_column_in_order_with_its_cards(auth_client, session, user, stages):
    first, technical = stages
    job(session, user, "Early Co", status="interview")
    job(session, user, "Later Co", status="interview", stage_id=technical.id)

    html = auth_client.get("/").text

    keys = re.findall(r'<section[^>]*data-column="([\w-]+)"', html)
    assert keys == ["saved", "applied", f"interview-{first.id}", f"interview-{technical.id}",
                    "offer", "rejected"]  # fmt: skip
    assert "Interview" in html and "· 2 stages" in html
    assert "Early Co" in section(html, f"interview-{first.id}")
    assert "Later Co" in section(html, f"interview-{technical.id}")
    assert "Technical interview" in section(html, f"interview-{technical.id}")
    # The drop list names its column and its status.
    assert f'data-status="interview" data-column="interview-{technical.id}"' in html


def test_stage_names_are_escaped(auth_client, session, user):
    job(session, user, "Acme")  # the board is drawn only when there are jobs
    stage_service.create(session, user, "<b>Panel</b>")

    html = auth_client.get("/").text

    assert "<b>Panel</b>" not in html and "&lt;b&gt;Panel&lt;/b&gt;" in html


def test_show_more_is_per_stage(auth_client, session, user, stages):
    first, technical = stages
    for number in range(21):
        job(session, user, f"Co {number:02}", status="interview", stage_id=technical.id)

    html = auth_client.get("/").text
    assert "Show more (1)" in section(html, f"interview-{technical.id}")
    assert f"more=interview-{technical.id}" in html

    html = auth_client.get(f"/?more=interview-{technical.id}").text
    assert "Show more" not in section(html, f"interview-{technical.id}")


@pytest.mark.parametrize(
    "more", ["interview-abc", "interview-0", "interview-99999999999", "<script>", "interview"]
)
def test_odd_more_values_change_nothing(auth_client, session, user, more):
    response = auth_client.get(f"/?more={more}")

    assert response.status_code == 200
    assert "<script>" not in response.text


# --- Dragging a card ------------------------------------------------------------------------


def test_drop_into_a_stage(auth_client, session, user, stages):
    first, technical = stages
    card = job(session, user, "Acme", status="interview")

    response = send(
        auth_client, "PATCH", f"/applications/{card.id}/move", column=f"interview-{technical.id}"
    )

    assert response.status_code == 204
    events = trigger(response)
    assert events["toast"]["message"] == "Acme moved to Technical interview."
    assert events["open-interview"] == card.id  # a new round: the modal asks for its date
    session.refresh(card)
    assert card.interview_stage_id == technical.id and card.status == "interview"


def test_drop_from_applied_into_a_stage(auth_client, session, user, stages):
    first, technical = stages
    card = job(session, user, "Acme", status="applied")

    send(auth_client, "PATCH", f"/applications/{card.id}/move", column=f"interview-{technical.id}")

    session.refresh(card)
    assert (card.status, card.interview_stage_id) == ("interview", technical.id)


def test_undo_of_a_stage_move(auth_client, session, user, stages):
    first, technical = stages
    card = job(session, user, "Acme", status="interview")
    response = send(
        auth_client, "PATCH", f"/applications/{card.id}/move", column=f"interview-{technical.id}"
    )

    undone = send(
        auth_client, "POST", "/applications/undo", token=trigger(response)["toast"]["undo_token"]
    )

    assert trigger(undone)["toast"]["message"] == "Undone."
    session.refresh(card)
    assert card.interview_stage_id == first.id


def test_the_old_status_field_still_works(auth_client, session, user, stages):
    first, _ = stages
    card = job(session, user, "Acme")

    send(auth_client, "PATCH", f"/applications/{card.id}/move", status="interview")

    session.refresh(card)
    assert card.interview_stage_id == first.id


def test_bad_columns_are_422_and_change_nothing(auth_client, session, user, stages):
    first, technical = stages
    other = create_user(session, email="other@example.com", password="y" * 12, full_name="O")
    theirs = stage_service.stages(session, other)[0]
    gone = stage_service.create(session, user, "Gone")
    stage_service.delete(session, user, gone, first)
    card = job(session, user, "Acme")

    for bad in (
        "interview-abc",
        "interview-0",
        "interview-99999999999",
        f"interview-{theirs.id}",
        f"interview-{gone.id}",
        "archived",
        "",
    ):
        response = send(auth_client, "PATCH", f"/applications/{card.id}/move", column=bad)
        assert response.status_code == 422, bad
    session.refresh(card)
    assert card.status == "saved" and card.interview_stage_id is None


# --- parse_column ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("saved", ("saved", None)),
        ("interview", ("interview", None)),
        ("interview-12", ("interview", 12)),
        ("interview-2147483647", ("interview", 2147483647)),
        ("interview-2147483648", None),
        ("interview-012", None),
        ("interview-١٢", None),  # other digits than 0-9
        ("interview-12 ", None),
        ("withdrawn", None),
        ("", None),
    ],
)
def test_parse_column(value, expected):
    assert apps.parse_column(value) == expected


# --- Managing stages (step 4) -----------------------------------------------------------


def test_the_board_offers_add_and_stage_menus(auth_client, session, user, stages):
    first, technical = stages
    job(session, user, "Acme")

    html = auth_client.get("/").text

    assert 'data-dialog-open="add-stage"' in html
    assert f'data-dialog-url="/applications/stages/{technical.id}/delete"' in html
    assert f'hx-post="/applications/stages/{technical.id}/rename"' in html
    assert "data-stage-list" in html and f'data-stage-id="{first.id}"' in html
    # The fixed columns have no menu.
    assert "Stage options" not in section(html, "saved")


def test_the_last_stage_has_no_delete(auth_client, session, user):
    job(session, user, "Acme")
    only = stage_service.stages(session, user)[0]

    html = auth_client.get("/").text

    assert "Interview keeps at least one stage." in html
    assert f"/applications/stages/{only.id}/delete" not in html


def test_with_eight_stages_the_add_button_is_off(auth_client, session, user):
    job(session, user, "Acme")
    for number in range(2, 9):
        stage_service.create(session, user, f"Round {number}")

    html = auth_client.get("/").text

    assert 'data-dialog-open="add-stage"' not in html
    assert "Interview has the most stages allowed (8)" in html


def test_add_a_stage(auth_client, session, user):
    response = send(auth_client, "POST", "/applications/stages", name="Final round")

    assert response.status_code == 200
    events = trigger(response)
    assert events["toast"]["message"] == "Final round added."
    assert events["close-dialog"] == "add-stage" and events["applications-changed"]
    assert [s.name for s in stage_service.stages(session, user)] == ["Interview", "Final round"]


@pytest.mark.parametrize(
    ("name", "message"),
    [("", "Enter a name."), ("x" * 250, "Use 30 characters or fewer."), ("interview", "exists")],
)
def test_add_errors_come_back_in_the_form(auth_client, session, user, name, message):
    response = send(auth_client, "POST", "/applications/stages", name=name)

    assert response.status_code == 200
    assert message in response.text and 'id="add-stage-form"' in response.text
    assert "HX-Trigger" not in response.headers
    assert len(stage_service.stages(session, user)) == 1


def test_rename(auth_client, session, user, stages):
    _, technical = stages

    response = send(
        auth_client, "POST", f"/applications/stages/{technical.id}/rename", name="Tech round"
    )

    assert response.status_code == 204
    assert trigger(response)["toast"]["message"] == "Renamed to Tech round."
    session.refresh(technical)
    assert technical.name == "Tech round"


def test_rename_to_the_same_name_says_nothing(auth_client, session, user, stages):
    _, technical = stages

    response = send(
        auth_client,
        "POST",
        f"/applications/stages/{technical.id}/rename",
        name="Technical interview",
    )

    assert "toast" not in trigger(response)
    assert trigger(response)["applications-changed"]


def test_a_bad_rename_says_why_and_keeps_the_name(auth_client, session, user, stages):
    _, technical = stages

    response = send(auth_client, "POST", f"/applications/stages/{technical.id}/rename", name="")

    assert trigger(response)["toast"]["message"] == "Enter a name."
    session.refresh(technical)
    assert technical.name == "Technical interview"


def test_reorder(auth_client, session, user, stages):
    first, technical = stages

    response = auth_client.post(
        "/applications/stages/order",
        data={"ids": [str(technical.id), str(first.id)]},
        headers={"HX-Request": "true", "X-CSRF-Token": csrf_token(auth_client)},
    )

    assert response.status_code == 204
    assert [s.name for s in stage_service.stages(session, user)] == [
        "Technical interview",
        "Interview",
    ]


def order(client, ids):
    return client.post(
        "/applications/stages/order",
        data={"ids": [str(i) for i in ids]},
        headers={"HX-Request": "true", "X-CSRF-Token": csrf_token(client)},
    )


def test_a_wrong_order_is_422(auth_client, session, user, stages):
    first, technical = stages
    other = create_user(session, email="other@example.com", password="y" * 12, full_name="O")
    theirs = stage_service.stages(session, other)[0]

    for ids in ([first.id], [first.id, theirs.id], [first.id, first.id], ["x", first.id], []):
        assert order(auth_client, ids).status_code == 422, ids
    assert order(auth_client, list(range(1, 11))).status_code == 422  # more than 8
    assert [s.name for s in stage_service.stages(session, user)] == [
        "Interview",
        "Technical interview",
    ]


def test_the_delete_confirmation_names_the_jobs_and_the_other_stages(
    auth_client, session, user, stages
):
    first, technical = stages
    job(session, user, "Acme", status="interview", stage_id=technical.id)
    job(session, user, "Beta", status="interview", stage_id=technical.id)

    html = auth_client.get(f"/applications/stages/{technical.id}/delete").text

    assert "Move its 2 jobs to" in html
    assert f'<option value="{first.id}">Interview</option>' in html
    assert f'<option value="{technical.id}"' not in html


def test_the_delete_confirmation_of_the_last_stage_is_a_toast(auth_client, session, user):
    only = stage_service.stages(session, user)[0]

    response = auth_client.get(f"/applications/stages/{only.id}/delete")

    assert response.status_code == 204
    assert trigger(response)["toast"]["message"] == "Interview keeps at least one stage."


def test_delete_moves_the_jobs_and_undo_brings_them_back(auth_client, session, user, stages):
    first, technical = stages
    card = job(session, user, "Acme", status="interview", stage_id=technical.id)

    response = send(
        auth_client, "POST", f"/applications/stages/{technical.id}/delete", target=str(first.id)
    )

    events = trigger(response)
    assert events["toast"]["message"] == ("Technical interview deleted. 1 job moved to Interview.")
    assert events["toast"]["undo_url"] == "/applications/stages/undo"
    assert events["close-dialog"] == "delete-stage"
    session.refresh(card)
    assert card.interview_stage_id == first.id

    undone = send(
        auth_client, "POST", "/applications/stages/undo", token=events["toast"]["undo_token"]
    )

    assert trigger(undone)["toast"]["message"] == "Undone."
    session.refresh(card)
    assert card.interview_stage_id == technical.id
    again = send(
        auth_client, "POST", "/applications/stages/undo", token=events["toast"]["undo_token"]
    )
    assert trigger(again)["toast"]["message"] == "Nothing to undo."


def test_a_broken_undo_token_is_nothing_to_undo(auth_client):
    response = send(auth_client, "POST", "/applications/stages/undo", token="nonsense")

    assert trigger(response)["toast"]["message"] == "Nothing to undo."


def test_another_users_stage_is_404(auth_client, session, user):
    other = create_user(session, email="other@example.com", password="y" * 12, full_name="O")
    theirs = stage_service.create(session, other, "Their round")

    assert auth_client.get(f"/applications/stages/{theirs.id}/delete").status_code == 404
    for url, data in (
        (f"/applications/stages/{theirs.id}/rename", {"name": "Mine now"}),
        (f"/applications/stages/{theirs.id}/delete", {}),
    ):
        assert send(auth_client, "POST", url, **data).status_code == 404
    session.refresh(theirs)
    assert theirs.name == "Their round" and theirs.deleted_at is None


# --- List view, detail picker and MCP (step 5) -------------------------------------------


def test_the_list_names_the_stage_when_there_are_several(auth_client, session, user, stages):
    _, technical = stages
    job(session, user, "Acme", status="interview", stage_id=technical.id)

    html = auth_client.get("/?view=list").text

    assert "Interview · Technical interview" in html


def test_the_list_says_only_interview_with_one_stage(auth_client, session, user):
    job(session, user, "Acme", status="interview")

    html = auth_client.get("/?view=list").text

    assert "Interview ·" not in html and ">Interview</span>" in html


def test_the_detail_picker_lists_the_stages(auth_client, session, user, stages):
    first, technical = stages
    card = job(session, user, "Acme", status="interview", stage_id=technical.id)

    html = auth_client.get(f"/applications/{card.id}").text

    assert f'<option value="interview-{first.id}">Interview · Interview</option>' in html
    assert (
        f'<option value="interview-{technical.id}" selected>Interview · Technical interview' in html
    )
    assert '<option value="archived">Archived</option>' in html


def test_the_detail_picker_moves_to_a_stage(auth_client, session, user, stages):
    first, technical = stages
    card = job(session, user, "Acme", status="interview")

    response = send(
        auth_client, "POST", f"/applications/{card.id}/status", status=f"interview-{technical.id}"
    )

    assert trigger(response)["toast"]["message"] == "Acme moved to Technical interview."
    session.refresh(card)
    assert card.interview_stage_id == technical.id


def test_the_detail_picker_refuses_a_foreign_or_odd_stage(auth_client, session, user, stages):
    other = create_user(session, email="other@example.com", password="y" * 12, full_name="O")
    theirs = stage_service.stages(session, other)[0]
    card = job(session, user, "Acme")

    for bad in (f"interview-{theirs.id}", "interview-abc", "withdrawn"):
        response = send(auth_client, "POST", f"/applications/{card.id}/status", status=bad)
        assert response.status_code == 422, bad
    session.refresh(card)
    assert card.status == "saved"


def test_mcp_names_the_stage(session, user, stages):
    from app import mcp_server

    _, technical = stages
    card = job(session, user, "Acme", status="interview", stage_id=technical.id)
    saved = job(session, user, "Beta")

    assert mcp_server.get_application(session, user, card.id)["interview_stage"] == (
        "Technical interview"
    )
    listed = mcp_server.list_applications(session, user)["applications"]
    by_id = {row["id"]: row for row in listed}
    assert by_id[card.id]["interview_stage"] == "Technical interview"
    assert by_id[saved.id]["interview_stage"] is None
