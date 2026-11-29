"""Canva documents (M15a1, D-207): the authorization and error cases the feature tests
don't reach yet: logged-out access, other users' data, odd input, rate limits, the
limit on Undo, signed but odd Undo tokens, archived jobs and sent (locked) copies."""

import json

import pytest
from sqlmodel import Session, select

from app import mcp_server as m
from app.models import Application, DeletedItem, ExternalDocument, User
from app.services import application_service as apps
from app.services import canva_service, trash_service, undo_service
from app.services.auth_service import create_user
from tests.helpers import csrf_token

HTMX = {"HX-Request": "true"}
LINK = "https://www.canva.com/design/{}/edit"


def headers(client):
    return HTMX | {"X-CSRF-Token": csrf_token(client)}


def canva(session, user, design: str, **fields) -> ExternalDocument:
    document = ExternalDocument(
        user_id=user.id,
        kind=fields.pop("kind", "cv"),
        title=fields.pop("title", f"CV {design}"),
        canva_design_id=design,
        canva_url=LINK.format(design),
        **fields,
    )
    session.add(document)
    session.commit()
    session.refresh(document)
    return document


def documents(engine, user) -> list[ExternalDocument]:
    with Session(engine) as check:
        return list(check.exec(select(ExternalDocument).where(ExternalDocument.user_id == user.id)))


def fresh(engine, model, row_id):
    with Session(engine) as check:
        return check.get(model, row_id)


def toast_of(response) -> str:
    return json.loads(response.headers["HX-Trigger"])["toast"]["message"]


def add(client, **fields):
    data = {"kind": "cv", "role": "master", "title": "CV · Master"} | fields
    data.setdefault("link", LINK.format("DAGmaster01"))
    return client.post("/canva", data=data, headers=headers(client))


@pytest.fixture
def job(session, user):
    return apps.create(session, user, company="Northwind Labs", job_title="Backend Engineer")


@pytest.fixture
def other(session) -> User:
    return create_user(session, email="other@example.com", password="x" * 12, full_name="O")


# --- Logged out ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/canva/new"),
        ("get", "/canva/1/edit"),
        ("get", "/documents?kind=cv"),
        ("post", "/canva"),
        ("post", "/canva/1"),
        ("delete", "/canva/1"),
        ("post", "/applications/1/canva-cv"),
        ("delete", "/applications/1/canva-letter"),
        ("post", "/settings/documents"),
        ("post", "/undo/delete"),
    ],
)
def test_logged_out_is_sent_to_login(client, method, path):
    # With a valid CSRF token, so it's the login check that stops the request.
    kwargs = {"headers": {"X-CSRF-Token": csrf_token(client)}, "follow_redirects": False}
    if method == "post":
        kwargs["data"] = {"document": "1", "document_source": "canva", "token": "x"}

    response = getattr(client, method)(path, **kwargs)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")


def test_logged_out_writes_change_nothing(client, session, engine, user, job):
    copy = canva(session, user, "DAGcopy0001")
    apps.link_canva(session, user, job, copy)
    send = {"headers": {"X-CSRF-Token": csrf_token(client)}, "follow_redirects": False}

    client.post(f"/canva/{copy.id}", data={"title": "Hacked", "link": copy.canva_url}, **send)
    client.delete(f"/canva/{copy.id}", **send)
    client.delete(f"/applications/{job.id}/canva-cv", **send)
    client.post("/settings/documents", data={"document_source": "canva"}, **send)

    (saved,) = documents(engine, user)
    assert saved.title == f"CV {copy.canva_design_id}"
    assert fresh(engine, Application, job.id).canva_cv_id == copy.id
    assert fresh(engine, User, user.id).document_source == "unfurl"


# --- Other users' data ---------------------------------------------------------------------------


def test_someone_elses_letter_is_404(auth_client, session, engine, other, job):
    theirs = canva(session, other, "DAGtheirs01", kind="cover_letter")

    response = auth_client.post(
        f"/applications/{job.id}/canva-letter",
        data={"document": theirs.id},
        headers=headers(auth_client),
    )

    assert response.status_code == 404
    assert fresh(engine, Application, job.id).canva_letter_id is None
    assert fresh(engine, ExternalDocument, theirs.id).application_id is None


