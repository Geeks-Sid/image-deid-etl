import json
import logging
import os
import sys
import zipfile
from urllib.parse import quote, urlsplit

import requests
import urllib3

from image_deid_etl.config import get_env, require_env
from image_deid_etl.exceptions import DataError, ImageDeidError, ImproperlyConfigured, OrthancError, redact

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

logger = logging.getLogger(__name__)


def get_orthanc_url():
    """Build the Orthanc base URL, embedding percent-encoded basic-auth credentials."""
    env = require_env("ORTHANC_CREDENTIALS", "ORTHANC_HOST")
    credentials, host = env["ORTHANC_CREDENTIALS"], env["ORTHANC_HOST"]

    user, _, password = credentials.partition(":")
    if not user or not password:
        raise ImproperlyConfigured(
            "ORTHANC_CREDENTIALS is not in username:password form.",
            "Set ORTHANC_CREDENTIALS=username:password (no quotes inside the value, no spaces).",
        )
    if "/" in host:
        raise ImproperlyConfigured(
            "ORTHANC_HOST must be a bare hostname.",
            "Remove the http(s):// prefix and any path, e.g. ORTHANC_HOST=orthanc.example.org. "
            "If Orthanc is served over HTTPS, also set ORTHANC_SCHEME=https.",
        )

    scheme = (get_env("ORTHANC_SCHEME") or "http").lower()
    if scheme not in ("http", "https"):
        raise ImproperlyConfigured(
            f"ORTHANC_SCHEME must be http or https, not {scheme!r}.",
            "Leave ORTHANC_SCHEME unset for plain HTTP.",
        )

    port = get_env("ORTHANC_PORT") or "80"
    if not (port.isdigit() and 0 < int(port) < 65536):
        raise ImproperlyConfigured(
            f"ORTHANC_PORT is not a valid port number: {port!r}.",
            "Use a number between 1 and 65535 (Orthanc's web port is usually 80 or 8042).",
        )
    if scheme == "http" and port == "443":
        logger.warning("ORTHANC_PORT=443 with plain http; if requests fail, set ORTHANC_SCHEME=https.")

    # Percent-encode so a password containing @ / : # cannot corrupt the URL.
    return f"{scheme}://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}"


CONNECT_TIMEOUT = 10
METADATA_READ_TIMEOUT = 60
# shortcut: Orthanc may spend minutes preparing a large study zip before the first byte; fixed 15 min cap, raise it for very large studies.
ARCHIVE_READ_TIMEOUT = 900


def _request(method, orthanc_url, path, read_timeout=None, **kwargs):
    """Call Orthanc and return the response, or raise OrthancError with a next step (credentials are never echoed)."""
    parts = urlsplit(orthanc_url)
    where = f"{parts.hostname}:{parts.port}"
    timeout = (CONNECT_TIMEOUT, read_timeout or METADATA_READ_TIMEOUT)
    try:
        response = requests.request(method, orthanc_url + path, verify=False, timeout=timeout, **kwargs)
    except requests.exceptions.Timeout as error:
        raise OrthancError(
            f"Orthanc at {where} timed out on {method} {path}.",
            "Orthanc may be overloaded or unreachable. Retry shortly and check your network/VPN.",
        ) from error
    except requests.exceptions.ConnectionError as error:
        raise OrthancError(
            f"Cannot connect to Orthanc at {where}.",
            "Check ORTHANC_HOST/ORTHANC_PORT, that Orthanc is running, and that you are on the CHOP network/VPN.",
        ) from error
    except requests.exceptions.RequestException as error:
        raise OrthancError(f"{method} {path} to Orthanc at {where} failed: {redact(error)}") from None

    status = response.status_code
    if status in (401, 403):
        raise OrthancError(
            f"Orthanc at {where} rejected the credentials (HTTP {status}).",
            "Check ORTHANC_CREDENTIALS (username:password); ask the Orthanc administrator if it was changed recently.",
        )
    if status == 404:
        raise OrthancError(
            f"Orthanc at {where} has nothing at {path} (HTTP 404).",
            "Check the study UUID is an Orthanc study ID from this Orthanc, not an accession number or MRN. "
            "Look it up with POST /tools/find on AccessionNumber.",
        )
    if not response.ok:
        raise OrthancError(
            f"Orthanc at {where} returned HTTP {status} for {method} {path}.",
            "Retry; if it persists, check the Orthanc server logs.",
        )
    return response


def _json(response, path):
    try:
        return response.json()
    except ValueError:
        raise OrthancError(
            f"Orthanc returned something other than JSON for {path}.",
            "ORTHANC_HOST/ORTHANC_PORT may point at a proxy or login page instead of the Orthanc REST API.",
        ) from None


def _get_json(orthanc_url, path):
    return _json(_request("GET", orthanc_url, path), path)


def _find(orthanc_url, level, query):
    response = _request("POST", orthanc_url, "/tools/find", data=json.dumps({"Level": level, "Query": query}))
    return _json(response, "/tools/find")


