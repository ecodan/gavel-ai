"""compare_runs over fixture run pairs: matching, warnings, legacy variants, artifacts."""

import json
from pathlib import Path
from typing import Dict, Optional

import pytest
from run_dir_builder import Scores, uniform, write_run

from gavel_ai.core.compare import (
    CompareResult,
    compare_runs,
    render_compare_markdown,
    write_compare_artifacts,
)
from gavel_ai.core.exceptions import ConfigError
from gavel_ai.core.gates import GateReport, GateResult
from gavel_ai.models.config import StatsConfig

pytestmark = pytest.mark.unit

CFG = StatsConfig(bootstrap_samples=200, permutation_samples=500)


def varied(n: int, base: float, **kw: object) -> Dict[str, Optional[float]]:
    """Per-scenario scores with spread so intervals are well-defined."""
    out = uniform(n, base, **kw)  # type: ignore[arg-type]
    return {s: (None if v is None else round(v + 0.05 * (int(s[1:]) % 3), 3)) for s, v in out.items()}


@pytest.fixture
def eval_dir(tmp_path: Path) -> Path:
    path = tmp_path / "eval"
    path.mkdir()
    return path


def pair(eval_dir: Path, base: Scores, cand: Scores, **cand_kw: object) -> CompareResult:
    b = write_run(eval_dir, "run-20260101-000001", base)
    c = write_run(eval_dir, "run-20260102-000001", cand, **cand_kw)  # type: ignore[arg-type]
    return compare_runs(b, c, CFG, baseline_spec="previous", eval_name="eval")


def test_regression_is_detected_with_top_regressions(eval_dir: Path) -> None:
    result = pair(eval_dir, {"a": {"j": varied(30, 0.8)}}, {"a": {"j": varied(30, 0.6)}})
    (c,) = result.comparisons
    assert c.verdict == "regressed" and c.delta == pytest.approx(-0.2)
    assert (c.baseline_run, c.candidate_run) == ("run-20260101-000001", "run-20260102-000001")
    assert len(c.top_regressions) == 5 and result.shared_scenarios == 30
    assert result.warnings == [] and result.baseline_spec == "previous"


def test_top_n_limits_rows(eval_dir: Path) -> None:
    b = write_run(eval_dir, "run-20260101-000001", {"a": {"j": varied(30, 0.8)}})
    c = write_run(eval_dir, "run-20260102-000001", {"a": {"j": varied(30, 0.6)}})
    result = compare_runs(b, c, CFG, top_n=2)
    assert len(result.comparisons[0].top_regressions) == 2


def test_disjoint_scenarios_raise(eval_dir: Path) -> None:
    b = write_run(eval_dir, "run-20260101-000001", {"a": {"j": uniform(3, 0.5, prefix="x")}})
    c = write_run(eval_dir, "run-20260102-000001", {"a": {"j": uniform(3, 0.5, prefix="y")}})
    with pytest.raises(ConfigError, match="share no scenarios"):
        compare_runs(b, c, CFG)


def test_partial_overlap_warns_and_compares_shared(eval_dir: Path) -> None:
    base = {"a": {"j": varied(30, 0.8, skip=["s28", "s29"])}}
    cand = {"a": {"j": varied(30, 0.8, skip=["s0", "s1"])}}
    result = pair(eval_dir, base, cand)
    assert result.shared_scenarios == 26
    assert result.warnings[0].startswith("Scenario sets differ: comparing 26 shared scenarios")
    assert "(2 only in baseline, 2 only in candidate)" in result.warnings[0]


def test_judge_config_change_warns(eval_dir: Path) -> None:
    b = write_run(eval_dir, "run-20260101-000001", {"a": {"tone": varied(10, 0.8)}},
                  hashes={"tone": "old"})
    c = write_run(eval_dir, "run-20260102-000001", {"a": {"tone": varied(10, 0.8)}},
                  hashes={"tone": "new"})
    result = compare_runs(b, c, CFG)
    assert "Judge 'tone' changed between runs: deltas may reflect the judge, not the subject." in result.warnings


