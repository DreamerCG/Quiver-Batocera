import logging
import os
from pathlib import Path


ZENITY_COMPAT = Path("/userdata/system/Quiver/bin/zenity-compat/zenity")
_logger = logging.getLogger(__name__)


def enable_zenity_compat(env: dict[str, str]) -> None:
    if not ZENITY_COMPAT.is_file() or not os.access(ZENITY_COMPAT, os.X_OK):
        _logger.warning("Quiver : adaptateur Zenity absent ou non exécutable : %s", ZENITY_COMPAT)
        return

    directory = str(ZENITY_COMPAT.parent)
    path = env.get("PATH", os.defpath)
    if path.split(os.pathsep)[0] != directory:
        env["PATH"] = directory + os.pathsep + path
