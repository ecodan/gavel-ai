"""
Baseline resolution for ``oneshot compare`` and gates.

A baseline spec is one of: a run id, a run-directory path (so CI can restore a copy of a
run from a cache or a commit), ``milestone`` or ``previous``. Runs are ordered by run id
(creation time), never by manifest timestamp: a re-judge rewrites the manifest timestamp
of an old run.
"""

import json
import logging
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger(__name__)

MILESTONE = "milestone"
PREVIOUS = "previous"


def list_run_dirs(eval_dir: Path) -> List[Path]:
    """Run directories of an eval in run-id order (oldest first)."""
    runs_dir: Path = eval_dir / "runs"
    if not runs_dir.is_dir():
        return []
    return sorted((d for d in runs_dir.iterdir() if d.is_dir()), key=lambda d: d.name)


def read_manifest(run_dir: Path) -> dict:
    """The run's ``manifest.json`` as a dict; empty when absent or unreadable."""
    manifest: Path = run_dir / "manifest.json"
    if not manifest.exists():
        return {}
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning(f"Could not read {manifest}")
        return {}
    return data if isinstance(data, dict) else {}


def display_run_id(run_dir: Path) -> str:
    """The id shown for a run: its manifest ``run_id``, else the directory name."""
    return str(read_manifest(run_dir).get("run_id") or run_dir.name)


def _resolve_path(eval_dir: Path, spec: str) -> Optional[Path]:
    candidate = Path(spec)
    options: List[Path] = [candidate] if candidate.is_absolute() else [eval_dir / spec, Path.cwd() / spec]
    for option in options:
        if option.is_dir():
            return option
    return None


def resolve_baseline(eval_dir: Path, spec: str, candidate_run_id: str) -> Optional[Path]:
    """Resolve a baseline spec to a run directory, or ``None`` when nothing matches.

    - ``"milestone"``: the run with the greatest run id whose manifest has
      ``is_milestone: true``, excluding the candidate.
    - ``"previous"``: the greatest run id that sorts before the candidate's.
    - a spec containing a path separator: that directory (relative to ``eval_dir``, the
      working directory, or absolute).
    - otherwise ``eval_dir/runs/<spec>``, falling back to a directory of that name.
    """
    runs: List[Path] = list_run_dirs(eval_dir)
    if spec == MILESTONE:
        milestones = [
            d for d in runs if d.name != candidate_run_id and read_manifest(d).get("is_milestone") is True
        ]
        return milestones[-1] if milestones else None
    if spec == PREVIOUS:
        earlier = [d for d in runs if d.name < candidate_run_id]
        return earlier[-1] if earlier else None
    if "/" in spec or "\\" in spec:
        return _resolve_path(eval_dir, spec)
    by_id: Path = eval_dir / "runs" / spec
    if by_id.is_dir():
        return by_id
    return _resolve_path(eval_dir, spec)
