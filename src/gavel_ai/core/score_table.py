"""
Long-form score table loaded from a run directory.

``load_score_table`` is the single reader of persisted scores: statistics, compare and
gates consume a :class:`ScoreTable` instead of re-parsing run artifacts, so they behave
identically on fresh runs and on runs written before trials existed.

Inputs: ``results_judged.jsonl`` (per-record judges, including external ones),
``results_deterministic.json`` (population metrics) and ``manifest.json`` (run id).
All are optional apart from the judged results; absent files yield empty parts.
"""

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ScoreRow:
    """One judge score for one (variant, scenario, trial)."""

    variant_id: str
    judge_id: str
    scenario_id: str
    trial: int
    score: Optional[float]
    errored: bool


@dataclass(frozen=True)
class PopulationSample:
    """One per-sample result of a deterministic (population) metric.

    ``y_true`` / ``y_pred`` are the strings persisted in ``PerSampleDeterministicResult``
    (classifier: normalized labels; regression: ``str(float)``); callers convert by
    judge type.
    """

    variant_id: str
    metric_id: str
    scenario_id: str
    trial: int
    y_true: Optional[str]
    y_pred: Optional[str]
    probability: Optional[Any]
    skipped: bool


@dataclass
class ScoreTable:
    """All scores of one run in long form."""

    run_id: str
    rows: List[ScoreRow] = field(default_factory=list)
    population: List[PopulationSample] = field(default_factory=list)
    trials: int = 1

    def by_cell(self) -> Dict[Tuple[str, str], Dict[str, List[float]]]:
        """``(variant, judge) -> scenario -> [score per scored trial]``.

        Errored rows carry no score and are left out, so a scenario whose every trial
        errored does not appear in its cell.
        """
        cells: Dict[Tuple[str, str], Dict[str, List[float]]] = {}
        for row in self.rows:
            if row.errored or row.score is None:
                continue
            cells.setdefault((row.variant_id, row.judge_id), {}).setdefault(
                row.scenario_id, []
            ).append(row.score)
        return cells


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            entries.append(json.loads(line))
    return entries


def _last_entry_per_record(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Keep the last entry per (scenario, variant, trial); warn when duplicates are dropped."""
    latest: Dict[Tuple[str, str, int], Dict[str, Any]] = {}
    for entry in entries:
        key = (entry["scenario_id"], entry["variant_id"], int(entry.get("trial", 0) or 0))
        latest[key] = entry
    dropped: int = len(entries) - len(latest)
    if dropped:
        logger.warning(
            f"results_judged.jsonl holds {dropped} duplicate entr{'y' if dropped == 1 else 'ies'} "
            "(an older re-judge appended instead of replacing); using the last entry per record"
        )
    return list(latest.values())


def read_judged_entries(run_dir: Path) -> List[Dict[str, Any]]:
    """Entries of ``results_judged.jsonl`` with duplicates collapsed to the last per record.

    Returns an empty list when the file does not exist.
    """
    judged = run_dir / "results_judged.jsonl"
    return _last_entry_per_record(_read_jsonl(judged)) if judged.exists() else []


def _rows_from_entries(entries: List[Dict[str, Any]]) -> List[ScoreRow]:
    rows: List[ScoreRow] = []
    for entry in entries:
        trial: int = int(entry.get("trial", 0) or 0)
        record_errored: bool = entry.get("error") is not None
        for judge in entry.get("judges", []):
            errored: bool = record_errored or judge.get("error") is not None
            score: Optional[float] = None if errored else float(judge["score"])
            rows.append(
                ScoreRow(
                    variant_id=entry["variant_id"],
                    judge_id=judge["judge_id"],
                    scenario_id=entry["scenario_id"],
                    trial=trial,
                    score=score,
                    errored=errored,
                )
            )
    return rows


def _population_from_file(path: Path) -> List[PopulationSample]:
    samples: List[PopulationSample] = []
    data: Dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    for result in data.get("results", []):
        variant: str = result.get("variant_id") or ""
        for s in result.get("samples", []):
            samples.append(
                PopulationSample(
                    variant_id=variant,
                    metric_id=result["metric_name"],
                    scenario_id=s["scenario_id"],
                    trial=int(s.get("trial", 0) or 0),
                    y_true=s.get("actual"),
                    y_pred=s.get("prediction"),
                    probability=s.get("probability"),
                    skipped=s.get("skip_reason") is not None,
                )
            )
    return samples


def load_score_table(run_dir: Path) -> ScoreTable:
    """Load a run's scores. Never raises for pre-initiative runs.

    Duplicate judged entries (left by a pre-initiative re-judge) collapse to the last
    entry per ``(scenario_id, variant_id, trial)`` with a WARNING.
    """
    run_id: str = run_dir.name
    manifest = run_dir / "manifest.json"
    if manifest.exists():
        run_id = str(json.loads(manifest.read_text(encoding="utf-8")).get("run_id", run_id))

    entries: List[Dict[str, Any]] = read_judged_entries(run_dir)
    det = run_dir / "results_deterministic.json"
    population: List[PopulationSample] = _population_from_file(det) if det.exists() else []

    max_trial: int = max((int(e.get("trial", 0) or 0) for e in entries), default=0)
    max_trial = max([max_trial, *(s.trial for s in population)])
    return ScoreTable(
        run_id=run_id,
        rows=_rows_from_entries(entries),
        population=population,
        trials=max_trial + 1,
    )
