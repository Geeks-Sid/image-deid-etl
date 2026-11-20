import pytest

from image_deid_etl.config import get_env, require, require_env
from image_deid_etl.exceptions import ImproperlyConfigured


def test_blank_and_whitespace_values_count_as_unset(monkeypatch):
    # The setup guide's template ships `FLYWHEEL_ON_PREM_API_KEY=" "` and `ORTHANC_CREDENTIALS=""`.
    monkeypatch.setenv("A", " ")
    monkeypatch.setenv("B", "")
    assert get_env("A") is None
    assert get_env("B") is None
    assert get_env("C_NEVER_SET") is None


def test_values_are_stripped(monkeypatch):
    monkeypatch.setenv("A", "  secret\n")
    assert require("A") == "secret"


def test_all_problems_are_reported_in_one_error(monkeypatch):
    monkeypatch.delenv("MISSING_ONE", raising=False)
    monkeypatch.setenv("BLANK_ONE", " ")
    monkeypatch.setenv("PLACEHOLDER_ONE", "Unused-Placeholder")
    monkeypatch.setenv("GOOD_ONE", "x")
    with pytest.raises(ImproperlyConfigured) as excinfo:
        require_env("MISSING_ONE", "BLANK_ONE", "PLACEHOLDER_ONE", "GOOD_ONE")
    message = str(excinfo.value)
    assert "MISSING_ONE, BLANK_ONE" in message
    assert "PLACEHOLDER_ONE" in message
    assert "GOOD_ONE" not in message
    assert ".env.sample" in excinfo.value.hint


@pytest.mark.parametrize(
    "wrong, right",
    [("PHI_BUCKET_NAME", "PHI_DATA_BUCKET_NAME"), ("FW_ON_PREM_API_KEY", "FLYWHEEL_ON_PREM_API_KEY")],
)
def test_misnamed_variable_is_called_out(monkeypatch, wrong, right):
    monkeypatch.delenv(right, raising=False)
    monkeypatch.setenv(wrong, "value")
    with pytest.raises(ImproperlyConfigured) as excinfo:
        require(right)
    assert f"{wrong} is set but the tool reads {right}" in excinfo.value.hint


def test_returns_values_when_everything_is_set(monkeypatch):
    monkeypatch.setenv("A", "1")
    monkeypatch.setenv("B", "2")
    assert require_env("A", "B") == {"A": "1", "B": "2"}
