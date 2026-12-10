import io
import json
import socket
import zipfile

import pandas as pd
import pytest

from image_deid_etl import orthanc as client
from image_deid_etl.exceptions import DataError, OrthancError

UUID = "d1b90c78-d9b579f2-a4664679-7ede472b-978d73a2"
OTHER = "aaaaaaaa-bbbbbbbb-cccccccc-dddddddd-eeeeeeee"


def make_zip(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def serve_study(server, modality="MR", archive=None):
    server.json("GET", f"/studies/{UUID}/series", [{"MainDicomTags": {"Modality": modality}}])
    payload = archive if archive is not None else make_zip({"PAT/STUDY/SERIES/a.dcm": b"dicom"})
    server.route("GET", f"/studies/{UUID}/archive", (200, payload, None))


def test_download_extracts_study_and_leaves_no_partial_file(fake_orthanc, tmp_path):
    serve_study(fake_orthanc)
    data_dir = f"{tmp_path}/DICOMs/"
    orthanc_url = client.get_orthanc_url()
    client.download_unpack_copy(orthanc_url, UUID, data_dir, ["DX", "US"])

    assert (tmp_path / "DICOMs/PAT/STUDY/SERIES/a.dcm").read_bytes() == b"dicom"
    assert sorted(p.name for p in (tmp_path / "DICOMs").iterdir() if p.is_file()) == [f"{UUID}.zip"]


def test_credentials_with_special_characters_reach_the_server_as_basic_auth(fake_orthanc):
    fake_orthanc.json("GET", "/studies/", [])
    client.all_study_uuids(client.get_orthanc_url())
    assert fake_orthanc.calls[0][2].startswith("Basic ")


def test_skipped_modality_downloads_nothing(fake_orthanc, tmp_path):
    serve_study(fake_orthanc, modality="DX")
    client.download_unpack_copy(client.get_orthanc_url(), UUID, f"{tmp_path}/DICOMs/", ["DX"])
    assert not [call for call in fake_orthanc.calls if call[1].endswith("/archive")]


def test_unknown_study_gives_a_hint_about_uuid_vs_accession(fake_orthanc, tmp_path):
    with pytest.raises(OrthancError) as excinfo:
        client.download_unpack_copy(client.get_orthanc_url(), UUID, f"{tmp_path}/D/", [])
    assert "404" in str(excinfo.value)
    assert "accession" in excinfo.value.hint


def test_rejected_credentials_error_never_contains_the_password(fake_orthanc):
    fake_orthanc.json("GET", "/studies/", {}, status=401)
    with pytest.raises(OrthancError) as excinfo:
        client.all_study_uuids(client.get_orthanc_url())
    assert "p@ss" not in str(excinfo.value) and "p%40ss" not in str(excinfo.value)
    assert "ORTHANC_CREDENTIALS" in excinfo.value.hint


def test_unreachable_orthanc_names_host_and_port_but_not_credentials(monkeypatch):
    with socket.socket() as sock:  # grab a port that nothing listens on
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    monkeypatch.setenv("ORTHANC_CREDENTIALS", "alice:p@ss")
    monkeypatch.setenv("ORTHANC_HOST", "127.0.0.1")
    monkeypatch.setenv("ORTHANC_PORT", str(port))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    with pytest.raises(OrthancError) as excinfo:
        client.all_study_uuids(client.get_orthanc_url())
    assert f"127.0.0.1:{port}" in str(excinfo.value)
    assert "p@ss" not in str(excinfo.value) and "p%40ss" not in str(excinfo.value)


def test_slow_orthanc_times_out_with_a_retry_hint(fake_orthanc, monkeypatch):
    import time

    monkeypatch.setattr(client, "METADATA_READ_TIMEOUT", 0.2)
    fake_orthanc.route("GET", "/studies/", lambda body: (time.sleep(1), (200, b"[]", None))[1])
    with pytest.raises(OrthancError, match="timed out"):
        client.all_study_uuids(client.get_orthanc_url())


def test_non_json_reply_points_at_host_and_port(fake_orthanc):
    fake_orthanc.route("GET", "/studies/", (200, b"<html>Login</html>", None))
    with pytest.raises(OrthancError) as excinfo:
        client.all_study_uuids(client.get_orthanc_url())
    assert "ORTHANC_HOST" in excinfo.value.hint


def test_study_without_series_is_a_data_error(fake_orthanc, tmp_path):
    fake_orthanc.json("GET", f"/studies/{UUID}/series", [])
    with pytest.raises(DataError, match="no series"):
        client.download_unpack_copy(client.get_orthanc_url(), UUID, f"{tmp_path}/D/", [])


def test_missing_modality_tag_does_not_crash_or_skip(fake_orthanc, tmp_path):
    fake_orthanc.json("GET", f"/studies/{UUID}/series", [{"MainDicomTags": {}}])
    fake_orthanc.route("GET", f"/studies/{UUID}/archive", (200, make_zip({"P/S/A/a.dcm": b"x"}), None))
    client.download_unpack_copy(client.get_orthanc_url(), UUID, f"{tmp_path}/D/", ["DX"])
    assert (tmp_path / "D/P/S/A/a.dcm").exists()


def test_truncated_download_is_reported_and_leaves_nothing_behind(fake_orthanc, tmp_path):
    fake_orthanc.json("GET", f"/studies/{UUID}/series", [{"MainDicomTags": {"Modality": "MR"}}])
    fake_orthanc.route("GET", f"/studies/{UUID}/archive", (200, b"PK\x03\x04partial", 5000))
    data_dir = tmp_path / "D"
    with pytest.raises(OrthancError, match="interrupted"):
        client.download_unpack_copy(client.get_orthanc_url(), UUID, f"{data_dir}/", [])
    assert list(data_dir.iterdir()) == []


def test_empty_zip_left_by_an_earlier_failed_download_is_refetched(fake_orthanc, tmp_path):
    serve_study(fake_orthanc)
    data_dir = tmp_path / "D"
    data_dir.mkdir()
    (data_dir / f"{UUID}.zip").write_bytes(b"")  # what `curl ... > file` left behind on failure
    client.download_unpack_copy(client.get_orthanc_url(), UUID, f"{data_dir}/", [])
    assert (data_dir / "PAT/STUDY/SERIES/a.dcm").exists()


def test_garbage_archive_is_deleted_and_reported(fake_orthanc, tmp_path):
    serve_study(fake_orthanc, archive=b"not a zip at all")
    data_dir = tmp_path / "D"
    with pytest.raises(DataError, match="not a valid zip"):
        client.download_unpack_copy(client.get_orthanc_url(), UUID, f"{data_dir}/", [])
    assert not (data_dir / f"{UUID}.zip").exists()


def test_cached_valid_archive_is_not_downloaded_again(fake_orthanc, tmp_path):
    serve_study(fake_orthanc)
    data_dir = tmp_path / "D"
    data_dir.mkdir()
    (data_dir / f"{UUID}.zip").write_bytes(make_zip({"P/S/A/cached.dcm": b"c"}))
    client.download_unpack_copy(client.get_orthanc_url(), UUID, f"{data_dir}/", [])
    assert (data_dir / "P/S/A/cached.dcm").exists()
    assert not [call for call in fake_orthanc.calls if call[1].endswith("/archive")]


def test_get_uuids_all_returns_only_unprocessed_in_stable_order(fake_orthanc):
    fake_orthanc.json("GET", "/studies/", [OTHER, UUID, "third"])
    new, missing, _ = client.get_uuids(client.get_orthanc_url(), [UUID], "all")
    assert new == ["aaaaaaaa-bbbbbbbb-cccccccc-dddddddd-eeeeeeee", "third"]
    assert missing == []


def test_get_uuids_by_accession_handles_every_row_not_just_the_last(fake_orthanc):
    answers = {"A1": [UUID], "A2": [], "A3": [OTHER]}
    fake_orthanc.route("POST", "/tools/find", lambda body: (200, json.dumps(answers[json.loads(body)["Query"]["AccessionNumber"]]).encode(), None))
    frame = pd.DataFrame({"accession_num": ["A1", "A2", "A3"]})
    found, missing, frame = client.get_uuids(client.get_orthanc_url(), frame, "accession")
    assert found == [UUID, OTHER]
    assert missing == ["A2"]
    assert frame["uuids"].tolist() == [[UUID], [" "], [OTHER]]


def test_get_uuids_rejects_unknown_lookup_type():
    with pytest.raises(ValueError, match="in_type"):
        client.get_uuids("http://x", pd.DataFrame(), "bogus")


def test_is_json_tells_json_from_dicom_bytes():
    # Regression: IsJson used `sys` without importing it; the bare except hid the NameError, so JSON was never recognised
    # and UploadBuffer posted JSON files to Orthanc as if they were DICOM.
    assert client.IsJson(b'{"a": 1}') is True
    assert client.IsJson(b"DICM\x00\x01\xff") is False
