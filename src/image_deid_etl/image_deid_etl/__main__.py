import argparse
import json
import logging.config
import os
import re
import sys
import tempfile
from glob import glob, escape as glob_escape

import boto3
import botocore.exceptions
import flywheel

from image_deid_etl.custom_etl import delete_acquisitions_by_modality, delete_sessions
from image_deid_etl.custom_flywheel import inject_sidecar_metadata
from image_deid_etl.database import (
    create_schema,
    import_uuids_from_set,
    get_all_processed_uuids,
    check_database,
)
from image_deid_etl.config import get_env, require, require_env
from image_deid_etl.exceptions import (
    DatabaseError,
    DataError,
    FlywheelError,
    ImageDeidError,
    ImproperlyConfigured,
    redact,
)
from image_deid_etl.tools import run_tool
from image_deid_etl.ids import validate_study_ids
from image_deid_etl import __version__
from image_deid_etl.main_pipeline import validate_info, run_deid
from image_deid_etl.orthanc import get_orthanc_url, get_uuids, download_unpack_copy
from image_deid_etl.custom_ambra import download_and_extract_study

# Set at image build time (see the Dockerfile) so logs and --version identify the exact build.
BUILD = os.getenv("IMAGE_DEID_ETL_GIT_COMMIT", "unknown")
VERSION = f"{__version__} (build {BUILD})"

ENVIRONMENT = os.getenv("IMAGE_DEID_ETL_ENV", "Development")
VALID_ENVIRONMENTS = ("Production", "Staging", "Development")
# Validated in main(), not here, so a typo produces a message instead of an import-time traceback.
DEBUG = ENVIRONMENT == "Development"

# Configure Python's logging module. The Django project does a fantastic job explaining how logging works:
# https://docs.djangoproject.com/en/4.0/topics/logging/
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": os.getenv("IMAGE_DEID_ETL_LOG_LEVEL", "INFO"),
    },
}

if not DEBUG:
    # Initialize the Rollbar library for exception handling.
    # https://docs.rollbar.com/docs/python#other
    ROLLBAR = {
        "access_token": os.getenv("ROLLBAR_POST_SERVER_ITEM_ACCESS_TOKEN"),
        "environment": ENVIRONMENT.lower(),
    }

    import rollbar

    rollbar.init(**ROLLBAR)

    # Report uncaught exceptions to Rollbar.
    # https://docs.python.org/3/library/sys.html#sys.excepthook
    def excepthook(exc_type, exc_value, traceback):
        rollbar.report_exc_info((exc_type, exc_value, traceback))
        return sys.__excepthook__(exc_type, exc_value, traceback)

    sys.excepthook = excepthook

    # Report error messages to Rollbar's log handler.
    # https://github.com/rollbar/pyrollbar/blob/master/rollbar/logger.py
    LOGGING["handlers"]["rollbar"] = {
        "level": "ERROR",
        "class": "rollbar.logger.RollbarHandler",
    }
    LOGGING["root"]["handlers"].append("rollbar")


logging.config.dictConfig(LOGGING)
logger = logging.getLogger(__name__)


def initdb(args) -> int:
    logger.info("Initializing database schema...")
    create_schema()
    logger.info("Success!")

    return 0


def import_uuids(args) -> int:
    """
    This command is used for importing existing, processed UUIDs from a 1-D JSON
    file.
    """
    with args.file as uuid_file:
        try:
            uuids_to_import = json.load(uuid_file)
        except ValueError as error:
            raise ImproperlyConfigured(
                f"{uuid_file.name} is not valid JSON ({error}).",
                'Expected a flat JSON list of study IDs, e.g. ["d1b90c78-d9b579f2-a4664679-7ede472b-978d73a2"].',
            ) from None
    if not isinstance(uuids_to_import, list) or not all(isinstance(uuid, str) for uuid in uuids_to_import):
        raise ImproperlyConfigured(
            f"{args.file.name} must contain a flat JSON list of strings.",
            'Expected e.g. ["d1b90c78-d9b579f2-a4664679-7ede472b-978d73a2", "..."], not an object or nested list.',
        )
    uuids = validate_study_ids(uuids_to_import)
    added = import_uuids_from_set(uuids)
    logger.info("Imported %d new UUIDs (%d were already marked as processed).", added, len(uuids) - added)
    return 0


