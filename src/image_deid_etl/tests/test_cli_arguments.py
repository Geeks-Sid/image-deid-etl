import pytest

import image_deid_etl.__main__ as cli
from image_deid_etl import database


def run_cli(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["image-deid-etl", *argv])
    return cli.main()


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    database.get_engine.cache_clear()
    database.create_schema()
    yield
    database.get_engine.cache_clear()


@pytest.mark.parametrize("limit", ["0", "-3", "abc"])
def test_check_limit_must_be_a_positive_number(monkeypatch, limit, capsys):
    with pytest.raises(SystemExit) as excinfo:
        run_cli(monkeypatch, "check", "--limit", limit)
    assert excinfo.value.code == 2
    assert "whole number of at least 1" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [["--site", "--program", "cbtn"], ["--program", "--site", "x"], ["--site", "../etc"], ["--site", "a/b"], ["--site", ""]],
)
def test_site_and_program_must_have_valid_values(monkeypatch, argv, capsys):
    # Bare `--site` used to become the string "None" in every local path.
    with pytest.raises(SystemExit) as excinfo:
        run_cli(monkeypatch, *argv, "check")
    assert excinfo.value.code == 2


def test_run_rejects_a_header_row_before_contacting_anything(db, fake_orthanc, monkeypatch, caplog):
    # The documented loop reads uuid.txt, whose first line is the column header "uuid".
    monkeypatch.setenv("FLYWHEEL_ON_PREM_API_KEY", "key")
    monkeypatch.setenv("FLYWHEEL_GROUP", "d3b")
    assert run_cli(monkeypatch, "run", "--send-to-hipaa-flywheel", "uuid") == 2
    assert "'uuid' is not an Orthanc study ID" in caplog.text
    assert "header row" in caplog.text
    assert fake_orthanc.calls == []
