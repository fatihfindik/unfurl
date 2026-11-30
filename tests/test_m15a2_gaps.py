"""Sent PDFs and locks for Canva copies (M15a2, D-208): the authorization and error
cases the feature tests don't reach yet: logged-out access, other users' data, CSRF,
rate limits, odd ids and odd uploads, the quota with files waiting for Undo, database
paths that point outside sent/, forged Undo tokens with locked_external, the board
drag and the Undo of a deleted copy whose PDF is gone."""

import base64
import datetime as dt
import json

import pytest
from sqlmodel import Session, select

from app.models import Application, ApplicationDocument, DeletedItem, ExternalDocument, User
from app.models.base import as_utc
from app.services import application_service as apps
from app.services import sent_pdf_service, trash_service, undo_service
from app.services.auth_service import create_user
from tests.helpers import USER_PASSWORD, csrf_token, log_in

HTMX = {"HX-Request": "true"}
PDF = b"%PDF-1.7\n1 0 obj << >> endobj\ntrailer << >>\n%%EOF\n"
LINK = "https://www.canva.com/design/{}/edit"


def headers(client):
    return HTMX | {"X-CSRF-Token": csrf_token(client)}


def toast_of(response) -> str:
    return json.loads(response.headers["HX-Trigger"])["toast"]["message"]


def fresh(engine, model, row_id):
    with Session(engine) as check:
        return check.get(model, row_id)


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


def upload(client, document_id, data=PDF, name="cv.pdf"):
    return client.post(
        f"/canva/{document_id}/pdf",
        files={"pdf": (name, data, "application/pdf")},
        headers=headers(client),
    )


def stored_files(upload_dir) -> list:
    folder = upload_dir / "sent"
    return sorted(folder.iterdir()) if folder.exists() else []


PDF_SIZE = len(PDF)


def set_pdf_path(engine, document_id, path, size=PDF_SIZE):
    """Write a pdf_path straight into the database (a broken or changed value)."""
    with Session(engine) as change:
        row = change.get(ExternalDocument, document_id)
        row.pdf_path, row.pdf_name, row.pdf_size = path, "x.pdf", size
        change.add(row)
        change.commit()


def secret_file(upload_dir):
    """A file next to sent/ that no route may serve, export or delete."""
    upload_dir.mkdir(parents=True, exist_ok=True)
    secret = upload_dir / "secret.pdf"
    secret.write_bytes(PDF)
    return secret


@pytest.fixture
def job(session, user):
    return apps.create(session, user, company="Northwind Labs", job_title="Backend Engineer")


@pytest.fixture
def copy(session, user, job):
    document = canva(session, user, "DAGcopy0001")
    apps.link_canva(session, user, job, document)
    session.refresh(document)
    session.refresh(job)
    return document


@pytest.fixture
def other(session) -> User:
    return create_user(session, email="other@example.com", password="x" * 12, full_name="O")


# --- Logged out ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/canva/1/pdf"),
        ("post", "/canva/1/pdf"),
        ("delete", "/canva/1/pdf"),
        ("post", "/applications/1/canva-cv/send"),
        ("post", "/applications/1/canva-letter/send"),
    ],
)
def test_logged_out_is_sent_to_login(client, method, path):
    # With a valid CSRF token, so it's the login check that stops the request.
    kwargs = {"headers": {"X-CSRF-Token": csrf_token(client)}, "follow_redirects": False}
    if path.endswith("/pdf") and method == "post":
        kwargs["files"] = {"pdf": ("cv.pdf", PDF, "application/pdf")}

    response = getattr(client, method)(path, **kwargs)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")


def test_logged_out_writes_change_nothing(client, session, engine, user, copy, job, upload_dir):
    log_in(client)
    upload(client, copy.id)
    client.cookies.clear()
    saved = fresh(engine, ExternalDocument, copy.id).pdf_path
    send = {"headers": {"X-CSRF-Token": csrf_token(client)}, "follow_redirects": False}

    client.post(f"/canva/{copy.id}/pdf", files={"pdf": ("new.pdf", PDF, "x")}, **send)
    client.delete(f"/canva/{copy.id}/pdf", **send)
    client.post(f"/applications/{job.id}/canva-cv/send", **send)

    after = fresh(engine, ExternalDocument, copy.id)
    assert after.pdf_path == saved and after.pdf_name == "cv.pdf"
    assert not after.is_locked
    assert len(stored_files(upload_dir)) == 1


