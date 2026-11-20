import subprocess
from typing import Mapping, Optional, Sequence

from image_deid_etl.exceptions import ExternalToolError


def run_tool(args: Sequence[str], env: Optional[Mapping[str, str]] = None) -> int:
    """Run an external command without a shell and return its exit code.

    Arguments are passed verbatim, so DICOM-derived directory names (quotes, `$(...)`, `;`, spaces)
    cannot break or inject into the command, as they could with os.system().
    """
    try:
        return subprocess.run(list(args), env=env).returncode
    except FileNotFoundError:
        raise ExternalToolError(
            f"Required tool '{args[0]}' was not found on PATH.",
            "Run inside the container (./scripts/console): it bundles dcm2niix, gdcmconv, the Flywheel CLI (fw) and the AWS CLI.",
        ) from None
    except OSError as error:
        raise ExternalToolError(
            f"Could not run '{args[0]}': {error.strerror or error}.",
            "Check the tool is executable and that the container image was built correctly (./scripts/update).",
        ) from error
