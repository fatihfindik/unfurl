"""Canva short links (D-223): a pasted https://canva.link/<code> is expanded with one
request to canva.link, and only the design id is kept. No test reaches the network: the
connection is a fake (tests/conftest.py refuses any real one)."""

import http.client
import socket
import ssl

import pytest
from sqlmodel import Session, select

from app import mcp_server as m
from app.models import ExternalDocument
from app.services import canva_service
from tests.conftest import REAL_OPEN_CANVA_CONNECTION
from tests.helpers import csrf_token

SHORT = "https://canva.link/abcd1234efgh567"
DESIGN = "DAGfake0001"
TOKEN = "SHAREtokenFAKE0000000x"
REDIRECT = f"https://www.canva.com/design/{DESIGN}/{TOKEN}/edit?utm_source=sharebutton"
EDIT_LINK = f"https://www.canva.com/design/{DESIGN}/edit"


class FakeResponse:
    def __init__(self, status, location):
        self.status = status
        self._location = location

    def getheader(self, name):
        return self._location if name == "Location" else None


class FakeConnection:
    """Stands in for http.client.HTTPSConnection("canva.link")."""

    def __init__(self, status=301, location=REDIRECT, error=None):
        self.status, self.location, self.error = status, location, error
        self.requests: list[tuple[str, str, dict]] = []
        self.closed = False

    def request(self, method, path, headers=None):
        self.requests.append((method, path, headers or {}))

    def getresponse(self):
        if self.error is not None:
            raise self.error
        return FakeResponse(self.status, self.location)

    def close(self):
        self.closed = True


@pytest.fixture
def canva_link(monkeypatch):
    """Replace the connection; returns a function that sets what canva.link answers."""
    made: list[FakeConnection] = []

    def answer(**kwargs):
        def open_connection():
            connection = FakeConnection(**kwargs)
            made.append(connection)
            return connection

        monkeypatch.setattr(canva_service, "_open_connection", open_connection)
        return made

    answer()
    return answer


def headers(client):
    return {"HX-Request": "true", "X-CSRF-Token": csrf_token(client)}


@pytest.fixture
def canva_user(session, user):
    user.document_source = "canva"
    session.add(user)
    session.commit()
    return user


def add(client, link, **fields):
    data = {"kind": "cv", "role": "master", "title": "CV · Master", "link": link} | fields
    return client.post("/canva", data=data, headers=headers(client))


def saved(engine, user) -> list[ExternalDocument]:
    with Session(engine) as check:
        return list(check.exec(select(ExternalDocument).where(ExternalDocument.user_id == user.id)))


# --- Expanding ------------------------------------------------------------------------------


def test_a_short_link_is_saved_as_the_design_link(auth_client, engine, canva_user, canva_link):
    response = add(auth_client, SHORT)

    assert response.status_code == 200
    (document,) = saved(engine, canva_user)
    assert document.canva_design_id == DESIGN
    assert document.canva_url == EDIT_LINK
    assert TOKEN not in response.text


def test_the_request_is_one_plain_get_to_canva_link(auth_client, canva_user, canva_link):
    made = canva_link()

    add(auth_client, SHORT)

    (connection,) = made
    assert connection.requests == [
        ("GET", "/abcd1234efgh567", {"User-Agent": "Unfurl-link-check/1.0"})
    ]
    assert connection.closed


def test_the_real_connection_goes_only_to_canva_link():
    # Creating an HTTPSConnection doesn't connect yet, so this stays offline.
    connection = REAL_OPEN_CANVA_CONNECTION()

    assert isinstance(connection, http.client.HTTPSConnection)
    assert (connection.host, connection.port) == ("canva.link", 443)
    assert connection.timeout == 5


@pytest.mark.parametrize(
    "link",
    [
        SHORT + "/",
        SHORT + "?utm_source=share",
        "HTTPS://CANVA.LINK/abcd1234efgh567",
        "  " + SHORT + "  ",
        "https://canva.link/abcd",  # 4 characters, the shortest code
        "https://canva.link/" + "a" * 64,  # the longest
    ],
)
def test_short_link_forms_that_are_expanded(link, canva_link):
    made = canva_link()

    assert canva_service.expand_short_link(link, user_id=1) == EDIT_LINK
    assert len(made) == 1


@pytest.mark.parametrize(
    "link",
    [
        "http://canva.link/abcd1234efgh567",
        "https://canva.link.evil.com/abcd1234efgh567",
        "https://evil.com/canva.link/abcd1234efgh567",
        "https://canva.link/abcd1234efgh567/extra",
        "https://canva.link/abc",  # 3 characters
        "https://canva.link/" + "a" * 65,
        "https://canva.link/abc-def",
        "https://canva.link/abc\u212a",  # Kelvin sign: matches [K] only without re.ASCII
        "https://canva.link/" + "a" * 20 + "?" + "x" * 2000,  # longer than 2000
    ],
)
def test_other_links_are_not_expanded(link, auth_client, engine, canva_user, canva_link):
    made = canva_link()

    response = add(auth_client, link)

    assert made == []
    assert saved(engine, canva_user) == []
    assert canva_service.BAD_LINK in response.text.replace("&#39;", "'")


