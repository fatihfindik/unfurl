"""Canva documents (M15a1, D-207, SPEC §6.5): the setting, the Documents page in Canva
mode, adding, editing and removing (with Undo), and that only Canva links are kept."""

import pytest
from sqlmodel import Session, select

from app.models import Application, ExternalDocument, User
from app.services import canva_service
from app.services.auth_service import create_user
from tests.helpers import csrf_token, log_in

HTMX = {"HX-Request": "true"}


def headers(client):
    return HTMX | {"X-CSRF-Token": csrf_token(client)}


def use_canva(session, user):
    user.document_source = "canva"
    session.add(user)
    session.commit()


def add(client, **fields):
    data = {"kind": "cv", "role": "master", "title": "CV · Master"} | fields
    data.setdefault("link", "https://www.canva.com/design/DAGmaster01/edit")
    return client.post("/canva", data=data, headers=headers(client))


def documents(engine, user) -> list[ExternalDocument]:
    with Session(engine) as check:
        return list(check.exec(select(ExternalDocument).where(ExternalDocument.user_id == user.id)))


def flash_of(client) -> str:
    html = client.get("/documents").text
    marker = 'id="page-flash" hidden data-message="'
    return html.split(marker, 1)[1].split('"', 1)[0] if marker in html else ""


def token_of(client) -> str:
    html = client.get("/documents").text
    marker = 'data-undo-token="'
    return html.split(marker, 1)[1].split('"', 1)[0]


# --- The link --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("link", "design"),
    [
        ("https://www.canva.com/design/DAGxyz12345/edit", "DAGxyz12345"),
        ("https://www.canva.com/design/DAGxyz12345/abcTOKEN/edit?utm=share#x", "DAGxyz12345"),
        ("  https://www.canva.com/design/DAG_x-y1/view  ", "DAG_x-y1"),
        ("https://www.canva.com/design/DAGxyz12345", "DAGxyz12345"),
    ],
)
def test_canva_links_give_their_design_id(link, design):
    assert canva_service.design_id_of(link) == design


@pytest.mark.parametrize(
    "link",
    [
        "http://www.canva.com/design/DAGxyz12345/edit",  # not https
        "https://canva.com/design/DAGxyz12345/edit",  # another host
        "https://www.canva.com.evil.example/design/DAGxyz12345/edit",
        "https://evil.example/https://www.canva.com/design/DAGxyz12345",
        "https://www.canva.com/folder/DAGxyz12345",
        "https://www.canva.com/design/abc/edit",  # id too short
        "https://www.canva.com/design/" + "A" * 41,  # id too long
        "javascript:alert(1)//https://www.canva.com/design/DAGxyz12345",
        "",
    ],
)
def test_other_links_are_refused(link):
    assert canva_service.design_id_of(link) is None


def test_the_stored_link_is_rebuilt_from_the_id(auth_client, engine, user):
    # A share token in the path, a query and a fragment are never kept.
    add(auth_client, link="https://www.canva.com/design/DAGmaster01/SECRETtoken/view?utm=x#y")

    (document,) = documents(engine, user)
    assert document.canva_design_id == "DAGmaster01"
    assert document.canva_url == "https://www.canva.com/design/DAGmaster01/edit"


def test_a_bad_link_comes_back_with_a_message(auth_client, engine, user):
    response = add(auth_client, link="https://example.com/design/DAGmaster01")

    assert response.status_code == 200
    assert "Paste the link of a Canva design" in response.text
    assert documents(engine, user) == []


# --- Setting and page ---------------------------------------------------------------------------


def test_settings_switches_the_documents_page(auth_client, engine, user):
    assert "Add CV" in auth_client.get("/documents").text

    response = auth_client.post(
        "/settings/documents",
        data={"document_source": "canva", "default_doc_language": "en"},
        headers=headers(auth_client),
    )

    assert response.status_code == 200
    with Session(engine) as check:
        assert check.get(User, user.id).document_source == "canva"
    html = auth_client.get("/documents").text
    assert "Add Canva document" in html
    assert "Add CV" not in html
    assert "Profile strength" not in html