def test_someone_elses_letter_place_is_404(auth_client, session, engine, other):
    their_job = apps.create(session, other, company="Secret", job_title="PM")
    theirs = canva(session, other, "DAGtheirs01", kind="cover_letter")
    apps.link_canva(session, other, their_job, theirs)

    response = auth_client.delete(
        f"/applications/{their_job.id}/canva-letter", headers=headers(auth_client)
    )

    assert response.status_code == 404
    assert fresh(engine, Application, their_job.id).canva_letter_id == theirs.id


def test_a_foreign_id_in_the_place_is_not_unlinked(auth_client, session, engine, other, job):
    # Defence in depth: should a column ever point to another user's copy, it is not
    # treated as the user's own (current_canva checks the owner).
    theirs = canva(session, other, "DAGtheirs01")
    job.canva_cv_id = theirs.id
    session.add(job)
    session.commit()

    response = auth_client.delete(f"/applications/{job.id}/canva-cv", headers=headers(auth_client))

    assert response.status_code == 409


def test_the_new_form_ignores_someone_elses_job(auth_client, session, other):
    their_job = apps.create(session, other, company="Secret Corp", job_title="PM")

    response = auth_client.get(f"/canva/new?kind=cv&role=copy&application_id={their_job.id}")

    assert response.status_code == 200
    assert "Secret Corp" not in response.text


def test_the_canva_page_shows_only_the_users_documents(auth_client, session, user, other):
    user.document_source = "canva"
    session.add(user)
    session.commit()
    their_job = apps.create(session, other, company="Secret Corp", job_title="PM")
    canva(session, other, "DAGtheirs01", title="Their secret CV", application_id=their_job.id)
    canva(session, other, "DAGtheirm01", title="Their master", is_master=True)

    html = auth_client.get("/documents").text

    assert "Their secret CV" not in html
    assert "Their master" not in html
    assert "Secret Corp" not in html


def test_the_same_design_as_another_user_is_fine(auth_client, session, engine, user, other):
    # Duplicates are per user: another user's design neither blocks nor shows its title.
    canva(session, other, "DAGshared01", title="Their title", is_master=True)

    response = add(auth_client, link=LINK.format("DAGshared01"))

    assert "Their title" not in response.text
    assert [d.canva_design_id for d in documents(engine, user)] == ["DAGshared01"]
    assert len(documents(engine, other)) == 1


def test_editing_to_another_users_design_is_fine(auth_client, session, engine, user, other):
    canva(session, other, "DAGshared01", title="Their title")
    mine = canva(session, user, "DAGmine0001")

    response = auth_client.post(
        f"/canva/{mine.id}",
        data={"title": "Mine", "link": LINK.format("DAGshared01")},
        headers=headers(auth_client),
    )

    assert response.headers["HX-Redirect"] == "/documents"
    assert fresh(engine, ExternalDocument, mine.id).canva_design_id == "DAGshared01"


def test_someone_elses_delete_token_is_nothing_to_undo(auth_client, session, engine, user, other):
    theirs = canva(session, other, "DAGtheirs01")
    item_id = canva_service.delete(session, other, theirs)
    token = undo_service.make_delete_token(other, item_id)

    auth_client.post("/undo/delete", data={"token": token}, headers=headers(auth_client))

    assert documents(engine, user) == []
    assert documents(engine, other) == []
    assert fresh(engine, DeletedItem, item_id) is not None  # still theirs to undo


def remember(session, owner, payload) -> str:
    """A deleted Canva copy kept for Undo, as canva_service.delete leaves it."""
    item = trash_service.remember(session, owner, "external_document", payload)
    session.commit()
    return undo_service.make_delete_token(owner, item.id)


def payload_for(user, design: str, **fields) -> dict:
    document = ExternalDocument(
        user_id=user.id,
        kind="cv",
        title="Copy",
        canva_design_id=design,
        canva_url=LINK.format(design),
    )
    return trash_service.payload_of(document) | fields


def test_a_kept_copy_of_another_user_is_not_restored(auth_client, session, engine, user, other):
    # The copy is in the user's trash but names another owner: never restored.
    token = remember(session, user, payload_for(other, "DAGtheirs01"))

    auth_client.post("/undo/delete", data={"token": token}, headers=headers(auth_client))

    assert documents(engine, user) == []
    assert documents(engine, other) == []


