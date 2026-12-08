"""Housekeeping for the folders that hold downloaded third-party binaries."""

import logging
import re
from pathlib import Path

logger = logging.getLogger(__name__)

# Version markers are small files named after the installed release, such as
# ``v1.30.0`` (mkbrr), ``26.06`` (7-Zip), ``pesto-v0.12.0`` or ``version_26.10``.
_VERSION = r"v?\d+(?:\.\d+)+"


def remove_stale_version_markers(folder: Path, current: str, prefix: str = "") -> None:
    """Delete version markers left in ``folder`` by earlier installs.

    Only regular files directly inside ``folder`` whose whole name is ``prefix``
    followed by a version number are removed, so binaries, licences and
    subfolders are kept, as is the ``current`` marker.
    """
    pattern = re.compile(re.escape(prefix) + _VERSION)
    try:
        entries = list(folder.iterdir())
    except OSError:
        return
    for entry in entries:
        if entry.name == current or not pattern.fullmatch(entry.name):
            continue
        if entry.is_symlink() or not entry.is_file():
            continue
        try:
            entry.unlink()
            logger.debug("Removed stale version marker %s", entry)
        except OSError as error:
            logger.debug("Could not remove stale version marker %s: %s", entry, error)