def test_settings_refuses_an_unknown_source(auth_client, engine, user):
    response = auth_client.post(
        "/settings/documents",
        data={"document_source": "dropbox", "default_doc_language": "de"},
        headers=headers(auth_client),
    )

    assert "Choose where your documents live." in response.text
    with Session(engine) as check:
        saved = check.get(User, user.id)
        assert saved.document_source == "unfurl"
        assert saved.default_doc_language == "en"


def test_an_old_form_without_the_source_keeps_it(auth_client, session, engine, user):
    use_canva(session, user)
    auth_client.post(
        "/settings/documents", data={"default_doc_language": "de"}, headers=headers(auth_client)
    )

    with Session(engine) as check:
        assert check.get(User, user.id).document_source == "canva"


def test_the_canva_page_shows_masters_and_copies(auth_client, session, user):
    use_canva(session, user)
    job = Application(user_id=user.id, company="Northwind Labs", job_title="Backend Engineer")
    session.add(job)
    session.commit()
    add(auth_client)
    add(
        auth_client,
        role="copy",
        title="CV · Northwind",
        link="https://www.canva.com/design/DAGcopy0001/edit",
        application_id=str(job.id),
    )

    html = auth_client.get("/documents").text

    assert "CV · Master" in html
    assert "CV · Northwind" in html
    assert "Backend Engineer" in html
    assert 'href="https://www.canva.com/design/DAGcopy0001/edit"' in html
    assert 'rel="noopener noreferrer"' in html
    assert "Add master cover letter" in html  # no letter master yet


def test_the_copies_can_be_filtered_by_kind(auth_client, session, user):
    use_canva(session, user)
    add(
        auth_client, role="copy", title="A CV copy", link="https://www.canva.com/design/DAGcv000001"
    )
    add(
        auth_client,
        kind="cover_letter",
        role="copy",
        title="A letter copy",
        link="https://www.canva.com/design/DAGlet00001",
    )

    html = auth_client.get("/documents?kind=cover_letter").text

    assert "A letter copy" in html
    assert "A CV copy" not in html


# --- Adding --------------------------------------------------------------------------------------


def test_a_copy_points_to_the_master_and_the_job(auth_client, session, engine, user):
    job = Application(user_id=user.id, company="Northwind Labs", job_title="PM")
    session.add(job)
    session.commit()
    add(auth_client)

    response = add(
        auth_client,
        role="copy",
        title="CV · Northwind",
        link="https://www.canva.com/design/DAGcopy0001/edit",
        application_id=str(job.id),
    )

    assert response.headers["HX-Redirect"] == "/documents"
    master, copy = sorted(documents(engine, user), key=lambda d: d.id)
    assert copy.parent_id == master.id
    assert copy.application_id == job.id
    assert not copy.is_master


def test_one_master_per_kind(auth_client, engine, user):
    add(auth_client)

    response = add(auth_client, link="https://www.canva.com/design/DAGother001/edit")

    assert "You already have a master CV." in response.text
    assert len(documents(engine, user)) == 1


def test_the_same_design_is_added_once(auth_client, engine, user):
    add(auth_client)

    response = add(auth_client, role="copy", title="Again")

    assert "This design is already in Unfurl as" in response.text
    assert len(documents(engine, user)) == 1


def test_someone_elses_application_is_refused(auth_client, session, engine, user):
    other = create_user(
        session, email="other@example.com", password="a-long-password-1", full_name="Other"
    )
    theirs = Application(user_id=other.id, company="Secret", job_title="PM")
    session.add(theirs)
    session.commit()

    response = add(auth_client, role="copy", application_id=str(theirs.id))

    assert "Choose one of your applications." in response.text
    assert documents(engine, user) == []


@pytest.mark.parametrize(("field", "value"), [("kind", "photo"), ("role", "owner")])
def test_kind_and_role_are_checked(auth_client, engine, user, field, value):
    response = add(auth_client, **{field: value})

    assert response.status_code == 200
    assert documents(engine, user) == []


