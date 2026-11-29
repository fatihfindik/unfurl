"""Canva copies on an application (M15a1, D-207): link, change, Undo, the rule "one
kind, one linked document", the Apply tab and the Documents card in Canva mode, and
the MCP tools list_canva_documents / link_canva_document."""

import asyncio
import json

import pytest
from sqlmodel import Session

from app import mcp_server as m
from app.models import Application, CVDocument, ExternalDocument
from app.services import application_service as apps
from app.services.auth_service import create_user
from tests.helpers import csrf_token

HTMX = {"HX-Request": "true"}


def headers(client):
    return HTMX | {"X-CSRF-Token": csrf_token(client)}


def canva(session, user, design: str, **fields) -> ExternalDocument:
    document = ExternalDocument(
        user_id=user.id,
        kind=fields.pop("kind", "cv"),
        title=fields.pop("title", f"CV {design}"),
        canva_design_id=design,
        canva_url=f"https://www.canva.com/design/{design}/edit",
        **fields,
    )
    session.add(document)
    session.commit()
    session.refresh(document)
    return document


def fresh(engine, model, row_id):
    with Session(engine) as check:
        return check.get(model, row_id)


def undo_token(response) -> str:
    return json.loads(response.headers["HX-Trigger"])["toast"]["undo_token"]


@pytest.fixture
def canva_user(session, user):
    user.document_source = "canva"
    session.add(user)
    session.commit()
    return user


@pytest.fixture
def job(session, user):
    return apps.create(session, user, company="Northwind Labs", job_title="Backend Engineer")


@pytest.fixture
def other(session):
    return create_user(session, email="other@example.com", password="x" * 12, full_name="O")


# --- Linking -----------------------------------------------------------------------------------


def test_link_a_copy_and_undo(auth_client, session, engine, canva_user, job):
    copy = canva(session, canva_user, "DAGcopy0001")

    response = auth_client.post(
        f"/applications/{job.id}/canva-cv", data={"document": copy.id}, headers=headers(auth_client)
    )

    assert response.status_code == 204
    assert fresh(engine, Application, job.id).canva_cv_id == copy.id
    assert fresh(engine, ExternalDocument, copy.id).application_id == job.id

    undo = auth_client.post(
        "/applications/undo",
        data={"token": undo_token(response)},
        headers=headers(auth_client),
    )

    assert undo.status_code in (200, 204)
    assert fresh(engine, Application, job.id).canva_cv_id is None
    assert fresh(engine, ExternalDocument, copy.id).application_id is None


def test_linking_a_canva_copy_unlinks_the_unfurl_cv(auth_client, session, engine, user, job):
    cv = CVDocument(user_id=user.id, title="Unfurl CV", language="en")
    session.add(cv)
    session.commit()
    apps.link_cv(session, user, job, cv)
    copy = canva(session, user, "DAGcopy0001")

    auth_client.post(
        f"/applications/{job.id}/canva-cv", data={"document": copy.id}, headers=headers(auth_client)
    )

    saved = fresh(engine, Application, job.id)
    assert (saved.cv_id, saved.canva_cv_id) == (None, copy.id)


def test_linking_an_unfurl_cv_unlinks_the_canva_copy(session, engine, user, job):
    copy = canva(session, user, "DAGcopy0001")
    apps.link_canva(session, user, job, copy)
    cv = CVDocument(user_id=user.id, title="Unfurl CV", language="en")
    session.add(cv)
    session.commit()

    apps.link_cv(session, user, job, cv)

    saved = fresh(engine, Application, job.id)
    assert (saved.cv_id, saved.canva_cv_id) == (cv.id, None)


