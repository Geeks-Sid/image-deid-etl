import io
import os
import zipfile
from types import SimpleNamespace

import botocore.exceptions
import pytest

import image_deid_etl.__main__ as cli
import image_deid_etl.custom_flywheel as custom_flywheel
from image_deid_etl import database
from image_deid_etl.exceptions import DatabaseError, DataError

UUID = "d1b90c78-d9b579f2-a4664679-7ede472b-978d73a2"
OTHER = "aaaaaaaa-bbbbbbbb-cccccccc-dddddddd-eeeeeeee"
FW = 'case "$FAKE_FW_EXIT" in "") exit 0;; *) exit "$FAKE_FW_EXIT";; esac'


def run_cli(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["image-deid-etl", *argv])
    return cli.main()


def make_zip(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


@pytest.fixture
def pipeline(tmp_path, monkeypatch, fake_orthanc, fake_bin):
    """Orthanc -> on-prem Flywheel with a fake Orthanc, a real (sqlite) database and a fake `fw`."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("FLYWHEEL_ON_PREM_API_KEY", "key")
    monkeypatch.setenv("FLYWHEEL_GROUP", "d3b")
    database.get_engine.cache_clear()
    database.create_schema()
    fake_bin("fw", FW)

    def serve(uuid=UUID, modality="MR", files=None):
        fake_orthanc.json("GET", f"/studies/{uuid}/series", [{"MainDicomTags": {"Modality": modality}}])
        archive = make_zip(files or {"12345 Doe Jane/ACC1 MRI/MR t1/1.dcm": b"dicom"})
        fake_orthanc.route("GET", f"/studies/{uuid}/archive", (200, archive, None))

    fake_orthanc.serve = serve
    yield fake_orthanc
    database.get_engine.cache_clear()


def test_orthanc_to_on_prem_flywheel_end_to_end(pipeline, monkeypatch, fake_bin):
    pipeline.serve()
    assert run_cli(monkeypatch, "run", "--send-to-hipaa-flywheel", UUID) == 0
    assert database.get_all_processed_uuids() == [UUID]
    assert fake_bin.calls()[-1].startswith("fw ingest dicom cbtn/chop/DICOMs/ d3b CHOP_raw_data ")


def test_failed_upload_reports_exit_code_and_does_not_mark_the_study_processed(pipeline, monkeypatch, caplog):
    pipeline.serve()
    monkeypatch.setenv("FAKE_FW_EXIT", "5")
    assert run_cli(monkeypatch, "run", "--send-to-hipaa-flywheel", UUID) == 1
    assert "fw exit code 5" in caplog.text
    assert "--skip-existing" in caplog.text  # tells the user a rerun is safe
    assert database.get_all_processed_uuids() == []


def test_uninitialised_database_fails_before_any_download(pipeline, monkeypatch, caplog, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/fresh.db")
    database.get_engine.cache_clear()
    pipeline.serve()
    assert run_cli(monkeypatch, "run", "--send-to-hipaa-flywheel", UUID) == 1
    assert "initdb" in caplog.text
    assert pipeline.calls == []


def test_unknown_study_fails_with_the_uuid_and_leaves_the_database_alone(pipeline, monkeypatch, caplog):
    assert run_cli(monkeypatch, "run", "--send-to-hipaa-flywheel", UUID) == 1
    assert UUID in caplog.text and "404" in caplog.text
    assert database.get_all_processed_uuids() == []


def test_study_skipped_by_modality_is_still_marked_processed_without_uploading(pipeline, monkeypatch, fake_bin):
    pipeline.serve(modality="DX")
    assert run_cli(monkeypatch, "run", "--send-to-hipaa-flywheel", UUID) == 0
    assert database.get_all_processed_uuids() == [UUID]
    assert fake_bin.calls() == []


def test_failure_to_record_a_finished_study_says_what_to_do(pipeline, monkeypatch, caplog):
    pipeline.serve()

    def broken(uuids):
        raise DatabaseError("Cannot reach the database while marking UUIDs as processed: connection refused")

    monkeypatch.setattr(cli, "import_uuids_from_set", broken)
    assert run_cli(monkeypatch, "run", "--send-to-hipaa-flywheel", UUID) == 1
    assert "Processing finished, but recording the study as processed failed" in caplog.text
    assert f"({UUID})" in caplog.text and "importuuids" in caplog.text


def test_duplicate_uuids_on_the_command_line_are_processed_once(pipeline, monkeypatch):
    pipeline.serve()
    assert run_cli(monkeypatch, "run", "--send-to-hipaa-flywheel", UUID, UUID) == 0
    assert len([call for call in pipeline.calls if call[1].endswith("/archive")]) == 1


def test_rerunning_the_version_rename_does_not_stack_suffixes(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("LGG_v2", "HGG"):
        os.makedirs(f"cbtn/chop/NIfTIs/{name}")
    monkeypatch.setattr(cli, "_flywheel_client", lambda: object())
    monkeypatch.setattr(custom_flywheel, "confirm_proj_exists", lambda *args: None)
    monkeypatch.setenv("FLYWHEEL_GROUP", "d3b")
    cli.change_fw_proj_version(SimpleNamespace(program="cbtn", site="chop"), "v2")
    assert sorted(os.listdir("cbtn/chop/NIfTIs")) == ["HGG_v2", "LGG_v2"]


def test_version_rename_refuses_to_merge_into_an_existing_folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("HGG", "HGG_v2"):
        os.makedirs(f"cbtn/chop/NIfTIs/{name}")
    monkeypatch.setenv("FLYWHEEL_GROUP", "d3b")
    with pytest.raises(DataError, match="already exists"):
        cli.change_fw_proj_version(SimpleNamespace(program="cbtn", site="chop"), "v2")


# --- AWS Batch submission -------------------------------------------------------------------------------

class FakeBatch:
    def __init__(self, outcomes=()):
        self.jobs, self.outcomes = [], list(outcomes)
        self.meta = SimpleNamespace(region_name="us-east-1")

    def submit_job(self, **kwargs):
        self.jobs.append(kwargs)
        outcome = self.outcomes.pop(0) if self.outcomes else None
        if isinstance(outcome, Exception):
            raise outcome
        return {"jobId": f"job-{len(self.jobs)}"}


def client_error(code):
    return botocore.exceptions.ClientError({"Error": {"Code": code, "Message": "x"}}, "SubmitJob")


@pytest.fixture
def batch(monkeypatch):
    monkeypatch.setenv("AWS_JOB_QUEUE", "queue")
    monkeypatch.setenv("AWS_JOB_DEFINITION", "definition")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    fake = FakeBatch()
    fake.profiles = []

    def session(profile_name):
        fake.profiles.append(profile_name)
        return SimpleNamespace(client=lambda service: fake)

    monkeypatch.setattr(cli.boto3, "Session", session)
    return fake


def test_batch_command_is_unchanged_for_default_settings(batch, monkeypatch):
    assert run_cli(monkeypatch, "run", "--batch", "--send-to-hipaa-flywheel", "--dicom-source-ambra", "3e25959b-4305-4222-967c-8e540e35078a") == 0
    assert batch.jobs[0]["containerOverrides"]["command"] == [
        "image-deid-etl", "run", "--send-to-hipaa-flywheel", "--dicom-source-ambra", "3e25959b-4305-4222-967c-8e540e35078a",
    ]
    assert batch.jobs[0]["jobName"] == "ProcessStudy_3e25959b-4305-4222-967c-8e540e35078a"


def test_batch_forwards_program_site_and_skip_modalities(batch, monkeypatch):
    # These used to be dropped, so the job silently ran with the defaults.
    run_cli(monkeypatch, "--program", "corsica", "--site", "other", "run", "--batch", UUID, "--skip-modalities", "DX")
    assert batch.jobs[0]["containerOverrides"]["command"] == [
        "image-deid-etl", "--program", "corsica", "--site", "other", "run", UUID, "--skip-modalities", "DX",
    ]


def test_batch_honours_aws_profile_and_keeps_the_old_default(batch, monkeypatch):
    run_cli(monkeypatch, "run", "--batch", UUID)
    monkeypatch.setenv("AWS_PROFILE", "deid_pipeline")
    run_cli(monkeypatch, "run", "--batch", UUID)
    assert batch.profiles == ["chopd3bprd", "deid_pipeline"]


def test_missing_aws_profile_suggests_aws_configure_sso(batch, monkeypatch, caplog):
    def no_profile(profile_name):
        raise botocore.exceptions.ProfileNotFound(profile=profile_name)

    monkeypatch.setattr(cli.boto3, "Session", no_profile)
    assert run_cli(monkeypatch, "run", "--batch", UUID) == 2
    assert "aws configure sso" in caplog.text


def test_a_failed_submission_does_not_stop_the_others_and_is_listed(batch, monkeypatch, caplog):
    batch.outcomes = [client_error("ClientException"), None]
    assert run_cli(monkeypatch, "run", "--batch", UUID, OTHER) == 1
    assert [job["jobName"] for job in batch.jobs] == [f"ProcessStudy_{UUID}", f"ProcessStudy_{OTHER}"]
    assert f"Not submitted: {UUID}" in caplog.text
    assert "AWS_JOB_QUEUE" in caplog.text


def test_expired_sso_session_stops_after_the_first_failure_and_lists_everything_left(batch, monkeypatch, caplog):
    monkeypatch.setenv("AWS_PROFILE", "deid_pipeline")
    batch.outcomes = [client_error("ExpiredTokenException")]
    assert run_cli(monkeypatch, "run", "--batch", UUID, OTHER) == 1
    assert len(batch.jobs) == 1
    assert f"Not submitted: {UUID} {OTHER}" in caplog.text
    assert "aws sso login --profile deid_pipeline" in caplog.text


def test_large_batches_warn(batch, monkeypatch, caplog):
    uuids = [f"{i:08x}-bbbbbbbb-cccccccc-dddddddd-eeeeeeee" for i in range(21)]
    assert run_cli(monkeypatch, "run", "--batch", *uuids) == 0
    assert "Submitting 21 jobs at once" in caplog.text