def test_the_title_is_cleaned_and_limited(auth_client, engine, user):
    add(auth_client, title="  CV\x00 · Master\n ")
    assert documents(engine, user)[0].title == "CV  · Master"

    response = add(
        auth_client, title="x" * 121, link="https://www.canva.com/design/DAGlong00001/edit"
    )
    assert "At most 120 characters." in response.text


def test_the_limit_per_user(auth_client, session, engine, user, monkeypatch):
    monkeypatch.setattr(canva_service, "MAX_PER_USER", 1)
    add(auth_client)

    response = add(auth_client, role="copy", link="https://www.canva.com/design/DAGcopy0001")

    assert "You can keep up to" in response.text
    assert len(documents(engine, user)) == 1


def test_the_new_form_preselects_from_the_job(auth_client, session, user):
    job = Application(user_id=user.id, company="Northwind Labs", job_title="PM")
    session.add(job)
    session.commit()

    html = auth_client.get(f"/canva/new?kind=cover_letter&application_id={job.id}").text

    assert 'value="Cover letter · Northwind Labs"' in html
    assert f'<option value="{job.id}" selected' in html


# --- Editing ------------------------------------------------------------------------------------


def test_edit_changes_title_and_link(auth_client, engine, user):
    add(auth_client)
    (document,) = documents(engine, user)

    response = auth_client.post(
        f"/canva/{document.id}",
        data={"title": "Renamed", "link": "https://www.canva.com/design/DAGnew000001/edit"},
        headers=headers(auth_client),
    )

    assert response.headers["HX-Redirect"] == "/documents"
    (saved,) = documents(engine, user)
    assert saved.title == "Renamed"
    assert saved.canva_url == "https://www.canva.com/design/DAGnew000001/edit"


def test_a_locked_copy_cant_be_edited_or_removed(auth_client, session, engine, user):
    add(auth_client)
    (document,) = documents(engine, user)
    with Session(engine) as change:
        row = change.get(ExternalDocument, document.id)
        row.status = "locked"
        change.add(row)
        change.commit()

    assert auth_client.get(f"/canva/{document.id}/edit").status_code == 409
    edit = auth_client.post(
        f"/canva/{document.id}",
        data={"title": "x", "link": document.canva_url},
        headers=headers(auth_client),
    )
    assert edit.status_code == 409
    assert (
        auth_client.delete(f"/canva/{document.id}", headers=headers(auth_client)).status_code == 409
    )
    assert len(documents(engine, user)) == 1


# --- Ownership -----------------------------------------------------------------------------------


def test_someone_elses_document_is_404(client, session, engine, user):
    theirs = create_user(
        session, email="other@example.com", password="a-long-password-1", full_name="Other"
    )
    session.add(
        ExternalDocument(
            user_id=theirs.id,
            kind="cv",
            title="Theirs",
            canva_design_id="DAGtheirs01",
            canva_url="https://www.canva.com/design/DAGtheirs01/edit",
        )
    )
    session.commit()
    (document,) = documents(engine, theirs)
    log_in(client)

    assert client.get(f"/canva/{document.id}/edit").status_code == 404
    post = client.post(
        f"/canva/{document.id}",
        data={"title": "Mine", "link": document.canva_url},
        headers=headers(client),
    )
    assert post.status_code == 404
    assert client.delete(f"/canva/{document.id}", headers=headers(client)).status_code == 404
    assert documents(engine, theirs)[0].title == "Theirs"


@pytest.mark.parametrize("bad", ["abc", "0", "-1", "99999999999"])
def test_bad_ids_are_404(auth_client, bad):
    assert auth_client.get(f"/canva/{bad}/edit").status_code == 404


def test_logged_out_is_sent_to_login(client):
    assert client.get("/canva/new", follow_redirects=False).status_code in (303, 401)