def test_undo_never_links_into_someone_elses_job(auth_client, session, engine, user, other):
    their_job = apps.create(session, other, company="Secret", job_title="PM")
    payload = payload_for(user, "DAGcopy0001", application_id=their_job.id, _used_by=their_job.id)
    token = remember(session, user, payload)

    auth_client.post("/undo/delete", data={"token": token}, headers=headers(auth_client))

    (restored,) = documents(engine, user)
    assert restored.application_id is None
    assert fresh(engine, Application, their_job.id).canva_cv_id is None


@pytest.mark.parametrize("used_by", ["abc", -1, 2**70, None])
def test_undo_with_an_odd_used_by_restores_unlinked(auth_client, session, engine, user, used_by):
    token = remember(session, user, payload_for(user, "DAGcopy0001", _used_by=used_by))

    response = auth_client.post("/undo/delete", data={"token": token}, headers=headers(auth_client))

    assert response.status_code == 204
    (restored,) = documents(engine, user)
    assert restored.application_id is None


def test_undo_doesnt_link_back_into_a_sent_job(auth_client, session, engine, user, job):
    job.status = "applied"
    session.add(job)
    session.commit()
    token = remember(session, user, payload_for(user, "DAGcopy0001", _used_by=job.id))

    auth_client.post("/undo/delete", data={"token": token}, headers=headers(auth_client))

    assert len(documents(engine, user)) == 1
    assert fresh(engine, Application, job.id).canva_cv_id is None


# Was a bug (test-writer M15a1): restore linked back into an archived job.
def test_undo_doesnt_link_back_into_an_archived_job(auth_client, session, engine, user, job):
    job.archived = True
    session.add(job)
    session.commit()
    token = remember(session, user, payload_for(user, "DAGcopy0001", _used_by=job.id))

    auth_client.post("/undo/delete", data={"token": token}, headers=headers(auth_client))

    assert len(documents(engine, user)) == 1
    assert fresh(engine, Application, job.id).canva_cv_id is None


def test_a_locked_copy_in_the_trash_is_not_restored(auth_client, session, engine, user):
    # A sent copy is never deleted (D-208), so a locked one in the trash is not ours.
    token = remember(session, user, payload_for(user, "DAGsent0001", status="locked"))

    auth_client.post("/undo/delete", data={"token": token}, headers=headers(auth_client))

    assert documents(engine, user) == []


# --- Odd input ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "link",
    [
        LINK.format("DAGlong0001") + "?x=" + "a" * 2000,  # over 2000 characters
        "https://www.canva.com/design/" + "A" * 41,  # design id too long
        "https://www.canva.com/design/DAG12",  # design id too short
        "https://www.canva.com/design/DAGabc123\nhttps://evil.example",
        "https://www.canva.com/design/DAG<script>",
        "javascript:alert(1)//https://www.canva.com/design/DAGabc12345",
        "https://www.canva.com.evil.example/design/DAGabc12345",
        "http://www.canva.com/design/DAGabc12345",
        "",
    ],
    ids=[
        "oversized",
        "long id",
        "short id",
        "newline",
        "markup",
        "javascript",
        "lookalike host",
        "http",
        "empty",
    ],
)
def test_odd_links_save_nothing(auth_client, engine, user, link):
    response = add(auth_client, link=link)

    assert response.status_code == 200
    assert canva_service.BAD_LINK in response.text
    assert documents(engine, user) == []


def test_a_link_at_the_size_limit_is_stored_short(auth_client, engine, user):
    link = LINK.format("DAGlong0001") + "?x="
    link += "a" * (2000 - len(link))

    add(auth_client, link=link)

    (saved,) = documents(engine, user)
    assert saved.canva_url == LINK.format("DAGlong0001")


def test_an_oversized_link_doesnt_change_an_edit(auth_client, session, engine, user):
    mine = canva(session, user, "DAGmine0001", title="Mine")

    response = auth_client.post(
        f"/canva/{mine.id}",
        data={"title": "New", "link": LINK.format("DAGnew00001") + "?x=" + "a" * 2000},
        headers=headers(auth_client),
    )

    assert canva_service.BAD_LINK in response.text
    saved = fresh(engine, ExternalDocument, mine.id)
    assert (saved.title, saved.canva_design_id) == ("Mine", "DAGmine0001")


