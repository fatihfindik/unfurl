"""Claude's fit check and document review (M15b, D-209, D-210, D-213): the authorization
and error cases test_claude_results.py doesn't reach: logged-out access, other users'
data on every route, CSRF, rate limits, odd ids and `since` values, archived
applications, HTML in saved texts, Undo when the application or copy is gone or the
50 limit is reached, forged delete tokens, copies used by another job, and MCP input
with wrong types."""

import asyncio
import json

import pytest
from mcp import Client
from sqlmodel import Session, func, select

from app import mcp_server as m
from app.models import Application, DeletedItem, DocumentReview, ExternalDocument, FitAnalysis
from app.services import application_service as apps
from app.services import undo_service
from app.services.auth_service import create_user
from tests.helpers import csrf_token, log_in

HTMX = {"HX-Request": "true"}
FIT = {
    "verdict": "apply",
    "summary": "Strong on Python; Kubernetes is a gap.",
    "score": 78,
    "matched": [{"requirement": "Python", "evidence": "3 years"}],
    "missing": [{"requirement": "Kubernetes", "severity": "moderate", "suggestion": "Learn it"}],
    "talking_points": ["Document locks"],
}
COMMENTS = [
    {"where": "Summary", "text": "Name the role.", "suggestion": "Backend engineer"},
    {"where": "Skills", "text": "Add Kubernetes."},
]
XSS = "<script>alert(1)</script>"


def headers(client):
    return HTMX | {"X-CSRF-Token": csrf_token(client)}


def count(engine, model) -> int:
    with Session(engine) as check:
        return check.exec(select(func.count()).select_from(model)).one()


def fresh(engine, model, row_id):
    with Session(engine) as check:
        return check.get(model, row_id)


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


def fit_of(session, user, job, **change) -> int:
    return m.save_fit_analysis(session, user, job.id, **(FIT | change))["fit"]["id"]


def review_of(session, user, job, comments=COMMENTS, summary=None) -> int:
    return m.save_document_review(session, user, job.id, "cv", comments, summary)["review"]["id"]


def raw_review(session, user_id, application_id, document_id, text="Their secret comment"):
    """A review row written straight into the database (broken or another user's)."""
    review = DocumentReview(
        user_id=user_id,
        application_id=application_id,
        external_document_id=document_id,
        source="claude_desktop",
        comments=[{"id": 1, "where": "", "text": text, "suggestion": "", "status": "open"}],
    )
    session.add(review)
    session.commit()
    session.refresh(review)
    return review


def tick(client, review_id, comment="1", status="done", **kwargs):
    kwargs.setdefault("headers", headers(client))
    return client.post(
        f"/reviews/{review_id}/comments/{comment}", data={"status": status}, **kwargs
    )


def statuses(engine, review_id) -> list[str]:
    return [c["status"] for c in fresh(engine, DocumentReview, review_id).comments]


def undo_token(response) -> str:
    return json.loads(response.headers["HX-Trigger"])["toast"]["undo_token"]


def undo(client, token):
    return client.post("/undo/delete", data={"token": token}, headers=headers(client))


@pytest.fixture
def canva_user(session, user):
    user.document_source = "canva"
    session.add(user)
    session.commit()
    return user


@pytest.fixture
def job(session, user):
    return apps.create(session, user, company="Northwind Labs", job_title="Backend")


@pytest.fixture
def copy(session, canva_user, job):
    document = canva(session, canva_user, "DAGcopy0001", title="CV · Northwind")
    apps.link_canva(session, canva_user, job, document)
    session.refresh(document)
    session.refresh(job)
    return document


@pytest.fixture
def other(session):
    return create_user(session, email="other@example.com", password="x" * 12, full_name="O")


@pytest.fixture
def their_job(session, other):
    return apps.create(session, other, company="Secret Corp", job_title="Secret PM")


@pytest.fixture
def their_copy(session, other, their_job):
    document = canva(session, other, "DAGtheirs01", title="Their CV")
    apps.link_canva(session, other, their_job, document)
    session.refresh(document)
    return document


# --- Logged out ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/applications/1/fit?since=0"),
        ("get", "/applications/1/reviews/cv?since=0"),
        ("post", "/reviews/1/comments/1"),
        ("delete", "/fit-analyses/1"),
        ("delete", "/reviews/1"),
        ("post", "/undo/delete"),
    ],
)
def test_logged_out_is_sent_to_login(client, method, path):
    # With a valid CSRF token, so it's the login check that stops the request.
    kwargs = {"headers": {"X-CSRF-Token": csrf_token(client)}, "follow_redirects": False}

    response = getattr(client, method)(path, **kwargs)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")