def test_a_sent_unfurl_cv_is_never_replaced(auth_client, session, engine, user, job):
    sent = CVDocument(user_id=user.id, title="Sent", language="en", status="locked")
    session.add(sent)
    session.commit()
    job.cv_id = sent.id
    session.add(job)
    session.commit()
    copy = canva(session, user, "DAGcopy0001")

    response = auth_client.post(
        f"/applications/{job.id}/canva-cv", data={"document": copy.id}, headers=headers(auth_client)
    )

    assert response.status_code == 409
    assert fresh(engine, Application, job.id).cv_id == sent.id


def test_a_sent_canva_copy_blocks_an_unfurl_cv(session, user, job):
    sent = canva(session, user, "DAGsent0001", status="locked")
    job.canva_cv_id = sent.id
    session.add(job)
    session.commit()
    cv = CVDocument(user_id=user.id, title="Unfurl CV", language="en")
    session.add(cv)
    session.commit()

    assert apps.has_sent(session, user, job, CVDocument)
    with pytest.raises(apps.CannotLink):
        apps.link_cv(session, user, job, cv)


@pytest.mark.parametrize(
    "fields",
    [{"is_master": True}, {"status": "locked"}, {"kind": "cover_letter"}],
    ids=["master", "locked", "wrong kind"],
)
def test_what_cant_be_linked(auth_client, session, engine, user, job, fields):
    document = canva(session, user, "DAGnope0001", **fields)

    response = auth_client.post(
        f"/applications/{job.id}/canva-cv",
        data={"document": document.id},
        headers=headers(auth_client),
    )

    assert response.status_code in (409, 422)
    assert fresh(engine, Application, job.id).canva_cv_id is None


def test_a_copy_of_another_job_isnt_taken(auth_client, session, engine, user, job):
    first = apps.create(session, user, company="First", job_title="PM")
    copy = canva(session, user, "DAGcopy0001", application_id=first.id)

    response = auth_client.post(
        f"/applications/{job.id}/canva-cv", data={"document": copy.id}, headers=headers(auth_client)
    )

    assert response.status_code == 409


def test_archived_jobs_cant_link(auth_client, session, user, job):
    job.archived = True
    session.add(job)
    session.commit()
    copy = canva(session, user, "DAGcopy0001")

    response = auth_client.post(
        f"/applications/{job.id}/canva-cv", data={"document": copy.id}, headers=headers(auth_client)
    )

    assert response.status_code == 409


def test_unlink_and_undo(auth_client, session, engine, user, job):
    copy = canva(session, user, "DAGletter01", kind="cover_letter")
    apps.link_canva(session, user, job, copy)

    response = auth_client.delete(
        f"/applications/{job.id}/canva-letter", headers=headers(auth_client)
    )

    assert response.status_code == 204
    assert fresh(engine, Application, job.id).canva_letter_id is None
    auth_client.post(
        "/applications/undo",
        data={"token": undo_token(response)},
        headers=headers(auth_client),
    )
    assert fresh(engine, Application, job.id).canva_letter_id == copy.id


def test_someone_elses_job_and_copy_are_404(auth_client, session, user, other, job):
    theirs = canva(session, other, "DAGtheirs01")
    their_job = apps.create(session, other, company="Secret", job_title="PM")
    mine = canva(session, user, "DAGmine0001")

    assert (
        auth_client.post(
            f"/applications/{job.id}/canva-cv",
            data={"document": theirs.id},
            headers=headers(auth_client),
        ).status_code
        == 404
    )
    assert (
        auth_client.post(
            f"/applications/{their_job.id}/canva-cv",
            data={"document": mine.id},
            headers=headers(auth_client),
        ).status_code
        == 404
    )
    assert (
        auth_client.delete(
            f"/applications/{their_job.id}/canva-cv", headers=headers(auth_client)
        ).status_code
        == 404
    )


def test_an_unknown_kind_is_404(auth_client, job):
    response = auth_client.post(
        f"/applications/{job.id}/canva-photo", data={"document": 1}, headers=headers(auth_client)
    )
    assert response.status_code == 404


# --- The page in Canva mode ----------------------------------------------------------------------


