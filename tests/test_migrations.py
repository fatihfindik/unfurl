from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

ROOT = Path(__file__).parent.parent


@pytest.fixture
def alembic_config(tmp_path) -> Config:
    """Alembic pointed at a fresh SQLite file that is deleted after the test."""
    config = Config(ROOT / "alembic.ini")
    config.set_main_option("sqlalchemy.url", f"sqlite:///{tmp_path / 'migrations.db'}")
    return config


def current_revision(url: str) -> str | None:
    engine = create_engine(url)
    with engine.connect() as connection:
        if not inspect(connection).has_table("alembic_version"):
            return None
        return connection.execute(text("SELECT version_num FROM alembic_version")).scalar()


def test_upgrade_and_downgrade_run_cleanly(alembic_config):
    url = alembic_config.get_main_option("sqlalchemy.url")

    command.upgrade(alembic_config, "head")
    assert current_revision(url) == "0029"

    command.downgrade(alembic_config, "base")
    assert current_revision(url) is None

    # Running the chain again must also work (no leftovers from the downgrade).
    command.upgrade(alembic_config, "head")
    assert current_revision(url) == "0029"


def test_models_and_migrations_are_in_sync(alembic_config):
    # Fails if a model was changed without generating a migration for it.
    command.upgrade(alembic_config, "head")
    command.check(alembic_config)


def test_0015_fills_in_canonical_links_like_url_service(alembic_config):
    # The migration keeps its own copy of canonical_url (D-138); both must agree.
    import importlib.util

    from tests.test_url_service import EXAMPLES

    path = ROOT / "alembic/versions/0015_add_application_canonical_url.py"
    spec = importlib.util.spec_from_file_location("migration_0015", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    for link, expected in EXAMPLES:
        assert migration.canonical_url(link) == expected, link

    # Saved jobs that exist before 0015 get their canonical link. (This plain engine
    # doesn't turn on SQLite's foreign keys, so no user row is needed.)
    url = alembic_config.get_main_option("sqlalchemy.url")
    command.upgrade(alembic_config, "0014")
    engine = create_engine(url)
    with engine.begin() as connection:
        for row_id, link in [(1, "https://www.karriere.at/jobs/7654321?x=1"), (2, None)]:
            connection.execute(
                text(
                    "INSERT INTO application (id, user_id, company, job_title, remote_type,"
                    " job_url, source, description_raw, status, position, archived,"
                    " next_action_manual, last_activity_at, created_at, updated_at)"
                    " VALUES (:id, 1, 'Acme', 'Dev', 'unknown', :link, 'manual', '', 'saved',"
                    " 0, 0, 0, '2026-01-01', '2026-01-01', '2026-01-01')"
                ),
                {"id": row_id, "link": link},
            )
    command.upgrade(alembic_config, "0015")
    with engine.connect() as connection:
        rows = connection.execute(
            text("SELECT id, canonical_url FROM application ORDER BY id")
        ).all()
    assert rows == [(1, "https://karriere.at/jobs/7654321"), (2, None)]


def test_0024_adds_and_removes_soft_delete_and_archive(alembic_config):
    # D-200, D-201: both columns come with 0024 and leave again on downgrade.
    url = alembic_config.get_main_option("sqlalchemy.url")

    def columns(table: str) -> set[str]:
        with create_engine(url).connect() as connection:
            return {column["name"] for column in inspect(connection).get_columns(table)}

    command.upgrade(alembic_config, "0024")
    assert "deleted_at" in columns("learningtask")
    assert "archived_at" in columns("learninggoal")

    command.downgrade(alembic_config, "0023")
    assert "deleted_at" not in columns("learningtask")
    assert "archived_at" not in columns("learninggoal")


def test_0025_adds_and_removes_canva_documents(alembic_config):
    # D-207: the table, the links on application and applicationdocument, and the
    # setting come with 0025 (existing users stay on "unfurl") and leave on downgrade.
    url = alembic_config.get_main_option("sqlalchemy.url")
    command.upgrade(alembic_config, "0024")
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO user (email, password_hash, full_name, is_verified,"
                " privacy_accepted_at, session_version, plan, created_at, updated_at)"
                " VALUES ('a@example.com', 'x', 'A', 1, '2026-11-29', 0, 'free',"
                " '2026-11-29', '2026-11-29')"
            )
        )
    command.upgrade(alembic_config, "0025")
    inspector = inspect(engine)
    assert "externaldocument" in inspector.get_table_names()
    columns = {c["name"] for c in inspector.get_columns("application")}
    assert {"canva_cv_id", "canva_letter_id"} <= columns
    assert "external_document_id" in {
        c["name"] for c in inspector.get_columns("applicationdocument")
    }
    with engine.connect() as connection:
        assert connection.execute(text("SELECT document_source FROM user")).scalar() == "unfurl"

    command.downgrade(alembic_config, "0024")
    inspector = inspect(engine)
    assert "externaldocument" not in inspector.get_table_names()
    assert "canva_cv_id" not in {c["name"] for c in inspector.get_columns("application")}
    assert "document_source" not in {c["name"] for c in inspector.get_columns("user")}
    engine.dispose()


