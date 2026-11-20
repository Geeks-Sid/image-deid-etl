import json
import os

import pytest

import image_deid_etl.__main__ as cli
from image_deid_etl import database

ORTHANC = "d1b90c78-d9b579f2-a4664679-7ede472b-978d73a2"
OTHER = "aaaaaaaa-bbbbbbbb-cccccccc-dddddddd-eeeeeeee"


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


def uuid_file(tmp_path, content):
    path = tmp_path / "uuids.json"
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    return str(path)


def test_importuuids_reads_the_file_argument_and_reports_what_was_new(db, tmp_path, monkeypatch, caplog):
    # Regression: the command read `args.uuid_file` (the argument is `file`), so it always failed.
    assert run_cli(monkeypatch, "importuuids", uuid_file(tmp_path, [ORTHANC, OTHER])) == 0
    assert run_cli(monkeypatch, "importuuids", uuid_file(tmp_path, [ORTHANC])) == 0
    assert "Imported 2 new UUIDs (0 were already" in caplog.text
    assert "Imported 0 new UUIDs (1 were already marked as processed)" in caplog.text
    assert sorted(database.get_all_processed_uuids()) == sorted([ORTHANC, OTHER])


@pytest.mark.parametrize(
    "content, expected",
    [
        ("{not json", "not valid JSON"),
        ('{"uuids": []}', "flat JSON list of strings"),
        ("[[1, 2]]", "flat JSON list of strings"),
        ('["uuid", "%s"]' % ORTHANC, "1 of 2 study ID(s) are invalid"),
    ],
)
def test_importuuids_rejects_bad_files_without_importing_anything(db, tmp_path, monkeypatch, caplog, content, expected):
    assert run_cli(monkeypatch, "importuuids", uuid_file(tmp_path, content)) == 2
    assert expected in caplog.text
    assert database.get_all_processed_uuids() == []


def test_check_raw_prints_unprocessed_ids_sorted_and_nothing_when_there_are_none(db, fake_orthanc, monkeypatch, capsys):
    fake_orthanc.json("GET", "/studies/", [OTHER, ORTHANC])
    database.import_uuids_from_set([ORTHANC])
    assert run_cli(monkeypatch, "check", "--raw") == 0
    assert capsys.readouterr().out == OTHER + "\n"

    database.import_uuids_from_set([OTHER])
    assert run_cli(monkeypatch, "check", "--raw") == 0
    assert capsys.readouterr().out == ""  # a blank line would make `| xargs image-deid-etl run` run with no UUID


def test_upload2fw_subcommand_runs(monkeypatch, tmp_path, fake_bin):
    # Regression: the subcommand called upload2fw(args) without its required nifti_flag argument.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FLYWHEEL_API_KEY", "cloud-key")
    monkeypatch.setenv("FLYWHEEL_GROUP", "d3b")
    fake_bin("fw")
    os.makedirs("cbtn/chop/NIfTIs/LGG_v2/sub/ses")
    assert run_cli(monkeypatch, "upload2fw") == 0
    assert fake_bin.calls()[0].startswith("fw ingest folder --no-audit-log --group d3b --project LGG_v2")