def test_candidate_only_errors_are_excluded_and_counted(eval_dir: Path) -> None:
    base = {"a": {"j": varied(30, 0.8)}}
    cand = {"a": {"j": varied(30, 0.8, error=["s1", "s2"])}}
    result = pair(eval_dir, base, cand)
    assert result.comparisons[0].n_excluded_errors == 2
    assert result.warnings[0].startswith("2 scenarios errored in one run only")
    assert "(0 baseline, 2 candidate)" in result.warnings[0]


def test_trials_and_version_differences_warn(eval_dir: Path) -> None:
    b = write_run(eval_dir, "run-20260101-000001", {"a": {"j": varied(10, 0.8)}}, version=None)
    c = write_run(eval_dir, "run-20260102-000001", {"a": {"j": varied(10, 0.8)}}, trials=3)
    result = compare_runs(b, c, CFG)
    assert any(w.startswith("Trial counts differ (baseline 1, candidate 3)") for w in result.warnings)
    assert any("different gavel versions (baseline unknown, candidate 0.4.0)" in w for w in result.warnings)


def test_unmatched_variants_and_judges_are_listed(eval_dir: Path) -> None:
    base = {"a": {"j": varied(10, 0.8), "old": varied(10, 0.8)}, "gone": {"j": varied(10, 0.8)}}
    cand = {"a": {"j": varied(10, 0.8), "new": varied(10, 0.8)}, "fresh": {"j": varied(10, 0.8)}}
    result = pair(eval_dir, base, cand)
    assert result.unmatched_variants == {"baseline": ["gone"], "candidate": ["fresh"]}
    assert result.unmatched_judges == {"baseline": ["old"], "candidate": ["new"]}
    assert [(c.candidate_variant, c.judge_id) for c in result.comparisons] == [("a", "j")]


def test_legacy_baseline_maps_by_model_version(eval_dir: Path) -> None:
    base = {"claude-test": {"j": varied(30, 0.8)}}
    cand = {"haiku": {"j": varied(30, 0.7)}}
    result = pair(eval_dir, base, cand, model_versions={"haiku": "claude-test"})
    assert result.variant_mapping == {"claude-test": "haiku"}
    assert result.warnings[0].startswith("Baseline predates variant keys: matched")
    (c,) = result.comparisons
    assert (c.baseline_variant, c.candidate_variant) == ("claude-test", "haiku")
    assert result.unmatched_variants == {"baseline": [], "candidate": []}


def test_legacy_baseline_ambiguous_is_unmatched(eval_dir: Path) -> None:
    base = {"claude-test": {"j": varied(30, 0.8)}}
    cand = {"v1": {"j": varied(30, 0.7)}, "v2": {"j": varied(30, 0.7)}}
    result = pair(eval_dir, base, cand,
                  model_versions={"v1": "claude-test", "v2": "claude-test"})
    assert result.comparisons == [] and result.variant_mapping == {}
    assert any("re-run the baseline" in w for w in result.warnings)
    assert result.unmatched_variants["baseline"] == ["claude-test"]
    assert result.unmatched_variants["candidate"] == ["v1", "v2"]


def test_legacy_mapping_without_raw_versions_stays_unmatched(eval_dir: Path) -> None:
    result = pair(eval_dir, {"old-model": {"j": varied(10, 0.8)}}, {"haiku": {"j": varied(10, 0.8)}})
    assert result.variant_mapping == {} and result.comparisons == []


def test_lower_is_better_judge_direction(eval_dir: Path) -> None:
    b = write_run(eval_dir, "run-20260101-000001", {"a": {"err": varied(30, 0.2)}},
                  lower_is_better=["err"])
    c = write_run(eval_dir, "run-20260102-000001", {"a": {"err": varied(30, 0.1)}},
                  lower_is_better=["err"])
    (cmp,) = compare_runs(b, c, CFG).comparisons
    assert cmp.higher_is_better is False and cmp.verdict == "improved"


