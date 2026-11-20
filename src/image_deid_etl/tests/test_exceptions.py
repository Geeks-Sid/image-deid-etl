from image_deid_etl.exceptions import (
    ImageDeidError,
    ImproperlyConfigured,
    OrthancError,
    redact,
)


def test_redact_masks_url_credentials_everywhere_in_text():
    text = "GET http://user:p%40ss@orthanc:80/studies failed; retry http://u2:x@other/y"
    assert redact(text) == "GET http://***@orthanc:80/studies failed; retry http://***@other/y"


def test_redact_leaves_credential_free_text_alone():
    text = "see http://orthanc:80/studies and mail me at a@b.com"
    assert redact(text) == text


def test_str_includes_hint_only_when_given():
    assert str(ImageDeidError("boom")) == "boom"
    assert str(ImageDeidError("boom", hint="try again")) == "boom\n  Hint: try again"


def test_config_errors_exit_2_other_errors_exit_1():
    assert ImproperlyConfigured("x").exit_code == 2
    assert OrthancError("x").exit_code == 1


def test_all_errors_are_catchable_as_the_base_class():
    assert isinstance(OrthancError("x"), ImageDeidError)
    assert isinstance(ImproperlyConfigured("x"), ImageDeidError)