def check(args) -> int:
    new_uuids, _, _ = get_uuids(get_orthanc_url(), get_all_processed_uuids(), "all")

    # There is no guarantee that these UUIDs will be in any particular order,
    # only that they are unprocessed.
    if args.limit:
        new_uuids = new_uuids[: args.limit]

    if args.raw:
        # Print nothing when there is nothing new: a blank line makes GNU xargs run `image-deid-etl run` with no UUID.
        if new_uuids:
            print("\n".join(new_uuids))
    else:
        if new_uuids:
            logger.info("%d new studies found on Orthanc.", len(new_uuids))

            # Useful for local development. Allows you to mark all new studies as
            # processed, so the ETL doesn't try to process anything.
            if args.mark_processed:
                import_uuids_from_set(set(new_uuids))
                logger.info('Marked %d new studies as "processed."', len(new_uuids))
        else:
            logger.info("No new UUIDs found on Orthanc.")

    return 0


def validate(args) -> int:
    local_path = f"{args.program}/{args.site}/"
    file_path = local_path + "files/"

    # Validate that we have all the right info/mapping
    logger.info("Generating subject mapping for validation.")
    validate_info(local_path, args.program, file_path)

    return 0


def _positive_int(value):
    try:
        number = int(value)
    except ValueError:
        number = 0
    if number < 1:
        raise argparse.ArgumentTypeError(f"{value!r} is not a whole number of at least 1")
    return number


def _site_name(value):
    # The site becomes part of local directory paths, which later code splits on '/'.
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", value) or ".." in value:
        raise argparse.ArgumentTypeError(
            f"{value!r} is not a valid site name; use letters, digits, '-', '_' or '.' (it becomes a directory name)"
        )
    return value


DEFAULT_SKIP_MODALITIES = ["DX", "US"]
# Ambra, the Flywheel connector and `fw ingest` have shown connection errors under heavy concurrency; the team
# pushes "tens at a time". This only warns.
BATCH_WARN_THRESHOLD = 20
_AWS_AUTH_ERROR_CODES = {
    "ExpiredToken", "ExpiredTokenException", "UnrecognizedClientException", "InvalidClientTokenId", "AccessDeniedException",
}


def _batch_command(args, uuid):
    """The command each AWS Batch job runs; mirrors the local invocation so --program/--site/--skip-modalities carry over."""
    command = ["image-deid-etl"]
    if args.program != "cbtn":
        command += ["--program", args.program]
    if args.site != "chop":
        command += ["--site", args.site]
    command.append("run")
    if args.send_to_hipaa_flywheel:
        command.append("--send-to-hipaa-flywheel")
    if args.dicom_source_ambra:
        command.append("--dicom-source-ambra")
    command.append(uuid)
    # Last, because --skip-modalities takes any number of values and would swallow a UUID placed after it.
    if args.skip_modalities != DEFAULT_SKIP_MODALITIES:
        command += ["--skip-modalities", *args.skip_modalities]
    return command