# --- CSRF ---------------------------------------------------------------------------------------


def test_upload_without_csrf_is_403(auth_client, engine, copy, upload_dir):
    response = auth_client.post(
        f"/canva/{copy.id}/pdf", files={"pdf": ("cv.pdf", PDF, "application/pdf")}, headers=HTMX
    )

    assert response.status_code == 403
    assert fresh(engine, ExternalDocument, copy.id).pdf_path is None
    assert stored_files(upload_dir) == []


def test_remove_without_csrf_is_403(auth_client, engine, copy, upload_dir):
    upload(auth_client, copy.id)

    response = auth_client.delete(f"/canva/{copy.id}/pdf", headers=HTMX | {"X-CSRF-Token": "wrong"})

    assert response.status_code == 403
    assert fresh(engine, ExternalDocument, copy.id).pdf_path is not None
    assert len(stored_files(upload_dir)) == 1


def test_lock_as_sent_without_csrf_is_403(auth_client, session, engine, user):
    job = apps.create(session, user, company="Later", job_title="PM")
    auth_client.post(
        f"/applications/{job.id}/status", data={"status": "applied"}, headers=headers(auth_client)
    )
    session.refresh(job)
    late = canva(session, user, "DAGlate0001")
    apps.link_canva(session, user, job, late)

    response = auth_client.post(f"/applications/{job.id}/canva-cv/send", headers=HTMX)

    assert response.status_code == 403
    assert not fresh(engine, ExternalDocument, late.id).is_locked


# --- Other users' data ---------------------------------------------------------------------------


def test_someone_elses_job_cant_be_locked_as_sent(auth_client, session, engine, other):
    their_job = apps.create(session, other, company="Secret", job_title="PM")
    their_job.status = "applied"
    session.add(their_job)
    session.commit()
    theirs = canva(session, other, "DAGtheirs01", application_id=their_job.id)
    their_job.canva_cv_id = theirs.id
    session.add(their_job)
    session.commit()

    response = auth_client.post(
        f"/applications/{their_job.id}/canva-cv/send", headers=headers(auth_client)
    )

    assert response.status_code == 404
    assert not fresh(engine, ExternalDocument, theirs.id).is_locked


def test_a_foreign_copy_in_the_place_is_not_locked(auth_client, session, engine, user, other):
    # A broken row: the user's sent job names another user's copy. It is never locked.
    job = apps.create(session, user, company="Later", job_title="PM")
    theirs = canva(session, other, "DAGtheirs01")
    job.status, job.canva_cv_id = "applied", theirs.id
    session.add(job)
    session.commit()

    response = auth_client.post(
        f"/applications/{job.id}/canva-cv/send", headers=headers(auth_client)
    )

    assert response.status_code == 409
    assert not fresh(engine, ExternalDocument, theirs.id).is_locked


def test_the_export_holds_only_the_users_pdfs(client, session, engine, user, other, upload_dir):
    theirs = canva(session, other, "DAGtheirs01")
    set_pdf_path(engine, theirs.id, sent_pdf_service.save(PDF + b"theirs"))
    log_in(client)

    response = client.post("/settings/export", data={"csrf_token": csrf_token(client)})

    assert json.loads(response.content)["sent_pdfs"] == []


def test_account_deletion_leaves_other_users_pdfs(client, session, engine, user, other, upload_dir):
    theirs = canva(session, other, "DAGtheirs01")
    set_pdf_path(engine, theirs.id, sent_pdf_service.save(PDF))
    user_id = user.id  # the object can't be read after the row is gone
    log_in(client)

    client.post(
        "/settings/delete-account",
        data={"password": USER_PASSWORD, "confirm": "DELETE"},
        headers=headers(client),
    )

    assert fresh(engine, User, user_id) is None
    assert len(stored_files(upload_dir)) == 1
    assert sent_pdf_service.file_of(fresh(engine, ExternalDocument, theirs.id).pdf_path)


# --- Odd ids and odd uploads ---------------------------------------------------------------------