def test_writes_need_csrf(auth_client, engine, user):
    response = auth_client.post(
        "/canva",
        data={
            "kind": "cv",
            "role": "master",
            "title": "x",
            "link": "https://www.canva.com/design/DAGmaster01",
        },
        headers=HTMX,
    )
    assert response.status_code == 403
    assert documents(engine, user) == []


# --- Removing and Undo ---------------------------------------------------------------------


def test_remove_and_undo_links_the_copy_back(auth_client, session, engine, user):
    add(auth_client)
    job = Application(user_id=user.id, company="Northwind", job_title="PM")
    session.add(job)
    session.commit()
    add(
        auth_client,
        role="copy",
        title="CV · Northwind",
        link="https://www.canva.com/design/DAGcopy0001/edit",
        application_id=str(job.id),
    )
    copy = next(d for d in documents(engine, user) if not d.is_master)
    with Session(engine) as change:
        row = change.get(Application, job.id)
        row.canva_cv_id = copy.id
        change.add(row)
        change.commit()

    response = auth_client.delete(f"/canva/{copy.id}", headers=headers(auth_client))

    assert response.headers["HX-Redirect"] == "/documents"
    assert [d.title for d in documents(engine, user)] == ["CV · Master"]
    with Session(engine) as check:
        assert check.get(Application, job.id).canva_cv_id is None
    token = token_of(auth_client)

    undo = auth_client.post("/undo/delete", data={"token": token}, headers=headers(auth_client))

    assert undo.status_code == 204
    restored = next(d for d in documents(engine, user) if not d.is_master)
    assert restored.title == "CV · Northwind"
    assert restored.canva_url == "https://www.canva.com/design/DAGcopy0001/edit"
    assert restored.application_id == job.id
    with Session(engine) as check:
        assert check.get(Application, job.id).canva_cv_id == restored.id


def test_undo_doesnt_link_back_over_an_unfurl_cv(auth_client, session, engine, user):
    # One kind has one linked document (D-207): a job that got an Unfurl CV meanwhile
    # keeps it.
    from app.models import CVDocument

    job = Application(user_id=user.id, company="Northwind", job_title="PM")
    session.add(job)
    session.commit()
    add(auth_client, role="copy", application_id=str(job.id))
    (copy,) = documents(engine, user)
    with Session(engine) as change:
        row = change.get(Application, job.id)
        row.canva_cv_id = copy.id
        change.add(row)
        change.commit()
    auth_client.delete(f"/canva/{copy.id}", headers=headers(auth_client))
    token = token_of(auth_client)
    with Session(engine) as change:
        cv = CVDocument(user_id=user.id, title="Unfurl CV", language="en")
        change.add(cv)
        change.commit()
        row = change.get(Application, job.id)
        row.cv_id = cv.id
        change.add(row)
        change.commit()

    auth_client.post("/undo/delete", data={"token": token}, headers=headers(auth_client))

    with Session(engine) as check:
        assert check.get(Application, job.id).canva_cv_id is None
    assert len(documents(engine, user)) == 1


def test_undo_of_a_master_waits_for_a_free_place(auth_client, engine, user):
    add(auth_client)
    (master,) = documents(engine, user)
    auth_client.delete(f"/canva/{master.id}", headers=headers(auth_client))
    token = token_of(auth_client)
    add(auth_client, link="https://www.canva.com/design/DAGnewmast01", title="New master")

    auth_client.post("/undo/delete", data={"token": token}, headers=headers(auth_client))

    assert [d.title for d in documents(engine, user)] == ["New master"]
    assert flash_of(auth_client) == "Nothing to undo."


def test_removing_a_master_keeps_its_copies(auth_client, engine, user):
    add(auth_client)
    add(auth_client, role="copy", title="Copy", link="https://www.canva.com/design/DAGcopy0001")
    master = next(d for d in documents(engine, user) if d.is_master)

    auth_client.delete(f"/canva/{master.id}", headers=headers(auth_client))

    (copy,) = documents(engine, user)
    assert copy.title == "Copy"
    assert copy.parent_id is None