def test_editing_to_an_own_design_twice_is_refused(auth_client, session, engine, user):
    canva(session, user, "DAGfirst001", title="First")
    second = canva(session, user, "DAGsecond01", title="Second")

    response = auth_client.post(
        f"/canva/{second.id}",
        data={"title": "Second", "link": LINK.format("DAGfirst001")},
        headers=headers(auth_client),
    )

    assert "This design is already in Unfurl as" in response.text
    assert fresh(engine, ExternalDocument, second.id).canva_design_id == "DAGsecond01"


@pytest.mark.parametrize("title", ["   ", "\x00\x01\t\n", ""])
def test_a_blank_title_is_refused(auth_client, engine, user, title):
    response = add(auth_client, title=title)

    assert "Give it a title." in response.text
    assert documents(engine, user) == []


def test_too_many_form_fields_is_400(auth_client, engine, user):
    data = {"kind": "cv", "role": "master", "title": "CV", "link": LINK.format("DAGmaster01")}
    data |= {f"extra{n}": "x" for n in range(10)}

    response = auth_client.post("/canva", data=data, headers=headers(auth_client))

    assert response.status_code == 400
    assert documents(engine, user) == []


def test_a_copy_for_an_archived_job_is_refused(auth_client, session, engine, user, job):
    job.archived = True
    session.add(job)
    session.commit()

    response = add(
        auth_client,
        role="copy",
        link=LINK.format("DAGcopy0001"),
        application_id=str(job.id),
        from_application=str(job.id),
    )

    assert "Choose one of your applications." in response.text
    assert documents(engine, user) == []


@pytest.mark.parametrize("bad", ["abc", "0", "-1", str(2**70), "1.5", "1e3"])
def test_bad_document_ids_are_404_for_every_write(auth_client, bad):
    edit = auth_client.post(
        f"/canva/{bad}",
        data={"title": "x", "link": LINK.format("DAGabc12345")},
        headers=headers(auth_client),
    )
    delete = auth_client.delete(f"/canva/{bad}", headers=headers(auth_client))

    assert (edit.status_code, delete.status_code) == (404, 404)


@pytest.mark.parametrize("bad", ["abc", "0", "-1", str(2**70), ""])
def test_bad_ids_in_the_link_form_are_404(auth_client, session, engine, user, job, bad):
    copy = canva(session, user, "DAGcopy0001")

    by_document = auth_client.post(
        f"/applications/{job.id}/canva-cv", data={"document": bad}, headers=headers(auth_client)
    )
    by_job = auth_client.post(
        f"/applications/{bad or 'x'}/canva-cv",
        data={"document": copy.id},
        headers=headers(auth_client),
    )

    assert (by_document.status_code, by_job.status_code) == (404, 404)
    assert fresh(engine, Application, job.id).canva_cv_id is None


def test_a_missing_document_field_is_404(auth_client, job):
    response = auth_client.post(f"/applications/{job.id}/canva-cv", headers=headers(auth_client))

    assert response.status_code == 404


@pytest.mark.parametrize("bad", ["abc", "0", str(2**70)])
def test_bad_ids_on_unlink_are_404(auth_client, bad):
    response = auth_client.delete(f"/applications/{bad}/canva-cv", headers=headers(auth_client))

    assert response.status_code == 404


@pytest.mark.parametrize(
    "query", ["kind=photo", "role=owner", "application_id=abc", f"application_id={2**70}"]
)
def test_the_new_form_falls_back_on_odd_params(auth_client, query):
    response = auth_client.get(f"/canva/new?{query}")

    assert response.status_code == 200


def test_an_odd_kind_filter_shows_every_copy(auth_client, session, user):
    user.document_source = "canva"
    session.add(user)
    session.commit()
    canva(session, user, "DAGcopy0001", title="CV · One")
    canva(session, user, "DAGlett0001", title="Letter · One", kind="cover_letter")

    html = auth_client.get("/documents?kind=<script>").text

    assert "CV · One" in html and "Letter · One" in html
    assert "?kind=<script>" not in html  # the odd value is never written back


