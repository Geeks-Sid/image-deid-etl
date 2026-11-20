import pytest

import image_deid_etl.__main__ as cli
from image_deid_etl.exceptions import OrthancError

ALL_VARS = [
    "AMBRA_HOST_URL", "AMBRA_USERNAME", "AMBRA_PASSWORD", "DATABASE_URL", "FLYWHEEL_API_KEY", "FLYWHEEL_GROUP",
    "FLYWHEEL_ON_PREM_API_KEY", "ORTHANC_CREDENTIALS", "ORTHANC_HOST", "ORTHANC_PORT", "PHI_DATA_BUCKET_NAME",
    "SUBJECT_ID_MAPPING_PATH", "AWS_JOB_QUEUE", "AWS_JOB_DEFINITION",
]


@pytest.fixture(autouse=True)
def empty_env(monkeypatch):
    for name in ALL_VARS:
        monkeypatch.delenv(name, raising=False)


def run_cli(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["image-deid-etl", *argv])
    return cli.main()


UUID = "d1b90c78-d9b579f2-a4664679-7ede472b-978d73a2"


def test_help_works_with_no_environment_at_all(monkeypatch, capsys):
    with pytest.raises(SystemExit) as excinfo:
        run_cli(monkeypatch, "-h")
    assert excinfo.value.code == 0
    assert "usage: image-deid-etl" in capsys.readouterr().out


def test_hipaa_upload_needs_only_orthanc_database_and_on_prem_settings(monkeypatch, caplog):
    # The old setup guide required placeholders for FLYWHEEL_API_KEY, PHI_DATA_BUCKET_NAME, SUBJECT_ID_MAPPING_PATH and AMBRA_*.
    assert run_cli(monkeypatch, "run", "--send-to-hipaa-flywheel", UUID) == 2
    message = caplog.text
    for needed in ("ORTHANC_CREDENTIALS", "ORTHANC_HOST", "DATABASE_URL", "FLYWHEEL_ON_PREM_API_KEY", "FLYWHEEL_GROUP"):
        assert needed in message
    for not_needed in ("FLYWHEEL_API_KEY,", "PHI_DATA_BUCKET_NAME", "SUBJECT_ID_MAPPING_PATH", "AMBRA_"):
        assert not_needed not in message


def test_ambra_source_needs_ambra_settings_but_not_orthanc_or_database(monkeypatch, caplog):
    assert run_cli(monkeypatch, "run", "--dicom-source-ambra", "--send-to-hipaa-flywheel", UUID) == 2
    assert "AMBRA_HOST_URL, AMBRA_USERNAME, AMBRA_PASSWORD" in caplog.text
    assert "ORTHANC" not in caplog.text and "DATABASE_URL" not in caplog.text


def test_full_deid_run_still_needs_cloud_flywheel_and_mapping_settings(monkeypatch, caplog):
    run_cli(monkeypatch, "run", UUID)
    assert "FLYWHEEL_API_KEY" in caplog.text and "SUBJECT_ID_MAPPING_PATH" in caplog.text


def test_leftover_placeholder_is_called_out_for_commands_that_need_the_value(monkeypatch, caplog):
    monkeypatch.setenv("FLYWHEEL_API_KEY", "unused-placeholder")
    monkeypatch.setenv("FLYWHEEL_GROUP", "d3b")
    assert run_cli(monkeypatch, "add-fw-metadata") == 2
    assert "still set to 'unused-placeholder': FLYWHEEL_API_KEY" in caplog.text


def test_batch_submission_needs_only_the_aws_job_settings(monkeypatch, caplog):
    run_cli(monkeypatch, "run", "--batch", UUID)
    assert "AWS_JOB_QUEUE, AWS_JOB_DEFINITION" in caplog.text
    assert "ORTHANC" not in caplog.text


def test_invalid_environment_name_is_a_message_not_an_import_traceback(monkeypatch, caplog):
    monkeypatch.setattr(cli, "ENVIRONMENT", "Prod")
    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    assert run_cli(monkeypatch, "initdb") == 2
    assert "Production, Staging, Development" in caplog.text


def test_expected_errors_exit_with_their_code_and_never_leak_credentials(monkeypatch, caplog):
    monkeypatch.setenv("DATABASE_URL", "sqlite://")

    def failing(args):
        raise OrthancError("GET http://alice:hunter2@orthanc:80/studies failed", hint="Check the VPN.")

    monkeypatch.setattr(cli, "initdb", failing)
    assert run_cli(monkeypatch, "initdb") == 1
    assert "hunter2" not in caplog.text
    assert "Hint: Check the VPN." in caplog.text


def test_missing_subcommand_prints_help_and_exits_2(monkeypatch, capsys):
    assert run_cli(monkeypatch) == 2
    assert "usage: image-deid-etl" in capsys.readouterr().out


def test_ctrl_c_exits_130_without_a_traceback(monkeypatch, caplog):
    monkeypatch.setenv("DATABASE_URL", "sqlite://")

    def interrupted(args):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "initdb", interrupted)
    assert run_cli(monkeypatch, "initdb") == 130
    assert "Interrupted" in caplog.text


def test_unexpected_exceptions_still_propagate_so_rollbar_sees_them(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "sqlite://")

    def bug(args):
        raise RuntimeError("a genuine bug")

    monkeypatch.setattr(cli, "initdb", bug)
    with pytest.raises(RuntimeError, match="genuine bug"):
        run_cli(monkeypatch, "initdb")

