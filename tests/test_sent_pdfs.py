"""Sent PDFs and locks for Canva copies (M15a2, D-208, SPEC §10.1, §10.2): upload,
download, replace, remove, the quota, the lock when a job is sent and its Undo, "Lock
as sent", MCP confirm_lock, Final check, the trash purge, account deletion, export."""

import datetime as dt
import json

import pytest
from sqlmodel import Session, select

from app import mcp_server as m
from app.models import Application, ApplicationDocument, DeletedItem, ExternalDocument
from app.services import application_service as apps
from app.services import sent_pdf_service, trash_service
from app.services.auth_service import create_user
from tests.helpers import csrf_token

HTMX = {"HX-Request": "true"}
PDF = b"%PDF-1.7\n1 0 obj << >> endobj\ntrailer << >>\n%%EOF\n"


def headers(client):
    return HTMX | {"X-CSRF-Token": csrf_token(client)}


def toast_of(response) -> str:
    return json.loads(response.headers["HX-Trigger"])["toast"]["message"]


def upload(client, document_id, data=PDF, name="CV Northwind.pdf"):
    return client.post(
        f"/canva/{document_id}/pdf",
        files={"pdf": (name, data, "application/pdf")},
        headers=headers(client),
    )


def fresh(engine, model, row_id):
    with Session(engine) as check:
        return check.get(model, row_id)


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
def copy(session, canva_user, job):
    document = ExternalDocument(
        user_id=canva_user.id,
        kind="cv",
        title="CV · Northwind",
        canva_design_id="DAGcopy0001",
        canva_url="https://www.canva.com/design/DAGcopy0001/edit",
    )
    session.add(document)
    session.commit()
    apps.link_canva(session, canva_user, job, document)
    session.refresh(document)
    return document


def stored_files(upload_dir) -> list:
    folder = upload_dir / "sent"
    return sorted(folder.iterdir()) if folder.exists() else []


# --- Upload and download -------------------------------------------------------------------------


def test_upload_and_download(auth_client, engine, copy, upload_dir):
    response = upload(auth_client, copy.id)

    assert response.status_code == 204
    assert toast_of(response) == "CV Northwind.pdf added."
    saved = fresh(engine, ExternalDocument, copy.id)
    assert saved.pdf_name == "CV Northwind.pdf"
    assert saved.pdf_size == len(PDF)
    assert saved.pdf_path.startswith("sent/") and saved.pdf_path.endswith(".pdf")
    assert "Northwind" not in saved.pdf_path  # the user's name is never a path
    (stored,) = stored_files(upload_dir)
    assert stored.read_bytes() == PDF

    download = auth_client.get(f"/canva/{copy.id}/pdf")

    assert download.status_code == 200
    assert download.content == PDF
    assert download.headers["content-type"] == "application/pdf"
    assert download.headers["content-disposition"].startswith("attachment;")
    assert "filename*=UTF-8''CV%20Northwind.pdf" in download.headers["content-disposition"]
    assert download.headers["x-content-type-options"] == "nosniff"
    assert "no-store" in download.headers["cache-control"]


@pytest.mark.parametrize(
    ("data", "name", "message"),
    [
        (b"<html>not a pdf</html>", "cv.pdf", sent_pdf_service.WRONG_TYPE),
        (PDF, "cv.exe", sent_pdf_service.WRONG_TYPE),
        (b"%PDF-" + b"x" * sent_pdf_service.MAX_BYTES, "big.pdf", sent_pdf_service.TOO_BIG),
    ],
    ids=["content", "name", "size"],
)
def test_what_is_refused(auth_client, engine, copy, upload_dir, data, name, message):
    response = upload(auth_client, copy.id, data, name)

    assert response.status_code == 204
    assert toast_of(response) == message
    assert fresh(engine, ExternalDocument, copy.id).pdf_path is None
    assert stored_files(upload_dir) == []


