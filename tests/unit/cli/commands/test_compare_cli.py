"""``gavel oneshot compare`` through CliRunner over hand-built run directories."""

import json
import shutil
from pathlib import Path
from typing import Any, Dict, Optional

import pytest
from typer.testing import CliRunner

from gavel_ai.cli.commands.oneshot import app as oneshot_app
from gavel_ai.cli.exit_codes import EXIT_GATE_FAILED, EXIT_OK, exit_code_for
from gavel_ai.core.compare import CompareResult
from gavel_ai.core.gates import GateReport, GateResult
from run_dir_builder import uniform, write_run

pytestmark = pytest.mark.unit

runner = CliRunner()
ENV = {"COLUMNS": "200"}


def spread(n: int, base: float, **kw: Any) -> Dict[str, Optional[float]]:
    out = uniform(n, base, **kw)
    return {s: (None if v is None else round(v + 0.05 * (int(s[1:]) % 3), 3)) for s, v in out.items()}


@pytest.fixture
def eval_root(tmp_path: Path) -> Path:
    config_dir = tmp_path / "ev" / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "eval_config.json").write_text(json.dumps({
        "eval_name": "ev", "eval_type": "oneshot", "test_subject_type": "local",
        "test_subjects": [{"prompt_name": "p", "judges": []}], "variants": ["a"],
        "scenarios": {"source": "file.local", "name": "s.json"},
        "stats": {"bootstrap_samples": 200, "permutation_samples": 500},
    }))
    return tmp_path


def set_gates(eval_root: Path, gates: Dict[str, Any]) -> None:
    path = eval_root / "ev" / "config" / "eval_config.json"
    config = json.loads(path.read_text())
    config["gates"] = gates
    path.write_text(json.dumps(config))


def compare(eval_root: Path, *args: str) -> Any:
    return runner.invoke(oneshot_app, ["compare", "--eval", "ev", "--eval-root", str(eval_root), *args], env=ENV)


def two_runs(eval_root: Path, base_shift: float = 0.8, cand_shift: float = 0.6, **cand_kw: Any) -> Path:
    eval_dir = eval_root / "ev"
    write_run(eval_dir, "run-20260101-000001", {"a": {"correctness": spread(30, base_shift)}}, milestone=True)
    return write_run(eval_dir, "run-20260102-000001", {"a": {"correctness": spread(30, cand_shift)}}, **cand_kw)


def test_regression_row_artifacts_and_exit_zero(eval_root: Path) -> None:
    candidate = two_runs(eval_root)
    result = compare(eval_root)
    assert result.exit_code == 0, result.output
    assert "▼ regressed" in result.output and "run-20260101-000001" in result.output
    assert "Candidate" in result.output and "Baseline" in result.output and "(resolved from 'milestone')" in result.output
    data = CompareResult.model_validate_json((candidate / "compare_run-20260101-000001.json").read_text())
    assert data.comparisons[0].verdict == "regressed"
    assert "| Variant | Judge |" in (candidate / "compare_run-20260101-000001.md").read_text()


def test_fail_on_regression_exits_3(eval_root: Path) -> None:
    two_runs(eval_root)
    assert compare(eval_root, "--fail-on-regression").exit_code == EXIT_GATE_FAILED


def test_fail_on_regression_passes_without_regression(eval_root: Path) -> None:
    two_runs(eval_root, 0.8, 0.8)
    assert compare(eval_root, "--fail-on-regression").exit_code == EXIT_OK


def test_json_stdout_is_pure_and_warnings_go_to_stderr(eval_root: Path) -> None:
    eval_dir = eval_root / "ev"
    write_run(eval_dir, "run-20260101-000001", {"a": {"correctness": spread(30, 0.8, skip=["s28", "s29"])}},
              milestone=True)
    write_run(eval_dir, "run-20260102-000001", {"a": {"correctness": spread(30, 0.8)}})
    result = compare(eval_root, "--json")
    assert result.exit_code == 0
    document = json.loads(result.stdout)
    assert document["shared_scenarios"] == 28
    assert "Scenario sets differ: comparing 28 shared scenarios" in document["warnings"][0]
    assert "Scenario sets differ" in result.stderr and "Scenario sets" not in result.stdout.split("{", 1)[0]