def test_the_apply_tab_offers_canva_copies(auth_client, session, canva_user, job):
    canva(session, canva_user, "DAGmaster01", is_master=True, title="CV · Master")
    canva(session, canva_user, "DAGcopy0001", title="CV · Northwind")

    html = auth_client.get(f"/applications/{job.id}").text

    assert "Link the Canva copies you made for this job." in html
    assert "CV · Northwind" in html  # in the "Use" picker
    assert "Open master in Canva" in html
    assert f'data-dialog-url="/canva/new?kind=cv&role=copy&application_id={job.id}"' in html
    assert "Make a copy of your master for this job." not in html  # Unfurl's text


def test_a_linked_copy_prepares_the_job(auth_client, session, canva_user, job):
    copy = canva(session, canva_user, "DAGcopy0001", title="CV · Northwind")
    apps.link_canva(session, canva_user, job, copy)

    html = auth_client.get(f"/applications/{job.id}").text

    assert "Edit in Canva" in html
    assert "CV in Canva" in html  # Final check opened
    assert "I have applied · mark as applied" in html


def test_unfurl_mode_is_unchanged(auth_client, session, user, job):
    canva(session, user, "DAGcopy0001", title="CV · Northwind")

    html = auth_client.get(f"/applications/{job.id}").text

    assert "Make a copy of your master for this job." in html
    assert "Link Canva copy" not in html


def test_adding_a_copy_from_the_job_links_it(auth_client, session, engine, canva_user, job):
    response = auth_client.post(
        "/canva",
        data={
            "kind": "cv",
            "role": "copy",
            "title": "CV · Northwind",
            "link": "https://www.canva.com/design/DAGcopy0001/edit",
            "application_id": str(job.id),
            "from_application": str(job.id),
        },
        headers=headers(auth_client),
    )

    assert response.headers["HX-Redirect"] == f"/applications/{job.id}"
    saved = fresh(engine, Application, job.id)
    assert saved.canva_cv_id is not None


# --- MCP ------------------------------------------------------------------------------------------


def test_mcp_lists_masters_and_copies(session, user, job):
    canva(session, user, "DAGmaster01", is_master=True, title="CV · Master")
    canva(session, user, "DAGcopy0001", application_id=job.id, title="CV · Northwind")

    result = m.list_canva_documents(session, user)

    assert [d["title"] for d in result["masters"]] == ["CV · Master"]
    (copy,) = result["copies"]
    assert copy["application"] == "Northwind Labs · Backend Engineer"
    assert copy["canva_url"] == "https://www.canva.com/design/DAGcopy0001/edit"


def test_mcp_lists_only_the_users_documents(session, user, other):
    canva(session, other, "DAGtheirs01", title="Their secret CV")

    result = m.list_canva_documents(session, user)

    assert result == {"masters": [], "copies": []}


def test_mcp_adds_and_links_a_copy(session, engine, user, job):
    result = m.link_canva_document(
        session,
        user,
        kind="cv",
        role="copy",
        canva_url="https://www.canva.com/design/DAGcopy0001/abcTOKEN/view",
        title="CV · Northwind",
        application_id=job.id,
    )

    assert result["created"] is True
    assert result["linked_to_application"] is True
    assert result["document"]["canva_url"] == "https://www.canva.com/design/DAGcopy0001/edit"
    assert fresh(engine, Application, job.id).canva_cv_id == result["document"]["id"]


