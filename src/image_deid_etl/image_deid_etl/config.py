"""Environment-variable access that fails with an actionable message instead of a traceback."""
import os
from typing import Dict, Optional

from image_deid_etl.exceptions import ImproperlyConfigured

# Older setup guides told people to fill unused variables with this so imports would not fail.
PLACEHOLDER = "unused-placeholder"

# Names people commonly set by mistake -> the name the code actually reads.
_COMMON_MISNAMES = {
    "PHI_DATA_BUCKET_NAME": ("PHI_BUCKET_NAME",),
    "FLYWHEEL_ON_PREM_API_KEY": ("FW_ON_PREM_API_KEY",),
}


def get_env(name: str) -> Optional[str]:
    """Return the stripped value, or None when unset or blank (e.g. `KEY=" "`)."""
    return os.getenv(name, "").strip() or None


def require_env(*names: str) -> Dict[str, str]:
    """Return {name: value}, or raise one error listing *every* missing or placeholder variable."""
    values, missing, placeholders = {}, [], []
    for name in names:
        value = get_env(name)
        if value is None:
            missing.append(name)
        elif value.lower() == PLACEHOLDER:
            placeholders.append(name)
        else:
            values[name] = value

    if not (missing or placeholders):
        return values

    problems = []
    if missing:
        problems.append(f"missing or empty: {', '.join(missing)}")
    if placeholders:
        problems.append(f"still set to '{PLACEHOLDER}': {', '.join(placeholders)}")
    hints = ["Set a real value in your .env file (see .env.sample), then restart the container so it is picked up."]
    for name in missing:
        for wrong in _COMMON_MISNAMES.get(name, ()):
            if get_env(wrong):
                hints.append(f"{wrong} is set but the tool reads {name}; rename it.")
    raise ImproperlyConfigured(
        "This command needs environment variables that are " + "; ".join(problems) + ".",
        " ".join(hints),
    )


def require(name: str) -> str:
    """Single-variable form of require_env."""
    return require_env(name)[name]
