"""The quick view panel on the board: the key facts of one job without leaving the
board (SPEC §6.7, §12 UX2-A; D-225)."""

import datetime as dt
import re

import pytest

from app.models import Application
from app.services import application_service as apps
from app.services import document_service as docs
from app.services.auth_service import create_user
from app.services.profile_service import get_or_create_profile


@pytest.fixture
def job(session, user) -> Application:
    return apps.create(
        session,
        user,
        company="Kranich Health",
        job_title="Senior PM",
        location="Vienna",
        remote_type="hybrid",
        job_url="https://example.com/jobs/1",
        salary_text="€70–80k",
    )


def peek(client, job):
    return client.get(f"/applications/{job.id}/peek")


# --- The panel -----------------------------------------------------------------------------------


def test_the_panel_shows_the_key_facts(auth_client, session, user, job):
    job.notes = "Ask Lena for a referral."
    session.add(job)
    session.commit()

    response = peek(auth_client, job)

    assert response.status_code == 200
    html = response.text
    assert f'data-peek-id="{job.id}"' in html and 'id="peek-title"' in html
    assert "Kranich Health" in html and "Senior PM" in html
    assert "Vienna · Hybrid" in html and "€70–80k" in html
    assert 'href="https://example.com/jobs/1"' in html and "View posting" in html
    assert "Next step" in html and "Ask Lena for a referral." in html
    assert "Recent activity" in html and "Saved" in html
    assert f'href="/applications/{job.id}"' in html and "Open full page" in html
    assert f'hx-post="/applications/{job.id}/archive"' in html


def test_empty_parts_are_left_out(auth_client, session, user):
    bare = apps.create(session, user, company="Bare Co", job_title="PM")

    html = peek(auth_client, bare).text

    assert "Notes" not in html  # no notes, no heading
    assert "Interview</h3>" not in html  # no interview date
    assert "View posting" not in html  # no link
    assert "Not linked yet" in html  # the two document rows are always there


def test_at_most_three_events_newest_first(auth_client, session, user, job):
    for text in ("First note", "Second note", "Third note", "Fourth note"):
        apps.add_note(session, user, job, text)

    html = peek(auth_client, job).text
    activity = re.search(r"Recent activity.*?</ol>", html, re.S).group(0)

    assert activity.count("<li") == 3
    assert "First note" not in activity and "Saved" not in activity
    assert activity.index("Fourth note") < activity.index("Second note")


def test_the_linked_cv_and_its_state(auth_client, session, user, job):
    get_or_create_profile(session, user)
    master = docs.create_cv(session, user, "Master CV", "en", "classic")
    copy = docs.copy_for_application(session, user, master, job, "Kranich · CV")
    apps.link_cv(session, user, job, copy)

    html = peek(auth_client, job).text

    assert "Kranich · CV · v1" in html and "Draft" in html


def test_an_interview_shows_its_line(auth_client, session, user, job):
    at = dt.datetime(2026, 12, 27, 9, 0, tzinfo=dt.UTC)
    apps.set_interview(session, user, job, at=at, interview_type="video", interview_with="Jonas")

    html = peek(auth_client, job).text

    assert "Interview</h3>" in html and "Video call" in html and "with Jonas" in html


def test_an_archived_job_offers_restore(auth_client, session, user, job):
    apps.archive(session, user, job)

    html = peek(auth_client, job).text

    assert "Archived · Saved" in html
    assert f'hx-post="/applications/{job.id}/restore"' in html
    assert "/archive" not in html and "/next-step/done" not in html


def test_text_is_escaped(auth_client, session, user):
    nasty = apps.create(session, user, company="<script>alert(1)</script>", job_title="PM")

    html = peek(auth_client, nasty).text

    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html


# --- Who may see it ------------------------------------------------------------------------------


def test_another_users_job_is_not_found(auth_client, session):
    other = create_user(session, email="other@example.com", password="x" * 12, full_name="O")
    theirs = apps.create(session, other, company="Their Co", job_title="PM")

    response = peek(auth_client, theirs)

    assert response.status_code == 404 and "Their Co" not in response.text


@pytest.mark.parametrize("bad_id", ["0", "-1", "abc", "99999999999999999999"])
def test_odd_ids_are_not_found(auth_client, bad_id):
    assert auth_client.get(f"/applications/{bad_id}/peek").status_code == 404


def test_logged_out_goes_to_login(client, job):
    response = client.get(f"/applications/{job.id}/peek", follow_redirects=False)

    assert response.status_code == 303 and response.headers["location"].startswith("/login")


def test_at_most_120_a_minute(auth_client, job):
    answers = [peek(auth_client, job).status_code for _ in range(121)]

    assert 429 not in answers[:120] and answers[120] == 429


# --- On the board --------------------------------------------------------------------------------


def test_the_board_has_the_panel_and_a_title_button_per_card(auth_client, job):
    html = auth_client.get("/").text

    dialog = re.search(r'<dialog id="peek".*?</dialog>', html, re.S).group(0)
    assert html.count('<dialog id="peek"') == 1
    assert 'aria-labelledby="peek-title"' in dialog
    assert "backdrop:" not in dialog  # not modal: the board stays usable (D-225)
    assert f'data-peek="{job.id}"' in html and 'aria-haspopup="dialog"' in html
    assert "Quick view Kranich Health" in html


def test_the_document_drawer_keeps_its_header_and_backdrop(auth_client, job):
    html = auth_client.get(f"/applications/{job.id}").text

    dialog = re.search(r'<dialog id="document-drawer".*?</dialog>', html, re.S).group(0)
    assert 'id="document-drawer-title"' in dialog and "backdrop:bg-black/40" in dialog


def test_another_users_document_never_shows(auth_client, session, user, job):
    # A broken link to someone else's CV or letter (never made by the app, but the
    # panel must not trust the ids): the panel says "Not linked yet".
    other = create_user(session, email="other@example.com", password="x" * 12, full_name="O")
    get_or_create_profile(session, other)
    theirs = docs.create_cv(session, other, "Their secret CV", "en", "classic")
    job.cv_id = theirs.id
    session.add(job)
    session.commit()

    html = peek(auth_client, job).text

    assert "Their secret CV" not in html and "Not linked yet" in html
