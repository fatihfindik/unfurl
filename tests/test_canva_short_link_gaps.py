"""Canva short links (D-223): who may make Unfurl send a request to canva.link, and which
links never get one. The connection is a fake (tests/test_canva_short_link.py); every
test checks that no request was made where none should be."""

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.main import app
from app.models import ExternalDocument
from app.services import canva_service
from app.services.auth_service import create_user
from tests.helpers import csrf_token, log_in
from tests.test_canva_short_link import EDIT_LINK, SHORT, canva_link  # noqa: F401

OTHER_EMAIL = "other@example.com"
OTHER_PASSWORD = "a-long-password-1"
PLAIN = "https://www.canva.com/design/DAGplain001/edit"


def headers(client):
    return {"HX-Request": "true", "X-CSRF-Token": csrf_token(client)}


def form(link, **fields):
    return {"kind": "cv", "role": "master", "title": "CV · Master", "link": link} | fields


def saved(engine, user) -> list[ExternalDocument]:
    with Session(engine) as check:
        return list(check.exec(select(ExternalDocument).where(ExternalDocument.user_id == user.id)))


def a_document(session, user, design="DAGowned001") -> ExternalDocument:
    document = ExternalDocument(
        user_id=user.id,
        kind="cv",
        title="CV · Mine",
        canva_design_id=design,
        canva_url=f"https://www.canva.com/design/{design}/edit",
    )
    session.add(document)
    session.commit()
    session.refresh(document)
    return document


@pytest.fixture
def other(session):
    return create_user(session, email=OTHER_EMAIL, password=OTHER_PASSWORD, full_name="Other")


# --- Login and CSRF -------------------------------------------------------------------------


