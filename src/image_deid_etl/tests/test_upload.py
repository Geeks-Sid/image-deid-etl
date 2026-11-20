import os
from types import SimpleNamespace

import pytest

import image_deid_etl.__main__ as cli
from image_deid_etl.exceptions import DataError, ExternalToolError, ImproperlyConfigured

# Records the credentials the real `fw` would read, since the temp config dir is deleted afterwards.
FW = 'echo "HOME_SET=$([ -n "$FLYWHEEL_USER_HOME" ] && echo yes)" >> "$FAKE_LOG"; cat "$FLYWHEEL_USER_HOME/.config/flywheel/user.json" >> "$FAKE_LOG"; echo >> "$FAKE_LOG"\ncase "$*" in *--project\\ BAD*) exit 7;; esac'

ARGS = SimpleNamespace(program="cbtn", site="chop", dicom_source_ambra=False)


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FLYWHEEL_GROUP", "d3b")
    monkeypatch.setenv("FLYWHEEL_API_KEY", "cloud-key")
    monkeypatch.setenv("FLYWHEEL_ON_PREM_API_KEY", "onprem-key")


def make_dicoms(*patients):
    for patient in patients:
        os.makedirs(f"cbtn/chop/DICOMs/{patient}/ACC1 MRI/MR t1")
    open("cbtn/chop/DICOMs/some-study.zip", "w").close()  # zips beside the patient folders must be ignored


def fw_calls(fake_bin):
    return [call for call in fake_bin.calls() if call.startswith("fw ")]


def test_dicom_upload_uses_on_prem_key_and_no_subject_override(env, fake_bin):
    fake_bin("fw", FW)
    make_dicoms("12345 Doe Jane")
    assert cli.upload2fw(ARGS, nifti_flag=0) == 0
    assert fw_calls(fake_bin) == ["fw ingest dicom cbtn/chop/DICOMs/ d3b CHOP_raw_data --no-audit-log --skip-existing -y --quiet"]
    log = "\n".join(fake_bin.calls())
    assert "HOME_SET=yes" in log and '"key": "onprem-key"' in log


def test_missing_patient_id_is_ingested_as_unknown_patient(env, fake_bin):
    fake_bin("fw", FW)
    make_dicoms("Unknown Patient")
    cli.upload2fw(ARGS, nifti_flag=0)
    assert fw_calls(fake_bin)[0].endswith("--quiet --subject Unknown_Patient")


def test_ambra_source_goes_to_the_ambra_landing_zone(env, fake_bin):
    fake_bin("fw", FW)
    make_dicoms("12345")
    cli.upload2fw(SimpleNamespace(program="cbtn", site="chop", dicom_source_ambra=True), nifti_flag=0)
    assert " d3b Ambra_landing_zone " in fw_calls(fake_bin)[0]


def test_unknown_patient_mixed_with_real_patients_is_refused_before_any_upload(env, fake_bin):
    # `--subject` would apply to everyone in the folder (e.g. leftovers from an earlier loop iteration).
    fake_bin("fw", FW)
    make_dicoms("Unknown Patient", "12345 Doe Jane")
    with pytest.raises(DataError) as excinfo:
        cli.upload2fw(ARGS, nifti_flag=0)
    assert "Unknown_Patient" in excinfo.value.hint and "rm -rf cbtn/chop/DICOMs/" in excinfo.value.hint
    assert "Doe" not in str(excinfo.value)  # patient names are PHI; never put them in errors
    assert fw_calls(fake_bin) == []


def test_empty_or_missing_dicom_directory_is_a_data_error_not_an_index_error(env, fake_bin):
    fake_bin("fw", FW)
    with pytest.raises(DataError, match="No DICOM folders"):
        cli.upload2fw(ARGS, nifti_flag=0)
    os.makedirs("cbtn/chop/DICOMs")
    with pytest.raises(DataError, match="No DICOM folders"):
        cli.upload2fw(ARGS, nifti_flag=0)


def test_nifti_upload_attempts_every_project_and_reports_the_failure(env, fake_bin):
    # Previously only the last project's exit code was kept, so an earlier failure was reported as success.
    fake_bin("fw", FW)
    os.makedirs("cbtn/chop/NIfTIs/BAD/sub/ses")
    os.makedirs("cbtn/chop/NIfTIs/LGG_v2/sub/ses")
    retcode = cli.upload2fw(ARGS, nifti_flag=1)
    assert retcode == 7
    projects = sorted(call.split("--project ")[1].split()[0] for call in fw_calls(fake_bin))
    assert projects == ["BAD", "LGG_v2"]
    assert '"key": "cloud-key"' in "\n".join(fake_bin.calls())


def test_nifti_upload_with_no_project_folders_is_a_data_error_not_unbound_local(env, fake_bin):
    fake_bin("fw", FW)
    os.makedirs("cbtn/chop/NIfTIs")
    with pytest.raises(DataError, match="no project folders"):
        cli.upload2fw(ARGS, nifti_flag=1)
    os.rmdir("cbtn/chop/NIfTIs")
    with pytest.raises(DataError, match="does not exist"):
        cli.upload2fw(ARGS, nifti_flag=1)


def test_project_names_with_spaces_or_shell_characters_are_one_argument(env, fake_bin):
    fake_bin("fw", FW)
    os.makedirs("cbtn/chop/NIfTIs/My Project; touch PWNED/sub/ses")
    cli.upload2fw(ARGS, nifti_flag=1)
    assert not os.path.exists("PWNED")
    assert "--project My Project; touch PWNED " in fw_calls(fake_bin)[0]


def test_missing_on_prem_key_names_the_variable_and_the_common_misspelling(env, fake_bin, monkeypatch):
    monkeypatch.delenv("FLYWHEEL_ON_PREM_API_KEY")
    monkeypatch.setenv("FW_ON_PREM_API_KEY", "x")
    make_dicoms("12345")
    with pytest.raises(ImproperlyConfigured) as excinfo:
        cli.upload2fw(ARGS, nifti_flag=0)
    assert "FLYWHEEL_ON_PREM_API_KEY" in str(excinfo.value)
    assert "FW_ON_PREM_API_KEY is set" in excinfo.value.hint


def test_missing_fw_cli_points_to_the_container(env, monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    make_dicoms("12345")
    with pytest.raises(ExternalToolError, match="'fw'"):
        cli.upload2fw(ARGS, nifti_flag=0)


def test_s3_backup_returns_the_real_exit_code(env, fake_bin, monkeypatch):
    monkeypatch.setenv("PHI_DATA_BUCKET_NAME", "my-bucket")
    fake_bin("aws", "exit 3")
    os.makedirs("cbtn/chop/NIfTIs")
    assert cli.s3_backup_niftis(ARGS) == 3
    assert fake_bin.calls() == ["aws s3 sync cbtn/chop/NIfTIs/ s3://my-bucket/imaging/radiology/cbtn/chop/NIfTIs/"]


def test_s3_backup_without_nifti_directory_is_a_data_error(env, fake_bin, monkeypatch):
    monkeypatch.setenv("PHI_DATA_BUCKET_NAME", "my-bucket")
    fake_bin("aws")
    with pytest.raises(DataError, match="nothing to back up"):
        cli.s3_backup_niftis(ARGS)
