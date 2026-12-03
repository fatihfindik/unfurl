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
