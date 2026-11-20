"""Validation of the study IDs people pass on the command line (often pasted from spreadsheets or loops)."""
import re
from typing import Iterable, List, Optional, Tuple

from image_deid_etl.exceptions import ImproperlyConfigured

# Orthanc study IDs are SHA-1 based: five groups of eight hex digits (44 characters).
_ORTHANC = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{8}){4}$", re.I)
_AMBRA = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$", re.I)
_DICOM_UID = re.compile(r"^\d+(\.\d+){3,}$")

_ORTHANC_EXAMPLE = "d1b90c78-d9b579f2-a4664679-7ede472b-978d73a2"
_AMBRA_EXAMPLE = "3e25959b-4305-4222-967c-8e540e35078a"


def _shown(value: str) -> str:
    # Values with digits might be an MRN or accession number (PHI), and error text reaches Rollbar.
    return repr(value[:40]) if not any(c.isdigit() for c in value) else f"a {len(value)}-character value"


def _problem(value: str, ambra: bool) -> Optional[Tuple[str, str]]:
    """Return (what is wrong, how to fix it), or None when the ID is valid for the chosen source."""
    if ambra:
        if _AMBRA.match(value):
            return None
        if _ORTHANC.match(value):
            return "is an Orthanc study ID", "Drop --dicom-source-ambra to read from Orthanc."
        if _DICOM_UID.match(value):
            return (
                "looks like a DICOM Study Instance UID",
                f"--dicom-source-ambra needs the Ambra study UUID (36 characters, like {_AMBRA_EXAMPLE}), not the DICOM UID.",
            )
        return "is not an Ambra study UUID", f"Expected 36 characters like {_AMBRA_EXAMPLE}."
    if _ORTHANC.match(value):
        return None
    if _AMBRA.match(value):
        return "is an Ambra study UUID", "Add --dicom-source-ambra to read from Ambra."
    if _DICOM_UID.match(value):
        return (
            "looks like a DICOM Study Instance UID",
            "Orthanc needs its own study ID. Look it up with POST /tools/find, e.g. "
            "{\"Level\":\"Study\",\"Query\":{\"StudyInstanceUID\":\"...\"}}.",
        )
    return (
        "is not an Orthanc study ID",
        f"Expected 44 characters like {_ORTHANC_EXAMPLE}. An accession number or MRN is not accepted; look the ID up with "
        "POST /tools/find. If the IDs come from a file, skip its header row and strip Windows line endings (tr -d '\\r').",
    )


def validate_study_ids(values: Iterable[str], ambra: bool = False) -> List[str]:
    """Strip whitespace, drop duplicates, and reject anything that is not a study ID, listing every bad value at once."""
    values = list(values)
    cleaned, problems = [], []
    for raw in values:
        value = raw.strip()
        if not value:
            problems.append(("an empty study ID", "A blank line or argument slipped in; skip blank lines in the input file."))
            continue
        problem = _problem(value, ambra)
        if problem:
            problems.append((f"{_shown(value)} {problem[0]}", problem[1]))
        elif value not in cleaned:
            cleaned.append(value)
    if problems:
        listed = "; ".join(p[0] for p in problems[:5]) + (" ..." if len(problems) > 5 else "")
        raise ImproperlyConfigured(f"{len(problems)} of {len(values)} study ID(s) are invalid: {listed}.", problems[0][1])
    return cleaned