def _submit_batch(args) -> int:
    env = require_env("AWS_JOB_QUEUE", "AWS_JOB_DEFINITION")
    profile = get_env("AWS_PROFILE") or "chopd3bprd"  # the profile this used to hard-code
    try:
        batch = boto3.Session(profile_name=profile).client("batch")
    except botocore.exceptions.ProfileNotFound as error:
        raise ImproperlyConfigured(
            f"AWS profile '{profile}' was not found.",
            "Set AWS_PROFILE in .env to a profile from ~/.aws/config (create one with `aws configure sso`).",
        ) from error
    except botocore.exceptions.BotoCoreError as error:
        raise ImproperlyConfigured(
            f"Could not create an AWS Batch client for profile '{profile}': {error}",
            "Check the profile has a region (us-east-1) and valid settings in ~/.aws/config.",
        ) from error

    if len(args.uuid) > BATCH_WARN_THRESHOLD:
        logger.warning(
            "Submitting %d jobs at once. Ambra and Flywheel have shown connection errors under heavy concurrency; "
            "consider submitting in groups of tens.",
            len(args.uuid),
        )

    not_submitted, auth_failure = [], False
    for position, uuid in enumerate(args.uuid):
        try:
            response = batch.submit_job(
                jobName=f"ProcessStudy_{uuid}",
                jobQueue=env["AWS_JOB_QUEUE"],
                jobDefinition=env["AWS_JOB_DEFINITION"],
                containerOverrides={"command": _batch_command(args, uuid)},
            )
        except (botocore.exceptions.ClientError, botocore.exceptions.BotoCoreError) as error:
            code = error.response["Error"]["Code"] if isinstance(error, botocore.exceptions.ClientError) else type(error).__name__
            logger.error("Could not submit a job for study %s: %s", uuid, code)
            auth_failure = code in _AWS_AUTH_ERROR_CODES or isinstance(error, botocore.exceptions.NoCredentialsError)
            if auth_failure:  # every remaining submission would fail the same way
                not_submitted += args.uuid[position:]
                break
            not_submitted.append(uuid)
            continue

        url = f"https://console.aws.amazon.com/batch/home?region={batch.meta.region_name}#jobs/detail/{response['jobId']}"
        logger.info("Job started for study %s! View here:\n%s", uuid, url)

    if not_submitted:
        logger.error("Not submitted: %s", " ".join(not_submitted))
        hint = (
            f"Your AWS SSO session has probably expired: run `aws sso login --profile {profile}`, then re-run only the studies listed above."
            if auth_failure
            else "Check AWS_JOB_QUEUE and AWS_JOB_DEFINITION name existing Batch resources in this account and region, "
            "then re-run only the studies listed above."
        )
        raise ImageDeidError(f"{len(not_submitted)} of {len(args.uuid)} AWS Batch job(s) were not submitted.", hint)
    return 0


