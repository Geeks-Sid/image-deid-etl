# Scenarios

What `image-deid-etl` does when things go right, wrong or odd, and where it can still fail. Keep this file current: the pull request template asks for an update whenever a scenario changes.

Version described: see `src/image_deid_etl/image_deid_etl/__init__.py` (this document was written for **0.2.0**).

**How to read it**

| Mark | Meaning |
| --- | --- |
| ✅ | Handled, with an automated test (named in the last column). |
| 🟡 | Handled in code, but the behaviour of the real service/tool could not be exercised here. Treat as unverified. |
| ❌ | Not handled. The failure mode is described. |

Expected failures print one message with a `Hint:` line and exit with a code: **2** configuration or arguments, **1** anything else, **130** Ctrl-C. Anything unexpected still raises a traceback, which Rollbar's `excepthook` reports in non-Development environments.

## 1. Which command needs which configuration

Set these in `.env` (see `.env.sample`). A variable that is missing, blank (`KEY=" "`) or still `unused-placeholder` is reported, all at once, before any work starts. Variables a command does not need are not read, so they can be left out.

| Command | Required environment |
| --- | --- |
| `initdb`, `importuuids` | `DATABASE_URL` |
| `check` | `DATABASE_URL`, `ORTHANC_CREDENTIALS`, `ORTHANC_HOST` |
| `run --send-to-hipaa-flywheel` (Orthanc) | `ORTHANC_CREDENTIALS`, `ORTHANC_HOST`, `DATABASE_URL`, `FLYWHEEL_ON_PREM_API_KEY`, `FLYWHEEL_GROUP` |
| `run --send-to-hipaa-flywheel --dicom-source-ambra` | `AMBRA_HOST_URL`, `AMBRA_USERNAME`, `AMBRA_PASSWORD`, `FLYWHEEL_ON_PREM_API_KEY`, `FLYWHEEL_GROUP` |
| `run` (de-identify, legacy) | Orthanc or Ambra variables as above, `FLYWHEEL_API_KEY`, `FLYWHEEL_GROUP`, `SUBJECT_ID_MAPPING_PATH` (cbtn) |
| `run --batch` | `AWS_JOB_QUEUE`, `AWS_JOB_DEFINITION`; optional `AWS_PROFILE` |
| `upload2fw`, `add-fw-metadata` | `FLYWHEEL_API_KEY`, `FLYWHEEL_GROUP` |
| `s3-backup-niftis` | `PHI_DATA_BUCKET_NAME` |

Optional: `ORTHANC_PORT` (default 80), `ORTHANC_SCHEME` (`http` default, or `https`), `IMAGE_DEID_ETL_ENV` (`Development`, `Staging`, `Production`), `IMAGE_DEID_ETL_LOG_LEVEL`, `ROLLBAR_POST_SERVER_ITEM_ACCESS_TOKEN`.

## 2. Configuration and startup

| | Scenario | Behaviour | Test |
| --- | --- | --- | --- |
| ✅ | `--help` / `--version` with no environment | Works; nothing is read at import time. | `test_cli.py`, `test_version.py` |
| ✅ | Variable missing, blank, or `unused-placeholder` | One error listing every offending variable, with "set a real value in `.env`, restart the container". | `test_config.py`, `test_cli.py` |
| ✅ | `PHI_BUCKET_NAME` or `FW_ON_PREM_API_KEY` set instead of the real name | Hint says which name the tool reads. (Note: `docker-compose.yml` only forwards the variables it lists, so a misnamed one never reaches the container.) | `test_config.py` |
| ✅ | `IMAGE_DEID_ETL_ENV` misspelled | Message listing valid values (was an import-time traceback). | `test_cli.py` |
| ✅ | No subcommand | Prints help, exit 2. | `test_cli.py` |
| ✅ | Ctrl-C | Exit 130, no traceback; nothing is marked processed. | `test_cli.py` |
| ✅ | Error text containing `user:password@` | Redacted before logging (logs go to Rollbar). | `test_exceptions.py`, `test_cli.py` |
| ❌ | `.env` edited while a container is running | Not detected; restart the container. | |

