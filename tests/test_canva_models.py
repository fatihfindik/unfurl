"""Canva documents, the data model (M15a1, D-207): the table's own rules, the new
links, the setting, and what the data export shows."""

import json

import pytest
from sqlalchemy.exc import IntegrityError

from app.models import Application, ApplicationDocument, ExternalDocument
from app.services.auth_service import create_user
from tests.account_data import fill_account
from tests.helpers import csrf_token


def canva(user, design_id: str, **fields) -> ExternalDocument:
    return ExternalDocument(
        user_id=user.id,
        kind=fields.pop("kind", "cv"),
        title=fields.pop("title", "CV"),
        canva_design_id=design_id,
        canva_url=f"https://www.canva.com/design/{design_id}/edit",
        **fields,
    )


def test_a_new_user_keeps_the_unfurl_editors(user):
    assert user.document_source == "unfurl"


def test_one_master_per_kind(session, user):
    session.add(canva(user, "DAGaaaaaa1", is_master=True))
    session.add(canva(user, "DAGaaaaaa2", is_master=True, kind="cover_letter"))
    session.commit()

    session.add(canva(user, "DAGaaaaaa3", is_master=True))
    with pytest.raises(IntegrityError):
        session.commit()


def test_copies_are_not_limited_by_the_master_index(session, user):
    for n in range(3):
        session.add(canva(user, f"DAGcopy{n:04d}"))
    session.commit()


def test_a_design_is_added_once_per_user(session, user):
    other = create_user(
        session, email="other@example.com", password="a-long-password-1", full_name="Other"
    )
    session.add(canva(user, "DAGsame0001"))
    session.add(canva(other, "DAGsame0001"))  # another user may add the same design
    session.commit()

    session.add(canva(user, "DAGsame0001", title="Again"))
    with pytest.raises(IntegrityError):
        session.commit()


def test_an_application_uses_one_canva_copy_per_kind(session, user):
    copy = canva(user, "DAGlinked01")
    session.add(copy)
    session.commit()
    first = Application(user_id=user.id, company="A", job_title="PM", canva_cv_id=copy.id)
    second = Application(user_id=user.id, company="B", job_title="PM", canva_cv_id=copy.id)
    session.add(first)
    session.commit()

    session.add(second)
    with pytest.raises(IntegrityError):
        session.commit()


def test_deleting_a_copy_empties_the_links(session, user):
    copy = canva(user, "DAGgone0001")
    session.add(copy)
    session.commit()
    job = Application(user_id=user.id, company="A", job_title="PM", canva_cv_id=copy.id)
    session.add(job)
    session.commit()
    sent = ApplicationDocument(
        user_id=user.id,
        application_id=job.id,
        doc_type="cv",
        external_document_id=copy.id,
        content_snapshot={"title": "CV"},
    )
    session.add(sent)
    session.commit()

    session.delete(copy)
    session.commit()
    session.refresh(job)
    session.refresh(sent)

    assert job.canva_cv_id is None
    assert sent.external_document_id is None
    assert sent.content_snapshot == {"title": "CV"}  # what was sent stays


def test_the_export_has_canva_documents_without_the_file_path(auth_client, session, user):
    rows = fill_account(session, user)

    response = auth_client.post("/settings/export", data={"csrf_token": csrf_token(auth_client)})

    data = json.loads(response.content)
    by_title = {row["title"]: row for row in data["canva_documents"]}
    assert set(by_title) == {"CV · Master", "CV · Acme"}
    copy = by_title["CV · Acme"]
    assert copy["canva_url"] == "https://www.canva.com/design/DAGcopy0001/edit"
    assert copy["pdf_name"] == "CV Acme.pdf"
    assert copy["application_id"] == rows["job"].id
    assert "pdf_path" not in copy
    assert "sent/0123456789abcdef.pdf" not in response.text
    assert data["account"]["document_source"] == "unfurl"