BAD_IDS = ["abc", "0", "-1", "1.5", "99999999999999999999", "%20", "1e3"]


@pytest.mark.parametrize("bad", BAD_IDS)
def test_bad_ids_are_404(auth_client, bad):
    assert auth_client.get(f"/canva/{bad}/pdf").status_code == 404
    assert upload(auth_client, bad).status_code == 404
    assert auth_client.delete(f"/canva/{bad}/pdf", headers=headers(auth_client)).status_code == 404
    send = auth_client.post(f"/applications/{bad}/canva-cv/send", headers=headers(auth_client))
    assert send.status_code == 404


@pytest.mark.parametrize("kind", ["photo", "cover_letter", "CV", ""])
def test_an_unknown_kind_to_send_is_404(auth_client, job, kind):
    response = auth_client.post(
        f"/applications/{job.id}/canva-{kind}/send", headers=headers(auth_client)
    )

    assert response.status_code == 404


def test_no_pdf_to_download_is_404(auth_client, copy):
    assert auth_client.get(f"/canva/{copy.id}/pdf").status_code == 404


def test_no_pdf_to_remove_is_409(auth_client, copy):
    response = auth_client.delete(f"/canva/{copy.id}/pdf", headers=headers(auth_client))

    assert response.status_code == 409


def test_a_missing_file_field_saves_nothing(auth_client, engine, copy, upload_dir):
    response = auth_client.post(
        f"/canva/{copy.id}/pdf",
        files={"other": ("cv.pdf", PDF, "application/pdf")},
        headers=headers(auth_client),
    )

    assert toast_of(response) == sent_pdf_service.UNREADABLE
    assert fresh(engine, ExternalDocument, copy.id).pdf_path is None
    assert stored_files(upload_dir) == []


def test_a_text_field_instead_of_a_file_saves_nothing(auth_client, engine, copy, upload_dir):
    response = auth_client.post(
        f"/canva/{copy.id}/pdf", data={"pdf": "%PDF-1.7"}, headers=headers(auth_client)
    )

    assert toast_of(response) == sent_pdf_service.UNREADABLE
    assert fresh(engine, ExternalDocument, copy.id).pdf_path is None


def test_an_empty_file_saves_nothing(auth_client, engine, copy, upload_dir):
    response = upload(auth_client, copy.id, data=b"", name="empty.pdf")

    assert toast_of(response) == sent_pdf_service.WRONG_TYPE
    assert fresh(engine, ExternalDocument, copy.id).pdf_path is None
    assert stored_files(upload_dir) == []


def test_two_files_are_refused(auth_client, engine, copy, upload_dir):
    response = auth_client.post(
        f"/canva/{copy.id}/pdf",
        files=[("pdf", ("a.pdf", PDF, "application/pdf")), ("pdf", ("b.pdf", PDF, "x"))],
        headers=headers(auth_client),
    )

    assert response.status_code == 400
    assert fresh(engine, ExternalDocument, copy.id).pdf_path is None
    assert stored_files(upload_dir) == []


# "١٢٣" is "123" in Arabic digits: str.isdigit() says yes, int() would read it.
@pytest.mark.parametrize("length", ["abc", "-1", "1e3", "١٢٣".encode(), " 100", ""])
def test_an_odd_content_length_saves_nothing(auth_client, engine, copy, upload_dir, length):
    response = auth_client.post(
        f"/canva/{copy.id}/pdf",
        content=b"x",
        headers=headers(auth_client)
        | {"Content-Type": "multipart/form-data; boundary=x", "Content-Length": length},
    )

    assert response.status_code == 204
    assert toast_of(response) == sent_pdf_service.UNREADABLE
    assert fresh(engine, ExternalDocument, copy.id).pdf_path is None
    assert stored_files(upload_dir) == []


def test_no_content_length_saves_nothing(auth_client, engine, copy, upload_dir):
    def chunks():  # a streamed body is sent without Content-Length (chunked)
        yield b"--x\r\n"

    response = auth_client.post(
        f"/canva/{copy.id}/pdf",
        content=chunks(),
        headers=headers(auth_client) | {"Content-Type": "multipart/form-data; boundary=x"},
    )

    assert toast_of(response) == sent_pdf_service.UNREADABLE
    assert fresh(engine, ExternalDocument, copy.id).pdf_path is None


