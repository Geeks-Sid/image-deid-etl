import io
import json
import os
from datetime import datetime

import pandas as pd
import pytest

from image_deid_etl import custom_etl
from image_deid_etl.exceptions import DataError
from image_deid_etl.main_pipeline import subject_info


def cbtn_all(rows):
    return pd.DataFrame(rows, columns=["CBTN Subject ID", "Age at Event Days", "Diagnoses"])


def projects_for(diagnoses):
    cbtn_df = cbtn_all([(f"C{i}", "100", diagnosis) for i, diagnosis in enumerate(diagnoses)])
    mapping = pd.DataFrame({"C_ID": [f"C{i}" for i in range(len(diagnoses))], "session_label": "100d_brain"})
    return custom_etl.get_fw_proj_cbtn(cbtn_df, mapping)[0]["fw_proj"].tolist()


def test_diagnoses_missing_from_the_original_mapping_get_a_project():
    # Regression: these combinations raised KeyError and stopped the study.
    assert projects_for(["Not Applicable", "Other; Sarcoma", "Dysplasia/Gliosis; Medulloblastoma", "Ependymoma; Meningioma; Schwannoma"]) == [
        "Other", "Sarcoma", "Medullo", "Multiple_diagnoses"]


def test_unmapped_diagnosis_names_the_diagnosis_and_the_mapping_file():
    with pytest.raises(DataError, match="Some New Tumour") as excinfo:
        projects_for(["Some New Tumour"])
    assert "diagnosis_mapping.json" in excinfo.value.hint


def test_closest_event_picks_the_diagnosis_when_a_subject_has_several():
    cbtn_df = pd.read_csv(io.StringIO("CBTN Subject ID,Age at Event Days,Diagnoses\nC1,100,Other; Sarcoma\nC1,900,Not Applicable\n"), dtype=str)
    mapping = pd.DataFrame({"C_ID": ["C1"], "session_label": ["850d_brain"]})
    assert custom_etl.get_fw_proj_cbtn(cbtn_df, mapping)[0]["fw_proj"].tolist() == ["Other"]


def test_unknown_mrn_in_orthanc_falls_back_to_the_dob_in_cbtn_all(monkeypatch):
    # Regression: patient_uuid[0] raised IndexError for an MRN Orthanc does not know.
    monkeypatch.setattr("image_deid_etl.orthanc.get_orthanc_url", lambda: "http://orthanc")
    monkeypatch.setattr("image_deid_etl.orthanc.get_patient_uuid_from_mrn", lambda url, mrn: [])
    monkeypatch.setattr(custom_etl, "get_dicom_fields", lambda data_dir: pd.DataFrame({
        "accession_num": ["ACC1"], "DOB": [""], "ImagingDate": [datetime(2020, 1, 11)], "ImagingTime": ["1200"],
        "RequestedProcDesc": ["MRI brain"], "PerformedProcDesc": ["MRI brain"], "StudyDesc": ["MRI brain"]}))
    sub_info = pd.DataFrame({"mrn": ["12345"], "accession_num": ["ACC1"], "first_name": ["Jane"], "last_name": ["Doe"]})
    cbtn_df = pd.DataFrame({"CBTN Subject ID": ["C1"], "MRN": ["012345"], "First Name": ["Jane"], "Last Name": ["Doe"], "DOB": ["01/01/10"]})
    sub_df, missing_ids, missing_sessions = custom_etl.get_subject_mapping_cbtn(custom_etl.logger, cbtn_df, sub_info, "unused")
    assert sub_df["C_ID"].tolist() == ["C1"] and missing_ids.empty and missing_sessions.empty
    assert sub_df["session_label"].tolist() == ["3662d_B_brain_12h00m"]  # days between the CBTN-all DOB and the study date


def test_missing_subject_id_csv_is_a_data_error(tmp_path, monkeypatch):
    # Regression: the handler caught IndexError, so a missing file escaped as a raw FileNotFoundError.
    (tmp_path / "DICOMs" / "012345 Doe Jane" / "ACC1 MRI brain" / "MR t1").mkdir(parents=True)
    monkeypatch.setenv("SUBJECT_ID_MAPPING_PATH", str(tmp_path / "missing.csv"))
    with pytest.raises(DataError, match="SUBJECT_ID_MAPPING_PATH"):
        subject_info(f"{tmp_path}/DICOMs/", "cbtn", f"{tmp_path}/")


# --- structure_nifti_files ---

SUB_MAPPING = pd.DataFrame({"C_ID": ["C1"], "session_label": ["100d_brain"], "fw_proj": ["LGG"]})


def add_acquisition(name, sidecar=None, raw=None):
    folder = f"cbtn/chop/DICOMs/sub/ses/{name}"
    os.makedirs(folder)
    open(f"{folder}/x.nii.gz", "w").close()
    padding = {f"key{i}": i for i in range(20)}  # sidecars with fewer than 20 keys are diverted to NIfTIs_short_json
    with open(f"{folder}/x.json", "w") as handle:
        handle.write(raw if raw is not None else json.dumps({**padding, **sidecar}))


def structure():
    custom_etl.structure_nifti_files("cbtn/chop/DICOMs/", SUB_MAPPING, "cbtn/chop/NIfTIs/", "cbtn")


@pytest.fixture
def in_tmp(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)


def test_excluded_acquisition_is_removed_without_crashing(in_tmp):
    # Regression: acq_target_dir was unset for excluded acquisitions, so os.listdir raised UnboundLocalError.
    add_acquisition("screen", {"SeriesDescription": "Screen Save", "SeriesNumber": 99})
    structure()
    assert not os.path.exists("cbtn/chop/DICOMs/sub/ses/screen")
    assert not [f for _, _, files in os.walk("cbtn/chop/NIfTIs") for f in files]


def test_kept_acquisition_is_filed_by_series_number_and_description_beside_an_excluded_one(in_tmp):
    add_acquisition("screen", {"SeriesDescription": "Screen Save", "SeriesNumber": 99})
    add_acquisition("t1", {"SeriesDescription": "t1 mprage", "SeriesNumber": 5})
    structure()
    assert os.path.exists("cbtn/chop/NIfTIs/LGG/C1/100d_brain/05 - t1 mprage/x.nii.gz")


def test_sidecar_without_series_description_is_labelled_by_series_number_only(in_tmp):
    add_acquisition("t1", {"SeriesNumber": 12})
    structure()
    assert os.path.exists("cbtn/chop/NIfTIs/LGG/C1/100d_brain/12/x.nii.gz")


@pytest.mark.parametrize("sidecar, raw, message", [
    ({"SeriesDescription": "t1"}, None, "no SeriesNumber"),
    (None, "{not json", "Cannot read the sidecar"),
])
def test_unusable_sidecar_names_the_file_instead_of_a_bare_key_error(in_tmp, sidecar, raw, message):
    add_acquisition("t1", sidecar, raw)
    with pytest.raises(DataError, match=message) as excinfo:
        structure()
    assert "x.json" in excinfo.value.message