## 3. Study IDs and CLI arguments

| | Scenario | Behaviour | Test |
| --- | --- | --- | --- |
| ✅ | `uuid.txt` loop passes the `uuid` header row, a blank line, or a value with `\r` | Whitespace/CR stripped; header and blanks rejected up front with a "skip the header row" hint, before any network call. | `test_ids.py`, `test_cli_arguments.py` |
| ✅ | Accession number or MRN given as a UUID | Rejected. The value is **not echoed** (it may be PHI and errors reach Rollbar); hint points at `POST /tools/find`. | `test_ids.py` |
| ✅ | Ambra UUID given without `--dicom-source-ambra` (or an Orthanc ID with it) | Rejected with the flag to add or drop. | `test_ids.py` |
| ✅ | DICOM Study Instance UID (`1.2.840...`) given | Recognised and explained. | `test_ids.py` |
| ✅ | Same UUID twice | Processed once. | `test_run.py` |
| ✅ | `--limit 0`, negative or non-numeric | Rejected (0 used to mean "no limit"). | `test_cli_arguments.py` |
| ✅ | Bare `--site`/`--program`, or `--site ../x`, `a/b`, empty | Rejected (bare `--site` became the path component `None`). | `test_cli_arguments.py` |
| ✅ | `check --raw` with nothing new | Prints nothing; a blank line made GNU `xargs` run `image-deid-etl run` with no UUID. | `test_cli_commands.py` |
| ❌ | `--skip-modalities DX US <uuid>` typed locally | `--skip-modalities` takes any number of values and swallows the UUID, so argparse reports a missing UUID. Put the UUID first. (Batch jobs already do.) | |

## 4. Orthanc

| | Scenario | Behaviour | Test |
| --- | --- | --- | --- |
| ✅ | Password contains `@ / : # ?` | Percent-encoded; verified to arrive as the right Basic auth header. | `test_orthanc_url.py` |
| ✅ | `ORTHANC_CREDENTIALS` not `user:password`; host pasted with `http://` or a path; bad port | Specific error and fix. | `test_orthanc_url.py` |
| ✅ | HTTPS-only Orthanc | `ORTHANC_SCHEME=https`; warns for http on port 443. | `test_orthanc_url.py` |
| ✅ | 401/403, 404, 5xx, unreachable host, timeout, non-JSON reply (proxy/login page) | `OrthancError` naming host:port and path (never credentials) with a hint. | `test_orthanc_client.py` |
| ✅ | Study has no series, or no `Modality` tag | `DataError`; missing modality is not skipped. | `test_orthanc_client.py` |
| ✅ | Modality in `--skip-modalities` (default `DX`, `US`) | Not downloaded; the UUID is still marked processed. | `test_orthanc_client.py`, `test_run.py` |
| ✅ | Download interrupted (connection drop, truncated body) | Detected by `Content-Length`; nothing left on disk (`.part` is removed). | `test_orthanc_client.py` |
| ✅ | Cached `<uuid>.zip` that is empty/corrupt (left by the old `curl`) | Deleted and fetched again. | `test_orthanc_client.py` |
| ✅ | Orthanc returns a non-zip | Archive deleted, `DataError`. | `test_orthanc_client.py` |
| ✅ | Re-running a study that is already downloaded | Cached archive reused. | `test_orthanc_client.py` |
| ✅ | Accession/MRN lookups with several rows | Every row processed (only the last was). | `test_orthanc_client.py` |
| ❌ | Several Orthanc UUIDs share one accession number | All are returned; the caller decides. Nothing de-duplicates them. | |
| ❌ | Skip decision uses only the **first** series' modality | A study whose first series is `DX` but later series are `MR` is skipped entirely. Existing behaviour, kept. | |
| ❌ | Orthanc is slow to prepare a very large study | Read timeout is 15 minutes (`ARCHIVE_READ_TIMEOUT`); longer is reported as a timeout. | |
| ❌ | TLS | Certificates are never verified (`verify=False`) and `http` sends credentials in clear. Intended for the internal network; not safe elsewhere. | |