def test_a_request_too_big_is_refused_before_reading(auth_client, copy):
    response = auth_client.post(
        f"/canva/{copy.id}/pdf",
        content=b"x",
        headers=headers(auth_client)
        | {
            "Content-Type": "multipart/form-data; boundary=x",
            "Content-Length": str(sent_pdf_service.MAX_REQUEST_BYTES + 1),
        },
    )
    assert toast_of(response) == sent_pdf_service.TOO_BIG


def test_the_shown_name_is_cleaned(auth_client, engine, copy):
    upload(auth_client, copy.id, name="../../etc/passwd evil.pdf")

    assert fresh(engine, ExternalDocument, copy.id).pdf_name == "passwd evil.pdf"


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("C:\\Users\\me\\CV.pdf", "CV.pdf"),
        ("cv\x00\x1b[31m.pdf", "cv[31m.pdf"),
        ("notes", "notes.pdf"),
        ("", "document.pdf"),
        ("x" * 300 + ".pdf", "x" * 116 + ".pdf"),
    ],
)
def test_display_name(name, shown):
    assert sent_pdf_service.display_name(name) == shown


def test_replace_deletes_the_old_file(auth_client, engine, copy, upload_dir):
    upload(auth_client, copy.id)
    (first,) = stored_files(upload_dir)

    upload(auth_client, copy.id, PDF + b"v2", name="v2.pdf")

    (second,) = stored_files(upload_dir)
    assert second != first
    assert fresh(engine, ExternalDocument, copy.id).pdf_name == "v2.pdf"


def test_remove_deletes_the_file(auth_client, engine, copy, upload_dir):
    upload(auth_client, copy.id)

    response = auth_client.delete(f"/canva/{copy.id}/pdf", headers=headers(auth_client))

    assert response.status_code == 204
    assert fresh(engine, ExternalDocument, copy.id).pdf_path is None
    assert stored_files(upload_dir) == []


def test_the_quota(auth_client, engine, copy, monkeypatch):
    monkeypatch.setattr(sent_pdf_service, "MAX_TOTAL", len(PDF) - 1)

    response = upload(auth_client, copy.id)

    assert toast_of(response) == sent_pdf_service.NO_ROOM
    assert fresh(engine, ExternalDocument, copy.id).pdf_path is None


def test_replacing_frees_its_own_space(auth_client, engine, copy, monkeypatch):
    upload(auth_client, copy.id)
    monkeypatch.setattr(sent_pdf_service, "MAX_FILES", 1)

    response = upload(auth_client, copy.id, name="again.pdf")

    assert toast_of(response) == "again.pdf added."


def test_someone_elses_pdf_is_404(client, session, engine, copy, upload_dir):
    from tests.helpers import log_in

    with Session(engine) as change:
        row = change.get(ExternalDocument, copy.id)
        row.pdf_path = sent_pdf_service.save(PDF)
        row.pdf_name = "x.pdf"
        change.add(row)
        change.commit()
    create_user(session, email="other@example.com", password="x" * 12, full_name="O")
    log_in(client, "other@example.com", "x" * 12)

    assert client.get(f"/canva/{copy.id}/pdf").status_code == 404
    assert upload(client, copy.id).status_code == 404
    assert client.delete(f"/canva/{copy.id}/pdf", headers=headers(client)).status_code == 404
    assert fresh(engine, ExternalDocument, copy.id).pdf_name == "x.pdf"


def test_a_path_outside_the_folder_is_never_served(auth_client, engine, copy, upload_dir):
    upload_dir.mkdir(parents=True, exist_ok=True)
    (upload_dir / "secret.pdf").write_bytes(PDF)
    with Session(engine) as change:
        row = change.get(ExternalDocument, copy.id)
        row.pdf_path = "../secret.pdf"
        change.add(row)
        change.commit()

    assert auth_client.get(f"/canva/{copy.id}/pdf").status_code == 404
    assert sent_pdf_service.file_of("sent/../secret.pdf") is None


# --- Lock -----------------------------------------------------------------------------------------


def mark_applied(client, job):
    return client.post(
        f"/applications/{job.id}/status", data={"status": "applied"}, headers=headers(client)
    )