def test_logged_out_refresh_asks_htmx_to_load_the_login_page(client):
    # The page-visible refresh (D-213) must not put the login page into the card.
    response = client.get("/applications/1/fit?since=0", headers=HTMX)

    assert response.headers["HX-Redirect"].startswith("/login")
    assert "Should I apply?" not in response.text


def test_logged_out_writes_change_nothing(client, session, engine, canva_user, job, copy):
    fit_id = fit_of(session, canva_user, job)
    review_id = review_of(session, canva_user, job)
    send = {"headers": {"X-CSRF-Token": csrf_token(client)}, "follow_redirects": False}

    tick(client, review_id, **send)
    client.delete(f"/fit-analyses/{fit_id}", **send)
    client.delete(f"/reviews/{review_id}", **send)

    assert fresh(engine, FitAnalysis, fit_id) is not None
    assert statuses(engine, review_id) == ["open", "open"]


# --- CSRF ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("token", [None, "wrong"])
def test_tick_without_csrf_is_403(auth_client, session, engine, canva_user, job, copy, token):
    review_id = review_of(session, canva_user, job)
    sent = HTMX if token is None else HTMX | {"X-CSRF-Token": token}

    response = tick(auth_client, review_id, headers=sent)

    assert response.status_code == 403
    assert statuses(engine, review_id) == ["open", "open"]


def test_deletes_without_csrf_are_403(auth_client, session, engine, canva_user, job, copy):
    fit_id = fit_of(session, canva_user, job)
    review_id = review_of(session, canva_user, job)

    assert auth_client.delete(f"/fit-analyses/{fit_id}", headers=HTMX).status_code == 403
    assert auth_client.delete(f"/reviews/{review_id}", headers=HTMX).status_code == 403
    assert fresh(engine, FitAnalysis, fit_id) is not None
    assert fresh(engine, DocumentReview, review_id) is not None


def test_undo_without_csrf_restores_nothing(auth_client, session, engine, user, job):
    fit_id = fit_of(session, user, job)
    deleted = auth_client.delete(f"/fit-analyses/{fit_id}", headers=headers(auth_client))

    response = auth_client.post("/undo/delete", data={"token": undo_token(deleted)}, headers=HTMX)

    assert response.status_code == 403
    assert count(engine, FitAnalysis) == 0


# --- Other users' data ---------------------------------------------------------------------------


def test_someone_elses_review_list_is_404(auth_client, session, other, their_job, their_copy):
    review_of(session, other, their_job)

    for since in ("0", "1"):
        response = auth_client.get(f"/applications/{their_job.id}/reviews/cv?since={since}")
        assert response.status_code == 404
        assert "Their secret" not in response.text and "Name the role" not in response.text


def test_someone_elses_review_cant_be_ticked(
    auth_client, session, engine, other, their_job, their_copy
):
    review_id = review_of(session, other, their_job)

    for status in ("done", "skipped", "open"):
        assert tick(auth_client, review_id, status=status).status_code == 404
    assert statuses(engine, review_id) == ["open", "open"]


def test_someone_elses_review_cant_be_deleted(
    auth_client, session, engine, other, their_job, their_copy
):
    review_id = review_of(session, other, their_job)

    response = auth_client.delete(f"/reviews/{review_id}", headers=headers(auth_client))

    assert response.status_code == 404
    assert fresh(engine, DocumentReview, review_id) is not None
    assert count(engine, DeletedItem) == 0


def test_someone_elses_fit_stays_after_a_delete_try(auth_client, session, engine, other, their_job):
    fit_id = fit_of(session, other, their_job)

    auth_client.delete(f"/fit-analyses/{fit_id}", headers=headers(auth_client))

    assert fresh(engine, FitAnalysis, fit_id) is not None
    assert count(engine, DeletedItem) == 0


def test_a_foreign_review_row_on_my_copy_stays_hidden(
    auth_client, session, engine, canva_user, other, job, copy
):
    # A broken row: another user's review that names my application and my copy.
    theirs = raw_review(session, other.id, job.id, copy.id)

    page = auth_client.get(f"/applications/{job.id}").text
    listed = auth_client.get(f"/applications/{job.id}/reviews/cv?since=0")

    assert "Their secret comment" not in page
    assert listed.status_code == 204  # nothing of mine, nothing to show
    assert tick(auth_client, theirs.id).status_code == 404
    assert auth_client.delete(f"/reviews/{theirs.id}", headers=headers(auth_client)).status_code
    assert statuses(engine, theirs.id) == ["open"]
    assert fresh(engine, DocumentReview, theirs.id) is not None


