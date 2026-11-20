import re
from typing import Optional

_URL_CREDENTIALS = re.compile(r"(?<=://)[^/@\s]+@")


def redact(text) -> str:
    """Mask `user:password@` in URLs so credentials never reach logs or Rollbar."""
    return _URL_CREDENTIALS.sub("***@", str(text))


class ImageDeidError(Exception):
    """An expected failure: a plain-language message plus an optional fix suggestion."""

    exit_code = 1

    def __init__(self, message: str, hint: Optional[str] = None):
        super().__init__(message)
        self.message = message
        self.hint = hint

    def __str__(self) -> str:
        return f"{self.message}\n  Hint: {self.hint}" if self.hint else self.message


class ImproperlyConfigured(ImageDeidError):
    """Environment variables or CLI arguments are missing or invalid."""

    exit_code = 2


class DatabaseError(ImageDeidError):
    """The processed-UUID database is unreachable or returned an error."""


class OrthancError(ImageDeidError):
    """Orthanc is unreachable or returned an unusable response."""


class AmbraError(ImageDeidError):
    """Ambra is unreachable or returned an unusable response."""


class FlywheelError(ImageDeidError):
    """Flywheel (SDK or CLI) rejected a request."""


class ExternalToolError(ImageDeidError):
    """A required command-line tool is missing or exited with an error."""


class DataError(ImageDeidError):
    """Input data (DICOMs, directory layout, mapping files) is missing or malformed."""