def test_mcp_returns_a_known_design_without_adding_it(session, engine, user):
    first = m.link_canva_document(
        session,
        user,
        kind="cv",
        role="master",
        canva_url="https://www.canva.com/design/DAGm0000001",
        title="CV · Master",
    )
    again = m.link_canva_document(
        session,
        user,
        kind="cv",
        role="copy",
        canva_url="https://www.canva.com/design/DAGm0000001",
        title="Other",
    )

    assert again["created"] is False
    assert again["document"]["id"] == first["document"]["id"]
    assert again["document"]["title"] == "CV · Master"


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ({"kind": "photo"}, "kind must be"),
        ({"role": "owner"}, "role must be"),
        ({"canva_url": "https://example.com/design/DAGx000001"}, "Canva design"),
        ({"title": ""}, "title"),
    ],
)
def test_mcp_checks_its_input(session, user, args, message):
    values = {
        "kind": "cv",
        "role": "copy",
        "canva_url": "https://www.canva.com/design/DAGcopy0001",
        "title": "CV",
    } | args

    with pytest.raises(m.Failed, match=message):
        m.link_canva_document(session, user, **values)


def test_mcp_refuses_someone_elses_or_an_archived_job(session, user, other, job):
    their_job = apps.create(session, other, company="Secret", job_title="PM")
    with pytest.raises(m.Failed, match="not found"):
        m.link_canva_document(
            session,
            user,
            kind="cv",
            role="copy",
            canva_url="https://www.canva.com/design/DAGcopy0001",
            title="CV",
            application_id=their_job.id,
        )
    job.archived = True
    session.add(job)
    session.commit()
    with pytest.raises(m.Failed, match="archived"):
        m.link_canva_document(
            session,
            user,
            kind="cv",
            role="copy",
            canva_url="https://www.canva.com/design/DAGcopy0001",
            title="CV",
            application_id=job.id,
        )


def test_mcp_tools_are_registered_read_and_write(engine, user):
    from mcp import Client

    async def main():
        async with Client(m.build_server(engine, user.id)) as client:
            return (await client.list_tools()).tools

    tools = {tool.name: tool for tool in asyncio.run(main())}

    assert tools["list_canva_documents"].annotations.read_only_hint is True
    assert tools["link_canva_document"].annotations.read_only_hint is False
    assert tools["link_canva_document"].annotations.destructive_hint is False


# --- Security review M15a1 ---------------------------------------------------------------------


def test_mcp_doesnt_replace_a_linked_draft(session, engine, user, job):
    # L1: a linked Unfurl CV stays; the new copy is only added.
    cv = CVDocument(user_id=user.id, title="Unfurl CV", language="en")
    session.add(cv)
    session.commit()
    apps.link_cv(session, user, job, cv)

    result = m.link_canva_document(
        session,
        user,
        kind="cv",
        role="copy",
        canva_url="https://www.canva.com/design/DAGcopy0001",
        title="CV · Northwind",
        application_id=job.id,
    )

    assert result["created"] is True
    assert result["linked_to_application"] is False
    saved = fresh(engine, Application, job.id)
    assert (saved.cv_id, saved.canva_cv_id) == (cv.id, None)


def test_adding_from_the_job_doesnt_replace_a_linked_copy(
    auth_client, session, engine, canva_user, job
):
    first = canva(session, canva_user, "DAGfirst001")
    apps.link_canva(session, canva_user, job, first)

    auth_client.post(
        "/canva",
        data={
            "kind": "cv",
            "role": "copy",
            "title": "Second",
            "link": "https://www.canva.com/design/DAGsecond01",
            "application_id": str(job.id),
            "from_application": str(job.id),
        },
        headers=headers(auth_client),
    )

    assert fresh(engine, Application, job.id).canva_cv_id == first.id


def test_restore_rebuilds_the_link_from_the_id(session, user):
    # L2: whatever the stored copy says, the link comes from the design id.
    from app.services import canva_service, trash_service

    payload = {
        "user_id": user.id,
        "kind": "cv",
        "is_master": False,
        "title": "CV",
        "canva_design_id": "DAGrestore1",
        "canva_url": "javascript:alert(1)",
        "status": "draft",
    }
    document = canva_service.restore(session, user, payload)
    assert document.canva_url == "https://www.canva.com/design/DAGrestore1/edit"

    with pytest.raises(trash_service.CannotRestore):
        canva_service.restore(session, user, payload | {"canva_design_id": "../x"})