def test_scenario_overlap_and_judge_change_warnings(eval_root: Path) -> None:
    eval_dir = eval_root / "ev"
    write_run(eval_dir, "run-20260101-000001", {"a": {"tone": spread(30, 0.8, skip=["s28", "s29"])}},
              milestone=True, hashes={"tone": "old"})
    write_run(eval_dir, "run-20260102-000001", {"a": {"tone": spread(30, 0.8)}}, hashes={"tone": "new"})
    result = compare(eval_root)
    assert "Scenario sets differ: comparing 28 shared scenarios (0 only in baseline, 2 only in candidate)." in result.output
    assert "Judge 'tone' changed between runs" in result.output


def test_errored_in_one_run_only_warning_and_count(eval_root: Path) -> None:
    eval_dir = eval_root / "ev"
    write_run(eval_dir, "run-20260101-000001", {"a": {"correctness": spread(30, 0.8)}}, milestone=True)
    candidate = write_run(eval_dir, "run-20260102-000001",
                          {"a": {"correctness": spread(30, 0.8, error=["s1", "s2"])}})
    result = compare(eval_root)
    assert "2 scenarios errored in one run only" in result.output
    data = json.loads((candidate / "compare_run-20260101-000001.json").read_text())
    assert data["comparisons"][0]["n_excluded_errors"] == 2


def test_disjoint_scenarios_exit_1(eval_root: Path) -> None:
    eval_dir = eval_root / "ev"
    write_run(eval_dir, "run-20260101-000001", {"a": {"j": uniform(5, 0.5, prefix="x")}}, milestone=True)
    write_run(eval_dir, "run-20260102-000001", {"a": {"j": uniform(5, 0.5, prefix="y")}})
    result = compare(eval_root)
    assert result.exit_code == 1 and "share no scenarios" in result.output


def test_no_milestone_prints_panel_with_hint(eval_root: Path) -> None:
    write_run(eval_root / "ev", "run-20260102-000001", {"a": {"j": spread(5, 0.5)}})
    result = compare(eval_root, "--baseline", "milestone")
    assert result.exit_code == 1
    assert "No baseline run" in result.output and "gavel oneshot milestone --run" in result.output


def test_no_runs_and_unknown_run(eval_root: Path) -> None:
    assert compare(eval_root).exit_code == 1
    two_runs(eval_root)
    result = compare(eval_root, "--run", "run-nope")
    assert result.exit_code == 1 and "run-nope" in result.output


def test_previous_and_explicit_run_flags(eval_root: Path) -> None:
    two_runs(eval_root)
    result = compare(eval_root, "--baseline", "previous", "--run", "run-20260102-000001")
    assert result.exit_code == 0 and "(resolved from 'previous')" in result.output


def test_path_baseline_equals_id_baseline(eval_root: Path) -> None:
    candidate = two_runs(eval_root)
    shutil.copytree(eval_root / "ev" / "runs" / "run-20260101-000001", eval_root / "copied")
    by_id = json.loads(compare(eval_root, "--baseline", "run-20260101-000001", "--json").stdout)
    by_path = json.loads(compare(eval_root, "--baseline", str(eval_root / "copied"), "--json").stdout)
    key = lambda d: [(c["judge_id"], c["delta"], c["verdict"]) for c in d["comparisons"]]  # noqa: E731
    assert key(by_id) == key(by_path) != []
    assert candidate.exists()