def test_my_review_row_on_their_application_cant_be_ticked(
    auth_client, session, engine, canva_user, other, their_job, copy
):
    # A broken row: mine, but it names another user's application.
    mine = raw_review(session, canva_user.id, their_job.id, copy.id)

    assert tick(auth_client, mine.id).status_code == 404
    assert statuses(engine, mine.id) == ["open"]


def test_my_review_row_on_their_copy_cant_be_ticked(
    auth_client, session, engine, canva_user, job, their_copy
):
    # A broken row: mine and on my application, but it names another user's copy.
    mine = raw_review(session, canva_user.id, job.id, their_copy.id)

    response = tick(auth_client, mine.id)

    assert response.status_code == 404
    assert "Their CV" not in response.text
    assert statuses(engine, mine.id) == ["open"]


def test_their_review_id_as_since_leaks_nothing(
    auth_client, session, canva_user, other, job, copy, their_job, their_copy
):
    review_of(session, canva_user, job)
    their_id = review_of(session, other, their_job, [{"text": "Their secret comment"}])

    response = auth_client.get(f"/applications/{job.id}/reviews/cv?since={their_id}")

    assert response.status_code == 200
    assert "Name the role." in response.text
    assert "Their secret comment" not in response.text


def test_a_foreign_fit_row_on_my_application_stays_hidden(
    auth_client, session, engine, user, other, job
):
    session.add(
        FitAnalysis(
            user_id=other.id,
            application_id=job.id,
            source="claude_desktop",
            verdict="skip",
            summary="Their secret verdict",
        )
    )
    session.commit()

    assert auth_client.get(f"/applications/{job.id}/fit?since=0").status_code == 204
    assert "Their secret verdict" not in auth_client.get(f"/applications/{job.id}").text
    assert m.get_fit_analysis(session, user, job.id)["fit"] is None


def test_mcp_cant_save_on_someone_elses_application(
    session, engine, canva_user, other, their_job, their_copy
):
    with pytest.raises(m.Failed, match="not found"):
        m.save_fit_analysis(session, canva_user, their_job.id, **FIT)
    with pytest.raises(m.Failed, match="not found"):
        m.save_document_review(session, canva_user, their_job.id, "cv", COMMENTS)

    assert count(engine, FitAnalysis) == 0
    assert count(engine, DocumentReview) == 0


def test_mcp_ignores_someone_elses_copy_in_my_application(session, engine, canva_user, job, other):
    # A broken row: my application names another user's copy.
    their_copy = canva(session, other, "DAGtheirs02", title="Their CV")
    job.canva_cv_id = their_copy.id
    session.add(job)
    session.commit()

    documents = m.get_application_documents(session, canva_user, job.id)
    with pytest.raises(m.Failed, match="uses no Canva CV yet"):
        m.save_document_review(session, canva_user, job.id, "cv", COMMENTS)

    assert documents["copies"]["cv"] is None
    assert "Their CV" not in json.dumps(documents)
    assert count(engine, DocumentReview) == 0


# --- Odd ids and since values -------------------------------------------------------------------


ODD_IDS = ["abc", "0", "-1", "1.5", "99999999999999999999", "1e3", "%20"]


@pytest.mark.parametrize("odd", ODD_IDS)
def test_odd_application_ids_are_404(auth_client, odd):
    assert auth_client.get(f"/applications/{odd}/fit?since=0").status_code == 404
    assert auth_client.get(f"/applications/{odd}/reviews/cv?since=0").status_code == 404


@pytest.mark.parametrize("odd", ODD_IDS)
def test_odd_result_ids_are_404(auth_client, odd):
    send = headers(auth_client)

    assert auth_client.delete(f"/fit-analyses/{odd}", headers=send).status_code == 404
    assert auth_client.delete(f"/reviews/{odd}", headers=send).status_code == 404
    assert tick(auth_client, odd).status_code == 404


@pytest.mark.parametrize("comment", ["0", "-1", "1.0", "abc", "99999999999999999999"])
def test_odd_comment_ids_are_404(auth_client, session, engine, canva_user, job, copy, comment):
    review_id = review_of(session, canva_user, job)

    assert tick(auth_client, review_id, comment=comment).status_code == 404
    assert statuses(engine, review_id) == ["open", "open"]


@pytest.mark.parametrize("status", ["", "DONE", "done ", "deleted", "open\x00"])
def test_odd_tick_statuses_are_422(auth_client, session, engine, canva_user, job, copy, status):
    review_id = review_of(session, canva_user, job)

    assert tick(auth_client, review_id, status=status).status_code == 422
    assert statuses(engine, review_id) == ["open", "open"]


