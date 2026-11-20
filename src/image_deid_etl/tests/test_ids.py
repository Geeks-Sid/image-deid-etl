import pytest

from image_deid_etl.exceptions import ImproperlyConfigured
from image_deid_etl.ids import validate_study_ids

ORTHANC = "d1b90c78-d9b579f2-a4664679-7ede472b-978d73a2"
OTHER = "aaaaaaaa-bbbbbbbb-cccccccc-dddddddd-eeeeeeee"
AMBRA = "3e25959b-4305-4222-967c-8e540e35078a"


def test_valid_ids_are_stripped_and_deduplicated_in_order():
    # `read -r uuid` from a Windows-edited file leaves a trailing \r on every line.
    assert validate_study_ids([f"{OTHER}\r", f" {ORTHANC} ", ORTHANC]) == [OTHER, ORTHANC]


def test_csv_header_row_from_a_uuid_file_is_rejected_with_a_file_hint():
    with pytest.raises(ImproperlyConfigured) as excinfo:
        validate_study_ids(["uuid", ORTHANC])
    assert "1 of 2 study ID(s) are invalid: 'uuid' is not an Orthanc study ID" in str(excinfo.value)
    assert "header row" in excinfo.value.hint


def test_every_bad_value_is_listed_at_once():
    with pytest.raises(ImproperlyConfigured) as excinfo:
        validate_study_ids(["", "uuid", "id", ORTHANC])
    assert "3 of 4" in str(excinfo.value)


def test_values_with_digits_are_never_echoed_because_they_may_be_an_mrn():
    with pytest.raises(ImproperlyConfigured) as excinfo:
        validate_study_ids(["1234567"])
    assert "1234567" not in str(excinfo.value) and "1234567" not in excinfo.value.hint
    assert "7-character value" in str(excinfo.value)


def test_ambra_uuid_given_to_the_orthanc_path_says_to_add_the_flag():
    with pytest.raises(ImproperlyConfigured) as excinfo:
        validate_study_ids([AMBRA])
    assert "--dicom-source-ambra" in excinfo.value.hint


def test_orthanc_id_given_to_the_ambra_path_says_to_drop_the_flag():
    with pytest.raises(ImproperlyConfigured) as excinfo:
        validate_study_ids([ORTHANC], ambra=True)
    assert "Drop --dicom-source-ambra" in excinfo.value.hint


def test_dicom_study_uid_is_recognised_for_both_sources():
    uid = "1.2.840.113619.2.55.3.604688"
    with pytest.raises(ImproperlyConfigured) as excinfo:
        validate_study_ids([uid], ambra=True)
    assert "DICOM Study Instance UID" in str(excinfo.value)
    assert "Ambra study UUID" in excinfo.value.hint
    with pytest.raises(ImproperlyConfigured) as excinfo:
        validate_study_ids([uid])
    assert "/tools/find" in excinfo.value.hint


def test_ambra_uuid_is_accepted_for_ambra():
    assert validate_study_ids([AMBRA.upper()], ambra=True) == [AMBRA.upper()]