def all_study_uuids(orthanc_url):
# get a list of all study uuids for a given instance
    uuids = _get_json(orthanc_url, '/studies/')
    if not isinstance(uuids, list):
        raise OrthancError("Orthanc's /studies/ did not return a list.", "Check ORTHANC_HOST/ORTHANC_PORT point at the Orthanc REST API.")
    return uuids

def all_patient_uuids(orthanc_url):
    return _get_json(orthanc_url, '/patients/')

def get_uuids_from_accession(orthanc_url,accession):
# requires orthanc_url
    return _find(orthanc_url, 'Study', {'AccessionNumber': str(accession)})

def get_uuids_from_mrn(orthanc_url,mrn):
# requires orthanc_url
    return _find(orthanc_url, 'Study', {'PatientID': str(mrn)})

def get_patient_uuid_from_mrn(orthanc_url, mrn):
    return _find(orthanc_url, 'Patient', {'PatientID': str(mrn)})

def get_uuids(orthanc_url,accession_df,in_type):
    if in_type not in ('all', 'accession', 'mrn'):
        raise ValueError(f"in_type must be 'all', 'accession' or 'mrn', not {in_type!r}")
    out_list = []
    missing_list=[]
    df_col=[]
    if in_type=='all':
        uuids = all_study_uuids(orthanc_url)
        out_list = sorted(set(uuids)-set(accession_df)) # find any new uuids
        accession_df=[]
    else:
        for ind,row in accession_df.iterrows():
            if in_type=='accession':
                unique_id = row['accession_num']
                uuids = get_uuids_from_accession(orthanc_url,unique_id)
            else:
                unique_id = row['MRN']
                uuids = get_uuids_from_mrn(orthanc_url,unique_id)
            if uuids:
                df_col.append(uuids)
                out_list = out_list + uuids
            else:
                df_col.append([' '])
                missing_list.append(unique_id)
        accession_df['uuids']=df_col

    return out_list,missing_list,accession_df

def get_study_metadata(orthanc_url,uuid):
# requires orthanc_url
    return _get_json(orthanc_url, f"/studies/{quote(uuid, safe='')}/")

def get_series_metadata(orthanc_url,uuid):
    return _get_json(orthanc_url, f"/studies/{quote(uuid, safe='')}/series")

def get_patient_metadata(orthanc_url,uuid):
    return _get_json(orthanc_url, f"/patients/{quote(uuid, safe='')}/")

def all_instance_mrns(orthanc_url):
# get a list of mrns for all studies on a given instance
#   this takes a lil while to run
    patient_uuids = all_patient_uuids(orthanc_url)
    all_mrns=[]
    for uuid in patient_uuids:
        mrn = get_patient_metadata(orthanc_url,uuid)['MainDicomTags']['PatientID']
        if mrn not in all_mrns:
            all_mrns.append(mrn)
    return all_mrns

def all_instance_accessions(orthanc_url):
# get a list of mrns for all studies on a given instance
#   this takes a lil while to run
    study_uuids = all_study_uuids(orthanc_url)
    all_accessions=[]
    for uuid in study_uuids:
        accession_num = get_study_metadata(orthanc_url,uuid)['MainDicomTags']['AccessionNumber']
        if accession_num not in all_accessions:
            all_accessions.append(accession_num)
    return all_accessions

def compare_s3_orthanc(orthanc_cred,orthanc_ip,orthanc_port,s3_path):
# compares uuids between processed data in S3 bucket & Orthanc
#   returns [list of uuids to process] if not matching & more data on Orthanc (trigger for pipeline)
#   returns 0 if matching, or not matching & more data on S3

    ## create local text file with list of files on s3 & load the list
    os.system('aws s3 ls '+s3_path+'/DICOMs/backup/ | awk '"'{print $4}'"' > s3_files.txt')
    with open('s3_files.txt', mode="r", encoding="utf-8") as f:
        s3_fns = f.readlines()

    ## strip file names to get list of uuids
    s3_uuids = []
    for file in s3_fns:
        fn = file.strip('.zip\n')
        s3_uuids.append(fn)

    ## create local text file with list of uuids on Orthanc & load the list
    localhost=orthanc_cred+'@'+orthanc_ip
    os.system('curl -s -k https://'+localhost+':'+orthanc_port+'/studies > all_study_uuids_'+orthanc_ip+'.json')
    with open('all_study_uuids_'+orthanc_ip+'.json') as data_file:
        orthanc_uuids = json.load(data_file)

    # sort in order to compare
    s3_uuids.sort()
    orthanc_uuids.sort()

    # compare the 2 lists, if not matching & more files on Orthanc, return list of uuids for the next process
    if s3_uuids != orthanc_uuids:
        if len(s3_uuids) < len(orthanc_uuids): # new data in Orthanc
            out_list = []
            for i in orthanc_uuids:
                if i not in s3_uuids:
                    out_list.append(i)
            return out_list
        else:
            return 0
    else:
        return 0