def test_a_body_bigger_than_its_content_length_is_still_capped(
    auth_client, engine, copy, upload_dir, monkeypatch
):
    # A client that lies about the size: the file read stops after MAX_BYTES + 1.
    monkeypatch.setattr(sent_pdf_service, "MAX_BYTES", 100)
    files = {"pdf": ("big.pdf", b"%PDF-" + b"x" * 500, "application/pdf")}
    request = auth_client.build_request(
        "POST", f"/canva/{copy.id}/pdf", files=files, headers=headers(auth_client)
    )
    request.headers["Content-Length"] = "10"

    response = auth_client.send(request)

    assert toast_of(response) == sent_pdf_service.TOO_BIG
    assert fresh(engine, ExternalDocument, copy.id).pdf_path is None
    assert stored_files(upload_dir) == []


# --- Rate limits ---------------------------------------------------------------------------------


def test_uploads_are_limited_to_20_an_hour(auth_client, copy):
    # Refused files count too: the limit protects the disk and the parser.
    codes = [upload(auth_client, copy.id, data=b"no").status_code for _ in range(21)]

    assert 429 not in codes[:20]
    assert codes[20] == 429


@pytest.mark.parametrize("path", ["/canva/{doc}/pdf", "/applications/{job}/canva-cv/send"])
def test_other_writes_are_limited_to_60_a_minute(auth_client, copy, job, path):
    url = path.format(doc=copy.id, job=job.id)
    method = auth_client.delete if url.endswith("/pdf") else auth_client.post

    codes = [method(url, headers=headers(auth_client)).status_code for _ in range(61)]

    assert 429 not in codes[:60]
    assert codes[60] == 429


# --- The quota counts files waiting for Undo ----------------------------------------------------


def test_a_deleted_copys_pdf_still_counts(auth_client, session, engine, user, copy, monkeypatch):
    upload(auth_client, copy.id)
    auth_client.delete(f"/canva/{copy.id}", headers=headers(auth_client))
    session.expunge(copy)  # SQLite may give the deleted copy's id to the next one
    second = canva(session, user, "DAGsecond01")
    monkeypatch.setattr(sent_pdf_service, "MAX_FILES", 1)

    response = upload(auth_client, second.id)

    assert toast_of(response) == sent_pdf_service.NO_ROOM
    assert fresh(engine, ExternalDocument, second.id).pdf_path is None


def test_a_deleted_copys_bytes_still_count(auth_client, session, engine, user, copy, monkeypatch):
    upload(auth_client, copy.id)
    auth_client.delete(f"/canva/{copy.id}", headers=headers(auth_client))
    session.expunge(copy)  # SQLite may give the deleted copy's id to the next one
    second = canva(session, user, "DAGsecond01")
    monkeypatch.setattr(sent_pdf_service, "MAX_TOTAL", 2 * len(PDF) - 1)

    assert toast_of(upload(auth_client, second.id)) == sent_pdf_service.NO_ROOM


def test_other_users_pdfs_dont_count(auth_client, session, engine, other, copy, monkeypatch):
    theirs = canva(session, other, "DAGtheirs01")
    set_pdf_path(engine, theirs.id, sent_pdf_service.save(PDF))
    monkeypatch.setattr(sent_pdf_service, "MAX_FILES", 1)

    assert toast_of(upload(auth_client, copy.id)) == "cv.pdf added."


@pytest.mark.parametrize("size", ["big", None, -5, 1.5])
def test_an_odd_size_in_the_trash_is_no_500(auth_client, session, user, copy, size):
    session.add(
        DeletedItem(
            user_id=user.id,
            kind="external_document",
            payload={"pdf_path": "sent/" + "a" * 32 + ".pdf", "pdf_size": size},
        )
    )
    session.commit()

    response = upload(auth_client, copy.id)

    assert response.status_code == 204


# --- A database path outside sent/ --------------------------------------------------------------

OUTSIDE = ["../secret.pdf", "sent/../secret.pdf", "secret.pdf", "/tmp/secret.pdf"]


