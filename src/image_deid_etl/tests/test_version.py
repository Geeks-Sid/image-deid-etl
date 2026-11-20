import re
from pathlib import Path

import pytest
from setuptools.config.setupcfg import read_configuration

import image_deid_etl
import image_deid_etl.__main__ as cli

ROOT = Path(__file__).resolve().parents[3]


def test_version_is_semver():
    assert re.fullmatch(r"\d+\.\d+\.\d+", image_deid_etl.__version__)


def test_packaging_reads_the_same_version():
    config = read_configuration(str(ROOT / "src/image_deid_etl/setup.cfg"))
    assert config["metadata"]["version"] == image_deid_etl.__version__


def test_changelog_has_an_entry_for_the_current_version():
    # Catches a version bump without release notes (and the reverse); the release workflow relies on this entry.
    changelog = (ROOT / "CHANGELOG.md").read_text()
    assert re.search(rf"^## \[{re.escape(image_deid_etl.__version__)}\]", changelog, re.M)


def test_version_flag_prints_version_and_build(monkeypatch, capsys):
    monkeypatch.setattr(cli, "VERSION", "9.9.9 (build abc1234)")
    monkeypatch.setattr("sys.argv", ["image-deid-etl", "--version"])
    with pytest.raises(SystemExit) as excinfo:
        cli.main()
    assert excinfo.value.code == 0
    assert capsys.readouterr().out.strip() == "image-deid-etl 9.9.9 (build abc1234)"