# --- When canva.link doesn't give a design ----------------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        {"status": 200, "location": None},
        {"status": 404, "location": None},
        {"status": 500, "location": REDIRECT},
        {"status": 301, "location": None},
        {"status": 301, "location": f"/design/{DESIGN}/edit"},  # relative
        {"status": 301, "location": f"https://www.canva.com.evil.com/design/{DESIGN}/edit"},
        {"status": 301, "location": f"http://www.canva.com/design/{DESIGN}/edit"},
        {"status": 302, "location": "https://www.canva.com/login"},
        {"error": TimeoutError("timed out")},
        {"error": socket.gaierror("no such host")},
        {"error": ConnectionRefusedError()},
        {"error": http.client.RemoteDisconnected("closed")},
        {"error": ssl.SSLError("bad certificate")},
    ],
)
def test_a_short_link_that_cant_be_opened_shows_a_clear_error(
    answer, auth_client, engine, canva_user, canva_link
):
    made = canva_link(**answer)

    response = add(auth_client, SHORT)

    assert response.status_code == 200
    assert saved(engine, canva_user) == []
    assert "Couldn&#39;t open this short link" in response.text
    assert f'value="{SHORT}"' in response.text  # what was typed stays in the form
    assert all(connection.closed for connection in made)


def test_failures_never_log_the_code_or_the_redirect(canva_link, caplog):
    canva_link(status=302, location=f"https://www.canva.com/login/{TOKEN}")

    with caplog.at_level("WARNING"):
        canva_service.expand_short_link(SHORT, user_id=1)

    assert "abcd1234efgh567" not in caplog.text
    assert TOKEN not in caplog.text
    assert "canva short link" in caplog.text


def test_tests_cannot_reach_canva():
    # Without the canva_link fixture the autouse guard refuses every connection.
    with pytest.raises(RuntimeError, match="must not open a connection"):
        canva_service._open_connection()


# --- Duplicates, editing, locks -----------------------------------------------------------------


def test_a_short_link_to_a_saved_design_is_a_duplicate_without_the_token(
    auth_client, engine, canva_user, canva_link
):
    add(auth_client, f"https://www.canva.com/design/{DESIGN}/edit")

    response = add(auth_client, SHORT, role="copy", title="CV · Again")

    assert len(saved(engine, canva_user)) == 1
    assert "already in Unfurl" in response.text
    assert TOKEN not in response.text


def test_editing_with_a_short_link_changes_the_design(
    auth_client, session, engine, canva_user, canva_link
):
    add(auth_client, "https://www.canva.com/design/DAGold00001/edit")
    (document,) = saved(engine, canva_user)

    response = auth_client.post(
        f"/canva/{document.id}",
        data={"link": SHORT, "title": "CV · Master"},
        headers=headers(auth_client),
    )

    assert response.status_code == 200
    (document,) = saved(engine, canva_user)
    assert document.canva_url == EDIT_LINK


def test_a_locked_copy_is_refused_before_any_request(
    auth_client, session, engine, canva_user, canva_link
):
    made = canva_link()
    locked = ExternalDocument(
        user_id=canva_user.id,
        kind="cv",
        title="CV · Sent",
        canva_design_id="DAGsent0001",
        canva_url="https://www.canva.com/design/DAGsent0001/edit",
        status="locked",
    )
    session.add(locked)
    session.commit()

    response = auth_client.post(
        f"/canva/{locked.id}",
        data={"link": SHORT, "title": "CV · Sent"},
        headers=headers(auth_client),
    )

    assert response.status_code == 409
    assert made == []


# --- The limit --------------------------------------------------------------------------------


def test_at_most_ten_expansions_per_user_per_minute(canva_link):
    made = canva_link()

    results = [canva_service.expand_short_link(SHORT, user_id=7) for _ in range(11)]

    assert results[:10] == [EDIT_LINK] * 10
    assert results[10] == SHORT  # not expanded: the form shows SHORT_LINK_FAILED
    assert len(made) == 10
    # Another user has their own count.
    assert canva_service.expand_short_link(SHORT, user_id=8) == EDIT_LINK


# --- MCP --------------------------------------------------------------------------------------


def test_mcp_expands_a_short_link(session, user, canva_link):
    result = m.link_canva_document(
        session, user, kind="cv", role="master", canva_url=SHORT, title="CV · Master"
    )

    assert result["document"]["canva_url"] == EDIT_LINK


def test_mcp_explains_a_short_link_it_cant_open(session, user, canva_link):
    canva_link(status=404, location=None)

    with pytest.raises(m.Failed, match="Couldn't open this short link"):
        m.link_canva_document(
            session, user, kind="cv", role="master", canva_url=SHORT, title="CV · Master"
        )