def test_applying_locks_the_copy_and_keeps_what_was_sent(auth_client, engine, copy, job):
    upload(auth_client, copy.id)

    response = mark_applied(auth_client, job)

    assert response.status_code == 204
    saved = fresh(engine, ExternalDocument, copy.id)
    assert saved.is_locked and saved.locked_at is not None
    with Session(engine) as check:
        (sent,) = check.exec(
            select(ApplicationDocument).where(ApplicationDocument.application_id == job.id)
        ).all()
    assert sent.external_document_id == copy.id
    assert sent.doc_type == "cv"
    assert sent.content_snapshot == {
        "source": "canva",
        "title": "CV · Northwind",
        "canva_url": "https://www.canva.com/design/DAGcopy0001/edit",
        "pdf_name": "CV Northwind.pdf",
        "pdf_size": len(PDF),
    }
    # Locked: the PDF and the copy don't change any more.
    assert upload(auth_client, copy.id).status_code == 409
    assert (
        auth_client.delete(f"/canva/{copy.id}/pdf", headers=headers(auth_client)).status_code == 409
    )
    assert auth_client.delete(f"/canva/{copy.id}", headers=headers(auth_client)).status_code == 409


def test_a_copy_without_pdf_is_locked_too(auth_client, engine, copy, job):
    mark_applied(auth_client, job)

    assert fresh(engine, ExternalDocument, copy.id).is_locked


def test_undo_unlocks(auth_client, engine, copy, job):
    response = mark_applied(auth_client, job)
    token = json.loads(response.headers["HX-Trigger"])["toast"]["undo_token"]

    auth_client.post("/applications/undo", data={"token": token}, headers=headers(auth_client))

    saved = fresh(engine, ExternalDocument, copy.id)
    assert not saved.is_locked and saved.locked_at is None
    assert fresh(engine, Application, job.id).status == "saved"
    with Session(engine) as check:
        assert check.exec(select(ApplicationDocument)).all() == []


def test_rejected_doesnt_lock(auth_client, engine, copy, job):
    auth_client.post(
        f"/applications/{job.id}/status", data={"status": "rejected"}, headers=headers(auth_client)
    )
    assert not fresh(engine, ExternalDocument, copy.id).is_locked


def test_lock_as_sent_for_a_copy_linked_after_applying(auth_client, session, engine, canva_user):
    job = apps.create(session, canva_user, company="Later", job_title="PM")
    auth_client.post(
        f"/applications/{job.id}/status", data={"status": "applied"}, headers=headers(auth_client)
    )
    late = ExternalDocument(
        user_id=canva_user.id,
        kind="cover_letter",
        title="Letter",
        canva_design_id="DAGlate0001",
        canva_url="https://www.canva.com/design/DAGlate0001/edit",
    )
    session.add(late)
    session.commit()
    session.refresh(job)
    apps.link_canva(session, canva_user, job, late)
    assert not fresh(engine, ExternalDocument, late.id).is_locked

    response = auth_client.post(
        f"/applications/{job.id}/canva-letter/send", headers=headers(auth_client)
    )

    assert response.status_code == 204
    assert fresh(engine, ExternalDocument, late.id).is_locked
    again = auth_client.post(
        f"/applications/{job.id}/canva-letter/send", headers=headers(auth_client)
    )
    assert again.status_code == 409


def test_lock_as_sent_needs_a_sent_job(auth_client, copy, job):
    response = auth_client.post(
        f"/applications/{job.id}/canva-cv/send", headers=headers(auth_client)
    )
    assert response.status_code == 409


def test_mcp_asks_before_locking_a_canva_copy(session, canva_user, copy, job):
    with pytest.raises(m.Failed, match="confirm_lock"):
        m.update_application_status(session, canva_user, job.id, "applied")

    m.update_application_status(session, canva_user, job.id, "applied", confirm_lock=True)
    session.expire_all()
    assert session.get(ExternalDocument, copy.id).is_locked


# --- Final check ----------------------------------------------------------------------------------