def test_a_copy_used_by_another_job_isnt_taken_twice(auth_client, session, engine, user, job):
    # The copy has no job of its own but another application uses it: the unique place
    # (canva_cv_id) refuses it with 409, not a server error.
    first = apps.create(session, user, company="First", job_title="PM")
    copy = canva(session, user, "DAGcopy0001")
    first.canva_cv_id = copy.id
    session.add(first)
    session.commit()

    response = auth_client.post(
        f"/applications/{job.id}/canva-cv", data={"document": copy.id}, headers=headers(auth_client)
    )

    assert response.status_code == 409
    assert fresh(engine, Application, job.id).canva_cv_id is None
    assert fresh(engine, Application, first.id).canva_cv_id == copy.id


# --- Rate limits ----------------------------------------------------------------------------------


def requests_for(client, session, user, job):
    copy = canva(session, user, "DAGcopy0001")
    return {
        "add": lambda: add(client, kind="photo"),  # refused, but still counted
        "edit": lambda: client.post(
            f"/canva/{copy.id}", data={"title": "", "link": ""}, headers=headers(client)
        ),
        "delete": lambda: client.delete("/canva/999999", headers=headers(client)),
        "link": lambda: client.post(
            f"/applications/{job.id}/canva-cv", data={"document": "x"}, headers=headers(client)
        ),
        "unlink": lambda: client.delete(
            f"/applications/{job.id}/canva-letter", headers=headers(client)
        ),
        "undo": lambda: client.post("/undo/delete", data={"token": "x"}, headers=headers(client)),
    }


@pytest.mark.parametrize("name", ["add", "edit", "delete", "link", "unlink", "undo"])
def test_writes_are_rate_limited(auth_client, session, user, job, name):
    send = requests_for(auth_client, session, user, job)[name]

    codes = [send().status_code for _ in range(61)]

    assert 429 not in codes[:60]
    assert codes[60] == 429


# --- The limit on Undo ----------------------------------------------------------------------------


def test_undo_respects_the_limit(auth_client, session, engine, user, monkeypatch):
    monkeypatch.setattr(canva_service, "MAX_PER_USER", 2)
    first = canva(session, user, "DAGfirst001")
    canva(session, user, "DAGsecond01")
    response = auth_client.delete(f"/canva/{first.id}", headers=headers(auth_client))
    assert response.headers["HX-Redirect"] == "/documents"
    (item,) = session.exec(select(DeletedItem).where(DeletedItem.user_id == user.id)).all()
    token = undo_service.make_delete_token(user, item.id)
    canva(session, user, "DAGthird001")  # the free place is taken again

    auth_client.post("/undo/delete", data={"token": token}, headers=headers(auth_client))

    assert sorted(d.canva_design_id for d in documents(engine, user)) == [
        "DAGsecond01",
        "DAGthird001",
    ]


def test_undo_twice_restores_once(auth_client, session, engine, user):
    copy = canva(session, user, "DAGcopy0001")
    item_id = canva_service.delete(session, user, copy)
    token = undo_service.make_delete_token(user, item_id)

    for _ in range(2):
        auth_client.post("/undo/delete", data={"token": token}, headers=headers(auth_client))

    assert len(documents(engine, user)) == 1


# --- Signed but odd Undo tokens for the Canva places ----------------------------------------------


def forged_undo(client, session, user, job, fields: dict, extra: dict | None = None):
    """Undo with a token signed by the app but written by hand (a leaked SECRET_KEY or a
    future bug in the token maker): the checks on its content must still hold."""
    newest = apps.newest_event_id(session, job)
    token = undo_service.make_change_token(user, job.id, [], newest, fields, extra)
    return client.post("/applications/undo", data={"token": token}, headers=headers(client))


def test_undo_never_links_someone_elses_copy(auth_client, session, engine, user, other, job):
    theirs = canva(session, other, "DAGtheirs01")

    response = forged_undo(auth_client, session, user, job, {"canva_cv_id": [theirs.id, None]})

    assert toast_of(response) == "Nothing to undo."
    assert fresh(engine, Application, job.id).canva_cv_id is None