def test_legacy_baseline_warning_and_ambiguity(eval_root: Path) -> None:
    eval_dir = eval_root / "ev"
    write_run(eval_dir, "run-20260101-000001", {"claude-test": {"j": spread(30, 0.8)}}, milestone=True)
    write_run(eval_dir, "run-20260102-000001", {"haiku": {"j": spread(30, 0.7)}},
              model_versions={"haiku": "claude-test"})
    mapped = compare(eval_root)
    assert mapped.exit_code == 0 and "Baseline predates variant keys: matched" in mapped.output
    assert "haiku" in mapped.output

    ambiguous_root = eval_root.parent / "amb"
    shutil.copytree(eval_root, ambiguous_root)
    shutil.rmtree(ambiguous_root / "ev" / "runs" / "run-20260102-000001")
    write_run(ambiguous_root / "ev", "run-20260102-000001",
              {"v1": {"j": spread(30, 0.7)}, "v2": {"j": spread(30, 0.7)}},
              model_versions={"v1": "claude-test", "v2": "claude-test"})
    result = compare(ambiguous_root)
    assert "re-run the baseline" in result.output and "Only in baseline: claude-test" in result.output


def test_configured_gates_exit_3_and_gates_json_untouched(eval_root: Path) -> None:
    candidate = two_runs(eval_root)
    (candidate / "gates.json").write_text('{"sentinel": true}')
    set_gates(eval_root, {"rules": [{"judge": "correctness", "max_regression": 0.02}], "max_error_rate": 0.5})
    result = compare(eval_root)
    assert result.exit_code == EXIT_GATE_FAILED, result.output
    assert "Gates" in result.output and "FAIL" in result.output
    assert (candidate / "gates.json").read_text() == '{"sentinel": true}'
    data = json.loads((candidate / "compare_run-20260101-000001.json").read_text())
    assert data["gates"]["results"][0]["status"] == "fail"
    assert "#### Gates" in (candidate / "compare_run-20260101-000001.md").read_text()
    assert compare(eval_root, "--no-gates").exit_code == 0


def test_fail_under_on_compare_and_malformed_usage_error(eval_root: Path) -> None:
    two_runs(eval_root)
    assert compare(eval_root, "--fail-under", "correctness=0.99").exit_code == 3
    assert compare(eval_root, "--fail-under", "correctness=0.1").exit_code == 0
    assert compare(eval_root, "--fail-under", "correctness").exit_code == 2


def test_gates_fail_closed_when_statistics_cannot_be_computed(
    eval_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    two_runs(eval_root)
    set_gates(eval_root, {"rules": [{"judge": "correctness", "min_mean": 0.1}]})

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("forced")

    monkeypatch.setattr("gavel_ai.cli.commands.oneshot.load_or_compute_run_stats", boom)
    result = compare(eval_root)
    assert result.exit_code == 3 and "no statistics available" in result.output


def test_top_option_and_lower_is_better_footnote(eval_root: Path) -> None:
    eval_dir = eval_root / "ev"
    write_run(eval_dir, "run-20260101-000001", {"a": {"err": spread(30, 0.2)}}, milestone=True,
              lower_is_better=["err"])
    write_run(eval_dir, "run-20260102-000001", {"a": {"err": spread(30, 0.5)}}, lower_is_better=["err"])
    result = compare(eval_root, "--top", "2")
    assert "err ↓" in result.output and "lower is better" in result.output
    assert result.output.count("→") == 2


def test_no_shared_pairs_message(eval_root: Path) -> None:
    eval_dir = eval_root / "ev"
    write_run(eval_dir, "run-20260101-000001", {"a": {"one": spread(5, 0.5)}}, milestone=True)
    write_run(eval_dir, "run-20260102-000001", {"a": {"two": spread(5, 0.5)}})
    result = compare(eval_root)
    assert result.exit_code == 0 and "No (variant, judge) pair" in result.output
    assert "Only in baseline: one" in result.output


def test_exit_code_mapping() -> None:
    failing = GateReport(run_id="r", results=[GateResult(rule="x", status="fail")])
    passing = GateReport(run_id="r", results=[GateResult(rule="x", status="skip")])
    assert exit_code_for(None) == EXIT_OK and exit_code_for(passing) == EXIT_OK
    assert exit_code_for(failing) == EXIT_GATE_FAILED
    assert exit_code_for(None, regressed=True) == EXIT_GATE_FAILED
