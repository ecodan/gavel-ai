"""
Run-to-run comparison (``oneshot compare`` and regression gates).

``compare_runs`` loads two :class:`ScoreTable`s and their judge specs, matches variants and
judges, restricts both sides to the scenarios they share, and runs the paired comparisons
of ``core/run_stats`` (Holm-adjusted per variant). It returns a :class:`CompareResult`
that is rendered to markdown and persisted as ``compare_<baseline>.json`` / ``.md``.
"""

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Sequence, Set, Tuple

from pydantic import BaseModel, Field

from gavel_ai.core.baselines import display_run_id, read_manifest
from gavel_ai.core.exceptions import ConfigError
from gavel_ai.core.gates import GateReport
from gavel_ai.core.judge_specs import JUDGE_SPECS_FILE, JudgeSpec, load_judge_specs
from gavel_ai.core.run_stats import (
    PairedComparison,
    compare_population_cells,
    compare_record_cells,
    finalize_comparisons,
)
from gavel_ai.core.score_table import PopulationSample, ScoreTable, load_score_table
from gavel_ai.models.config import StatsConfig
from gavel_ai.reporters.oneshot_reporter import VERDICT_CHIPS
from gavel_ai.storage.utils import atomic_write_text

logger = logging.getLogger(__name__)

Cell = Tuple[str, str]


class CompareResult(BaseModel):
    """Comparison of a candidate run against a baseline run (``compare_<baseline>.json``)."""

    schema_version: Literal[1] = 1
    eval_name: str
    candidate_run: str
    baseline_run: str
    baseline_spec: str = ""
    shared_scenarios: int
    only_in_baseline: int
    only_in_candidate: int
    trials_baseline: int = 1
    trials_candidate: int = 1
    ci_level: float = 0.95
    warnings: List[str] = Field(default_factory=list)
    comparisons: List[PairedComparison] = Field(default_factory=list)
    unmatched_variants: Dict[str, List[str]] = Field(
        default_factory=lambda: {"baseline": [], "candidate": []}
    )
    unmatched_judges: Dict[str, List[str]] = Field(
        default_factory=lambda: {"baseline": [], "candidate": []}
    )
    variant_mapping: Dict[str, str] = Field(default_factory=dict)
    gates: Optional[GateReport] = None


def _ordered_unique(values: Sequence[str]) -> List[str]:
    return list(dict.fromkeys(values))


def _variants_of(table: ScoreTable) -> List[str]:
    return _ordered_unique([r.variant_id for r in table.rows] + [p.variant_id for p in table.population])


def _judges_of(table: ScoreTable) -> List[str]:
    return _ordered_unique([r.judge_id for r in table.rows] + [p.metric_id for p in table.population])


def _scenarios_of(table: ScoreTable) -> Set[str]:
    return {r.scenario_id for r in table.rows} | {p.scenario_id for p in table.population}


def _snapshot_variants(run_dir: Path) -> List[str]:
    snapshot = run_dir / ".config" / "eval_config.json"
    if snapshot.exists():
        try:
            variants: Any = json.loads(snapshot.read_text(encoding="utf-8")).get("variants")
        except (OSError, ValueError):
            return []
        if isinstance(variants, list):
            return [str(v) for v in variants]
    return []


def _model_versions(run_dir: Path) -> Dict[str, str]:
    """Variant key -> model_version, from the run's raw records."""
    raw = run_dir / "results_raw.jsonl"
    versions: Dict[str, str] = {}
    if not raw.exists():
        return versions
    for line in raw.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record: Dict[str, Any] = json.loads(line)
        version: Optional[str] = record.get("model_version")
        if version and record["variant_id"] not in versions:
            versions[record["variant_id"]] = version
    return versions


def _map_legacy_variants(
    baseline_only: List[str], candidate_only: List[str], candidate_dir: Path, warnings: List[str]
) -> Dict[str, str]:
    """Pair pre-ADR-2 baseline variant ids (model versions) with candidate variant keys."""
    if not baseline_only or not candidate_only:
        return {}
    by_version: Dict[str, List[str]] = {}
    for variant, version in _model_versions(candidate_dir).items():
        if variant in candidate_only:
            by_version.setdefault(version, []).append(variant)
    mapping: Dict[str, str] = {}
    for old in baseline_only:
        matches: List[str] = by_version.get(old, [])
        if len(matches) == 1 and matches[0] not in mapping.values():
            mapping[old] = matches[0]
            warnings.append(
                f"Baseline predates variant keys: matched baseline '{old}' to candidate "
                f"'{matches[0]}' by model version."
            )
        elif len(matches) > 1:
            warnings.append(
                f"Baseline predates variant keys and '{old}' matches more than one candidate "
                "variant: re-run the baseline."
            )
    return mapping