def test_undo_never_moves_a_copy_to_someone_elses_job(
    auth_client, session, engine, user, other, job
):
    their_job = apps.create(session, other, company="Secret", job_title="PM")
    mine = canva(session, user, "DAGmine0001")
    apps.link_canva(session, user, job, mine)
    session.refresh(job)

    forged_undo(
        auth_client,
        session,
        user,
        job,
        {"canva_cv_id": [None, mine.id]},
        {"linked_canva_cv": [mine.id, their_job.id]},
    )

    assert fresh(engine, ExternalDocument, mine.id).application_id != their_job.id


def test_undo_never_deletes_someone_elses_copy(auth_client, session, engine, user, other, job):
    theirs = canva(session, other, "DAGtheirs01", application_id=job.id)

    forged_undo(auth_client, session, user, job, {}, {"created_canva_cv": theirs.id})

    assert fresh(engine, ExternalDocument, theirs.id) is not None


@pytest.mark.parametrize(
    "extra",
    [
        {"linked_canva_cv": "1"},
        {"linked_canva_cv": [1]},
        {"linked_canva_cv": ["1", None]},
        {"linked_canva_cv": [0, None]},
        {"linked_canva_letter": [1, "x"]},
        {"linked_canva_letter": [2**70, None]},
        {"created_canva_cv": -1},
        {"created_canva_letter": "1"},
        {"created_canva_letter": True},
    ],
)
def test_odd_canva_parts_of_a_token_are_nothing_to_undo(
    auth_client, session, engine, user, job, extra
):
    copy = canva(session, user, "DAGcopy0001")
    apps.link_canva(session, user, job, copy)
    session.refresh(job)

    response = forged_undo(auth_client, session, user, job, {}, extra)

    assert response.status_code == 204
    assert toast_of(response) == "Nothing to undo."
    assert fresh(engine, Application, job.id).canva_cv_id == copy.id


@pytest.mark.parametrize("value", ["1", -1, 0, 2**70, 1.5, True])
def test_odd_canva_field_values_are_nothing_to_undo(auth_client, session, user, job, value):
    response = forged_undo(auth_client, session, user, job, {"canva_letter_id": [value, None]})

    assert toast_of(response) == "Nothing to undo."


# --- Archived jobs and sent copies ----------------------------------------------------------------


def test_an_archived_job_keeps_its_copy(auth_client, session, engine, user, job):
    copy = canva(session, user, "DAGcopy0001")
    apps.link_canva(session, user, job, copy)
    job = session.get(Application, job.id)
    job.archived = True
    session.add(job)
    session.commit()

    response = auth_client.delete(f"/applications/{job.id}/canva-cv", headers=headers(auth_client))

    assert response.status_code == 409
    assert fresh(engine, Application, job.id).canva_cv_id == copy.id


def test_a_sent_copy_stays_linked(auth_client, session, engine, user, job):
    sent = canva(session, user, "DAGsent0001", status="locked", application_id=job.id)
    job.canva_cv_id = sent.id
    session.add(job)
    session.commit()

    response = auth_client.delete(f"/applications/{job.id}/canva-cv", headers=headers(auth_client))

    assert response.status_code == 409
    assert fresh(engine, Application, job.id).canva_cv_id == sent.id


def test_a_sent_copy_is_never_replaced_by_another(auth_client, session, engine, user, job):
    sent = canva(session, user, "DAGsent0001", status="locked", application_id=job.id)
    job.canva_cv_id = sent.id
    session.add(job)
    session.commit()
    newer = canva(session, user, "DAGnewer001")

    response = auth_client.post(
        f"/applications/{job.id}/canva-cv",
        data={"document": newer.id},
        headers=headers(auth_client),
    )

    assert response.status_code == 409
    assert fresh(engine, Application, job.id).canva_cv_id == sent.id
    assert fresh(engine, ExternalDocument, newer.id).application_id is None


def test_nothing_to_unlink_is_409(auth_client, job):
    response = auth_client.delete(f"/applications/{job.id}/canva-cv", headers=headers(auth_client))

    assert response.status_code == 409


# --- MCP tools ------------------------------------------------------------------------------------