@pytest.mark.parametrize("path", OUTSIDE)
def test_remove_never_deletes_a_file_outside(auth_client, engine, copy, upload_dir, path):
    secret = secret_file(upload_dir)
    set_pdf_path(engine, copy.id, path.replace("/tmp/secret.pdf", str(secret)))

    response = auth_client.delete(f"/canva/{copy.id}/pdf", headers=headers(auth_client))

    assert response.status_code == 204
    assert secret.read_bytes() == PDF
    assert fresh(engine, ExternalDocument, copy.id).pdf_path is None


@pytest.mark.parametrize("path", OUTSIDE)
def test_replace_never_deletes_a_file_outside(auth_client, engine, copy, upload_dir, path):
    secret = secret_file(upload_dir)
    set_pdf_path(engine, copy.id, path.replace("/tmp/secret.pdf", str(secret)))

    upload(auth_client, copy.id, name="new.pdf")

    assert secret.read_bytes() == PDF
    assert fresh(engine, ExternalDocument, copy.id).pdf_name == "new.pdf"


@pytest.mark.parametrize("path", OUTSIDE)
def test_absolute_and_odd_paths_are_never_served(auth_client, engine, copy, upload_dir, path):
    secret = secret_file(upload_dir)
    set_pdf_path(engine, copy.id, path.replace("/tmp/secret.pdf", str(secret)))

    assert auth_client.get(f"/canva/{copy.id}/pdf").status_code == 404


def test_a_link_inside_sent_is_never_followed(auth_client, engine, copy, upload_dir):
    # A name we could have made, but the file is a link to somewhere else.
    secret = secret_file(upload_dir)
    (upload_dir / "sent").mkdir()
    name = "sent/" + "b" * 32 + ".pdf"
    (upload_dir / name).symlink_to(secret)
    set_pdf_path(engine, copy.id, name)

    assert auth_client.get(f"/canva/{copy.id}/pdf").status_code == 404
    auth_client.delete(f"/canva/{copy.id}/pdf", headers=headers(auth_client))
    assert secret.read_bytes() == PDF


def test_the_export_skips_a_path_outside(auth_client, engine, copy, upload_dir):
    secret_file(upload_dir)
    set_pdf_path(engine, copy.id, "../secret.pdf")

    response = auth_client.post("/settings/export", data={"csrf_token": csrf_token(auth_client)})

    data = json.loads(response.content)
    assert data["sent_pdfs"] == []
    assert base64.b64encode(PDF).decode() not in response.text


def test_account_deletion_never_deletes_a_file_outside(
    auth_client, session, engine, user, copy, upload_dir
):
    secret = secret_file(upload_dir)
    set_pdf_path(engine, copy.id, "../secret.pdf")
    session.add(
        DeletedItem(
            user_id=user.id,
            kind="external_document",
            payload={"pdf_path": "sent/../secret.pdf", "pdf_size": 1},
        )
    )
    session.commit()
    user_id = user.id

    auth_client.post(
        "/settings/delete-account",
        data={"password": USER_PASSWORD, "confirm": "DELETE"},
        headers=headers(auth_client),
    )

    assert fresh(engine, User, user_id) is None
    assert secret.read_bytes() == PDF


@pytest.mark.parametrize("path", ["../secret.pdf", "sent/../secret.pdf", 5, None, ["x"]])
def test_the_purge_never_deletes_a_file_outside(session, user, upload_dir, path):
    secret = secret_file(upload_dir)
    item = DeletedItem(user_id=user.id, kind="external_document", payload={"pdf_path": path})
    session.add(item)
    session.commit()
    item.created_at = item.created_at - trash_service.KEEP - dt.timedelta(seconds=5)
    session.add(item)
    session.commit()

    trash_service.purge_old(session)
    session.commit()

    assert secret.read_bytes() == PDF
    assert session.exec(select(DeletedItem)).all() == []


def test_the_purge_keeps_a_pdf_still_waiting_for_undo(auth_client, session, copy, upload_dir):
    upload(auth_client, copy.id)
    auth_client.delete(f"/canva/{copy.id}", headers=headers(auth_client))

    trash_service.purge_old(session)
    session.commit()

    assert len(stored_files(upload_dir)) == 1