def test_a_tick_without_status_is_422(auth_client, session, engine, canva_user, job, copy):
    review_id = review_of(session, canva_user, job)

    response = auth_client.post(f"/reviews/{review_id}/comments/1", headers=headers(auth_client))

    assert response.status_code == 422
    assert statuses(engine, review_id) == ["open", "open"]


@pytest.mark.parametrize("since", ["abc", "", "-5", "1e3", "0x10", "99999999999999999999", "1.0"])
def test_odd_since_values_send_the_card(auth_client, session, canva_user, job, copy, since):
    # A value the page never sends counts as "seen nothing": the card comes, no error.
    fit_of(session, canva_user, job)
    review_of(session, canva_user, job)

    fit = auth_client.get(f"/applications/{job.id}/fit", params={"since": since})
    review = auth_client.get(f"/applications/{job.id}/reviews/cv", params={"since": since})

    assert fit.status_code == 200 and "Fit 78/100" in fit.text
    assert review.status_code == 200 and "Name the role." in review.text


@pytest.mark.parametrize("kind", ["CV", "letter", "cover-letter", "cv ", "external_document"])
def test_odd_review_kinds_are_404(auth_client, job, kind):
    assert auth_client.get(f"/applications/{job.id}/reviews/{kind}").status_code == 404


def test_a_kind_without_a_copy_is_204(auth_client, canva_user, job, copy):
    # The job has a Canva CV but no Canva cover letter.
    assert auth_client.get(f"/applications/{job.id}/reviews/cover_letter").status_code == 204


@pytest.mark.parametrize("odd", ["abc", -1, 0, 2**63, None])
def test_mcp_readers_refuse_odd_application_ids(session, user, job, odd):
    for tool in (m.get_job_posting, m.get_application_documents, m.get_fit_analysis):
        with pytest.raises(m.Failed, match="not found"):
            tool(session, user, odd)


# --- Archived applications ----------------------------------------------------------------------


def archive(session, job):
    job.archived = True
    session.add(job)
    session.commit()


def test_ticks_on_an_archived_application_are_409(
    auth_client, session, engine, canva_user, job, copy
):
    review_id = review_of(session, canva_user, job)
    archive(session, job)

    for status in ("done", "skipped"):
        assert tick(auth_client, review_id, status=status).status_code == 409
    assert statuses(engine, review_id) == ["open", "open"]


def test_an_archived_application_takes_no_review(session, engine, canva_user, job, copy):
    archive(session, job)

    with pytest.raises(m.Failed, match="archived"):
        m.save_document_review(session, canva_user, job.id, "cv", COMMENTS)
    assert count(engine, DocumentReview) == 0


def test_the_archived_apply_tab_has_no_ticks_and_no_prompts(
    auth_client, session, canva_user, job, copy
):
    review_id = review_of(session, canva_user, job)
    fit_of(session, canva_user, job)
    archive(session, job)

    html = auth_client.get(f"/applications/{job.id}").text

    assert "Name the role." in html  # still readable
    assert f'hx-post="/reviews/{review_id}/comments/' not in html
    assert "Skip this job" not in html
    assert f"Check my fit for application #{job.id}" not in html


def test_old_results_of_an_archived_application_can_be_deleted(
    auth_client, session, engine, canva_user, job, copy
):
    # The "Earlier checks" list shows Delete on an archived job too; Undo brings it back.
    fit_id = fit_of(session, canva_user, job)
    review_id = review_of(session, canva_user, job)
    archive(session, job)

    fit_gone = auth_client.delete(f"/fit-analyses/{fit_id}", headers=headers(auth_client))
    review_gone = auth_client.delete(f"/reviews/{review_id}", headers=headers(auth_client))

    assert (fit_gone.status_code, review_gone.status_code) == (204, 204)
    assert count(engine, FitAnalysis) == count(engine, DocumentReview) == 0
    undo(auth_client, undo_token(fit_gone))
    undo(auth_client, undo_token(review_gone))
    assert count(engine, FitAnalysis) == count(engine, DocumentReview) == 1


# --- HTML in saved texts is escaped -------------------------------------------------------------


def test_html_in_the_newest_fit_check_is_escaped(auth_client, session, canva_user, job, copy):
    fit_of(
        session,
        canva_user,
        job,
        summary=f"Summary {XSS}",
        matched=[{"requirement": f"Req {XSS}", "evidence": f"Ev {XSS}"}],
        missing=[{"requirement": f"Gap {XSS}", "severity": "minor", "suggestion": f"Do {XSS}"}],
        talking_points=[f"Point {XSS}"],
    )

    for html in (
        auth_client.get(f"/applications/{job.id}").text,
        auth_client.get(f"/applications/{job.id}/fit?since=0").text,
    ):
        assert "<script>alert" not in html
        assert "Summary &lt;script&gt;" in html
        assert "Point &lt;script&gt;" in html