## 5. Ambra

| | Scenario | Behaviour | Test |
| --- | --- | --- | --- |
| ✅ | Orthanc-only run | No Ambra variables and no Ambra login (it logged in at import time). | `test_ambra.py` |
| ✅ | Login failure, unknown/unshared study, unreachable host | `AmbraError` with a hint; password never echoed. | `test_ambra.py` |
| ✅ | Non-200 download | Message includes the study UUID (it read a non-existent `study.study_uuid`). | `test_ambra.py` |
| ✅ | PatientID or description contains `/`, `..`, `:` | Sanitised to a single directory name. | `test_ambra.py` |
| ✅ | PatientID missing | Stored under `Unknown Patient`, like Orthanc. | `test_ambra.py` |
| ✅ | Truncated or non-zip download | Detected; nothing left behind. | `test_ambra.py` |
| 🟡 | Exception classes raised by the real Ambra service | Mapped from the SDK's class list (`AuthFailed`, `NotFound`, ...); not exercised against Ambra. | |
| ❌ | Ambra stalls mid-download | The SDK call has no timeout configured here; the run can hang. | |
| ❌ | Studies are not recorded as processed for Ambra | By design (the database stores Orthanc IDs); rerunning an Ambra UUID re-downloads and re-ingests (`--skip-existing` skips files). | |

## 6. Upload to on-prem Flywheel (`run --send-to-hipaa-flywheel`)

| | Scenario | Behaviour | Test |
| --- | --- | --- | --- |
| ✅ | Normal Orthanc study | Download, extract, `fw ingest dicom` into `CHOP_raw_data` (`Ambra_landing_zone` for Ambra), then the UUID is marked processed. | `test_run.py` |
| ✅ | PatientID missing (`Unknown Patient` folder) | Ingested with `--subject Unknown_Patient`. | `test_upload.py` |
| ✅ | `Unknown Patient` **mixed with other patients** in `DICOMs/` | Refused before uploading (`--subject` would apply to everything in the folder). The hint says how to clear the folder. | `test_upload.py` |
| ✅ | No DICOM folders (all series filtered, or study skipped) | `DataError`, not `IndexError`. A run where nothing is left still marks the UUID processed. | `test_upload.py`, `test_run.py` |
| ✅ | `fw` exits non-zero | Error with the exit code and "rerun is safe (`--skip-existing`)"; the study is **not** marked processed. | `test_run.py` |
| ✅ | `fw` not installed | `ExternalToolError` pointing at `./scripts/console`. | `test_upload.py` |
| ✅ | Project/folder names with spaces or shell characters | Passed as single arguments, no shell. | `test_upload.py` |
| ✅ | Database not initialised or unreachable | Detected **before** downloading. | `test_run.py` |
| ✅ | Upload succeeded but recording it in the database failed | Error says so and how to record it; rerun is safe. | `test_run.py` |
| ✅ | Unknown study ID | `404` error that names the UUID; database untouched. | `test_run.py` |
| 🟡 | `fw ingest` semantics | Exit code is trusted as success/failure; that `--subject` applies to the whole ingest is an inference from the CLI's behaviour, not tested against Flywheel. | |
| ❌ | **Leftovers from earlier studies in the same container** (the `uuid.txt` loop) | `DICOMs/` is never cleaned. Each run re-scans and re-ingests earlier studies (skipped by `--skip-existing`, but slow), and once an `Unknown Patient` study is in the folder every later run is refused until you delete `cbtn/chop/DICOMs`. Use a fresh container, or `rm -rf cbtn/chop/DICOMs` between studies. | |
| ❌ | Two `run` commands at once in one container/working directory | They share `cbtn/chop/DICOMs/`; the second can upload the first's files under the wrong expectations. AWS Batch jobs are isolated by container. | |
| ❌ | Not enough disk | Study archives can be several GB; there is no free-space check. A write failure is reported (`ImageDeidError`) but only when it happens. | |
| ❌ | On-prem Flywheel project names | `CHOP_raw_data` and `Ambra_landing_zone` are hard-coded; Arastoo/other Orthancs go to the same project unless the code changes. | |

