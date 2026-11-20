import logging

import pytest

from image_deid_etl.custom_etl import convert_dicom2nifti
from image_deid_etl.exceptions import ExternalToolError
from image_deid_etl.tools import run_tool

# Succeeds (writes a NIfTI + sidecar) on the first call when FAKE_MODE=ok, otherwise only on the `-w 1` retry.
DCM2NIIX = 'for last; do :; done\nif [ "$FAKE_MODE" = ok ] || [ "$1" = "-w" ]; then echo "{}" > "$last/out.json"; : > "$last/out.nii.gz"; fi'


def make_acquisition(root, name="MR t1", patient="12345 Doe Jane", session="ACC1 MRI"):
    acquisition = root / "DICOMs" / patient / session / name
    acquisition.mkdir(parents=True)
    (acquisition / "1.dcm").write_bytes(b"not really dicom")
    return acquisition


def test_each_acquisition_is_converted_with_the_expected_arguments(tmp_path, fake_bin, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "ok")
    fake_bin("dcm2niix", DCM2NIIX)
    acquisition = make_acquisition(tmp_path)

    convert_dicom2nifti(f"{tmp_path}/DICOMs/")

    assert fake_bin.calls() == [f"dcm2niix -b y -ba y -f %d -p y -z y -v 0 {acquisition}"]
    assert (acquisition / "out.nii.gz").exists()


def test_acquisition_names_with_shell_syntax_are_passed_verbatim(tmp_path, fake_bin, monkeypatch):
    # Series descriptions come from scanners; `$(...)`, quotes and `;` must never reach a shell.
    monkeypatch.setenv("FAKE_MODE", "ok")
    monkeypatch.chdir(tmp_path)
    fake_bin("dcm2niix", DCM2NIIX)
    nasty = make_acquisition(tmp_path, name='T1 $(touch PWNED) "q"; `touch PWNED2`')

    convert_dicom2nifti(f"{tmp_path}/DICOMs/")

    assert fake_bin.calls() == [f"dcm2niix -b y -ba y -f %d -p y -z y -v 0 {nasty}"]
    assert not (tmp_path / "PWNED").exists() and not (tmp_path / "PWNED2").exists()
    assert (nasty / "out.nii.gz").exists()


def test_glob_characters_in_series_names_do_not_hide_the_converted_nifti(tmp_path, fake_bin, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "ok")
    fake_bin("dcm2niix", DCM2NIIX)
    bracketed = make_acquisition(tmp_path, name="T1 [axial] *")

    convert_dicom2nifti(f"{tmp_path}/DICOMs/")
    convert_dicom2nifti(f"{tmp_path}/DICOMs/")  # second pass must see the NIfTI and skip it

    assert len(fake_bin.calls()) == 1
    assert (bracketed / "out.nii.gz").exists()


def test_falls_back_to_gdcmconv_then_retries_when_no_nifti_appears(tmp_path, fake_bin):
    fake_bin("dcm2niix", DCM2NIIX)
    fake_bin("gdcmconv")
    acquisition = make_acquisition(tmp_path)

    convert_dicom2nifti(f"{tmp_path}/DICOMs/")

    calls = fake_bin.calls()
    assert [call.split()[0] for call in calls] == ["dcm2niix", "gdcmconv", "dcm2niix"]
    assert calls[1] == f"gdcmconv -w {acquisition}/1.dcm {acquisition}/1.dcm"
    assert calls[2].startswith("dcm2niix -w 1 ")
    assert (acquisition / "out.nii.gz").exists()


def test_acquisition_that_never_converts_is_summarised_without_failing_the_study(tmp_path, fake_bin, caplog):
    fake_bin("dcm2niix")  # never writes a NIfTI
    fake_bin("gdcmconv")
    make_acquisition(tmp_path, name="DTI single file")
    with caplog.at_level(logging.WARNING):
        convert_dicom2nifti(f"{tmp_path}/DICOMs/")
    assert "produced no NIfTI for 1 of 1 acquisition(s): DTI single file" in caplog.text


def test_already_converted_acquisitions_are_skipped(tmp_path, fake_bin):
    fake_bin("dcm2niix")
    acquisition = make_acquisition(tmp_path)
    (acquisition / "done.nii.gz").write_bytes(b"")
    convert_dicom2nifti(f"{tmp_path}/DICOMs/")
    assert fake_bin.calls() == []


def test_missing_dcm2niix_points_to_the_container(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))  # nothing installed
    make_acquisition(tmp_path)
    with pytest.raises(ExternalToolError) as excinfo:
        convert_dicom2nifti(f"{tmp_path}/DICOMs/")
    assert "dcm2niix" in str(excinfo.value)
    assert "./scripts/console" in excinfo.value.hint


def test_run_tool_returns_the_real_exit_code(fake_bin):
    # os.system() returned the wait status (code << 8), which sys.exit() truncates to 0 for any code.
    fake_bin("flaky", "exit 3")
    assert run_tool(["flaky"]) == 3


def test_run_tool_reports_non_executable_tools(tmp_path, monkeypatch):
    script = tmp_path / "broken"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o644)
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(ExternalToolError, match="Could not run 'broken'"):
        run_tool(["broken"])