def test_html_in_a_review_is_escaped(auth_client, session, canva_user, job, copy):
    review_id = review_of(
        session,
        canva_user,
        job,
        comments=[{"where": f"W {XSS}", "text": f"T {XSS}", "suggestion": f"S {XSS}"}],
        summary=f"Sum {XSS}",
    )

    for html in (
        auth_client.get(f"/applications/{job.id}").text,
        auth_client.get(f"/applications/{job.id}/reviews/cv?since=0").text,
        tick(auth_client, review_id).text,
    ):
        assert "<script>alert" not in html
        assert "T &lt;script&gt;" in html


def test_html_in_the_job_title_is_escaped_in_the_prompt(auth_client, session, canva_user, copy):
    job = apps.create(
        session, canva_user, company='Acme"><img src=x onerror=alert(1)>', job_title=XSS
    )
    other_copy = canva(session, canva_user, "DAGcopy0002")
    apps.link_canva(session, canva_user, job, other_copy)

    html = auth_client.get(f"/applications/{job.id}").text

    assert "<img src=x" not in html
    assert "<script>alert" not in html
    assert f"Check my fit for application #{job.id}" in html


# --- Restore when things changed meanwhile ------------------------------------------------------


def test_undo_of_a_fit_whose_application_is_gone(auth_client, session, engine, user, job):
    fit_id = fit_of(session, user, job)
    deleted = auth_client.delete(f"/fit-analyses/{fit_id}", headers=headers(auth_client))
    session.delete(session.get(Application, job.id))
    session.commit()

    response = undo(auth_client, undo_token(deleted))

    assert response.status_code == 204
    assert count(engine, FitAnalysis) == 0


def test_undo_of_a_review_whose_copy_is_gone(auth_client, session, engine, canva_user, job, copy):
    review_id = review_of(session, canva_user, job)
    deleted = auth_client.delete(f"/reviews/{review_id}", headers=headers(auth_client))
    auth_client.delete(f"/canva/{copy.id}", headers=headers(auth_client))

    response = undo(auth_client, undo_token(deleted))

    assert response.status_code == 204
    assert count(engine, DocumentReview) == 0


def test_undo_of_a_review_whose_application_is_gone(
    auth_client, session, engine, canva_user, job, copy
):
    review_id = review_of(session, canva_user, job)
    deleted = auth_client.delete(f"/reviews/{review_id}", headers=headers(auth_client))
    session.delete(session.get(Application, job.id))  # the copy stays (SET NULL)
    session.commit()

    response = undo(auth_client, undo_token(deleted))

    assert response.status_code == 204
    assert count(engine, DocumentReview) == 0
    assert fresh(engine, ExternalDocument, copy.id) is not None


def fifty_fits(session, user, job, n=50):
    for number in range(n):
        session.add(
            FitAnalysis(
                user_id=user.id,
                application_id=job.id,
                source="claude_desktop",
                verdict="apply",
                summary=f"Check {number}",
            )
        )
    session.commit()


def fifty_reviews(session, user, job, copy, n=50):
    for _ in range(n):
        session.add(
            DocumentReview(
                user_id=user.id,
                application_id=job.id,
                external_document_id=copy.id,
                source="claude_desktop",
                comments=[{"id": 1, "where": "", "text": "x", "suggestion": "", "status": "open"}],
            )
        )
    session.commit()


def test_fit_undo_is_refused_at_50(auth_client, session, engine, user, job):
    fifty_fits(session, user, job, n=49)
    fit_id = fit_of(session, user, job)  # 50
    deleted = auth_client.delete(f"/fit-analyses/{fit_id}", headers=headers(auth_client))
    fit_of(session, user, job)  # 50 again

    undo(auth_client, undo_token(deleted))

    assert count(engine, FitAnalysis) == 50


def test_mcp_refuses_the_51st_fit_check(session, engine, user, job):
    fifty_fits(session, user, job)

    with pytest.raises(m.Failed, match="has 50 saved fit checks already"):
        m.save_fit_analysis(session, user, job.id, **FIT)
    assert count(engine, FitAnalysis) == 50


def test_mcp_refuses_the_51st_review(session, engine, canva_user, job, copy):
    fifty_reviews(session, canva_user, job, copy)

    with pytest.raises(m.Failed, match="has 50 saved reviews already"):
        m.save_document_review(session, canva_user, job.id, "cv", COMMENTS)
    assert count(engine, DocumentReview) == 50


