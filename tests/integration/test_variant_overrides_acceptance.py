"""QA acceptance suite for variant-overrides, driven through the real CLI.

Every test runs ``gavel oneshot ...`` through ``typer.testing.CliRunner`` on real tmp eval
roots. Only the LLM boundary is patched (``ProviderFactory`` in ``prompt_processor``, via the
``fake_llm`` fixture); external subjects are real fixture scripts (``tests/fixtures/scripts``)
or ``httpx.MockTransport`` (the ``http_capture`` fixture). Judges are model-free scorers.

Each test's docstring names the technical-brief Success Criterion (SC1-SC6) or FR it
accepts. SC5 ("every existing test passes unchanged") is the full suite plus
``test_string_variant_regression.py``, which this partition does not modify.
"""

import json
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
from typer.testing import CliRunner, Result

from gavel_ai.cli.commands.oneshot import app as oneshot_app
from gavel_ai.cli.scaffolding import generate_agents_config
from gavel_ai.core.compare import CompareResult
from gavel_ai.core.gates import GateReport
from gavel_ai.core.run_stats import RunStats
from gavel_ai.judges import judge_executor

pytestmark = pytest.mark.integration

FIXTURE_SCRIPTS: Path = Path(__file__).parent.parent / "fixtures" / "scripts"
FIXTURE_EVAL: Path = Path(__file__).resolve().parents[1] / "fixtures" / "eval_root" / "support-bot"
ENV: Dict[str, str] = {"COLUMNS": "400"}
runner: CliRunner = CliRunner()

MODEL_A: Dict[str, Any] = {
    "model_provider": "anthropic",
    "model_family": "claude",
    "model_version": "claude-a-1",
    "model_parameters": {"temperature": 0.2, "max_tokens": 64},
    "provider_auth": {"api_key": "sk-ant-acceptance-secret"},
}
MODEL_B: Dict[str, Any] = {
    "model_provider": "openai",
    "model_family": "gpt",
    "model_version": "gpt-b-1",
    "model_parameters": {"temperature": 0.7, "max_tokens": 64},
    "provider_auth": {"api_key": "sk-openai-acceptance-secret"},
}
MODELS: Dict[str, Dict[str, Any]] = {"m-a": MODEL_A, "m-b": MODEL_B}
PROMPT_TOML: str = 'v1 = "Answer: {{text}}"\nv2 = "Answer briefly: {{text}}"\n'
N_SCENARIOS: int = 6
SCENARIOS: List[Dict[str, Any]] = [
    {"id": f"s{i}", "input": {"text": f"t{i}"}, "expected": f"answer {i}"}
    for i in range(N_SCENARIOS)
]
EXACT: Dict[str, Any] = {"name": "exact", "type": "exact_match", "config": {}}


