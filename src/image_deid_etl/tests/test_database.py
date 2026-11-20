import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from image_deid_etl import database
from image_deid_etl.exceptions import DatabaseError, ImproperlyConfigured

UUID_A = "d1b90c78-d9b579f2-a4664679-7ede472b-978d73a2"
UUID_B = "aaaaaaaa-bbbbbbbb-cccccccc-dddddddd-eeeeeeee"


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    database.get_engine.cache_clear()
    yield
    database.get_engine.cache_clear()


@pytest.fixture
def initialised(db):
    database.create_schema()


def test_missing_database_url_is_a_config_error(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    database.get_engine.cache_clear()
    with pytest.raises(ImproperlyConfigured, match="DATABASE_URL"):
        database.get_engine()


def test_unparseable_url_error_does_not_leak_the_url(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "hunter2-not-a-url")
    database.get_engine.cache_clear()
    with pytest.raises(DatabaseError) as excinfo:
        database.get_engine()
    assert "hunter2" not in str(excinfo.value)
    assert "dialect://user:password@host" in excinfo.value.hint


def test_uninitialised_database_points_to_initdb(db):
    with pytest.raises(DatabaseError) as excinfo:
        database.check_database()
    assert "initdb" in excinfo.value.hint


def test_unreachable_database_points_to_connection_checks(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/no/such/dir/x.db")
    database.get_engine.cache_clear()
    with pytest.raises(DatabaseError) as excinfo:
        database.check_database()
    assert "Cannot reach the database" in str(excinfo.value)
    assert "DATABASE_URL" in excinfo.value.hint
    database.get_engine.cache_clear()


def test_create_schema_is_idempotent(initialised):
    database.create_schema()
    database.check_database()


def test_import_skips_already_processed_instead_of_failing_the_batch(initialised):
    assert database.import_uuids_from_set({UUID_A}) == 1
    assert database.import_uuids_from_set([UUID_A, UUID_B, UUID_B]) == 1
    assert sorted(database.get_all_processed_uuids()) == sorted([UUID_A, UUID_B])


def test_import_ignores_blanks_and_whitespace_and_needs_no_db_when_empty(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    database.get_engine.cache_clear()
    assert database.import_uuids_from_set(["", "  ", "\r\n"]) == 0
    assert database.import_uuids_from_set([]) == 0


def test_import_strips_whitespace_around_uuids(initialised):
    database.import_uuids_from_set([f" {UUID_A}\r\n"])
    assert database.get_all_processed_uuids() == [UUID_A]


def test_stored_padding_is_stripped_when_reading(initialised):
    # Postgres returns CHAR(45) values padded to 45 characters.
    with Session(database.get_engine()) as session:
        session.execute(text("INSERT INTO processed_uuids (uuid) VALUES (:u)"), {"u": UUID_A + " "})
        session.commit()
    assert database.get_all_processed_uuids() == [UUID_A]