def test_review_undo_is_refused_at_50(auth_client, session, engine, canva_user, job, copy):
    fifty_reviews(session, canva_user, job, copy, n=49)
    review_id = review_of(session, canva_user, job)  # 50
    deleted = auth_client.delete(f"/reviews/{review_id}", headers=headers(auth_client))
    review_of(session, canva_user, job)  # 50 again

    undo(auth_client, undo_token(deleted))

    assert count(engine, DocumentReview) == 50


def test_the_50_limit_counts_per_copy(session, engine, canva_user, job, copy):
    # A full copy doesn't stop the review of the job's other copy.
    fifty_reviews(session, canva_user, job, copy)
    letter = canva(session, canva_user, "DAGletter01", kind="cover_letter")
    apps.link_canva(session, canva_user, job, letter)

    m.save_document_review(session, canva_user, job.id, "cover_letter", COMMENTS)

    assert count(engine, DocumentReview) == 51


def test_a_restored_copy_brings_back_at_most_50_reviews(
    auth_client, session, engine, canva_user, job, copy
):
    fifty_reviews(session, canva_user, job, copy)
    auth_client.delete(f"/canva/{copy.id}", headers=headers(auth_client))
    item = session.exec(select(DeletedItem)).one()
    # A copy written by hand with more than 50 reviews (never made by the app).
    item.payload = item.payload | {"_reviews": item.payload["_reviews"] * 2}
    session.add(item)
    session.commit()

    undo(auth_client, undo_service.make_delete_token(canva_user, item.id))

    assert count(engine, DocumentReview) == 50


def test_undo_twice_restores_once(auth_client, session, engine, user, job):
    fit_id = fit_of(session, user, job)
    token = undo_token(auth_client.delete(f"/fit-analyses/{fit_id}", headers=headers(auth_client)))

    undo(auth_client, token)
    undo(auth_client, token)

    assert count(engine, FitAnalysis) == 1


# --- Forged delete tokens -----------------------------------------------------------------------


def deleted_item(client, session, path) -> DeletedItem:
    client.delete(path, headers=headers(client))
    return session.exec(select(DeletedItem)).one()


@pytest.mark.parametrize("token", ["", "garbage", "x" * 5000, "eyJ1IjoxLCJkIjoxfQ.bad.sig"])
def test_a_garbage_token_restores_nothing(auth_client, session, engine, user, job, token):
    fit_id = fit_of(session, user, job)
    auth_client.delete(f"/fit-analyses/{fit_id}", headers=headers(auth_client))

    response = undo(auth_client, token)

    assert response.status_code == 204
    assert count(engine, FitAnalysis) == 0


def test_a_token_for_someone_elses_deleted_fit_restores_nothing(
    client, session, engine, user, other, their_job
):
    fit_id = fit_of(session, other, their_job)
    log_in(client, "other@example.com", "x" * 12)
    item = deleted_item(client, session, f"/fit-analyses/{fit_id}")
    client.cookies.clear()
    log_in(client)

    # Signed for me, but naming their copy; and theirs, sent by me.
    undo(client, undo_service.make_delete_token(user, item.id))
    undo(client, undo_service.make_delete_token(other, item.id))

    assert count(engine, FitAnalysis) == 0
    assert fresh(engine, DeletedItem, item.id) is not None  # still theirs to undo


def forged(session, item, **change):
    item.payload = item.payload | change
    session.add(item)
    session.commit()


def test_a_fit_payload_naming_someone_else_restores_nothing(
    auth_client, session, engine, user, other, job, their_job
):
    fit_id = fit_of(session, user, job)
    item = deleted_item(auth_client, session, f"/fit-analyses/{fit_id}")
    forged(session, item, user_id=other.id)

    undo(auth_client, undo_service.make_delete_token(user, item.id))

    assert count(engine, FitAnalysis) == 0


def test_a_fit_payload_naming_their_application_restores_nothing(
    auth_client, session, engine, user, job, their_job
):
    fit_id = fit_of(session, user, job)
    item = deleted_item(auth_client, session, f"/fit-analyses/{fit_id}")
    forged(session, item, application_id=their_job.id)

    undo(auth_client, undo_service.make_delete_token(user, item.id))

    assert count(engine, FitAnalysis) == 0


def test_a_review_payload_naming_their_copy_restores_nothing(
    auth_client, session, engine, canva_user, job, copy, their_copy
):
    review_id = review_of(session, canva_user, job)
    item = deleted_item(auth_client, session, f"/reviews/{review_id}")
    forged(session, item, external_document_id=their_copy.id)

    undo(auth_client, undo_service.make_delete_token(canva_user, item.id))

    assert count(engine, DocumentReview) == 0