@pytest.fixture(autouse=True)
def _quiet_module_loggers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep JudgeExecutor's module logger out of pytest's live-log handler (it closes
    CliRunner's stdout otherwise); same guard as the trustworthy-scores suite."""
    monkeypatch.setattr(judge_executor.logger, "propagate", False)


# --------------------------------------------------------------------------- helpers


def _index(prompt: str) -> int:
    return int(prompt.rsplit("t", 1)[1].split()[0])


def answer_by_arm(model_def: Any, prompt: str) -> str:
    """Deterministic mock model: the answer depends on the variant's model, temperature
    and prompt, so each arm scores differently under ``exact_match``.

    - ``m-b`` is always right;
    - ``m-a`` at temperature > 0.5 is wrong on even scenarios;
    - the brief prompt (``v2``) is wrong on scenario 0;
    - otherwise right.
    """
    i: int = _index(prompt)
    if model_def.model_version == "gpt-b-1":
        return f"answer {i}"
    if float(model_def.model_parameters.get("temperature", 0)) > 0.5 and i % 2 == 0:
        return "wrong"
    if prompt.startswith("Answer briefly") and i == 0:
        return "wrong"
    return f"answer {i}"


def local_eval(
    eval_builder: Any,
    variants: List[Any],
    *,
    agents: Optional[Dict[str, Any]] = None,
    judges: Optional[List[Dict[str, Any]]] = None,
    extra: Optional[Dict[str, Any]] = None,
    execution: Optional[Dict[str, Any]] = None,
    name: str = "local-eval",
) -> Any:
    """A local eval whose prompt ``default`` has versions v1 and v2 (latest)."""
    eval_extra: Dict[str, Any] = {
        "stats": {"bootstrap_samples": 200, "permutation_samples": 500},
        "async": {"num_workers": 2},
        **(extra or {}),
    }
    fixture: Any = eval_builder(
        name=name,
        models={k: dict(v) for k, v in MODELS.items()},
        agents=agents or {},
        variants=variants,
        judges=[EXACT] if judges is None else judges,
        scenarios=SCENARIOS,
        execution=execution,
        eval_extra=eval_extra,
    )
    (fixture.eval_dir / "config" / "prompts" / "default.toml").write_text(PROMPT_TOML)
    return fixture


def external_eval(
    eval_builder: Any,
    protocol: str,
    config: Dict[str, Any],
    variants: List[Any],
    *,
    judges: Optional[List[Dict[str, Any]]] = None,
    scenarios: Optional[List[Dict[str, Any]]] = None,
    extra: Optional[Dict[str, Any]] = None,
    name: str = "ext-eval",
) -> Any:
    """An external eval with ``agents.json`` holding no models and no agents."""
    fixture: Any = eval_builder(
        name=name,
        models={},
        variants=variants,
        scenarios=scenarios if scenarios is not None else SCENARIOS[:2],
        test_subjects=[
            {"system_id": "sut", "protocol": protocol, "config": config, "judges": judges or []}
        ],
        eval_extra={"test_subject_type": "external", "async": {"num_workers": 2}, **(extra or {})},
    )
    (fixture.eval_dir / "config" / "agents.json").write_text("{}")
    return fixture


def cli(*args: str) -> Result:
    return runner.invoke(oneshot_app, list(args), env=ENV)


def run(fixture: Any, *args: str) -> Result:
    result: Result = cli("run", "--eval", fixture.name, "--eval-root", str(fixture.root), *args)
    time.sleep(1.1)  # run ids have one-second resolution
    return result


def runs(fixture: Any) -> List[Path]:
    runs_dir: Path = fixture.eval_dir / "runs"
    return sorted(p for p in runs_dir.iterdir() if p.is_dir()) if runs_dir.exists() else []


def latest_run(fixture: Any) -> Path:
    return runs(fixture)[-1]


def records(run_dir: Path, name: str = "results_raw.jsonl") -> List[Dict[str, Any]]:
    lines: List[str] = (run_dir / name).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def flat(text: str) -> str:
    """CLI output with Rich panel borders and line wraps removed."""
    return re.sub(r"\s+", " ", re.sub(r"[│╭╮╰╯─]", " ", text))


def stats_of(run_dir: Path) -> RunStats:
    return RunStats.model_validate_json((run_dir / "run_stats.json").read_text(encoding="utf-8"))


def set_config(fixture: Any, **updates: Any) -> None:
    path: Path = fixture.eval_dir / "config" / "eval_config.json"
    config: Dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    config.update(updates)
    path.write_text(json.dumps(config), encoding="utf-8")


def means(stats: RunStats, judge_id: str = "exact") -> Dict[str, Optional[float]]:
    return {j.variant_id: j.mean for j in stats.judges if j.judge_id == judge_id}


# --------------------------------------------------------------------------- SC6 / FR-5


def test_inline_run_is_rejudged_reported_and_compared_with_string_baseline(
    eval_builder: Any, fake_llm: Any
) -> None:
    """SC6 / FR-5 (task 21): a run with inline variants can be re-judged, reported and
    compared like any other run, and variant ids appear in every output.

    Baseline: string variants (a ``_models`` key and a hand-written agent ``hot``).
    Candidate: the agent replaced by the equivalent inline variant with the same id, plus a
    new prompt-version arm. ``compare`` pairs the shared ids and lists the new one.
    """
    fake_llm.output_fn = answer_by_arm
    hot_agent: Dict[str, Any] = {
        "hot": {"model_id": "m-a", "model_parameters": {"temperature": 0.9}}
    }
    fixture: Any = local_eval(eval_builder, ["m-a", "hot"], agents=hot_agent)
    baseline: Result = run(fixture)
    assert baseline.exit_code == 0, baseline.output
    run_a: Path = latest_run(fixture)

    inline: List[Any] = [
        "m-a",
        {"id": "hot", "model": "m-a", "set": {"model_parameters.temperature": 0.9}},
        {"id": "v1-prompt", "model": "m-a", "set": {"prompt": "default:v1"}},
    ]
    set_config(fixture, variants=inline)
    (fixture.eval_dir / "config" / "agents.json").write_text(json.dumps({"_models": MODELS}))
    candidate: Result = run(fixture)
    assert candidate.exit_code == 0, candidate.output
    run_b: Path = latest_run(fixture)
    assert run_b != run_a

    # The same arm scores the same whether it is an agent or an inline variant.
    assert means(stats_of(run_a))["hot"] == means(stats_of(run_b))["hot"] == 0.5
    assert means(stats_of(run_b)) == pytest.approx({"m-a": 5 / 6, "hot": 0.5, "v1-prompt": 1.0})

    # Re-judge the inline run: same records, same scores, judged file rewritten whole.
    judged_before: List[Dict[str, Any]] = records(run_b, "results_judged.jsonl")
    stats_before: Dict[str, Optional[float]] = means(stats_of(run_b))
    rejudge: Result = cli("judge", "--run", run_b.name, "--eval", fixture.name,
                          "--eval-root", str(fixture.root))
    assert rejudge.exit_code == 0, rejudge.output
    assert "Completed judging (18 results processed)" in rejudge.output
    judged_after: List[Dict[str, Any]] = records(run_b, "results_judged.jsonl")
    assert len(judged_after) == len(judged_before) == 3 * N_SCENARIOS
    assert means(stats_of(run_b)) == stats_before
    assert {r["variant_id"] for r in judged_after} == {"m-a", "hot", "v1-prompt"}

    # Report: regenerated from disk with every id.
    report: Result = cli("report", "--run", run_b.name, "--eval", fixture.name,
                         "--eval-root", str(fixture.root))
    assert report.exit_code == 0, report.output
    html: str = (run_b / "report.html").read_text(encoding="utf-8")
    for variant_id in ("m-a", "hot", "v1-prompt"):
        assert variant_id in html
    assert "VariantSpec" not in html and "'set'" not in html  # no object reprs

    # Compare the inline run against the string-variant baseline.
    compared: Result = cli("compare", "--eval", fixture.name, "--eval-root", str(fixture.root),
                           "--run", run_b.name, "--baseline", run_a.name, "--json")
    assert compared.exit_code == 0, compared.output
    document: CompareResult = CompareResult.model_validate(json.loads(compared.stdout))
    assert document.baseline_run == run_a.name and document.candidate_run == run_b.name
    assert {c.candidate_variant for c in document.comparisons} == {"m-a", "hot"}
    assert document.unmatched_variants == {"baseline": [], "candidate": ["v1-prompt"]}
    by_variant: Dict[str, Any] = {c.candidate_variant: c for c in document.comparisons}
    assert by_variant["hot"].delta == 0.0 and by_variant["m-a"].delta == 0.0
    markdown: str = (run_b / f"compare_{run_a.name}.md").read_text(encoding="utf-8")
    assert "hot" in markdown and "m-a" in markdown

    table: Result = cli("compare", "--eval", fixture.name, "--eval-root", str(fixture.root),
                        "--run", run_b.name, "--baseline", run_a.name)
    assert table.exit_code == 0, table.output
    assert "hot" in table.output and "m-a" in table.output
