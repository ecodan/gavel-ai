"""Storage utility functions for gavel-ai."""

import hashlib
import os
import tempfile
from pathlib import Path
from typing import Dict


def compute_config_hash(config_files: Dict[str, Path]) -> str:
    """
    Compute SHA256 hash of configuration files.

    For reproducibility verification.

    Args:
        config_files: Dict mapping config name to Path
            (e.g., {"agents": Path(...), "eval_config": Path(...), ...})

    Returns:
        SHA256 hash as hex string

    Raises:
        FileNotFoundError: If any config file doesn't exist
    """
    hasher = hashlib.sha256()

    # Sort by key for consistent ordering
    for key in sorted(config_files.keys()):
        path = config_files[key]
        if not path.exists():
            raise FileNotFoundError(f"Config file not found: {path}")

        # Read file and hash content
        with open(path, "rb") as f:
            hasher.update(f.read())

    return hasher.hexdigest()


def atomic_write_text(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` atomically (temp file in the same directory + ``os.replace``)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp_name, path)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