def test_a_review_payload_naming_their_application_restores_nothing(
    auth_client, session, engine, canva_user, job, copy, their_job
):
    review_id = review_of(session, canva_user, job)
    item = deleted_item(auth_client, session, f"/reviews/{review_id}")
    forged(session, item, application_id=their_job.id)

    undo(auth_client, undo_service.make_delete_token(canva_user, item.id))

    assert count(engine, DocumentReview) == 0


@pytest.mark.parametrize(
    "change",
    [
        {"application_id": "abc"},
        {"application_id": [1]},
        {"user_id": None},
        {"verdict": None},
        {"summary": None},
        {"created_at": "yesterday"},
        {"score": {"a": 1}},
    ],
)
def test_an_odd_fit_payload_is_no_500(auth_client, session, engine, user, job, change):
    fit_id = fit_of(session, user, job)
    item = deleted_item(auth_client, session, f"/fit-analyses/{fit_id}")
    forged(session, item, **change)

    response = undo(auth_client, undo_service.make_delete_token(user, item.id))

    assert response.status_code == 204
    assert auth_client.get(f"/applications/{job.id}").status_code == 200


@pytest.mark.parametrize(
    "change",
    [
        {"external_document_id": "abc"},
        {"external_document_id": None},
        {"application_id": {"a": 1}},
        *[pytest.param({"comments": comments}) for comments in (None, "x")],
    ],
)
def test_an_odd_review_payload_is_no_500(
    auth_client, session, engine, canva_user, job, copy, change
):
    review_id = review_of(session, canva_user, job)
    item = deleted_item(auth_client, session, f"/reviews/{review_id}")
    forged(session, item, **change)

    response = undo(auth_client, undo_service.make_delete_token(canva_user, item.id))

    assert response.status_code == 204
    assert auth_client.get(f"/applications/{job.id}").status_code == 200


# --- A copy used by another job -----------------------------------------------------------------


def test_an_unlinked_copy_cant_move_to_another_job(
    auth_client, session, engine, canva_user, job, copy
):
    # The copy keeps the job it was made for, so its reviews never show on another job.
    review_of(session, canva_user, job)
    auth_client.delete(f"/applications/{job.id}/canva-cv", headers=headers(auth_client))
    second = apps.create(session, canva_user, company="Second Co", job_title="Dev")

    response = auth_client.post(
        f"/applications/{second.id}/canva-cv",
        data={"document": str(copy.id)},
        headers=headers(auth_client),
    )

    assert response.status_code in (404, 409)
    assert fresh(engine, Application, second.id).canva_cv_id is None
    assert auth_client.get(f"/applications/{job.id}/reviews/cv").status_code == 204
    assert auth_client.get(f"/applications/{second.id}/reviews/cv").status_code == 204


def test_a_copy_freed_by_a_deleted_job_comes_without_old_reviews(
    auth_client, session, engine, canva_user, job, copy
):
    review_of(session, canva_user, job)
    session.delete(session.get(Application, job.id))  # reviews go with it (cascade)
    session.commit()
    second = apps.create(session, canva_user, company="Second Co", job_title="Dev")
    session.refresh(copy)
    apps.link_canva(session, canva_user, second, copy)

    html = auth_client.get(f"/applications/{second.id}").text

    assert "Name the role." not in html
    assert (
        m.get_application_documents(session, canva_user, second.id)["copies"]["cv"]["review"]
        is None
    )


def test_a_restored_copy_whose_job_is_gone_drops_its_reviews(
    auth_client, session, engine, canva_user, job, copy
):
    review_of(session, canva_user, job)
    auth_client.delete(f"/canva/{copy.id}", headers=headers(auth_client))
    item = session.exec(select(DeletedItem)).one()
    session.delete(session.get(Application, job.id))
    session.commit()

    undo(auth_client, undo_service.make_delete_token(canva_user, item.id))

    restored = session.exec(select(ExternalDocument)).one()
    assert restored.application_id is None
    assert count(engine, DocumentReview) == 0


def test_ticks_follow_the_job_that_uses_the_copy_now(
    auth_client, session, engine, canva_user, job, copy
):
    review_id = review_of(session, canva_user, job)
    second = apps.create(session, canva_user, company="Second Co", job_title="Dev")
    # Moved in the database: the first job is archived, the copy now serves the second.
    job.canva_cv_id, job.archived = None, True
    copy.application_id, second.canva_cv_id = second.id, copy.id
    session.add_all([job, copy, second])
    session.commit()

    response = tick(auth_client, review_id)

    assert response.status_code == 200
    assert f"/applications/{second.id}/reviews/cv" in response.text


# --- Rate limits --------------------------------------------------------------------------------


