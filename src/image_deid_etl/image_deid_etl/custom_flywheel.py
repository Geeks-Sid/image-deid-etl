import json
import logging
import os
from glob import glob
import pandas as pd
from fuzzywuzzy import process
import flywheel

from image_deid_etl.exceptions import FlywheelError

logger = logging.getLogger(__name__)

def confirm_proj_exists(fw_client: flywheel.Client, flywheel_group: str, data_dir: str):
    # check if project already exists on Flywheel,
    # if not then create it & add users based on group Projects Template
    fw_proj_dirs = glob(data_dir+'*')
    for proj_path in fw_proj_dirs:
        fw_proj_label = proj_path.split('/')[-1]
        try:
            fw_client.lookup(os.path.join(flywheel_group, fw_proj_label))
        except flywheel.ApiException as error:
            # Only "not found" means "create it". Any other failure (auth, outage) used to be
            # treated the same way, which tried to create projects that already exist.
            if error.status != 404:
                raise FlywheelError(
                    f"Flywheel could not look up project '{flywheel_group}/{fw_proj_label}' (HTTP {error.status}: {error.reason}).",
                    "Check FLYWHEEL_API_KEY is valid and has access to the group (FLYWHEEL_GROUP), then retry.",
                ) from error
            logger.info(f'Creating new Flywheel project:{fw_proj_label}')
            group = fw_client.get(flywheel_group)
            project = group.add_project(label = fw_proj_label)
            project_id = project['_id']
            existing_perms = project['permissions']
            existing_usrs = []
            for perm in existing_perms:
                existing_usrs.append(perm['_id'])
            logger.info(f'Adding users to new Flywheel project {fw_proj_label} based on group Projects Template')
            for grp_usr in group['permissions_template']:
                usr_id = grp_usr['_id']
                if usr_id not in existing_usrs:
                    fw_client.add_project_permission(project_id, grp_usr)

def inject_sidecar_metadata(fw_client: flywheel.Client, flywheel_group: str, data_dir: str):
# for all JSON sidecar files on the local system, 
# get target Flywheel information from the directory labels
# then grab the acquisition container labels directly from Flywheel
# match the JSON to a container based on matching SeriesNum+SeriesDescription
# "inject" all fields from that JSON into the metadata of files in that container
#
#
#   NOTE:
#       -- assumes that no 2 acquisitions are labeled the exact same on Flywheel
#       -- assumes 1 session per UUID (1 project, 1 session, 1 subject)

    json_files = glob(data_dir+'*/*/*/*/*.json')

    # use directory labels to get target Flywheel path
    try: # catches when have empty data_dir or sub-dir's
        fw_proj = glob(data_dir+'*')[0].split('/')[-1]
        subject = glob(data_dir+'*/*')[0].split('/')[-1]
        session = glob(data_dir+'*/*/*')[0].split('/')[-1]
        flywheel_path = f"{flywheel_group}/{fw_proj}/{subject}/{session}"
    except IndexError:
        logger.info("No NIfTI output to inject metadata for.")
        return
    
    # get labels of acquisitions for this session on Flywheel
    try:
        session_cntr = fw_client.lookup(flywheel_path)
    except flywheel.ApiException as error:
        raise FlywheelError(
            f"Flywheel could not find the uploaded session (HTTP {error.status}: {error.reason}).",
            "The upload may still be indexing, or it failed. Wait a minute and run `image-deid-etl add-fw-metadata` again.",
        ) from error
    fw_acq_labels = []
    for acquisition in session_cntr.acquisitions():
        fw_acq_labels.append(acquisition.label)

    # match local JSON files to acquisitions in the given session based on matching SeriesNumber + SeriesDesc
    for file in json_files:
        try:
            with open(file,'r') as sidecar:
                metadata = json.load(sidecar, strict=False)
            series_num = str(metadata['SeriesNumber'])
        except (OSError, ValueError, KeyError) as error:
            logger.warning("Skipping sidecar '%s': cannot read SeriesNumber (%r).", os.path.basename(file), error)
            continue
        if len(series_num) == 1:
            series_num = '0'+series_num
        series_desc = metadata.get('SeriesDescription', '')
        target_label = f'{series_num} - {series_desc}' if series_desc else series_num
        matching_flywheel_acq = process.extractOne(target_label, fw_acq_labels, score_cutoff=60) # find closest match
        if matching_flywheel_acq:
            matching_flywheel_acq = matching_flywheel_acq[0]
            fw_path_to_acq = f"{flywheel_path}/{matching_flywheel_acq}"
            acq = fw_client.lookup(fw_path_to_acq)
            ## get nifti container w/in this acquisition
            base = os.path.basename(file) # get JSON file name w/o file ending
            nii_fn = os.path.splitext(base)[0] + '.nii.gz'
            logger.info('Adding JSON metadata to '+fw_path_to_acq+'/'+nii_fn)
            try:
                nii_cntr = acq.get_file(nii_fn)
                nii_cntr.update_info(metadata)
            except Exception as error: # missing file (get_file -> None) or an API error; metadata is best-effort
                logger.warning("Could not add metadata to %s (missing corresponding JSON/NIfTI?): %r", nii_fn, error)
            # add in 'CT' modality classifications b/c there's an issue with Flywheel not doing it
            if metadata.get('Modality') == 'CT':
                logger.info('Adding CT modality')
                for acq_file in acq.files:
                    if acq_file.name.endswith('.nii.gz'):
                        stem = acq_file.name[:-len('.nii.gz')] # not .strip('nii.gz'), which strips characters
                        for name in (acq_file.name, stem+'.json', stem+'.bval', stem+'.bvec'):
                            try:
                                acq.replace_file_classification(name,{},modality='CT')
                            except flywheel.ApiException as error: # e.g. CTs have no bval/bvec files
                                logger.debug("Could not classify %s: %r", name, error)
