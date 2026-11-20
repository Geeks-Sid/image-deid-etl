import json
import os

import pytest

from image_deid_etl.custom_etl import filter_sidecars, get_subject_info_dir
from image_deid_etl.exceptions import DataError


def make_session(tmp_path, subject, session):
    path = tmp_path / "DICOMs" / subject / session / "MR t1"
    path.mkdir(parents=True)
    return f"{tmp_path}/DICOMs/"


def test_subject_info_is_read_from_the_folder_names(tmp_path):
    data_dir = make_session(tmp_path, "012345 Doe Jane", "ACC1 MRI brain")
    frame = get_subject_info_dir(data_dir)
    assert frame.to_dict("records") == [{"mrn": "12345", "accession_num": "ACC1", "first_name": "Jane", "last_name": "Doe"}]


def test_mrn_starting_with_letters_from_the_parent_path_is_not_mangled(tmp_path):
    # Regression: str.strip(data_dir) removes any *characters* of data_dir (here m, r, t, p...), turning 'MR123' into 'R123'.
    data_dir = make_session(tmp_path, "MR123 Doe Jane", "ACC1 MRI")
    assert get_subject_info_dir(data_dir)["mrn"].tolist() == ["MR123"]
    assert get_subject_info_dir(data_dir.rstrip("/"))["mrn"].tolist() == ["MR123"]


def test_unknown_patient_folder_does_not_crash_the_parser(tmp_path):
    # 'Unknown Patient' has two words, so the old parser raised IndexError reading the first name.
    data_dir = make_session(tmp_path, "Unknown Patient", "ACC9 CT head")
    row = get_subject_info_dir(data_dir).to_dict("records")[0]
    assert (row["mrn"], row["accession_num"], row["first_name"]) == ("Unknown", "ACC9", "")


def write_sidecar(tmp_path, content):
    folder = tmp_path / "DICOMs" / "sub" / "ses" / "acq"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "x.json"
    path.write_text(content)
    return path


def test_sidecar_phi_fields_are_removed(tmp_path):
    path = write_sidecar(tmp_path, json.dumps({"InstitutionName": "CHOP", "StationName": "X", "SeriesNumber": 3}))
    filter_sidecars(f"{tmp_path}/DICOMs/")
    assert json.loads(path.read_text()) == {"SeriesNumber": 3}


def test_unreadable_sidecar_fails_closed_instead_of_leaving_phi_in_place(tmp_path):
    path = write_sidecar(tmp_path, '{"InstitutionName": "CHOP", broken')
    with pytest.raises(DataError) as excinfo:
        filter_sidecars(f"{tmp_path}/DICOMs/")
    assert "Nothing was uploaded" in excinfo.value.hint
    assert "CHOP" in path.read_text() and os.path.exists(path)  # untouched, so nothing half-written either
