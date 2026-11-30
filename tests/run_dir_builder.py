"""Build real on-disk run directories (judged results, specs, manifest) for compare/gate tests."""

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

# variant -> judge -> scenario -> score (None means the scenario errored for that judge)
Scores = Dict[str, Dict[str, Dict[str, Optional[float]]]]


def write_run(
    eval_dir: Path,
    run_id: str,
    scores: Scores,
    *,
    threshold: Optional[float] = 0.5,
    hashes: Optional[Dict[str, str]] = None,
    lower_is_better: Optional[List[str]] = None,
    milestone: bool = False,
    comment: Optional[str] = None,
    version: Optional[str] = "0.4.0",
    model_versions: Optional[Dict[str, Optional[str]]] = None,
    trials: int = 1,
    snapshot_variants: bool = True,
    specs: bool = True,
    parent: Optional[Path] = None,
) -> Path:
    """Write one run under ``eval_dir/runs`` (or ``parent``) and return its directory."""
    run_dir: Path = (parent if parent is not None else eval_dir / "runs") / run_id
    run_dir.mkdir(parents=True)
    judge_ids: List[str] = list(dict.fromkeys(j for v in scores.values() for j in v))
    entries: Dict[Any, Dict[str, Any]] = {}
    for variant, judges in scores.items():
        for judge_id, by_scenario in judges.items():
            for scenario, score in by_scenario.items():
                for trial in range(trials):
                    entry = entries.setdefault(
                        (variant, scenario, trial),
                        {"scenario_id": scenario, "variant_id": variant, "trial": trial,
                         "error": None, "judges": []},
                    )
                    entry["judges"].append(
                        {"judge_id": judge_id, "score": score or 0.0,
                         "error": None if score is not None else "judge failed"}
                    )
    (run_dir / "results_judged.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in entries.values())
    )
    versions: Dict[str, Optional[str]] = model_versions or {}
    (run_dir / "results_raw.jsonl").write_text(
        "".join(
            json.dumps({"scenario_id": e["scenario_id"], "variant_id": e["variant_id"],
                        "trial": e["trial"], "error": None,
                        "model_version": versions.get(e["variant_id"])}) + "\n"
            for e in entries.values()
        )
    )
    manifest: Dict[str, Any] = {"run_id": run_id, "timestamp": "2026-11-28T14:02:33",
                                "is_milestone": milestone, "milestone_comment": comment}
    if version:
        manifest["gavel_version"] = version
    (run_dir / "manifest.json").write_text(json.dumps(manifest))
    if specs:
        (run_dir / "judge_specs.json").write_text(json.dumps({
            "schema_version": 1,
            "judges": [
                {"judge_id": j, "type": "llm", "kind": "llm", "threshold": threshold,
                 "higher_is_better": j not in (lower_is_better or []),
                 "config_hash": (hashes or {}).get(j, f"hash-{j}")}
                for j in judge_ids
            ],
        }))
    if snapshot_variants:
        (run_dir / ".config").mkdir()
        (run_dir / ".config" / "eval_config.json").write_text(json.dumps({"variants": list(scores)}))
    return run_dir


def uniform(scenarios: int, value: float, *, prefix: str = "s", skip: Optional[List[str]] = None,
            error: Optional[List[str]] = None) -> Dict[str, Optional[float]]:
    """``{s0: value, ...}`` with optional absent (``skip``) and errored (``error``) scenarios."""
    out: Dict[str, Optional[float]] = {}
    for i in range(scenarios):
        sid = f"{prefix}{i}"
        if skip and sid in skip:
            continue
        out[sid] = None if error and sid in error else value
    return out
