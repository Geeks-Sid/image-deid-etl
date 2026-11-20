#!/usr/bin/env python3
import logging
import os
import re
import shutil
import zipfile
from contextlib import contextmanager

import requests
from ambra_sdk.api import Api
from ambra_sdk.exceptions.base import AmbraException
from ambra_sdk.exceptions.service import (
    AuthFailed,
    AuthorizationRequired,
    InvalidCredentials,
    NotFound,
    NotPermitted,
)

from image_deid_etl.config import require_env
from image_deid_etl.exceptions import AmbraError, DataError, redact

logger = logging.getLogger(__name__)


@contextmanager
def _translate_errors(action):
    """Turn Ambra SDK and network errors into AmbraError with a next step."""
    try:
        yield
    except (AuthFailed, AuthorizationRequired, InvalidCredentials) as error:
        raise AmbraError(
            f"Ambra rejected the credentials while {action}.",
            "Check AMBRA_USERNAME, AMBRA_PASSWORD and AMBRA_HOST_URL; the account may be locked or the password changed.",
        ) from error
    except (NotFound, NotPermitted) as error:
        raise AmbraError(
            f"Ambra says the study is missing or not permitted while {action}.",
            "Check the argument is an Ambra *study* UUID and that the study is shared with the AMBRA_USERNAME account.",
        ) from error
    except AmbraException as error:
        raise AmbraError(f"Ambra error while {action}: {redact(str(error).splitlines()[0])}") from error
    except requests.exceptions.RequestException as error:
        raise AmbraError(
            f"Cannot reach Ambra while {action}: {redact(error)}",
            "Check AMBRA_HOST_URL (it should look like https://access.ambrahealth.com/api/v3) and your network/VPN.",
        ) from None


def get_ambra_api():
    """Log in to Ambra. Credentials are read here, not at import, so Orthanc-only runs need none."""
    env = require_env("AMBRA_HOST_URL", "AMBRA_USERNAME", "AMBRA_PASSWORD")
    with _translate_errors("logging in"):
        return Api.with_creds(env["AMBRA_HOST_URL"], env["AMBRA_USERNAME"], env["AMBRA_PASSWORD"])

def get_ambra_user_info(api):
    return api.Session.user().get()

def route_study(api, study_uuid):
    # Route the unsent studies to the destination
    manual_route_id = '3e25959b-4305-4222-967c-8e540e35078a' # D3b to (on-prem) Flywheel
    print(f"Routing study {study_uuid}...")
    send_result = api.Study.manual_route(
        uuid=study_uuid,
        route_id=manual_route_id
        )
    send_result.get()

def ambra_download_study(api, study, output_path):
    """Download the study to a local zip; the file only appears at output_path once it is complete."""
    r = api.Storage.Study.download(engine_fqdn=study.engine_fqdn,
                                        namespace=study.storage_namespace,
                                        study_uid=study.study_uid,
                                        bundle='dicom',
                                        phi_namespace=study.phi_namespace)
    if r.status_code != 200:
        raise AmbraError(
            f"Error downloading study {study.uuid} from Ambra (HTTP {r.status_code}).",
            "HTTP 403/404 usually means the study is not shared with this account; 5xx means Ambra is busy, so retry later.",
        )
    partial = output_path + ".part"
    try:
        with open(partial, 'wb') as f:
            shutil.copyfileobj(r.raw, f)
        expected = r.headers.get("Content-Length")
        if expected and os.path.getsize(partial) != int(expected):
            raise AmbraError(
                f"Download of study {study.uuid} from Ambra was interrupted.",
                "Re-run the same command; the download starts over.",
            )
        os.replace(partial, output_path)
    finally:
        if os.path.exists(partial):
            os.remove(partial)


def _path_part(value, fallback):
    """Make a DICOM string safe as ONE directory name (a '/' in a study description would nest directories)."""
    cleaned = re.sub(r"[\\/:\x00-\x1f]+", "_", str(value or "")).strip().strip(".")
    return cleaned or fallback


def download_and_extract_study(uuid, dicom_dir):
    """Download an Ambra study and unpack it to {dicom_dir}/{PatientID}/{StudyDescription}/."""
    api = get_ambra_api()
    with _translate_errors(f"looking up study {uuid}"):
        study = api.Study.get(uuid=uuid).get()

    # "Unknown Patient" matches the directory name Orthanc uses, which upload2fw keys off.
    extract_dir = os.path.join(dicom_dir, _path_part(study.patientid, "Unknown Patient"), _path_part(study.study_description, "Unknown Study"))
    os.makedirs(dicom_dir, exist_ok=True)
    zip_path = os.path.join(dicom_dir, f"{uuid}.zip")
    with _translate_errors(f"downloading study {uuid}"):
        ambra_download_study(api, study, zip_path)

    try:
        with zipfile.ZipFile(zip_path, 'r') as zip_ref:
            zip_ref.extractall(extract_dir)
    except zipfile.BadZipFile:
        os.remove(zip_path)
        raise DataError(
            f"The archive Ambra sent for study {uuid} is not a valid zip file.",
            "It was deleted; re-run to download it again.",
        ) from None
