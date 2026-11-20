import base64
from urllib.parse import unquote, urlsplit

import pytest
import requests

from image_deid_etl.exceptions import ImproperlyConfigured
from image_deid_etl.orthanc import get_orthanc_url


@pytest.fixture
def orthanc_env(monkeypatch):
    monkeypatch.setenv("ORTHANC_CREDENTIALS", "alice:s3cret")
    monkeypatch.setenv("ORTHANC_HOST", "orthanc.example.org")
    monkeypatch.delenv("ORTHANC_PORT", raising=False)


def test_default_port_is_80(orthanc_env):
    assert get_orthanc_url() == "http://alice:s3cret@orthanc.example.org:80"


def test_special_characters_in_password_survive_a_real_request_preparation(orthanc_env, monkeypatch):
    password = "p@ss/w:rd#?"
    monkeypatch.setenv("ORTHANC_CREDENTIALS", f"alice:{password}")
    url = get_orthanc_url()

    parts = urlsplit(url)
    assert parts.hostname == "orthanc.example.org"
    assert (parts.username, unquote(parts.password)) == ("alice", password)

    prepared = requests.Session().prepare_request(requests.Request("GET", url + "/studies/"))
    sent = base64.b64decode(prepared.headers["Authorization"].split()[1]).decode()
    assert sent == f"alice:{password}"


@pytest.mark.parametrize("bad", ["justausername", "alice:", ":password"])
def test_credentials_must_be_user_colon_password(orthanc_env, monkeypatch, bad):
    monkeypatch.setenv("ORTHANC_CREDENTIALS", bad)
    with pytest.raises(ImproperlyConfigured, match="username:password"):
        get_orthanc_url()


@pytest.mark.parametrize("bad", ["http://orthanc.example.org", "orthanc.example.org/ui"])
def test_host_with_scheme_or_path_is_rejected(orthanc_env, monkeypatch, bad):
    monkeypatch.setenv("ORTHANC_HOST", bad)
    with pytest.raises(ImproperlyConfigured, match="bare hostname"):
        get_orthanc_url()


@pytest.mark.parametrize("bad", ["eighty", "0", "70000", "-1"])
def test_invalid_port_is_rejected(orthanc_env, monkeypatch, bad):
    monkeypatch.setenv("ORTHANC_PORT", bad)
    with pytest.raises(ImproperlyConfigured, match="ORTHANC_PORT"):
        get_orthanc_url()


def test_blank_credentials_from_the_setup_template_are_reported_as_missing(orthanc_env, monkeypatch):
    monkeypatch.setenv("ORTHANC_CREDENTIALS", "")
    with pytest.raises(ImproperlyConfigured, match="ORTHANC_CREDENTIALS"):
        get_orthanc_url()


def test_https_scheme_is_supported_for_https_only_orthancs(orthanc_env, monkeypatch):
    monkeypatch.setenv("ORTHANC_SCHEME", "HTTPS")
    monkeypatch.setenv("ORTHANC_PORT", "443")
    assert get_orthanc_url() == "https://alice:s3cret@orthanc.example.org:443"


def test_unknown_scheme_is_rejected(orthanc_env, monkeypatch):
    monkeypatch.setenv("ORTHANC_SCHEME", "ftp")
    with pytest.raises(ImproperlyConfigured, match="http or https"):
        get_orthanc_url()


def test_pasting_an_https_url_as_host_points_at_orthanc_scheme(orthanc_env, monkeypatch):
    monkeypatch.setenv("ORTHANC_HOST", "https://orthanc.example.org")
    with pytest.raises(ImproperlyConfigured) as excinfo:
        get_orthanc_url()
    assert "ORTHANC_SCHEME=https" in excinfo.value.hint


def test_plain_http_on_port_443_warns(orthanc_env, monkeypatch, caplog):
    monkeypatch.setenv("ORTHANC_PORT", "443")
    get_orthanc_url()
    assert "ORTHANC_SCHEME=https" in caplog.text