def test_the_purge_only_deletes_pdfs_of_canva_items(session, engine, user, copy, upload_dir):
    # Another kind of deleted item that happens to hold a pdf_path: not ours to delete.
    kept = sent_pdf_service.save(PDF)
    set_pdf_path(engine, copy.id, kept)
    item = DeletedItem(user_id=user.id, kind="cv", payload={"pdf_path": kept})
    session.add(item)
    session.commit()
    item.created_at = item.created_at - trash_service.KEEP - dt.timedelta(seconds=5)
    session.add(item)
    session.commit()

    trash_service.purge_old(session)
    session.commit()

    assert sent_pdf_service.file_of(kept) is not None


# --- Locks: the board drag, a locked copy's PDF -------------------------------------------------


def test_dragging_to_interview_locks_the_copy(auth_client, engine, copy, job):
    upload(auth_client, copy.id)

    response = auth_client.patch(
        f"/applications/{job.id}/move",
        data={"status": "interview", "after_id": ""},
        headers=headers(auth_client),
    )

    assert response.status_code == 204
    saved = fresh(engine, ExternalDocument, copy.id)
    assert saved.is_locked and saved.locked_at is not None
    with Session(engine) as check:
        (sent,) = check.exec(select(ApplicationDocument)).all()
    assert sent.external_document_id == copy.id
    token = json.loads(response.headers["HX-Trigger"])["toast"]["undo_token"]
    assert upload(auth_client, copy.id).status_code == 409

    auth_client.post("/applications/undo", data={"token": token}, headers=headers(auth_client))

    assert not fresh(engine, ExternalDocument, copy.id).is_locked
    assert fresh(engine, Application, job.id).status == "saved"


@pytest.mark.parametrize("status", ["saved", "rejected", "ghosted"])
def test_dragging_elsewhere_doesnt_lock(auth_client, engine, copy, job, status):
    auth_client.patch(
        f"/applications/{job.id}/move",
        data={"status": status, "after_id": ""},
        headers=headers(auth_client),
    )

    assert not fresh(engine, ExternalDocument, copy.id).is_locked


def test_lock_as_sent_on_an_archived_job_is_409(auth_client, session, engine, user, copy, job):
    job = session.get(Application, job.id)
    job.status, job.archived = "applied", True
    session.add(job)
    session.commit()

    response = auth_client.post(
        f"/applications/{job.id}/canva-cv/send", headers=headers(auth_client)
    )

    assert response.status_code == 409
    assert not fresh(engine, ExternalDocument, copy.id).is_locked


def test_the_pdf_of_a_locked_copy_is_still_downloaded(auth_client, session, engine, copy, job):
    upload(auth_client, copy.id)
    auth_client.post(
        f"/applications/{job.id}/status", data={"status": "applied"}, headers=headers(auth_client)
    )

    response = auth_client.get(f"/canva/{copy.id}/pdf")

    assert response.status_code == 200
    assert response.content == PDF


# --- Forged Undo tokens with locked_external ----------------------------------------------------


def forged_undo(client, session, user, job, extra: dict):
    """Undo with a token signed by the app but written by hand (a leaked SECRET_KEY or a
    future bug in the token maker): the checks on its content must still hold."""
    session.expire_all()
    job = session.get(Application, job.id)
    newest = apps.newest_event_id(session, job)
    token = undo_service.make_change_token(user, job.id, [], newest, {}, extra)
    return client.post("/applications/undo", data={"token": token}, headers=headers(client))


def locked_at(engine, document_id) -> str:
    return as_utc(fresh(engine, ExternalDocument, document_id).locked_at).isoformat()


def test_undo_never_unlocks_someone_elses_copy(auth_client, session, engine, user, other, job):
    their_job = apps.create(session, other, company="Secret", job_title="PM")
    theirs = canva(session, other, "DAGtheirs01")
    apps.link_canva(session, other, their_job, theirs)
    apps.move(session, other, their_job, "applied")
    stamp = locked_at(engine, theirs.id)

    forged_undo(auth_client, session, user, job, {"locked_external": [[theirs.id, stamp]]})

    assert fresh(engine, ExternalDocument, theirs.id).is_locked