def run(args) -> int:
    args.uuid = validate_study_ids(args.uuid, ambra=args.dicom_source_ambra)
    if args.batch:
        return _submit_batch(args)

    if not DEBUG:
        # In production, include the UUID(s) currently being processed in the
        # Rollbar payload.
        # https://docs.rollbar.com/docs/custom-data
        def payload_handler(payload):
            payload["data"]["custom"] = {"uuid": args.uuid, "version": VERSION}
            return payload

        rollbar.events.add_payload_handler(payload_handler)

    local_path = f"{args.program}/{args.site}/"

    # Fail before any download if the result cannot be recorded (e.g. `initdb` was never run), not after the upload.
    if not args.dicom_source_ambra:
        check_database()

    for position, uuid in enumerate(args.uuid, start=1):
        logger.info("Study %d of %d: %s", position, len(args.uuid), uuid)
        if args.dicom_source_ambra:
            # download study from Ambra and unpack it
            download_and_extract_study(uuid, local_path + "DICOMs/")
        else:
            # download study from Orthanc
            download_unpack_copy(
                get_orthanc_url(),
                uuid,
                local_path + "DICOMs/",
                args.skip_modalities,
            )

    # Remove any acquisitions/sessions that we don't want to process.
    delete_acquisitions_by_modality(local_path + "DICOMs/", "OT") # other
    delete_acquisitions_by_modality(local_path + "DICOMs/", "SR") # SR Document
    delete_acquisitions_by_modality(local_path + "DICOMs/", "XA") # X-Ray Angiography
    delete_acquisitions_by_modality(local_path + "DICOMs/", "US") # ultrasound

    # Delete any "script" sessions
    delete_sessions(local_path + "DICOMs/", "script")
    delete_sessions(local_path + "DICOMs/", "Bone Scan")

    # if there are no DICOMs to process, then exit
    if len(glob(local_path + "DICOMs/*/*/*")) == 0: # checks if there are any acquisition dir's
        logger.info("No DICOMs found. Exiting.") # if there are no valid DICOMs to proces, then exit (still add the uuid to the RDS)
    else:
        if args.send_to_hipaa_flywheel:
            logger.info("Uploading identified DICOMs to HIPAA-compliant Flywheel instance.")
            retcode = upload2fw(args, nifti_flag=0)
            if retcode != 0:
                patient_dirs = glob(f"{local_path}DICOMs/*/")
                session_dirs = glob(f"{local_path}DICOMs/*/*/")
                if patient_dirs:
                    print(f'     Orthanc PatientID: {patient_dirs[0].split("/")[-2]}')
                if session_dirs:
                    print(f'     Orthanc AccessionNumber: {session_dirs[0].split("/")[-2].split(" ")[0]}')
                raise FlywheelError(
                    f"Uploading DICOMs to the HIPAA Flywheel failed (fw exit code {retcode}).",
                    "Read the fw output above. Common causes: a wrong or expired FLYWHEEL_ON_PREM_API_KEY, the on-prem "
                    "Flywheel being unreachable (VPN), or a DICOM Flywheel rejects. Re-running is safe: --skip-existing "
                    "skips files that were already uploaded.",
                )

        else:
            # Run conversion, de-id, quarantine suspicious files, and restructure output for upload.
            logger.info("Commencing de-identification process...")
            missing_ses_flag, missing_subj_id_flag = run_deid(local_path, args.program)

            if missing_ses_flag:
                raise DataError(
                    "Unable to generate a session label for at least one study.",
                    f"A DICOM header lacks the body part, imaging date or birth date. See {local_path}files/missing_sessions_<date>.csv "
                    "for the accession numbers; fix the data or process those studies another way.",
                )
            if missing_subj_id_flag:
                raise DataError(
                    "Unable to find a subject ID for at least one study.",
                    f"No C-ID matches the MRN or name in SUBJECT_ID_MAPPING_PATH. See {local_path}files/missing_subject_ids_<date>.csv; "
                    "add the MRN to the mapping file and re-run.",
                )
            else:
                logger.info('Updating target Flywheel project with version info...')
                change_fw_proj_version(args, 'v2')

                logger.info('Uploading "safe" files to Flywheel...')
                retcode = upload2fw(args, nifti_flag=1)
                if retcode != 0:
                    raise RuntimeError(
                        f"Error uploading NIfTIs to Flywheel (exit code {retcode})."
                    )

                logger.info("Injecting sidecar metadata...")
                add_fw_metadata(args)

                logger.info("DONE PROCESSING STUDIES")
                if os.path.exists(local_path + "NIfTIs_to_check/"):
                    logger.info("There are files to check in: " + local_path + "NIfTIs_to_check/")
                if os.path.exists(local_path + "NIfTIs_short_json/"):
                    logger.info("There are files to check in: " + local_path + "NIfTIs_short_json/")

    if not args.dicom_source_ambra:
        logger.info("Updating list of UUIDs...")
        try:
            import_uuids_from_set(args.uuid)
        except DatabaseError as error:
            raise DatabaseError(
                f"Processing finished, but recording the study as processed failed: {error.message}",
                f"`check` will list these studies as new again. Once the database is reachable, save the UUIDs ({' '.join(args.uuid)}) "
                "as a JSON list and run `image-deid-etl importuuids <file>`. Re-running is also safe: uploads skip existing files.",
            ) from error

    return 0

def _flywheel_client():
    """Cloud Flywheel SDK client; a bad key fails here with a fix instead of deep inside a later call."""
    api_key = require("FLYWHEEL_API_KEY")
    try:
        return flywheel.Client(api_key)
    except (flywheel.ApiException, ValueError) as error:
        raise FlywheelError(
            "Flywheel did not accept FLYWHEEL_API_KEY.",
            "Generate a new key from your Flywheel profile. It must be a key for the site this tool uploads to "
            "(cloud Flywheel for NIfTIs; the on-prem key is FLYWHEEL_ON_PREM_API_KEY).",
        ) from error


