import json
from types import SimpleNamespace

import flywheel
import pytest

from image_deid_etl.custom_flywheel import confirm_proj_exists, inject_sidecar_metadata
from image_deid_etl.exceptions import FlywheelError


class FakeClient:
    def __init__(self, lookup_error=None, acquisitions=()):
        self.lookup_error = lookup_error
        self.created, self.permissions = [], []
        self.acquisitions = {a.label: a for a in acquisitions}

    def lookup(self, path):
        if self.lookup_error:
            raise self.lookup_error
        return self.acquisitions.get(path.rsplit("/", 1)[-1]) or SimpleNamespace(acquisitions=lambda: list(self.acquisitions.values()))

    def get(self, group):
        def add_project(label):
            self.created.append(label)
            return {"_id": "p1", "permissions": [{"_id": "owner"}]}

        return _Group(add_project)

    def add_project_permission(self, project_id, user):
        self.permissions.append(user["_id"])


class _Group(dict):
    def __init__(self, add_project):
        super().__init__(permissions_template=[{"_id": "owner"}, {"_id": "reader"}])
        self.add_project = add_project


class FakeAcquisition:
    def __init__(self, label, file_names, missing=()):
        self.label = label
        self.missing = missing
        self.files = [SimpleNamespace(name=n) for n in file_names]
        self.classified = []
        self.info = {}

    def get_file(self, name):
        if name in self.missing:  # the real SDK returns None for a file that is not on Flywheel
            return None
        return SimpleNamespace(update_info=lambda metadata: self.info.update(metadata))

    def replace_file_classification(self, name, classification, modality=None):
        self.classified.append(name)


def make_project_dir(tmp_path):
    (tmp_path / "NIfTIs" / "LGG_v2").mkdir(parents=True)
    return f"{tmp_path}/NIfTIs/"


def test_missing_project_is_created_with_only_the_missing_template_users(tmp_path):
    client = FakeClient(lookup_error=flywheel.ApiException(status=404, reason="Not Found"))
    confirm_proj_exists(client, "d3b", make_project_dir(tmp_path))
    assert client.created == ["LGG_v2"]
    assert client.permissions == ["reader"]  # "owner" was already on the new project


def test_non_404_lookup_failure_is_reported_not_treated_as_missing(tmp_path):
    # Previously a bare `except:` created a project on ANY error, including auth failures and outages.
    client = FakeClient(lookup_error=flywheel.ApiException(status=403, reason="Forbidden"))
    with pytest.raises(FlywheelError) as excinfo:
        confirm_proj_exists(client, "d3b", make_project_dir(tmp_path))
    assert "403" in str(excinfo.value)
    assert "FLYWHEEL_API_KEY" in excinfo.value.hint
    assert client.created == []


def write_sidecar(tmp_path, name, content):
    folder = tmp_path / "NIfTIs" / "LGG_v2" / "SUB1" / "100d_B_brain" / "01 - t1"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(json.dumps(content) if not isinstance(content, str) else content)
    return f"{tmp_path}/NIfTIs/"


def test_ct_classification_covers_json_bval_and_bvec_by_exact_stem(tmp_path):
    # Regression: the bvec step used '.bval', and .strip('nii.gz') could eat letters from the stem.
    acquisition = FakeAcquisition("01 - t1", ["zing.nii.gz"])
    client = FakeClient(acquisitions=[acquisition])
    data_dir = write_sidecar(tmp_path, "zing.json", {"SeriesNumber": 1, "SeriesDescription": "t1", "Modality": "CT"})
    inject_sidecar_metadata(client, "d3b", data_dir)
    assert acquisition.classified == ["zing.nii.gz", "zing.json", "zing.bval", "zing.bvec"]
    assert acquisition.info["SeriesNumber"] == 1


def test_sidecar_without_series_number_is_skipped_not_fatal(tmp_path, caplog):
    acquisition = FakeAcquisition("01 - t1", ["a.nii.gz"])
    data_dir = write_sidecar(tmp_path, "a.json", {"SeriesDescription": "t1"})
    inject_sidecar_metadata(FakeClient(acquisitions=[acquisition]), "d3b", data_dir)
    assert "Skipping sidecar 'a.json'" in caplog.text
    assert acquisition.info == {}


def test_corrupt_sidecar_is_skipped_not_fatal(tmp_path, caplog):
    data_dir = write_sidecar(tmp_path, "a.json", "{not json")
    inject_sidecar_metadata(FakeClient(acquisitions=[FakeAcquisition("01 - t1", [])]), "d3b", data_dir)
    assert "Skipping sidecar 'a.json'" in caplog.text


def test_session_missing_on_flywheel_suggests_rerunning_add_fw_metadata(tmp_path):
    data_dir = write_sidecar(tmp_path, "a.json", {"SeriesNumber": 1})
    client = FakeClient(lookup_error=flywheel.ApiException(status=404, reason="Not Found"))
    with pytest.raises(FlywheelError) as excinfo:
        inject_sidecar_metadata(client, "d3b", data_dir)
    assert "add-fw-metadata" in excinfo.value.hint


def test_empty_output_directory_is_a_no_op(tmp_path):
    (tmp_path / "NIfTIs").mkdir()
    inject_sidecar_metadata(FakeClient(), "d3b", f"{tmp_path}/NIfTIs/")


@pytest.mark.parametrize("bad_sidecar", [
    {"SeriesNumber": 1, "SeriesDescription": "t1"},  # valid, but its NIfTI is not on Flywheel
    "{not json",
])
def test_one_bad_sidecar_does_not_stop_injection_for_the_rest_of_the_session(tmp_path, bad_sidecar):
    # Regression: a missing NIfTI (get_file -> None) or an unreadable sidecar aborted the whole session.
    session = tmp_path / "NIfTIs" / "LGG_v2" / "SUB1" / "100d_B_brain"
    for folder, name, content in [("01 - t1", "bad.json", bad_sidecar), ("02 - t2", "good.json", {"SeriesNumber": 2, "SeriesDescription": "t2"})]:
        (session / folder).mkdir(parents=True)
        (session / folder / name).write_text(content if isinstance(content, str) else json.dumps(content))
    bad = FakeAcquisition("01 - t1", ["bad.nii.gz"], missing={"bad.nii.gz"})
    good = FakeAcquisition("02 - t2", ["good.nii.gz"])
    inject_sidecar_metadata(FakeClient(acquisitions=[bad, good]), "d3b", f"{tmp_path}/NIfTIs/")
    assert good.info == {"SeriesNumber": 2, "SeriesDescription": "t2"}
    assert bad.info == {}