def test_population_metric_compared(eval_dir: Path) -> None:
    def add_population(run_dir: Path, wrong: int) -> None:
        samples = [{"scenario_id": f"s{i}", "actual": "y", "prediction": "n" if i < wrong else "y"}
                   for i in range(30)]
        (run_dir / "results_deterministic.json").write_text(json.dumps({"results": [
            {"variant_id": "a", "metric_name": "acc", "samples": samples}]}))
        specs = json.loads((run_dir / "judge_specs.json").read_text())
        specs["judges"].append({"judge_id": "acc", "type": "classifier", "kind": "deterministic",
                                "threshold": None, "higher_is_better": True, "config_hash": "h",
                                "report_metric": "accuracy"})
        (run_dir / "judge_specs.json").write_text(json.dumps(specs))

    b = write_run(eval_dir, "run-20260101-000001", {"a": {"j": varied(30, 0.8)}})
    c = write_run(eval_dir, "run-20260102-000001", {"a": {"j": varied(30, 0.8)}})
    add_population(b, 3)
    add_population(c, 12)
    result = compare_runs(b, c, CFG)
    acc = next(x for x in result.comparisons if x.judge_id == "acc")
    assert acc.delta == pytest.approx(-0.3) and acc.verdict == "regressed"


def test_missing_specs_use_unknown_defaults(eval_dir: Path) -> None:
    b = write_run(eval_dir, "run-20260101-000001", {"a": {"j": varied(10, 0.8)}}, specs=False,
                  snapshot_variants=False)
    c = write_run(eval_dir, "run-20260102-000001", {"a": {"j": varied(10, 0.7)}}, specs=False,
                  snapshot_variants=False)
    (cmp,) = compare_runs(b, c, CFG).comparisons
    assert cmp.kind == "unknown" and cmp.higher_is_better is True


def test_artifacts_roundtrip_and_markdown(eval_dir: Path) -> None:
    result = pair(eval_dir, {"a": {"j": varied(30, 0.8)}}, {"a": {"j": varied(30, 0.6)}})
    candidate = eval_dir / "runs" / "run-20260102-000001"
    json_path, md_path = write_compare_artifacts(result, candidate)
    assert json_path.name == "compare_run-20260101-000001.json"
    assert CompareResult.model_validate_json(json_path.read_text()) == result
    md = md_path.read_text()
    assert "| Variant | Judge |" in md and "▼ regressed" in md
    assert "<summary>Top regressions: a / j</summary>" in md


def test_markdown_covers_warnings_unmatched_gates_and_lower_is_better(eval_dir: Path) -> None:
    base = {"a": {"j": varied(10, 0.8)}, "gone": {"j": varied(10, 0.8)}}
    b = write_run(eval_dir, "run-20260101-000001", base, lower_is_better=["j"])
    c = write_run(eval_dir, "run-20260102-000001", {"a": {"j": varied(10, 0.8)}}, lower_is_better=["j"])
    result = compare_runs(b, c, CFG)
    result.unmatched_judges["candidate"] = ["new"]
    result.warnings.append("custom warning")
    result.gates = GateReport(run_id="r", results=[
        GateResult(judge_id=None, variant_id="a", rule="max_error_rate 0.02", status="fail",
                   observed="0.1"),
        GateResult(judge_id="j", variant_id="a", rule="min_mean 0.5", status="skip", reason="no baseline"),
    ])
    md = render_compare_markdown(result)
    assert "> ! custom warning" in md and "↓ lower is better" in md
    assert "Only in baseline (variants): gone" in md and "Only in candidate (judges): new" in md
    assert "#### Gates" in md and "| – | a | max_error_rate 0.02 | 0.1 | FAIL |" in md
    assert "no baseline | SKIP" in md


def test_markdown_handles_insufficient_data(eval_dir: Path) -> None:
    result = pair(eval_dir, {"a": {"j": {"s0": 0.5}}}, {"a": {"j": {"s0": 0.4}}})
    md = render_compare_markdown(result)
    assert "n/a" in md and "? insufficient data" in md


def test_legacy_baseline_without_specs_does_not_warn_judge_changed(eval_dir: Path) -> None:
    b = write_run(eval_dir, "run-20260101-000001", {"a": {"tone": varied(10, 0.8)}},
                  specs=False, snapshot_variants=False)
    c = write_run(eval_dir, "run-20260102-000001", {"a": {"tone": varied(10, 0.8)}},
                  hashes={"tone": "new"})
    result = compare_runs(b, c, CFG)
    assert not any("changed between runs" in w for w in result.warnings)
