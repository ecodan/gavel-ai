"""
Judge specifications persisted alongside a run (``judge_specs.json``).

A spec records *which judges produced the scores* of a run: kind, effective
threshold, score direction, deterministic-metric parameters and a hash of the
judge's resolved configuration. Statistics, compare and gates read specs instead of
the live eval config, because ``oneshot judge`` re-scores with the live config and a
plugin judge may not be installed when the run is compared later.
"""

import hashlib
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field

from gavel_ai.judges.deterministic_metric import METRIC_DIRECTION, DeterministicMetric
from gavel_ai.judges.judge_registry import JudgeRegistry
from gavel_ai.models.config import EvalConfig, JudgeConfig
from gavel_ai.storage.utils import atomic_write_text

if TYPE_CHECKING:
    from gavel_ai.core.steps.judge_runner import PreparedJudges

logger = logging.getLogger(__name__)

JUDGE_SPECS_FILE = "judge_specs.json"
_EXCLUDED_CONFIG_KEYS = frozenset({"api_key", "base_url"})


class JudgeSpec(BaseModel):
    """Persisted description of one judge (an entry of ``judge_specs.json``)."""

    model_config = ConfigDict(extra="ignore")

    judge_id: str
    type: str
    kind: str = Field(
        description='"llm" | "scorer" | "plugin" | "deterministic" | "external" (open set)'
    )
    threshold: Optional[float] = None
    higher_is_better: bool = True
    report_metric: Optional[str] = None
    metric_params: Dict[str, Any] = Field(default_factory=dict)
    config_hash: str


def _judge_class(judge_type: str) -> Optional[type]:
    return JudgeRegistry.get_class(judge_type)


def _kind(cfg: JudgeConfig) -> str:
    if cfg.protocol in ("http", "script"):
        return "external"
    return str(getattr(_judge_class(cfg.type), "kind", "llm"))


def _effective_threshold(cfg: JudgeConfig) -> Optional[float]:
    """``config["threshold"]`` if set, else ``threshold``, else the class default."""
    from_config: Any = (cfg.config or {}).get("threshold")
    if from_config is not None:
        return float(from_config)
    if cfg.threshold is not None:
        return float(cfg.threshold)
    default: Any = getattr(_judge_class(cfg.type), "default_threshold", None)
    return None if default is None else float(default)


def _file_hashes(config: Dict[str, Any], eval_dir: Optional[Path]) -> Dict[str, str]:
    """sha256 of files named by config values (``callable`` targets, ``*_path`` keys)."""
    if eval_dir is None:
        return {}
    root: Path = eval_dir.resolve()
    hashes: Dict[str, str] = {}
    for key, value in config.items():
        if not isinstance(value, str) or not (key == "callable" or key.endswith("_path")):
            continue
        candidate: Path = (root / value.split(":", 1)[0]).resolve()
        if candidate.is_file() and candidate.is_relative_to(root):
            hashes[key] = hashlib.sha256(candidate.read_bytes()).hexdigest()
    return hashes


def compute_config_hash(cfg: JudgeConfig, eval_dir: Optional[Path]) -> str:
    """Hash a judge's resolved, un-templated configuration.

    ``_gavel_*`` keys, ``api_key`` and ``base_url`` are excluded so moving a repo or
    rotating a key does not read as "judge changed"; file contents referenced from
    the config (inside ``eval_dir``) are included so an edited plugin or schema does.
    """
    config: Dict[str, Any] = {
        k: v
        for k, v in (cfg.config or {}).items()
        if not k.startswith("_gavel_") and k not in _EXCLUDED_CONFIG_KEYS
    }
    payload: Dict[str, Any] = {
        "type": cfg.type,
        "threshold": _effective_threshold(cfg),
        "criteria": cfg.criteria,
        "evaluation_steps": cfg.evaluation_steps,
        "model": cfg.model,
        "config": config,
        "files": _file_hashes(config, eval_dir),
    }
    canonical: str = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _spec_for(cfg: JudgeConfig, resolved: JudgeConfig, eval_dir: Optional[Path]) -> JudgeSpec:
    judge_class: Optional[type] = _judge_class(cfg.type)
    deterministic: bool = (
        cfg.protocol not in ("http", "script")
        and judge_class is not None
        and issubclass(judge_class, DeterministicMetric)
    )
    spec = JudgeSpec(
        judge_id=cfg.judge_id,
        type=cfg.type,
        kind=_kind(cfg),
        threshold=None if deterministic else _effective_threshold(cfg),
        higher_is_better=True,
        config_hash=compute_config_hash(resolved, eval_dir),
    )
    if deterministic:
        raw: Dict[str, Any] = cfg.config or {}
        default_metric: str = str(getattr(judge_class, "default_report_metric", "accuracy"))
        metric: str = str(raw.get("report_metric", default_metric))
        spec.report_metric = metric
        spec.higher_is_better = METRIC_DIRECTION.get(metric, True)
        spec.metric_params.update(judge_class.metric_params_from(raw))  # type: ignore[union-attr]
    return spec


def build_judge_specs(prepared: "PreparedJudges", eval_dir: Path) -> List[JudgeSpec]:
    """Build specs from the judge configurations a run actually scored with."""
    return [
        _spec_for(cfg, resolved, eval_dir)
        for cfg, resolved in zip(prepared.configs, prepared.resolved, strict=True)
    ]


def write_judge_specs(run_dir: Path, specs: List[JudgeSpec]) -> None:
    """Atomically write ``judge_specs.json``."""
    document: Dict[str, Any] = {
        "schema_version": 1,
        "judges": [s.model_dump() for s in specs],
    }
    atomic_write_text(run_dir / JUDGE_SPECS_FILE, json.dumps(document, indent=2))


def _specs_from_eval_config(eval_config: EvalConfig) -> Dict[str, JudgeSpec]:
    """Best-effort specs from raw (unresolved) judge configs; used only as a fallback."""
    return {
        judge.judge_id: _spec_for(judge, judge, None)
        for subject in (eval_config.test_subjects or [])
        for judge in (subject.judges or [])
    }


def load_judge_specs(
    run_dir: Path, fallback_eval_config: Optional[EvalConfig] = None
) -> Dict[str, JudgeSpec]:
    """Load the specs of a run, keyed by judge id.

    Order: ``judge_specs.json`` -> ``.config/eval_config.json`` snapshot ->
    ``fallback_eval_config``. The last two log a WARNING because thresholds and
    "judge changed" detection may not reflect the judges that scored the run.
    """
    specs_file: Path = run_dir / JUDGE_SPECS_FILE
    if specs_file.exists():
        data: Dict[str, Any] = json.loads(specs_file.read_text(encoding="utf-8"))
        return {j["judge_id"]: JudgeSpec.model_validate(j) for j in data.get("judges", [])}

    snapshot: Path = run_dir / ".config" / "eval_config.json"
    if snapshot.exists():
        logger.warning(
            f"{specs_file} not found - deriving judge specs from the run's config snapshot; "
            "thresholds and judge-change detection may be stale"
        )
        return _specs_from_eval_config(
            EvalConfig.model_validate(json.loads(snapshot.read_text(encoding="utf-8")))
        )
    if fallback_eval_config is not None:
        logger.warning(
            f"{specs_file} and the config snapshot not found - deriving judge specs from the "
            "current eval config; thresholds and judge-change detection may be stale"
        )
        return _specs_from_eval_config(fallback_eval_config)
    logger.warning(f"No judge specs available for {run_dir}")
    return {}