def _unknown_spec(judge_id: str) -> JudgeSpec:
    return JudgeSpec(judge_id=judge_id, type="unknown", kind="unknown", config_hash="")


def _record_cells(table: ScoreTable, shared: Set[str]) -> Dict[Cell, Dict[str, List[float]]]:
    cells: Dict[Cell, Dict[str, List[float]]] = {}
    for key, by_scenario in table.by_cell().items():
        cells[key] = {s: v for s, v in by_scenario.items() if s in shared}
    return cells


def _population_cells(table: ScoreTable, shared: Set[str]) -> Dict[Cell, List[PopulationSample]]:
    cells: Dict[Cell, List[PopulationSample]] = {}
    for sample in table.population:
        if sample.scenario_id in shared:
            cells.setdefault((sample.variant_id, sample.metric_id), []).append(sample)
    return cells


def _cells_present(table: ScoreTable) -> Set[Cell]:
    return {(r.variant_id, r.judge_id) for r in table.rows} | {
        (p.variant_id, p.metric_id) for p in table.population
    }


def _judge_change_warnings(
    judge_ids: Sequence[str], base: Dict[str, JudgeSpec], cand: Dict[str, JudgeSpec]
) -> List[str]:
    out: List[str] = []
    for judge_id in judge_ids:
        b, c = base.get(judge_id), cand.get(judge_id)
        if b is not None and c is not None and b.config_hash and c.config_hash and b.config_hash != c.config_hash:
            out.append(
                f"Judge '{judge_id}' changed between runs: deltas may reflect the judge, not the subject."
            )
    return out