def test_undo_never_unlocks_a_copy_of_another_job(auth_client, session, engine, user, job):
    second = apps.create(session, user, company="Second", job_title="PM")
    elsewhere = canva(session, user, "DAGelse0001")
    apps.link_canva(session, user, second, elsewhere)
    apps.move(session, user, second, "applied")
    stamp = locked_at(engine, elsewhere.id)

    forged_undo(auth_client, session, user, job, {"locked_external": [[elsewhere.id, stamp]]})

    assert fresh(engine, ExternalDocument, elsewhere.id).is_locked


@pytest.mark.parametrize(
    "stamp", ["2020-01-01T00:00:00+00:00", "", 0, None, ["x"], {"a": 1}, "WRONG"]
)
def test_undo_with_another_lock_time_keeps_the_lock(
    auth_client, session, engine, user, copy, job, stamp
):
    auth_client.post(
        f"/applications/{job.id}/status", data={"status": "applied"}, headers=headers(auth_client)
    )

    response = forged_undo(auth_client, session, user, job, {"locked_external": [[copy.id, stamp]]})

    assert response.status_code == 204
    assert fresh(engine, ExternalDocument, copy.id).is_locked


@pytest.mark.parametrize(
    "value",
    [
        "x",
        1,
        {"a": 1},
        [1],
        [[1]],
        [[1, "t", "u"]],
        [["1", "t"]],
        [[0, "t"]],
        [[-1, "t"]],
        [[2**70, "t"]],
        [[1.5, "t"]],
        [[True, "t"]],
        [None],
    ],
)
def test_odd_locked_external_is_nothing_to_undo(
    auth_client, session, engine, user, copy, job, value
):
    auth_client.post(
        f"/applications/{job.id}/status", data={"status": "applied"}, headers=headers(auth_client)
    )

    response = forged_undo(auth_client, session, user, job, {"locked_external": value})

    assert response.status_code == 204
    assert toast_of(response) == "Nothing to undo."
    assert fresh(engine, ExternalDocument, copy.id).is_locked
    assert fresh(engine, Application, job.id).status == "applied"


def test_a_real_token_of_another_user_is_nothing_to_undo(
    client, session, engine, user, other, copy, job
):
    log_in(client)
    response = client.post(
        f"/applications/{job.id}/status", data={"status": "applied"}, headers=headers(client)
    )
    token = json.loads(response.headers["HX-Trigger"])["toast"]["undo_token"]
    client.cookies.clear()
    log_in(client, "other@example.com", "x" * 12)

    answer = client.post("/applications/undo", data={"token": token}, headers=headers(client))

    assert toast_of(answer) == "Nothing to undo."
    assert fresh(engine, ExternalDocument, copy.id).is_locked


# --- Undo of a deleted copy whose PDF is gone ----------------------------------------------------


def delete_token(client, session, user, copy):
    client.delete(f"/canva/{copy.id}", headers=headers(client))
    (item,) = session.exec(select(DeletedItem).where(DeletedItem.user_id == user.id)).all()
    return item, undo_service.make_delete_token(user, item.id)


def restored_copy(engine, user) -> ExternalDocument:
    with Session(engine) as check:
        (row,) = check.exec(select(ExternalDocument).where(ExternalDocument.user_id == user.id))
        return row


def test_undo_of_a_copy_whose_pdf_is_gone(auth_client, session, engine, user, copy, upload_dir):
    upload(auth_client, copy.id)
    _, token = delete_token(auth_client, session, user, copy)
    for path in stored_files(upload_dir):
        path.unlink()

    response = auth_client.post("/undo/delete", data={"token": token}, headers=headers(auth_client))

    assert response.status_code == 204
    restored = restored_copy(engine, user)
    assert restored.canva_design_id == copy.canva_design_id
    assert restored.pdf_path is None and restored.pdf_name is None
    assert restored.pdf_size is None and restored.pdf_uploaded_at is None
    assert auth_client.get(f"/canva/{restored.id}/pdf").status_code == 404


@pytest.mark.parametrize("path", ["../secret.pdf", "sent/../secret.pdf", "/etc/hosts"])
def test_undo_never_restores_a_path_outside(
    auth_client, session, engine, user, copy, upload_dir, path
):
    secret_file(upload_dir)
    upload(auth_client, copy.id)
    item, token = delete_token(auth_client, session, user, copy)
    item.payload = item.payload | {"pdf_path": path}
    session.add(item)
    session.commit()

    auth_client.post("/undo/delete", data={"token": token}, headers=headers(auth_client))

    restored = restored_copy(engine, user)
    assert restored.pdf_path is None
    assert auth_client.get(f"/canva/{restored.id}/pdf").status_code == 404