def _download_archive(orthanc_url, uuid, output_path):
    """Stream the study zip to disk atomically: an interrupted download never leaves a half-written .zip behind."""
    partial = output_path + ".part"
    try:
        path = f"/studies/{quote(uuid, safe='')}/archive"
        with _request("GET", orthanc_url, path, read_timeout=ARCHIVE_READ_TIMEOUT, stream=True) as response:
            with open(partial, "wb") as out:
                for chunk in response.iter_content(chunk_size=1 << 20):
                    out.write(chunk)
            # urllib3 1.x does not raise when the connection drops before Content-Length bytes arrive.
            expected = response.headers.get("Content-Length")
            if expected and response.raw.tell() != int(expected):
                raise OrthancError(
                    f"Download of study {uuid} was interrupted: got {response.raw.tell()} of {expected} bytes.",
                    "Re-run the same command; the download starts over.",
                )
        os.replace(partial, output_path)
    except requests.exceptions.RequestException as error:  # Also an OSError, so it must come first.
        raise OrthancError(
            f"Download of study {uuid} was interrupted: {redact(error)}",
            "Re-run the same command; the download starts over.",
        ) from None
    except OSError as error:
        raise ImageDeidError(
            f"Could not write the archive for study {uuid} to {output_path}: {error.strerror or error}.",
            "Free up disk space (study archives can be several GB) and check write permission on the data directory.",
        ) from error
    finally:
        if os.path.exists(partial):
            os.remove(partial)


def download_unpack_copy(orthanc_url, uuid, data_dir, ses_mod_to_skip):
    """Download and unpack a specified study from Orthanc"""
    os.makedirs(data_dir, exist_ok=True)

    info = get_series_metadata(orthanc_url,uuid)
    if not info:
        raise DataError(
            f"Study {uuid} exists on Orthanc but has no series.",
            "The study may still be uploading to Orthanc or was emptied; try again later.",
        )
    modality = info[0].get('MainDicomTags', {}).get('Modality')
    if modality is None:
        logger.warning("Study %s: first series has no Modality tag; not skipping it.", uuid)
    if modality not in (ses_mod_to_skip or ()):
        output_path = f"{data_dir}{uuid}.zip"

        # A zip left by an interrupted older download has no central directory; fetch it again.
        if os.path.exists(output_path) and not zipfile.is_zipfile(output_path):
            logger.warning("Cached archive for study %s is incomplete or corrupt; downloading it again.", uuid)
            os.remove(output_path)

        # Download the study archive from Orthanc.
        if not os.path.exists(output_path):
            logger.info("Downloading study %s...", uuid)
            _download_archive(orthanc_url, uuid, output_path)
        else:
            logger.info("Already downloaded study %s. Skipping download.", uuid)

        # Unpack the study archive.
        logger.info("Extracting study %s...", uuid)
        try:
            with zipfile.ZipFile(output_path, 'r') as zip_ref:
                zip_ref.extractall(data_dir)
        except zipfile.BadZipFile:
            os.remove(output_path)
            raise DataError(
                f"The archive Orthanc sent for study {uuid} is not a valid zip file.",
                "It was deleted; re-run to download it again. If it fails repeatedly the study may be damaged in Orthanc.",
            ) from None
    else:
        # E.g., Skip digital radiography or ultrasound images.
        logger.info("Not downloading study %s; skipping modality %s.", uuid, modality)

# the following code is to upload a .zip to an Orthanc instance
#   modified from: https://hg.orthanc-server.com/orthanc/file/Orthanc-1.9.7/OrthancServer/Resources/Samples/ImportDicomFiles/OrthancImport.py
def IsJson(content):
    try:
        if (sys.version_info >= (3, 0)):
            json.loads(content.decode())
            return True
        else:
            json.loads(content)
            return True
    except:
        return False

def UploadBuffer(dicom,target_url):
    if IsJson(dicom):
        return
    r = requests.post('%s/instances' % target_url, verify=False, data = dicom) # this is the upload
    try:
        r.raise_for_status()
    except:
        return
    # info = r.json()
    # r2 = requests.get('%s/instances/%s/tags?short' % (target_url, info['ID']),
    #                   verify = False)
    # r2.raise_for_status()
    # tags = r2.json()
    # print('')
    # print('New imported study:')
    # print('  Orthanc ID of the patient: %s' % info['ParentPatient'])
    # print('  Orthanc ID of the study: %s' % info['ParentStudy'])
    # print('  DICOM Patient ID: %s' % (
    #     tags['0010,0020'] if '0010,0020' in tags else '(empty)'))
    # print('  DICOM Study Instance UID: %s' % (
    #     tags['0020,000d'] if '0020,000d' in tags else '(empty)'))
    # print('')

def upload_dicoms(path,target_url):
    print('Uploading DICOMs to Orthanc at '+target_url)
    for root,dirs,files in os.walk(path):
        for file in files:
            f = open(os.path.join(root,file), 'rb')
            content = f.read()
            UploadBuffer(content,target_url)
            f.close()