def test_0026_adds_and_removes_fit_analyses_and_reviews(alembic_config):
    url = alembic_config.get_main_option("sqlalchemy.url")
    command.upgrade(alembic_config, "0026")
    with create_engine(url).connect() as connection:
        tables = set(inspect(connection).get_table_names())
    assert {"fitanalysis", "documentreview"} <= tables

    command.downgrade(alembic_config, "0025")
    with create_engine(url).connect() as connection:
        tables = set(inspect(connection).get_table_names())
    assert not {"fitanalysis", "documentreview"} & tables


def test_0027_adds_and_removes_practice_sessions(alembic_config):
    url = alembic_config.get_main_option("sqlalchemy.url")
    command.upgrade(alembic_config, "0027")
    with create_engine(url).connect() as connection:
        assert "practicesession" in inspect(connection).get_table_names()

    command.downgrade(alembic_config, "0026")
    with create_engine(url).connect() as connection:
        assert "practicesession" not in inspect(connection).get_table_names()


def test_0028_puts_interview_cards_into_a_default_stage(alembic_config):
    # D-218: every user gets one "Interview" stage and their interview cards (archived
    # ones too) go into it; other cards and users without jobs are fine too.
    url = alembic_config.get_main_option("sqlalchemy.url")
    command.upgrade(alembic_config, "0027")
    engine = create_engine(url)
    with engine.begin() as connection:
        for user_id in (1, 2):
            connection.execute(
                text(
                    "INSERT INTO user (id, email, password_hash, full_name, is_verified,"
                    " privacy_accepted_at, session_version, plan, document_source,"
                    " created_at, updated_at) VALUES (:id, :email, 'x', 'A', 1, '2026-12-01',"
                    " 0, 'free', 'unfurl', '2026-12-01', '2026-12-01')"
                ),
                {"id": user_id, "email": f"u{user_id}@example.com"},
            )
        for row_id, status, archived in [(1, "interview", 0), (2, "interview", 1), (3, "saved", 0)]:
            connection.execute(
                text(
                    "INSERT INTO application (id, user_id, company, job_title, remote_type,"
                    " source, description_raw, status, position, archived, next_action_manual,"
                    " last_activity_at, created_at, updated_at) VALUES (:id, 1, 'Acme', 'Dev',"
                    " 'unknown', 'manual', '', :status, 0, :archived, 0, '2026-12-01',"
                    " '2026-12-01', '2026-12-01')"
                ),
                {"id": row_id, "status": status, "archived": archived},
            )

    command.upgrade(alembic_config, "0028")
    with engine.connect() as connection:
        stages = connection.execute(
            text("SELECT id, user_id, name, position, deleted_at FROM interviewstage")
        ).all()
        assert sorted((s.user_id, s.name, s.position, s.deleted_at) for s in stages) == [
            (1, "Interview", 0, None),
            (2, "Interview", 0, None),
        ]
        first = next(s.id for s in stages if s.user_id == 1)
        links = connection.execute(
            text("SELECT id, interview_stage_id FROM application ORDER BY id")
        ).all()
        assert links == [(1, first), (2, first), (3, None)]

    command.downgrade(alembic_config, "0027")
    inspector = inspect(engine)
    assert "interviewstage" not in inspector.get_table_names()
    assert "interview_stage_id" not in {c["name"] for c in inspector.get_columns("application")}
    engine.dispose()


def test_0029_adds_deleted_at_to_applications(alembic_config):
    # D-226: a nullable column; existing applications are not deleted (NULL).
    url = alembic_config.get_main_option("sqlalchemy.url")
    command.upgrade(alembic_config, "0029")
    engine = create_engine(url)
    columns = {c["name"]: c for c in inspect(engine).get_columns("application")}
    assert columns["deleted_at"]["nullable"] is True
    indexes = {i["name"] for i in inspect(engine).get_indexes("application")}
    assert "ix_application_deleted_at" in indexes

    command.downgrade(alembic_config, "0028")
    assert "deleted_at" not in {c["name"] for c in inspect(engine).get_columns("application")}
    engine.dispose()