def change_fw_proj_version(args, ver_label) -> int:
    from image_deid_etl.custom_flywheel import confirm_proj_exists
    source_path = f"{args.program}/{args.site}/NIfTIs/"

    if not os.path.isdir(source_path):
        raise DataError(
            f"{source_path} does not exist, so there are no projects to version.",
            "The de-identification step produced no NIfTIs, usually because the subject mapping was empty.",
        )

    # change local directory names appropriately
    logger.info('Appending version number to target Flywheel project label')
    fw_proj_dirs = glob(glob_escape(source_path)+'*')
    for proj_path in fw_proj_dirs:
        fw_proj_label = proj_path.split('/')[-1]
        if fw_proj_label.endswith('_'+ver_label):
            continue  # renamed by an earlier run that stopped before uploading; renaming again would give *_v2_v2
        new_label = fw_proj_label+'_'+ver_label
        new_path = os.path.join(source_path, new_label)
        if os.path.exists(new_path):
            raise DataError(
                f"Cannot rename the project folder '{fw_proj_label}' to '{new_label}': that folder already exists.",
                f"An earlier run left {new_path} behind. Upload or delete it (or the whole {source_path} folder) and re-run.",
            )
        os.rename(proj_path, new_path)

    # make sure the project exists on the Flywheel instance (if not, create a new project)
    fw_client = _flywheel_client()
    confirm_proj_exists(fw_client, require("FLYWHEEL_GROUP"), source_path)

def upload2fw(args, nifti_flag=1) -> int:
    """Upload NIfTIs (nifti_flag) to cloud Flywheel, or identified DICOMs to on-prem Flywheel. Returns the `fw` exit code."""
    group = require("FLYWHEEL_GROUP")
    # This is a hack so that the Flywheel CLI can consume credentials from the
    # environment.
    with tempfile.TemporaryDirectory() as flywheel_user_home:
        logger.info(f"Writing fake Flywheel CLI credentials to {flywheel_user_home}...")
        # The Flywheel CLI will look for its config directory at this path.
        fw_env = {**os.environ, "FLYWHEEL_USER_HOME": flywheel_user_home}
        # Create the fake config directory.
        os.makedirs(f"{flywheel_user_home}/.config/flywheel/", exist_ok=True)

        ## Upload NIfTI's to (cloud) Flywheel instance
        if nifti_flag:
            # Write our Flywheel credentials to JSON in the config directory.
            with open(f"{flywheel_user_home}/.config/flywheel/user.json", "w") as f:
                json.dump({"key": require("FLYWHEEL_API_KEY"), "root": False}, f, ensure_ascii=False)

            source_path = f"{args.program}/{args.site}/NIfTIs/"

            if not os.path.isdir(source_path):
                raise DataError(
                    f"{source_path} does not exist, so there is nothing to upload.",
                    "The de-identification step produced no NIfTIs, usually because the subject mapping was empty; "
                    "check the missing_*.csv files in the files/ directory.",
                )
            fw_projects = next(os.walk(source_path))[1]
            if not fw_projects:
                raise DataError(
                    f"{source_path} contains no project folders, so there is nothing to upload.",
                    "Every acquisition was filtered out or quarantined; check NIfTIs_to_check/ and NIfTIs_short_json/.",
                )

            # Ingest every project even if one fails, and report the first failure.
            retcode = 0
            for fw_project in fw_projects:  # for each project dir
                proj_path = os.path.join(source_path, fw_project)
                project_retcode = run_tool(
                    ["fw", "ingest", "folder", "--no-audit-log", "--group", group, "--project", fw_project,
                     "--skip-existing", "-y", "--quiet", proj_path],
                    env=fw_env,
                )
                if project_retcode != 0:
                    logger.error("fw ingest failed for project '%s' (exit code %d).", fw_project, project_retcode)
                    retcode = retcode or project_retcode
        else:
            # Write our Flywheel credentials to JSON in the config directory.
            with open(f"{flywheel_user_home}/.config/flywheel/user.json", "w") as f:
                json.dump({"key": require("FLYWHEEL_ON_PREM_API_KEY"), "root": False}, f, ensure_ascii=False)

            # define on-prem Flywheel project
            source_path = f"{args.program}/{args.site}/DICOMs/"
            if getattr(args, "dicom_source_ambra", False):
                fw_project = 'Ambra_landing_zone'
            else:
                fw_project = 'CHOP_raw_data'

            # handle missing PatientID
            patient_ids = sorted(os.path.basename(p.rstrip('/')) for p in glob(f"{glob_escape(source_path)}*/"))
            if not patient_ids:
                raise DataError(
                    f"No DICOM folders found in {source_path}, so there is nothing to upload.",
                    "The study may have been skipped by modality (see --skip-modalities) or contained only OT/SR/XA/US series.",
                )
            has_unknown = 'Unknown Patient' in patient_ids
            if has_unknown and len(patient_ids) > 1:
                # `--subject` applies to the whole ingest, so a mixed folder would mislabel real patients.
                raise DataError(
                    f"DICOMs without a PatientID ('Unknown Patient') are mixed with other patients' DICOMs in {source_path}.",
                    f"Uploading them together would file every patient under subject Unknown_Patient. Clear leftovers from earlier "
                    f"runs (rm -rf {source_path}) and run the Unknown Patient study on its own.",
                )
            subject_args = ['--subject', 'Unknown_Patient'] if has_unknown else []
            # run the Flywheel CLI for ingest
            retcode = run_tool(
                ["fw", "ingest", "dicom", source_path, group, fw_project, "--no-audit-log", "--skip-existing", "-y",
                 "--quiet", *subject_args],
                env=fw_env,
            )
    return retcode