## 7. AWS Batch (`run --batch`)

| | Scenario | Behaviour | Test |
| --- | --- | --- | --- |
| ✅ | Default flags | Job command identical to before: `image-deid-etl run [--send-to-hipaa-flywheel] [--dicom-source-ambra] <uuid>`. | `test_run.py` |
| ✅ | Non-default `--program`, `--site`, `--skip-modalities` | Forwarded (they were silently dropped). `--skip-modalities` goes last. | `test_run.py` |
| ✅ | `AWS_PROFILE` set / unset | Used / falls back to the previously hard-coded `chopd3bprd`. Unknown profile suggests `aws configure sso`. | `test_run.py` |
| ✅ | One submission fails | The rest are still submitted; every unsubmitted UUID is listed so you can retry just those. Exit 1. | `test_run.py` |
| ✅ | SSO session expired | Stops at the first failure, lists everything not submitted, hint `aws sso login --profile <name>`. | `test_run.py` |
| ✅ | More than 20 UUIDs | Warning (team guidance is tens at a time for Ambra/Flywheel). It does not limit. | `test_run.py` |
| 🟡 | Real AWS error codes | Auth failures are recognised by a fixed list of codes; others are treated as configuration problems. | |
| ❌ | Job failures after submission | Not tracked. Check the Batch console; a failed `run` exits non-zero, so the job shows FAILED. | |
| ❌ | The Terraform job definition's default command | It runs the legacy de-identify path (`run <uuid>`); the HIPAA copy happens only when `--batch` overrides the command with the flags above. | |

## 8. Processed-UUID database

| | Scenario | Behaviour | Test |
| --- | --- | --- | --- |
| ✅ | Postgres `CHAR(45)` returns 44-character IDs space-padded | Stripped on read. Verified with `postgres:14.2` (the compose version): `octet_length` is 45 and the value has a trailing space, so padded IDs never equalled Orthanc's, and `check` would always list every study as new. | `test_database.py` |
| ✅ | Importing UUIDs that already exist, duplicates, blanks | Skipped; the batch no longer fails, and the number added is reported. | `test_database.py`, `test_cli_commands.py` |
| ✅ | `importuuids` with invalid JSON, a non-list, nested lists or invalid IDs | Specific error; nothing imported. | `test_cli_commands.py` |
| ✅ | Table missing, host unreachable, bad `DATABASE_URL` | `DatabaseError` with a hint; the URL (password) is never echoed. | `test_database.py` |
| ❌ | Two jobs record the same UUID at the same instant | Both pass the "already processed?" check and one insert fails with a database error (reported, not retried). Practically only with duplicate submissions. | |
| ❌ | The database is not a source of truth for Ambra studies | See section 5. | |

## 9. Local conversion and legacy de-identification

The de-identification step now lives in the Flywheel gear workflow; this code path is kept but only hardened against crashes and PHI risks, not redesigned.

