# Image De-identification ETL 📸

The Image De-identification ETL is a WIP tool to assist with reading DICOM images from Orthanc, conversion to anonymized NIfTI images, and uploading to Flywheel. It can also copy identified studies from Orthanc or Ambra to the on-premise (HIPAA) Flywheel without de-identifying them (`run --send-to-hipaa-flywheel`).

- [Getting Started](#getting-started)
  - [Dependencies](#dependencies)
  - [Instructions](#instructions)
  - [Configuration](#configuration)
- [Example Usage](#example-usage)
  - [Copy studies from Orthanc to the on-premise Flywheel](#copy-studies-from-orthanc-to-the-on-premise-flywheel)
- [Troubleshooting](#troubleshooting)
- [Development](#development)
  - [AWS](#aws)
  - [Tests and releases](#tests-and-releases)

## Getting Started

### Dependencies

- [Docker 20.10+](https://docs.docker.com/engine/install/)
- [Docker Compose 1.29+](https://docs.docker.com/compose/install/)

### Instructions

First, copy the following file, renaming it to `.env` in the process:

```console
$ cp .env.sample .env
```

Then, customize its contents with a text editor. `.env.sample` is grouped by purpose; fill in only what the commands you run need (see [Configuration](#configuration)) and leave the rest empty. Do not fill unused variables with placeholder text:

- For `AWS_PROFILE`, follow [these](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sso.html#sso-configure-profile) instructions to configure a named profile for yourself. Use https://d-906762f877.awsapps.com/start as the SSO start URL and `us-east-1` as the SSO region. Assign the name of the profile you create to the value for `AWS_PROFILE`.
- For `ORTHANC_CREDENTIALS`, use your Orthanc username and password specified like `username:password`.
- For `ORTHANC_HOST`, specify the hostname (minus `http(s)://`) that you use to access Orthanc. For an Orthanc that is only served over HTTPS, also set `ORTHANC_SCHEME=https`.
- For `FLYWHEEL_ON_PREM_API_KEY`, generate an API key from your user profile on the on-premise Flywheel.
- For `FLYWHEEL_API_KEY`, generate an API key from your cloud Flywheel user profile.
- For `FLYWHEEL_GROUP`, specify either `d3b` or an alternative group created for testing (e.g., your name).
- For `PHI_DATA_BUCKET_NAME`, specify the bucket name where the ETL should backup NIfTI files.
- For `SUBJECT_ID_MAPPING_PATH`, specify the [path](https://pandas.pydata.org/docs/reference/api/pandas.read_csv.html) to the CSV file containing subject ID mappings.

Next, run `update` to build the container image and initialize the database:

```console
$ ./scripts/update
```

Finally, use `console` to enter a shell environment within the container that contains all the CLI's dependencies:

```console
$ ./scripts/console
```

And, voilà, the CLI should fully functional ✨:

```console
$ image-deid-etl -h
usage: image-deid-etl [-h] [--program {cbtn,corsica}] [--site SITE] [--version]
                      {initdb,importuuids,check,validate,run,upload2fw,add-fw-metadata,s3-backup-niftis} ...

A WIP tool to assist with reading DICOM images from Orthanc, conversion to anonymized NIfTI images, and uploading to Flywheel.

positional arguments:
  {initdb,importuuids,check,validate,run,upload2fw,add-fw-metadata,s3-backup-niftis}
    validate            check sub/ses mapping
    run                 download images and run deidentification
    upload2fw           upload results to Flywheel, when complete
    add-fw-metadata     add metadata in JSON sidecars to NIfTIs on Flywheel
    s3-backup-niftis    copies NIfTIs to S3

optional arguments:
  -h, --help            show this help message and exit
  --program {cbtn,corsica}
                        program namespace (default: cbtn)
  --site SITE           site namespace (default: chop)
  --version             show program's version number and exit
```

### Configuration

Each command checks the environment variables it needs before doing any work and lists every missing one at once. Variables a command does not use are not read, so there is no need to fill them with placeholders.

| Command | Needs |
| --- | --- |
| `run --send-to-hipaa-flywheel` | `ORTHANC_CREDENTIALS`, `ORTHANC_HOST`, `DATABASE_URL`, `FLYWHEEL_ON_PREM_API_KEY`, `FLYWHEEL_GROUP` |
| `run --send-to-hipaa-flywheel --dicom-source-ambra` | `AMBRA_HOST_URL`, `AMBRA_USERNAME`, `AMBRA_PASSWORD`, `FLYWHEEL_ON_PREM_API_KEY`, `FLYWHEEL_GROUP` |
| `run --batch` | `AWS_JOB_QUEUE`, `AWS_JOB_DEFINITION` (defaults are set in `docker-compose.yml`), `AWS_PROFILE` |
| `run` (de-identification) | the source variables above, `FLYWHEEL_API_KEY`, `FLYWHEEL_GROUP`, `SUBJECT_ID_MAPPING_PATH` |
| `check` | `DATABASE_URL`, `ORTHANC_CREDENTIALS`, `ORTHANC_HOST` |
| `s3-backup-niftis` | `PHI_DATA_BUCKET_NAME` |

`DATABASE_URL` is set by `docker-compose.yml`. [SCENARIOS.md](SCENARIOS.md) lists every command and what happens when something goes wrong.

## Example Usage

To check Orthanc for and process N number of new studies, pipe the output of `check` into the `run` command (`-r` stops `xargs` from running `run` with no UUID when there is nothing new):

```console
$ image-deid-etl check --limit N --raw | xargs -r image-deid-etl run
```

To process an individual study, specify an Orthanc UUID after the `run` command:

```console
$ image-deid-etl run UUID
```

An Orthanc UUID is 44 characters, like `d1b90c78-d9b579f2-a4664679-7ede472b-978d73a2`. Find it from an accession number with Orthanc's REST API:

```console
$ curl -s -u "$ORTHANC_CREDENTIALS" "http://$ORTHANC_HOST:$ORTHANC_PORT/tools/find" \
    -d '{"Level":"Study","Query":{"AccessionNumber":"12345678"}}'
```

Add `--version` to any invocation to see which build you are running; the same line is logged at the start of every run.

### Copy studies from Orthanc to the on-premise Flywheel

This copies the identified DICOMs to the `CHOP_raw_data` project (`Ambra_landing_zone` with `--dicom-source-ambra`) without de-identifying them, then marks the Orthanc study as processed:

```console
$ image-deid-etl run --send-to-hipaa-flywheel UUID
```

To submit many studies as AWS Batch jobs instead of running them in your container, add `--batch`. Submit them in groups of tens: Ambra and Flywheel have shown connection errors under heavy concurrency.

```console
$ image-deid-etl run --batch --send-to-hipaa-flywheel UUID1 UUID2 UUID3
```

To loop over a file with one UUID per line (a header row, blank lines and Windows line endings are fine to skip, but are rejected if they reach `run`):

```bash
tail -n +2 uuid.txt | tr -d '\r' | while IFS= read -r uuid; do
  [ -z "$uuid" ] && continue
  image-deid-etl run --send-to-hipaa-flywheel "$uuid" < /dev/null || echo "$uuid" >> failed.txt
  # Downloaded DICOMs accumulate in cbtn/chop/DICOMs. Clear them so the next study is not uploaded
  # together with this one (a study without a PatientID cannot share the folder with other patients).
  rm -rf cbtn/chop/DICOMs
done
```

## Troubleshooting

Failures print one message with a `Hint:` line. Exit codes: `2` configuration or arguments, `1` anything else, `130` Ctrl-C.

| Message mentions | Likely cause and fix |
| --- | --- |
| missing or empty / still set to `unused-placeholder` | Set a real value in `.env`, then restart the container (`./scripts/console`). |
| `PHI_BUCKET_NAME is set but the tool reads PHI_DATA_BUCKET_NAME` | Rename the variable in `.env`. |
| `... is not an Orthanc study ID` | Not a 44-character Orthanc ID (a header row, accession number or Ambra UUID). See the hint. |
| `The processed_uuids table does not exist` | Run `image-deid-etl initdb` (`./scripts/update` does this). |
| `Orthanc ... rejected the credentials` / `Cannot connect to Orthanc` | Check `ORTHANC_CREDENTIALS`, `ORTHANC_HOST`, `ORTHANC_PORT`, and your VPN. |
| `DICOMs without a PatientID ... are mixed with other patients' DICOMs` | Delete `cbtn/chop/DICOMs` and run that study on its own. |
| `aws sso login` | Your AWS SSO session expired. Run `aws sso login --profile <AWS_PROFILE>`. |

## Development

### AWS

CHOP's AWS SSO configuration will automatically sign you out of your session every 1 to 2 hours. If you encounter any permission errors, your session has likely expired. Follow [these](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sso.html#sso-using-profile) instructions to refresh your login, using the `aws sso login` command.

If you do not have the AWS CLI v2 installed locally, you will need to execute these steps from within the container image.

### Tests and releases

The tests run without network access, AWS, Flywheel or Orthanc:

```console
$ cd src/image_deid_etl && pip install -r requirements-dev.txt && pytest
```

CI runs them on every pull request and gates the image build and deployment on them. The version is defined in `src/image_deid_etl/image_deid_etl/__init__.py`, changes are recorded in [CHANGELOG.md](CHANGELOG.md), and [CONTRIBUTING.md](CONTRIBUTING.md#releases) describes how to cut a release.
