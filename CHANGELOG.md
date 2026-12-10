# Changelog

All notable changes to this project are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project uses [Semantic Versioning](https://semver.org/). The version lives in
`src/image_deid_etl/image_deid_etl/__init__.py`; see [CONTRIBUTING.md](CONTRIBUTING.md#releases) for how to cut a release.

## [0.2.0] - 2026-11-20

### Added

- `image-deid-etl --version` and a version/build line at the start of every run (the build is the git commit baked into the image).
- Actionable error messages: expected failures print one message with a `Hint:` and exit with a code (`2` configuration or arguments, `1` anything else, `130` Ctrl-C) instead of a traceback. Unexpected errors still raise, so Rollbar reports them.
- Each command checks the environment it needs up front and lists every missing variable at once. `run --send-to-hipaa-flywheel` needs only Orthanc (or Ambra), `DATABASE_URL` (Orthanc source) and the on-prem Flywheel key and group.
- Study ID validation for `run` and `importuuids` (catches a `uuid` header row, blank lines, CRLF, an accession number, an Ambra UUID given to the Orthanc path, and a DICOM Study Instance UID).
- `ORTHANC_SCHEME` (`http` default, or `https`).
- Automated tests (`src/image_deid_etl/tests`), a CI test and lint job that gates the image build, and a tag-driven release workflow.
- `SCENARIOS.md`: what the pipeline handles today and where it can still fail.

### Changed

- Configuration is read where it is used, not at import. `AMBRA_*`, `FLYWHEEL_API_KEY`, `PHI_DATA_BUCKET_NAME` and `SUBJECT_ID_MAPPING_PATH` are only required by the commands that use them, so the `unused-placeholder` values the setup guide asked for can be deleted (a leftover placeholder is reported when a command does need the value). Blank values such as `KEY=" "` count as missing.
- `--program` and `--site` require a value (a bare flag used to become the path component `None`); `--site` must be a plain directory name; `check --limit` must be at least 1.
- Running with no subcommand prints help and exits 2 (was 0).
- `run --batch` honours `AWS_PROFILE` (falling back to the previously hard-coded `chopd3bprd`) and forwards `--program`, `--site` and `--skip-modalities` to the job.
- `check` returns study IDs in sorted order, and `check --raw` prints nothing when there is nothing new.
- `importuuids` and `run` skip UUIDs that are already marked processed instead of failing the whole batch.
- `upload2fw` refuses to upload DICOMs without a PatientID together with other patients' DICOMs.

### Fixed

- Study archives were fetched with `os.system("curl ... > file")`: no timeout, failures left an empty `.zip` that was then reused forever, and the UUID and credentials went through a shell. Downloads now stream through `requests` with timeouts, are written atomically and verified.
- `dcm2niix`, `gdcmconv`, `fw ingest` and `aws s3 sync` run without a shell; series descriptions containing quotes or `$(...)` can no longer break or inject commands.
- `s3-backup-niftis` reported success when `aws s3 sync` failed (`os.system` returns `code << 8`, which `sys.exit` truncates to 0).
- `fw ingest folder` only reported the last project's exit code; no project folders raised `UnboundLocalError`.
- `importuuids` always failed (it read `args.uuid_file`; the argument is `file`). The `upload2fw` subcommand raised `TypeError`.
- Ambra: logging in at import time, a failed download raising `AttributeError` (`study.study_uuid`), and study descriptions with `/` creating nested directories.
- Orthanc passwords containing `@ / : #` corrupted the URL; credentials could appear in error messages.
- `get_uuids` only processed the last accession/MRN row; `get_subject_info_dir` mangled MRNs that start with letters found in the data path.
- Processed UUIDs were compared against space-padded `CHAR(45)` values, so Postgres-stored UUIDs never matched Orthanc's.
- `change_fw_proj_version` was not idempotent (`LGG_v2_v2`, or a crash on rerun).
- CT classification in Flywheel: `.bvec` was classified as `.bval` and file stems were corrupted by `.strip('nii.gz')`.
- A sidecar that cannot be parsed now stops the run instead of leaving PHI fields in a file that would be uploaded.
- A CBTN-all diagnosis with no entry in `diagnosis_mapping.json` stops the study with a message naming the diagnosis and the file, instead of a bare `KeyError`.

### Removed

- `upload_dir_2_fw` (unreferenced and referenced undefined names).

### Security

- Error messages and logs redact `user:password@` in URLs, and never echo values that could be an MRN or accession number.

## [0.1.0]

- Initial release (version recorded in `setup.cfg`; no changelog was kept).
