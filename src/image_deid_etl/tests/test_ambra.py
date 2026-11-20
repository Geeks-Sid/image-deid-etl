import io
import zipfile
from types import SimpleNamespace

import pytest
import requests
from ambra_sdk.exceptions.service import InvalidCredentials, NotFound

from image_deid_etl import custom_ambra
from image_deid_etl.exceptions import AmbraError, DataError, ImproperlyConfigured

UUID = "11111111-2222-3333-4444-555555555555"


def make_zip():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("IMG0001.dcm", b"dicom")
    return buffer.getvalue()


def fake_api(study=None, status=200, body=None, headers=None, get_error=None):
    study = study or SimpleNamespace(
        uuid=UUID, patientid="12345", study_description="MRI Brain", accession_number="ACC1",
        engine_fqdn="e", storage_namespace="n", study_uid="1.2.3", phi_namespace="p",
    )

    def get(uuid):
        if get_error:
            raise get_error
        return SimpleNamespace(get=lambda: study)

    response = SimpleNamespace(status_code=status, raw=io.BytesIO(body if body is not None else make_zip()), headers=headers or {})
    return SimpleNamespace(
        Study=SimpleNamespace(get=get),
        Storage=SimpleNamespace(Study=SimpleNamespace(download=lambda **kwargs: response)),
    )


@pytest.fixture
def patch_api(monkeypatch):
    def apply(**kwargs):
        monkeypatch.setattr(custom_ambra, "get_ambra_api", lambda: fake_api(**kwargs))
    return apply


def test_importing_the_module_needs_no_credentials_and_makes_no_network_call():
    # Regression: the module used to raise ImproperlyConfigured and log in to Ambra at import time.
    assert custom_ambra.get_ambra_api


def test_all_three_ambra_variables_are_required(monkeypatch):
    for name in ("AMBRA_HOST_URL", "AMBRA_USERNAME", "AMBRA_PASSWORD"):
        monkeypatch.setenv(name, "unused-placeholder")
    with pytest.raises(ImproperlyConfigured, match="AMBRA_HOST_URL, AMBRA_USERNAME, AMBRA_PASSWORD"):
        custom_ambra.get_ambra_api()


def test_login_network_failure_is_reported_with_the_host_hint(monkeypatch):
    monkeypatch.setenv("AMBRA_HOST_URL", "https://ambra.invalid/api/v3")
    monkeypatch.setenv("AMBRA_USERNAME", "u")
    monkeypatch.setenv("AMBRA_PASSWORD", "hunter2")

    def boom(*args, **kwargs):
        raise requests.exceptions.ConnectionError("dns failure")

    monkeypatch.setattr(custom_ambra.Api, "with_creds", boom)
    with pytest.raises(AmbraError) as excinfo:
        custom_ambra.get_ambra_api()
    assert "AMBRA_HOST_URL" in excinfo.value.hint
    assert "hunter2" not in str(excinfo.value)


def test_download_extracts_under_patient_and_study_description(patch_api, tmp_path):
    patch_api()
    custom_ambra.download_and_extract_study(UUID, f"{tmp_path}/DICOMs/")
    assert (tmp_path / "DICOMs/12345/MRI Brain/IMG0001.dcm").read_bytes() == b"dicom"
    assert not list((tmp_path / "DICOMs").glob("*.part"))


def test_slash_in_study_description_cannot_nest_or_escape_directories(patch_api, tmp_path):
    study = SimpleNamespace(
        uuid=UUID, patientid="../../evil", study_description="CT/MR: head", accession_number="A",
        engine_fqdn="e", storage_namespace="n", study_uid="1", phi_namespace="p",
    )
    patch_api(study=study)
    custom_ambra.download_and_extract_study(UUID, f"{tmp_path}/DICOMs/")
    dirs = sorted(p.relative_to(tmp_path / "DICOMs").as_posix() for p in (tmp_path / "DICOMs").glob("*/*") if p.is_dir())
    assert dirs == ["_.._evil/CT_MR_ head"]


def test_missing_patient_id_uses_the_unknown_patient_directory(patch_api, tmp_path):
    study = SimpleNamespace(
        uuid=UUID, patientid=None, study_description="", accession_number=None,
        engine_fqdn="e", storage_namespace="n", study_uid="1", phi_namespace="p",
    )
    patch_api(study=study)
    custom_ambra.download_and_extract_study(UUID, f"{tmp_path}/DICOMs/")
    assert (tmp_path / "DICOMs/Unknown Patient/Unknown Study/IMG0001.dcm").exists()


def test_non_200_download_reports_status_and_the_study_uuid(patch_api, tmp_path):
    # Regression: the error path read a non-existent `study.study_uuid`, raising AttributeError instead.
    patch_api(status=403)
    with pytest.raises(AmbraError) as excinfo:
        custom_ambra.download_and_extract_study(UUID, f"{tmp_path}/DICOMs/")
    assert UUID in str(excinfo.value) and "403" in str(excinfo.value)
    assert "shared" in excinfo.value.hint


def test_truncated_download_leaves_nothing_behind(patch_api, tmp_path):
    patch_api(headers={"Content-Length": "999999"})
    with pytest.raises(AmbraError, match="interrupted"):
        custom_ambra.download_and_extract_study(UUID, f"{tmp_path}/DICOMs/")
    assert list((tmp_path / "DICOMs").iterdir()) == []


def test_garbage_archive_is_deleted_and_reported(patch_api, tmp_path):
    patch_api(body=b"not a zip")
    with pytest.raises(DataError, match="not a valid zip"):
        custom_ambra.download_and_extract_study(UUID, f"{tmp_path}/DICOMs/")
    assert not (tmp_path / "DICOMs" / f"{UUID}.zip").exists()


def test_unknown_study_is_reported_with_sharing_hint(patch_api, tmp_path):
    patch_api(get_error=NotFound())
    with pytest.raises(AmbraError) as excinfo:
        custom_ambra.download_and_extract_study(UUID, f"{tmp_path}/DICOMs/")
    assert "study* UUID" in excinfo.value.hint


def test_bad_credentials_point_at_the_ambra_variables(patch_api, tmp_path):
    patch_api(get_error=InvalidCredentials())
    with pytest.raises(AmbraError) as excinfo:
        custom_ambra.download_and_extract_study(UUID, f"{tmp_path}/DICOMs/")
    assert "AMBRA_PASSWORD" in excinfo.value.hint