def add_fw_metadata(args) -> int:
    local_path = f"{args.program}/{args.site}/"

    fw_client = _flywheel_client()

    inject_sidecar_metadata(fw_client, require("FLYWHEEL_GROUP"), local_path + "NIfTIs/")

    return 0


def s3_backup_niftis(args) -> int:
    bucket = require("PHI_DATA_BUCKET_NAME")
    local_path = f"{args.program}/{args.site}/NIfTIs/"
    if not os.path.isdir(local_path):
        raise DataError(
            f"{local_path} does not exist, so there is nothing to back up.",
            "Run `image-deid-etl run` first, or check --program/--site.",
        )
    s3_path = f"s3://{bucket}/imaging/radiology/{args.program}/{args.site}/NIfTIs/"

    # Returns aws's real exit code; os.system's wait status (code << 8) became exit status 0 in sys.exit().
    return run_tool(["aws", "s3", "sync", local_path, s3_path])


def _run_needs(args):
    """Variables `run` needs for the chosen source/destination, so a missing one fails before any download."""
    if args.batch:
        return ("AWS_JOB_QUEUE", "AWS_JOB_DEFINITION")
    if args.dicom_source_ambra:
        needs = ["AMBRA_HOST_URL", "AMBRA_USERNAME", "AMBRA_PASSWORD"]
    else:
        needs = ["ORTHANC_CREDENTIALS", "ORTHANC_HOST", "DATABASE_URL"]
    if args.send_to_hipaa_flywheel:
        needs += ["FLYWHEEL_ON_PREM_API_KEY", "FLYWHEEL_GROUP"]
    else:
        needs += ["FLYWHEEL_API_KEY", "FLYWHEEL_GROUP"]
        if args.program == "cbtn":
            needs.append("SUBJECT_ID_MAPPING_PATH")
    return tuple(needs)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="A WIP tool to assist with reading DICOM images from Orthanc, conversion to anonymized NIfTI "
        "images, and uploading to Flywheel.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--program",
        default="cbtn",
        choices=["cbtn", "corsica"],
        help="program namespace",
    )
    parser.add_argument(
        "--site",
        default="chop",
        type=_site_name,
        help="site namespace",
    )
    def no_command(args):
        parser.print_help()
        return 2

    parser.add_argument("--version", action="version", version=f"image-deid-etl {VERSION}")
    parser.set_defaults(func=no_command, needs=lambda args: ())

    subparsers = parser.add_subparsers()

    parser_initdb = subparsers.add_parser("initdb")
    parser_initdb.set_defaults(func=initdb, needs=lambda args: ("DATABASE_URL",))

    parser_import_uuids = subparsers.add_parser("importuuids")
    parser_import_uuids.add_argument(
        "file",
        type=argparse.FileType("r"),
        help="JSON file containing Orthanc UUIDs to process",
    )
    parser_import_uuids.set_defaults(func=import_uuids, needs=lambda args: ("DATABASE_URL",))

    parser_check = subparsers.add_parser("check")
    parser_check.add_argument(
        "-l",
        "--limit",
        type=_positive_int,
        help="only use the last NUM UUIDs, instead of all UUIDs",
    )
    parser_check.add_argument(
        "--mark-processed",
        action="store_true",
        help="mark all Orthanc UUIDs found as processed",
    )
    parser_check.add_argument(
        "-r",
        "--raw",
        action="store_true",
        help="returns a newline-delimited list of unprocessed UUIDs",
    )
    parser_check.set_defaults(
        func=check, needs=lambda args: ("DATABASE_URL", "ORTHANC_CREDENTIALS", "ORTHANC_HOST")
    )

    parser_validate = subparsers.add_parser("validate", help="check sub/ses mapping")
    parser_validate.set_defaults(
        func=validate, needs=lambda args: ("SUBJECT_ID_MAPPING_PATH",) if args.program == "cbtn" else ()
    )

    parser_run = subparsers.add_parser(
        "run",
        help="download images and run deidentification",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser_run.add_argument(
        "--batch",
        action="store_true",
        help="skip local processing and submit job(s) to AWS Batch",
    )
    parser_run.add_argument(
        "--send-to-hipaa-flywheel",
        action="store_true",
        help="upload identified DICOMs to HIPAA-compliant Flywheel instance",
    )
    parser_run.add_argument(
        "--dicom-source-ambra",
        action="store_true",
        help="whether to source DICOMs from Ambra (default: Orthanc)",
    )
    parser_run.add_argument(
        "--skip-modalities",
        nargs="*",
        default=DEFAULT_SKIP_MODALITIES,
        help="space-delimited list of modalities to skip",
    )
    parser_run.add_argument(
        "uuid", nargs="+", help="space-delimited list of UUIDs to process"
    )
    parser_run.set_defaults(func=run, needs=_run_needs)

    parser_upload2fw = subparsers.add_parser(
        "upload2fw",
        help="upload results to Flywheel, when complete",
    )
    parser_upload2fw.set_defaults(func=upload2fw, needs=lambda args: ("FLYWHEEL_API_KEY", "FLYWHEEL_GROUP"))

    parser_add_fw_metadata = subparsers.add_parser(
        "add-fw-metadata", help="add metadata in JSON sidecars to NIfTIs on Flywheel"
    )
    parser_add_fw_metadata.set_defaults(
        func=add_fw_metadata, needs=lambda args: ("FLYWHEEL_API_KEY", "FLYWHEEL_GROUP")
    )

    parser_s3_backup_niftis = subparsers.add_parser(
        "s3-backup-niftis", help="copies NIfTIs to S3"
    )
    parser_s3_backup_niftis.set_defaults(func=s3_backup_niftis, needs=lambda args: ("PHI_DATA_BUCKET_NAME",))

    args = parser.parse_args()
    try:
        if ENVIRONMENT not in VALID_ENVIRONMENTS:
            raise ImproperlyConfigured(
                f"IMAGE_DEID_ETL_ENV={ENVIRONMENT!r} is not valid.",
                f"Use one of: {', '.join(VALID_ENVIRONMENTS)}.",
            )
        logger.info("image-deid-etl %s", VERSION)
        require_env(*args.needs(args))
        return args.func(args)
    except ImageDeidError as error:
        # One readable message with its fix instead of a traceback; redact() keeps credentials out of logs and Rollbar.
        logger.error("%s", redact(error))
        return error.exit_code
    except KeyboardInterrupt:
        logger.error("Interrupted; nothing further was processed or marked as processed.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