def compare_runs(  # noqa: C901
    baseline_dir: Path,
    candidate_dir: Path,
    cfg: StatsConfig,
    *,
    top_n: int = 5,
    baseline_spec: str = "",
    eval_name: Optional[str] = None,
) -> CompareResult:
    """Compare ``candidate_dir`` with ``baseline_dir``.

    Args:
        baseline_dir: Baseline run directory (any directory holding a run's artifacts).
        candidate_dir: Candidate run directory.
        cfg: Statistics settings (bootstrap, permutation, alpha, ...).
        top_n: Rows kept in each comparison's top regressions / improvements.
        baseline_spec: What the user asked for (``milestone``, ``previous``, an id or a path).
        eval_name: Eval name for the header (default: derived from the candidate path).

    Raises:
        ConfigError: when the runs share no scenarios.
    """
    base_table: ScoreTable = load_score_table(baseline_dir)
    cand_table: ScoreTable = load_score_table(candidate_dir)
    base_specs: Dict[str, JudgeSpec] = load_judge_specs(baseline_dir)
    cand_specs: Dict[str, JudgeSpec] = load_judge_specs(candidate_dir)
    base_manifest, cand_manifest = read_manifest(baseline_dir), read_manifest(candidate_dir)
    baseline_id, candidate_id = display_run_id(baseline_dir), display_run_id(candidate_dir)

    base_scenarios, cand_scenarios = _scenarios_of(base_table), _scenarios_of(cand_table)
    shared: Set[str] = base_scenarios & cand_scenarios
    if not shared:
        raise ConfigError(
            f"Runs '{baseline_id}' and '{candidate_id}' share no scenarios: nothing to compare"
        )
    only_base, only_cand = len(base_scenarios - shared), len(cand_scenarios - shared)

    warnings: List[str] = []
    if only_base or only_cand:
        warnings.append(
            f"Scenario sets differ: comparing {len(shared)} shared scenarios "
            f"({only_base} only in baseline, {only_cand} only in candidate)."
        )

    # Variants: exact key matches first, then the legacy model-version mapping (ADR-2).
    cand_order: List[str] = _variants_of(cand_table)
    snapshot_order: List[str] = [v for v in _snapshot_variants(candidate_dir) if v in cand_order]
    cand_variants: List[str] = snapshot_order + [v for v in cand_order if v not in snapshot_order]
    base_variants: List[str] = _variants_of(base_table)
    base_only = [v for v in base_variants if v not in cand_variants]
    cand_only = [v for v in cand_variants if v not in base_variants]
    mapping: Dict[str, str] = _map_legacy_variants(base_only, cand_only, candidate_dir, warnings)
    pairs: List[Tuple[str, str]] = [(v, v) for v in cand_variants if v in base_variants]
    pairs += list(mapping.items())
    pairs.sort(key=lambda p: cand_variants.index(p[1]))
    unmatched_variants: Dict[str, List[str]] = {
        "baseline": [v for v in base_only if v not in mapping],
        "candidate": [v for v in cand_only if v not in mapping.values()],
    }

    # Judges present on both sides, in candidate order.
    base_judges, cand_judges = _judges_of(base_table), _judges_of(cand_table)
    cand_judge_order: List[str] = _ordered_unique([*cand_specs, *cand_judges])
    judge_ids: List[str] = [j for j in cand_judge_order if j in base_judges and j in cand_judges]
    unmatched_judges: Dict[str, List[str]] = {
        "baseline": [j for j in base_judges if j not in cand_judges],
        "candidate": [j for j in cand_judges if j not in base_judges],
    }
    # Specs derived by fallback (no judge_specs.json) hash differently from resolved ones:
    # a "judge changed" warning would be spurious, so only compare recorded specs.
    if (baseline_dir / JUDGE_SPECS_FILE).exists() and (candidate_dir / JUDGE_SPECS_FILE).exists():
        warnings.extend(_judge_change_warnings(judge_ids, base_specs, cand_specs))

    if base_table.trials != cand_table.trials:
        warnings.append(
            f"Trial counts differ (baseline {base_table.trials}, candidate {cand_table.trials}): "
            "per-scenario means are compared."
        )
    base_version, cand_version = base_manifest.get("gavel_version"), cand_manifest.get("gavel_version")
    if base_version != cand_version and (base_version or cand_version):
        warnings.append(
            "Runs were produced by different gavel versions "
            f"(baseline {base_version or 'unknown'}, candidate {cand_version or 'unknown'})."
        )

    base_cells, cand_cells = _record_cells(base_table, shared), _record_cells(cand_table, shared)
    base_pop, cand_pop = _population_cells(base_table, shared), _population_cells(cand_table, shared)
    base_present, cand_present = _cells_present(base_table), _cells_present(cand_table)

    comparisons: List[PairedComparison] = []
    errored: Dict[str, Set[str]] = {"baseline": set(), "candidate": set()}
    for base_variant, cand_variant in pairs:
        family: List[PairedComparison] = []
        for judge_id in judge_ids:
            b_key, c_key = (base_variant, judge_id), (cand_variant, judge_id)
            if b_key not in base_present or c_key not in cand_present:
                continue
            spec: JudgeSpec = cand_specs.get(judge_id) or base_specs.get(judge_id) or _unknown_spec(judge_id)
            if spec.report_metric and b_key in base_pop and c_key in cand_pop:
                family.append(
                    compare_population_cells(
                        base_pop[b_key], cand_pop[c_key], spec,
                        baseline_variant=base_variant, candidate_variant=cand_variant, cfg=cfg,
                        baseline_run=baseline_id, candidate_run=candidate_id,
                    )
                )
            else:
                b_cell, c_cell = base_cells.get(b_key, {}), cand_cells.get(c_key, {})
                errored["baseline"] |= set(c_cell) - set(b_cell)
                errored["candidate"] |= set(b_cell) - set(c_cell)
                family.append(
                    compare_record_cells(
                        b_cell, c_cell, judge_id=judge_id, kind=spec.kind,
                        higher_is_better=spec.higher_is_better,
                        baseline_variant=base_variant, candidate_variant=cand_variant, cfg=cfg,
                        baseline_run=baseline_id, candidate_run=candidate_id,
                    )
                )
        for c in finalize_comparisons(family, cfg):
            c.top_regressions = c.top_regressions[:top_n]
            c.top_improvements = c.top_improvements[:top_n]
            comparisons.append(c)

    excluded: int = len(errored["baseline"] | errored["candidate"])
    if excluded:
        warnings.append(
            f"{excluded} scenarios errored in one run only and are excluded from deltas "
            f"({len(errored['baseline'])} baseline, {len(errored['candidate'])} candidate)."
        )
    return CompareResult(
        eval_name=eval_name or candidate_dir.parent.parent.name,
        candidate_run=candidate_id,
        baseline_run=baseline_id,
        baseline_spec=baseline_spec,
        shared_scenarios=len(shared),
        only_in_baseline=only_base,
        only_in_candidate=only_cand,
        trials_baseline=base_table.trials,
        trials_candidate=cand_table.trials,
        ci_level=cfg.ci_level,
        warnings=warnings,
        comparisons=comparisons,
        unmatched_variants=unmatched_variants,
        unmatched_judges=unmatched_judges,
        variant_mapping=mapping,
    )