def test_mcp_list_refuses_an_unknown_kind(session, user):
    with pytest.raises(m.Failed, match="kind must be"):
        m.list_canva_documents(session, user, kind="photo")


def test_mcp_list_filters_by_kind(session, user):
    canva(session, user, "DAGcopy0001", title="A CV")
    canva(session, user, "DAGlett0001", title="A letter", kind="cover_letter")

    result = m.list_canva_documents(session, user, kind="cover_letter")

    assert [d["title"] for d in result["copies"]] == ["A letter"]


def test_mcp_list_hides_someone_elses_job(session, user, other):
    # Defence in depth: a copy pointing to another user's job never names that job.
    their_job = apps.create(session, other, company="Secret Corp", job_title="PM")
    canva(session, user, "DAGcopy0001", application_id=their_job.id)

    (copy,) = m.list_canva_documents(session, user)["copies"]

    assert copy["application_id"] is None
    assert copy["application"] is None


def call_link(session, user, **args):
    values = {
        "kind": "cv",
        "role": "copy",
        "canva_url": LINK.format("DAGcopy0001"),
        "title": "CV · Northwind",
    } | args
    return m.link_canva_document(session, user, **values)


def test_mcp_a_master_has_no_job(session, engine, user, job):
    with pytest.raises(m.Failed, match="master belongs to no application"):
        call_link(session, user, role="master", application_id=job.id)

    assert documents(engine, user) == []


def test_mcp_refuses_an_oversized_link(session, engine, user):
    with pytest.raises(m.Failed, match="Canva design"):
        call_link(session, user, canva_url=LINK.format("DAGcopy0001") + "?x=" + "a" * 2000)

    assert documents(engine, user) == []


@pytest.mark.parametrize("bad", [0, -1, 2**70])
def test_mcp_refuses_odd_application_ids(session, engine, user, bad):
    with pytest.raises(m.Failed, match="not found"):
        call_link(session, user, application_id=bad)

    assert documents(engine, user) == []


def test_mcp_a_second_master_is_refused(session, engine, user):
    canva(session, user, "DAGmaster01", is_master=True)

    with pytest.raises(m.Failed, match="master CV already"):
        call_link(session, user, role="master", canva_url=LINK.format("DAGmaster02"))

    assert len(documents(engine, user)) == 1


def test_mcp_respects_the_limit(session, engine, user, monkeypatch):
    monkeypatch.setattr(canva_service, "MAX_PER_USER", 1)
    canva(session, user, "DAGfirst001")

    with pytest.raises(m.Failed, match="You can keep up to"):
        call_link(session, user)

    assert len(documents(engine, user)) == 1


def test_mcp_doesnt_return_someone_elses_design(session, engine, user, other):
    canva(session, other, "DAGcopy0001", title="Their title")

    result = call_link(session, user)

    assert result["created"] is True
    assert result["document"]["title"] == "CV · Northwind"
    assert fresh(engine, ExternalDocument, result["document"]["id"]).user_id == user.id


def test_mcp_doesnt_take_a_sent_place(session, engine, user, job):
    sent = canva(session, user, "DAGsent0001", status="locked", application_id=job.id)
    job.canva_cv_id = sent.id
    session.add(job)
    session.commit()

    result = call_link(session, user, application_id=job.id)

    assert (result["created"], result["linked_to_application"]) == (True, False)
    assert fresh(engine, Application, job.id).canva_cv_id == sent.id


def test_mcp_doesnt_move_a_known_copy_to_another_job(session, engine, user, job):
    first = apps.create(session, user, company="First", job_title="PM")
    copy = canva(session, user, "DAGcopy0001", application_id=first.id)

    result = call_link(session, user, application_id=job.id)

    assert (result["created"], result["linked_to_application"]) == (False, False)
    assert fresh(engine, ExternalDocument, copy.id).application_id == first.id
    assert fresh(engine, Application, job.id).canva_cv_id is None


def test_mcp_doesnt_link_a_known_master_as_a_copy(session, engine, user, job):
    canva(session, user, "DAGcopy0001", is_master=True)

    result = call_link(session, user, application_id=job.id)

    assert (result["created"], result["linked_to_application"]) == (False, False)
    assert fresh(engine, Application, job.id).canva_cv_id is None
