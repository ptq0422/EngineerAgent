"""Store one preview image per saved native model version."""

import logging
import re
from uuid import uuid4

from PIL import Image

logger = logging.getLogger(__name__)
MAX_SNAPSHOT_BYTES = 4 * 1024 * 1024


def model_snapshot_path(artifact, checksum):
    if not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{64}", checksum):
        return None
    return artifact.with_suffix(".snapshots") / f"{checksum}.png"


def has_model_snapshot(path):
    return (path is not None and not path.is_symlink() and not path.parent.is_symlink()
            and path.is_file() and 0 < path.stat().st_size <= MAX_SNAPSHOT_BYTES)


async def capture_model_snapshot(artifact, checksum, export):
    """Use the caller's active model and leave the last valid snapshot intact."""
    path = model_snapshot_path(artifact, checksum)
    if path is None:
        return False
    pending = path.with_name(f".{uuid4().hex}.png")
    try:
        if has_model_snapshot(path):
            return True
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.parent.is_symlink():
            return False
        await export({"file_path": str(pending), "format_type": "png", "width": 1000, "height": 750,
                      "view_orientation": "isometric"})
        if not has_model_snapshot(pending):
            return False
        with Image.open(pending, formats=["PNG"]) as image:
            if not (0 < image.width <= 2000 and 0 < image.height <= 2000):
                return False
            image.verify()
        pending.replace(path)
        return True
    except Exception:
        logger.debug("Could not capture the saved model preview", exc_info=True)
        return False
    finally:
        try:
            if not path.parent.is_symlink():
                pending.unlink(missing_ok=True)
        except OSError:
            logger.debug("Could not remove an unfinished model preview", exc_info=True)