def test_logged_out_add_makes_no_request(client, canva_link):  # noqa: F811
    made = canva_link()
    token = csrf_token(client)  # a valid token, so only the missing login stops it

    response = client.post("/canva", data=form(SHORT, csrf_token=token), follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")
    assert made == []


def test_logged_out_edit_makes_no_request(client, session, engine, user, canva_link):  # noqa: F811
    made = canva_link()
    document = a_document(session, user)

    response = client.post(
        f"/canva/{document.id}",
        data={"link": SHORT, "title": "x", "csrf_token": csrf_token(client)},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert made == []
    assert [d.canva_url for d in saved(engine, user)] == [document.canva_url]


@pytest.mark.parametrize("token", [None, "wrong-token"])
def test_without_the_csrf_token_no_request_is_made(
    token,
    auth_client,
    session,
    engine,
    user,
    canva_link,  # noqa: F811
):
    made = canva_link()
    document = a_document(session, user)
    sent = {"HX-Request": "true"} | ({"X-CSRF-Token": token} if token else {})

    add = auth_client.post("/canva", data=form(SHORT), headers=sent)
    edit = auth_client.post(
        f"/canva/{document.id}", data={"link": SHORT, "title": "x"}, headers=sent
    )

    assert (add.status_code, edit.status_code) == (403, 403)
    assert made == []
    assert [d.canva_url for d in saved(engine, user)] == [document.canva_url]


# --- Ownership --------------------------------------------------------------------------------


def test_another_users_document_is_404_without_a_request(
    auth_client,
    session,
    engine,
    other,
    canva_link,  # noqa: F811
):
    made = canva_link()
    theirs = a_document(session, other, design="DAGtheirs01")

    response = auth_client.post(
        f"/canva/{theirs.id}",
        data={"link": SHORT, "title": "Mine now"},
        headers=headers(auth_client),
    )

    assert response.status_code == 404
    assert made == []
    (unchanged,) = saved(engine, other)
    assert (unchanged.title, unchanged.canva_design_id) == ("CV · Mine", "DAGtheirs01")


@pytest.mark.parametrize("bad", ["abc", "0", "99999999999"])
def test_a_bad_id_is_404_without_a_request(bad, auth_client, canva_link):  # noqa: F811
    made = canva_link()

    response = auth_client.post(
        f"/canva/{bad}", data={"link": SHORT, "title": "x"}, headers=headers(auth_client)
    )

    assert response.status_code == 404
    assert made == []


def test_too_many_fields_is_400_without_a_request(auth_client, engine, user, canva_link):  # noqa: F811
    made = canva_link()
    data = form(SHORT) | {f"extra{i}": "x" for i in range(10)}

    response = auth_client.post("/canva", data=data, headers=headers(auth_client))

    assert response.status_code == 400
    assert made == []
    assert saved(engine, user) == []


# --- Limits -----------------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/canva", "/canva/{id}"])
def test_the_route_limit_stops_short_links_too(
    path,
    auth_client,
    session,
    user,
    canva_link,  # noqa: F811
):
    made = canva_link()
    document = a_document(session, user)
    url = path.format(id=document.id)
    token = headers(auth_client)
    # Plain links use up the per-IP route limit (60/minute) without any request.
    codes = [auth_client.post(url, data=form(PLAIN), headers=token).status_code for _ in range(60)]

    response = auth_client.post(url, data=form(SHORT), headers=token)

    assert 429 not in codes
    assert response.status_code == 429
    assert made == []


def test_the_expansion_limit_is_counted_per_user_over_http(
    auth_client,
    engine,
    user,
    other,
    canva_link,  # noqa: F811
):
    made = canva_link()
    token = headers(auth_client)
    for _ in range(canva_service.MAX_EXPANSIONS):
        auth_client.post("/canva", data=form(SHORT), headers=token)
    assert len(made) == canva_service.MAX_EXPANSIONS

    # User A's next short link is not expanded: the form says so and nothing is saved.
    refused = auth_client.post("/canva", data=form(SHORT, role="copy"), headers=token)
    assert len(made) == canva_service.MAX_EXPANSIONS
    assert "Couldn&#39;t open this short link" in refused.text
    assert len(saved(engine, user)) == 1  # only the first one (the rest were duplicates)

    # User B, from the same IP, still has a full count.
    with TestClient(app) as other_client:
        assert log_in(other_client, OTHER_EMAIL, OTHER_PASSWORD).status_code == 303
        response = other_client.post("/canva", data=form(SHORT), headers=headers(other_client))

    assert response.status_code == 200
    assert len(made) == canva_service.MAX_EXPANSIONS + 1
    (document,) = saved(engine, other)
    assert document.canva_url == EDIT_LINK


# --- Unfurl mode --------------------------------------------------------------------------------


def test_in_unfurl_mode_a_short_link_edit_expands_like_in_canva_mode(
    auth_client,
    session,
    engine,
    user,
    canva_link,  # noqa: F811
):
    # document_source only switches what the pages show (SPEC §4, D-207); the Canva
    # registry stays usable, so the same rules apply in "unfurl" mode.
    assert user.document_source == "unfurl"
    made = canva_link()
    document = a_document(session, user)

    response = auth_client.post(
        f"/canva/{document.id}",
        data={"link": SHORT, "title": "CV · Mine"},
        headers=headers(auth_client),
    )

    assert response.status_code == 200
    assert len(made) == 1
    (document,) = saved(engine, user)
    assert document.canva_url == EDIT_LINK


# --- Links that are never expanded -------------------------------------------------------------


@pytest.mark.parametrize(
    "link",
    [
        "https://canva.link/abcd\r\nHost: evil.com",
        "https://canva.link/ab\ncd",
        "https://canva.link/\r\nabcd",
        "https://canva.link/abcd%0d%0a",
        "https://canva.link/١٢٣٤",  # Arabic-Indic digits
        "https://canva.link/abc۴",  # Extended Arabic-Indic digit
        "https://canva.link/abc１",  # fullwidth digit 1
        "https://canva.link/abcé",  # a letter, but not A-Z
        # IGNORECASE makes [a-z] also match these two (they case-fold to k and s).
        "https://canva.link/abcK",  # KELVIN SIGN
        "https://canva.link/abcſ",  # LATIN SMALL LETTER LONG S
    ],
)
def test_links_with_control_or_non_ascii_characters_are_not_expanded(
    link,
    auth_client,
    engine,
    user,
    canva_link,  # noqa: F811
):
    made = canva_link()

    assert canva_service.expand_short_link(link, user.id) == link
    response = auth_client.post("/canva", data=form(link), headers=headers(auth_client))

    assert made == []
    assert response.status_code == 200
    assert saved(engine, user) == []


def test_a_cr_lf_in_the_query_never_reaches_the_request(canva_link):  # noqa: F811
    # The query is dropped, so a CR or LF after "?" can't end up in the request line.
    made = canva_link()

    result = canva_service.expand_short_link("https://canva.link/abcd?x\rHost: evil.com", user_id=1)

    assert result == EDIT_LINK
    ((method, path, sent_headers),) = made[0].requests
    assert path == "/abcd"
    assert "evil.com" not in str(sent_headers)