| | Scenario | Behaviour | Test |
| --- | --- | --- | --- |
| ✅ | Series description contains quotes, `$(...)`, `;`, spaces | `dcm2niix` and `gdcmconv` run without a shell. | `test_conversion.py` |
| ✅ | Series name contains `[ ] * ?` | Escaped for `glob`, so converted files are found. | `test_conversion.py` |
| ✅ | `dcm2niix` produces nothing | `gdcmconv` decompress-and-retry; still nothing is summarised in one warning (series names only). | `test_conversion.py` |
| ✅ | `dcm2niix` missing | `ExternalToolError`. | `test_conversion.py` |
| ✅ | Sidecar JSON unreadable | **Fails closed**: stops before upload rather than leave PHI fields in a file. | `test_legacy_deid.py` |
| ✅ | MRN begins with letters that occur in the data path (`MR123`) | Parsed correctly (`str.strip` mangled it). `Unknown Patient` folders no longer crash the parser. | `test_legacy_deid.py` |
| ✅ | CT file classification on Flywheel | `.nii.gz`, `.json`, `.bval`, `.bvec` each by exact stem. | `test_flywheel_helpers.py` |
| ✅ | Flywheel project lookup fails with something other than 404 | Reported instead of trying to create the project. | `test_flywheel_helpers.py` |
| ✅ | Sidecar without `SeriesNumber` when injecting metadata | Skipped with a warning (the upload already happened). | `test_flywheel_helpers.py` |
| ✅ | Re-running after an interrupted upload | `*_v2` folders are not renamed to `*_v2_v2`; an existing target stops the run with a hint. | `test_run.py` |
| ✅ | `aws s3 sync` fails | Real exit code is returned (`os.system` made it 0). | `test_upload.py` |
| 🟡 | `dcm2niix` exit code | Still ignored: only a missing NIfTI triggers the `gdcmconv` fallback, as before. Using the real code would change when DICOMs are rewritten in place. | |
| 🟡 | Flywheel `lookup` raises `ApiException` with status 404 for a missing project | Assumed from the SDK; not exercised against Flywheel. | |
| ❌ | Several studies in one local run | Many functions assume one study (`glob(...)[0]`, fixed path depths such as `split('/')[3:-1]`); the mapping step assumes one row. | |
| ❌ | Malformed DICOM dates (`PatientBirthDate`, `StudyDate`) | `datetime.strptime` raises a bare `ValueError`. | |
| ❌ | Burned-in pixel PHI | Only heuristics on sidecar length and series names; no pixel inspection. | |
| ❌ | Modules that are unused | `custom_dicom.py`, `images.py`, `pandas_fns.py` and several helpers in `orthanc.py` (`compare_s3_orthanc`, `UploadBuffer`, `upload_dicoms`) are not hardened and still use shells. | |

## 10. Logging, PHI and secrets

| | Scenario | Behaviour |
| --- | --- | --- |
| ✅ | Credentials in URLs | Redacted in every `ImageDeidError` message that reaches the log. |
| ✅ | Values that might be MRNs/accession numbers in new messages | Not echoed. |
| ✅ | Flywheel keys | Written to a temporary config directory for `fw` and deleted afterwards. |
| ❌ | Existing log lines | `print(file_path)` in the de-id code and the `Orthanc PatientID/AccessionNumber` printout after a failed upload write patient folder names to the console. In AWS Batch that is CloudWatch, in your account, but it is not Rollbar-safe if those lines were ever routed there. They are unchanged. |
| ❌ | Error log lines are sent to Rollbar | Anything logged at ERROR level leaves the process. New messages avoid PHI; third-party exception text is passed through `redact()` only for credentials. |
| ❌ | Dependencies | Pins are old (e.g. `requests 2.27.1`, `urllib3 1.26.8`, `pillow 9.0.1`) and were not audited. |

## 11. Releases and CI

| | Scenario | Behaviour |
| --- | --- | --- |
| ✅ | Version bumped without a changelog entry | A test fails. |
| ✅ | Tag does not match `__version__` | The release workflow fails before building. |
| ✅ | Tests or lint fail | CI does not build, publish or deploy. |
| 🟡 | The workflows themselves | Parsed as YAML locally; they have not run on GitHub yet. |
| ❌ | Release images are not pushed to ECR | `cipublish` still tags images with the 7-character commit only. |