def test_undo_by_another_user_restores_nothing(client, session, engine, user, other, copy):
    log_in(client)
    upload(client, copy.id)
    item, _ = delete_token(client, session, user, copy)
    client.cookies.clear()
    log_in(client, "other@example.com", "x" * 12)
    token = undo_service.make_delete_token(other, item.id)

    client.post("/undo/delete", data={"token": token}, headers=headers(client))

    with Session(engine) as check:
        assert check.exec(select(ExternalDocument)).all() == []
        assert check.get(DeletedItem, item.id) is not None


@pytest.mark.parametrize("path", [5, ["x"], {"a": 1}])
def test_undo_with_an_odd_pdf_path_is_no_500(auth_client, session, engine, user, copy, path):
    # Never written by the app; a broken copy may be refused, but never an error page.
    upload(auth_client, copy.id)
    item, token = delete_token(auth_client, session, user, copy)
    item.payload = item.payload | {"pdf_path": path}
    session.add(item)
    session.commit()

    response = auth_client.post("/undo/delete", data={"token": token}, headers=headers(auth_client))

    assert response.status_code == 204
    with Session(engine) as check:
        for row in check.exec(select(ExternalDocument)):
            assert row.pdf_path is None or isinstance(row.pdf_path, str)


# --- A copy locked while the PDF request runs (security review M15a2, L1) -------------------------


def lock_in_db(engine, document_id):
    """Another request (Applied, "Lock as sent") locks the copy in the meantime."""
    with Session(engine) as change:
        row = change.get(ExternalDocument, document_id)
        row.status, row.locked_at = "locked", dt.datetime.now(dt.UTC)
        change.add(row)
        change.commit()


def test_an_upload_racing_a_lock_is_409_and_keeps_the_sent_pdf(
    auth_client, engine, copy, upload_dir, monkeypatch
):
    upload(auth_client, copy.id)
    (sent_file,) = stored_files(upload_dir)
    check_room = sent_pdf_service.check_room

    def lock_then_check(session, user_id, *args, **kwargs):
        lock_in_db(engine, copy.id)  # after the route read the copy as a draft
        return check_room(session, user_id, *args, **kwargs)

    monkeypatch.setattr(sent_pdf_service, "check_room", lock_then_check)

    response = upload(auth_client, copy.id, PDF + b"v2", name="v2.pdf")

    assert response.status_code == 409
    saved = fresh(engine, ExternalDocument, copy.id)
    assert saved.pdf_name == "cv.pdf"
    assert stored_files(upload_dir) == [sent_file]  # the new file is gone again
    assert sent_file.read_bytes() == PDF


def test_a_remove_racing_a_lock_is_409_and_keeps_the_file(
    auth_client, engine, copy, upload_dir, monkeypatch
):
    from app.services import canva_service

    upload(auth_client, copy.id)
    get_owned = canva_service.get_owned

    def get_then_lock(session, user, document_id):
        document = get_owned(session, user, document_id)
        lock_in_db(engine, copy.id)
        return document

    monkeypatch.setattr(canva_service, "get_owned", get_then_lock)

    response = auth_client.delete(f"/canva/{copy.id}/pdf", headers=headers(auth_client))

    assert response.status_code == 409
    assert fresh(engine, ExternalDocument, copy.id).pdf_name == "cv.pdf"
    assert len(stored_files(upload_dir)) == 1


@pytest.mark.parametrize(
    "path",
    [
        "sent/" + "a" * 32 + ".pdf\n",  # `$` alone would let a newline through
        "xsent/" + "a" * 32 + ".pdf",
        "sent/" + "a" * 32 + ".pdf/..",
        "sent/" + "A" * 32 + ".pdf",
        "sent/" + "a" * 31 + ".pdf",
    ],
)
def test_only_paths_we_make_are_files(upload_dir, path):
    (upload_dir / "sent").mkdir(parents=True)
    (upload_dir / ("sent/" + "a" * 32 + ".pdf")).write_bytes(PDF)

    assert sent_pdf_service.file_of(path) is None