# ------------------------------------------------------------------ rendering


def _fmt(value: Optional[float], signed: bool = False) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.2f}" if signed else f"{value:.2f}"


def delta_ci_text(c: PairedComparison) -> str:
    """``[lo, hi]`` of the delta, or ``n/a``."""
    if c.delta_ci_low is None or c.delta_ci_high is None:
        return "n/a"
    return f"[{c.delta_ci_low:+.2f}, {c.delta_ci_high:+.2f}]"


def verdict_text(c: PairedComparison) -> str:
    """``▼ regressed`` etc."""
    _, glyph, words = VERDICT_CHIPS[c.verdict]
    return f"{glyph} {words}"


def render_compare_markdown(result: CompareResult) -> str:  # noqa: C901
    """GitHub-flavoured markdown of a comparison (the ``compare_<baseline>.md`` file)."""
    level: float = round(result.ci_level * 100, 1)
    spec: str = f' ({result.baseline_spec})' if result.baseline_spec else ""
    lines: List[str] = [
        f"### gavel compare: {result.eval_name}",
        f"**Candidate** `{result.candidate_run}` vs **baseline** `{result.baseline_run}`{spec} "
        f"· {result.shared_scenarios} shared scenarios · trials {result.trials_candidate}",
        "",
    ]
    for warning in result.warnings:
        lines.append(f"> ! {warning}")
    if result.warnings:
        lines.append("")
    lines += [
        "| Variant | Judge | Baseline | Candidate | Δ | " f"Δ {level:g}% CI | p (adj) | Verdict |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for c in result.comparisons:
        p: str = "n/a" if c.p_adjusted is None else f"{c.p_adjusted:.3g}"
        lines.append(
            f"| {c.candidate_variant} | {c.judge_id}{'' if c.higher_is_better else ' ↓'} | "
            f"{_fmt(c.baseline_mean)} | {_fmt(c.candidate_mean)} | {_fmt(c.delta, True)} | "
            f"{delta_ci_text(c)} | {p} | {verdict_text(c)} |"
        )
    lines.append("")
    if any(not c.higher_is_better for c in result.comparisons):
        lines += ["↓ lower is better", ""]
    for side, title in (("baseline", "Only in baseline"), ("candidate", "Only in candidate")):
        if result.unmatched_variants.get(side):
            lines.append(f"{title} (variants): {', '.join(result.unmatched_variants[side])}")
        if result.unmatched_judges.get(side):
            lines.append(f"{title} (judges): {', '.join(result.unmatched_judges[side])}")
    for c in result.comparisons:
        if not c.top_regressions:
            continue
        lines += [
            "",
            f"<details><summary>Top regressions: {c.candidate_variant} / {c.judge_id}</summary>",
            "",
            "| Scenario | Baseline | Candidate | Δ |",
            "|---|---|---|---|",
        ]
        lines += [
            f"| {r.scenario_id} | {r.baseline:.2f} | {r.candidate:.2f} | {r.delta:+.2f} |"
            for r in c.top_regressions
        ]
        lines.append("</details>")
    if result.gates is not None:
        lines += ["", "#### Gates", "", "| Judge | Variant | Rule | Observed | Result |", "|---|---|---|---|---|"]
        for g in result.gates.results:
            observed: str = g.observed or g.reason or ""
            lines.append(
                f"| {g.judge_id or '–'} | {g.variant_id or '–'} | {g.rule} | {observed} | {g.status.upper()} |"
            )
    return "\n".join(lines).rstrip() + "\n"


def _file_stem(baseline_run: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in baseline_run)


def write_compare_artifacts(result: CompareResult, candidate_dir: Path) -> Tuple[Path, Path]:
    """Atomically write ``compare_<baseline>.json`` and ``.md`` into the candidate run dir."""
    stem: str = f"compare_{_file_stem(result.baseline_run)}"
    json_path, md_path = candidate_dir / f"{stem}.json", candidate_dir / f"{stem}.md"
    atomic_write_text(json_path, json.dumps(result.model_dump(mode="json"), indent=2))
    atomic_write_text(md_path, render_compare_markdown(result))
    return json_path, md_path


__all__ = [
    "CompareResult",
    "compare_runs",
    "delta_ci_text",
    "render_compare_markdown",
    "verdict_text",
    "write_compare_artifacts",
]