def test_final_check_asks_for_the_pdf(auth_client, copy, job):
    html = auth_client.get(f"/applications/{job.id}").text

    assert 'data-check="cv_pdf" data-status="warn"' in html
    assert "Add the CV PDF you send" in html  # not "cv" (manual test, 2026-11-30)
    assert 'data-check="letter_linked" data-status="warn"' in html
    assert f'hx-post="/canva/{copy.id}/pdf"' in html

    upload(auth_client, copy.id)
    html = auth_client.get(f"/applications/{job.id}").text

    assert 'data-check="cv_pdf" data-status="ok"' in html
    assert "CV Northwind.pdf" in html


def test_progress_shows_the_sent_pdf(auth_client, copy, job):
    upload(auth_client, copy.id)
    mark_applied(auth_client, job)

    html = auth_client.get(f"/applications/{job.id}").text

    assert "Sent · locked" in html
    assert f'href="/canva/{copy.id}/pdf"' in html
    assert "Sent PDF" in html


# --- Deleting, purge, account deletion, export ----------------------------------------------------


def test_a_deleted_copy_keeps_its_pdf_for_undo(auth_client, engine, canva_user, copy, upload_dir):
    upload(auth_client, copy.id)
    auth_client.delete(f"/canva/{copy.id}", headers=headers(auth_client))
    assert len(stored_files(upload_dir)) == 1  # still there for Undo
    html = auth_client.get("/documents").text
    token = html.split('data-undo-token="', 1)[1].split('"', 1)[0]

    auth_client.post("/undo/delete", data={"token": token}, headers=headers(auth_client))

    with Session(engine) as check:
        (restored,) = check.exec(
            select(ExternalDocument).where(ExternalDocument.user_id == canva_user.id)
        ).all()
    assert restored.pdf_name == "CV Northwind.pdf"
    assert sent_pdf_service.file_of(restored.pdf_path).read_bytes() == PDF


def test_the_purge_deletes_the_pdf_of_an_expired_copy(
    auth_client, session, engine, copy, upload_dir
):
    upload(auth_client, copy.id)
    auth_client.delete(f"/canva/{copy.id}", headers=headers(auth_client))
    with Session(engine) as change:
        item = change.exec(select(DeletedItem)).one()
        item.created_at = item.created_at - trash_service.KEEP - dt.timedelta(seconds=5)
        change.add(item)
        change.commit()

    with Session(engine) as purge:
        trash_service.purge_old(purge)
        purge.commit()

    assert stored_files(upload_dir) == []


def test_account_deletion_removes_every_pdf(
    auth_client, session, engine, canva_user, job, upload_dir
):
    from tests.helpers import USER_PASSWORD

    kept = ExternalDocument(
        user_id=canva_user.id,
        kind="cv",
        title="Kept",
        canva_design_id="DAGkept0001",
        canva_url="https://www.canva.com/design/DAGkept0001/edit",
    )
    waiting = ExternalDocument(
        user_id=canva_user.id,
        kind="cover_letter",
        title="Waiting",
        canva_design_id="DAGwait0001",
        canva_url="https://www.canva.com/design/DAGwait0001/edit",
    )
    session.add(kept)
    session.add(waiting)
    session.commit()
    upload(auth_client, kept.id)
    upload(auth_client, waiting.id, name="letter.pdf")
    auth_client.delete(f"/canva/{waiting.id}", headers=headers(auth_client))
    assert len(stored_files(upload_dir)) == 2

    auth_client.post(
        "/settings/delete-account",
        data={"password": USER_PASSWORD, "confirm": "DELETE"},
        headers=headers(auth_client),
    )

    assert stored_files(upload_dir) == []


def test_the_export_holds_the_pdfs(auth_client, copy):
    upload(auth_client, copy.id)

    response = auth_client.post("/settings/export", data={"csrf_token": csrf_token(auth_client)})

    import base64

    data = json.loads(response.content)
    (pdf,) = data["sent_pdfs"]
    assert pdf["canva_document_id"] == copy.id
    assert pdf["name"] == "CV Northwind.pdf"
    assert base64.b64decode(pdf["data"]) == PDF
    assert "pdf_path" not in data["canva_documents"][0]