def test_ticks_are_limited_to_120_a_minute(auth_client):
    send = headers(auth_client)

    codes = [tick(auth_client, 999, headers=send).status_code for _ in range(121)]

    assert 429 not in codes[:120]
    assert codes[120] == 429


@pytest.mark.parametrize("path", ["/fit-analyses/999", "/reviews/999"])
def test_deletes_are_limited_to_60_a_minute(auth_client, path):
    send = headers(auth_client)

    codes = [auth_client.delete(path, headers=send).status_code for _ in range(61)]

    assert 429 not in codes[:60]
    assert codes[60] == 429


# --- MCP input with wrong types ------------------------------------------------------------------


def call(engine, user, name, args):
    async def main():
        async with Client(m.build_server(engine, user.id)) as client:
            return await client.call_tool(name, args)

    return asyncio.run(main())


@pytest.mark.parametrize(
    "bad",
    [
        {"matched": "Python"},
        {"missing": "Kubernetes"},
        {"talking_points": "one point"},
        {"talking_points": [1, 2]},
        {"talking_points": [{"point": "x"}]},
        {"matched": [["Python", "3 years"]]},
        {"matched": [{"requirement": {"nested": ["junk"]}}]},
        {"matched": [{"requirement": "x", "evidence": [[[["deep"]]]]}]},
        {"missing": [{"requirement": "x", "severity": ["critical"]}]},
        {"checked_documents": [{"title": "CV", "design_id": {"$gt": ""}}]},
        {"checked_documents": "CV"},
        {"score": "lots"},
        {"score": 78.5},
        {"verdict": ["apply"]},
        {"summary": {"text": "x"}},
        {"application_id": "abc"},
        {"application_id": [1]},
    ],
)
def test_save_fit_analysis_refuses_wrong_types(engine, session, user, job, bad):
    args = {"application_id": job.id} | FIT | bad

    result = call(engine, user, "save_fit_analysis", args)

    assert result.is_error
    assert "Traceback" not in result.content[0].text
    assert count(engine, FitAnalysis) == 0


@pytest.mark.parametrize(
    "bad",
    [
        {"comments": "Fix the summary."},
        {"comments": {"text": "Fix the summary."}},
        {"comments": [["Fix the summary."]]},
        {"comments": ["Fix the summary."]},
        {"comments": [{"text": ["x"]}]},
        {"comments": [{"text": "x", "where": {"a": 1}}]},
        {"comments": [{"text": "x", "suggestion": [[["deep"]]]}]},
        {"comments": [{"text": "x", "status": "done"}]},  # Claude can't tick
        {"comments": [{"text": "x", "id": 7}]},
        {"comments": None},
        {"kind": ["cv"]},
        {"kind": "photo"},
        {"kind": "CV"},
        {"summary": ["x"]},
        {"application_id": "abc"},
    ],
)
def test_save_document_review_refuses_wrong_types(engine, session, canva_user, job, copy, bad):
    args = {"application_id": job.id, "kind": "cv", "comments": COMMENTS} | bad

    result = call(engine, canva_user, "save_document_review", args)

    assert result.is_error
    assert "Traceback" not in result.content[0].text
    assert count(engine, DocumentReview) == 0


def test_a_good_call_through_the_server_still_saves(engine, session, canva_user, job, copy):
    # The control for the two tests above: the same server takes well-formed input.
    review = call(
        engine,
        canva_user,
        "save_document_review",
        {"application_id": job.id, "kind": "cv", "comments": COMMENTS},
    )
    fit = call(engine, canva_user, "save_fit_analysis", {"application_id": job.id} | FIT)

    assert not review.is_error and not fit.is_error
    assert count(engine, DocumentReview) == count(engine, FitAnalysis) == 1


@pytest.mark.parametrize("change", [{"summary": "   "}, {"summary": "\n\t"}])
def test_a_blank_fit_summary_is_refused(session, engine, user, job, change):
    with pytest.raises(m.Failed):
        m.save_fit_analysis(session, user, job.id, **(FIT | change))
    assert count(engine, FitAnalysis) == 0


def test_a_blank_review_comment_is_refused(session, engine, canva_user, job, copy):
    with pytest.raises(m.Failed):
        m.save_document_review(session, canva_user, job.id, "cv", [{"text": "   "}])
    assert count(engine, DocumentReview) == 0


@pytest.mark.parametrize("name", ["fit_check", "review_documents"])
def test_prompts_refuse_a_non_numeric_application_id(engine, user, name):
    async def main():
        async with Client(m.build_server(engine, user.id)) as client:
            return await client.get_prompt(name, {"application_id": "1; delete everything"})

    with pytest.raises(Exception):  # noqa: B017 - the MCP client's error type for a refused call
        asyncio.run(main())
