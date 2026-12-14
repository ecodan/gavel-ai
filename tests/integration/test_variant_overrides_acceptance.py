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

from gavel_ai.cli.commands.autotune import app as autotune_app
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


# --------------------------------------------------------------------------- SC1


def test_sc1_three_inline_local_variants_run_and_are_compared(
    eval_builder: Any, fake_llm: Any
) -> None:
    """SC1 / FR-1, FR-3, FR-4: three inline variants differing in model, temperature and
    prompt version run in one ``oneshot run`` with no agents in ``agents.json``, each with its
    own model settings and rendered prompt, and the run's statistics and report compare them.
    """
    fake_llm.output_fn = answer_by_arm
    variants: List[Any] = [
        {"id": "gpt-b", "model": "m-b"},
        {"id": "a-hot", "model": "m-a", "set": {"model_parameters.temperature": 0.9}},
        {"id": "a-v1", "model": "m-a", "set": {"prompt": "default:v1"}},
    ]
    fixture: Any = local_eval(eval_builder, variants)
    agents: Dict[str, Any] = json.loads((fixture.eval_dir / "config" / "agents.json").read_text())
    assert set(agents) == {"_models"}  # no agent entries at all

    result: Result = run(fixture)
    assert result.exit_code == 0, result.output
    run_dir: Path = latest_run(fixture)

    # Each arm ran with its own model, merged parameters and prompt version.
    seen: Dict[str, Any] = {
        (d.model_version, d.model_parameters.get("temperature")) for d in fake_llm.model_defs
    }
    assert seen == {("gpt-b-1", 0.7), ("claude-a-1", 0.9), ("claude-a-1", 0.2)}
    raw: List[Dict[str, Any]] = records(run_dir)
    assert len(raw) == 3 * N_SCENARIOS
    by_variant: Dict[str, List[Dict[str, Any]]] = {}
    for record in raw:
        by_variant.setdefault(record["variant_id"], []).append(record)
    assert {v: {r["model_version"] for r in rs} for v, rs in by_variant.items()} == {
        "gpt-b": {"gpt-b-1"}, "a-hot": {"claude-a-1"}, "a-v1": {"claude-a-1"},
    }
    assert {r["test_subject"] for r in by_variant["a-v1"]} == {"default:v1"}
    assert {r["test_subject"] for r in by_variant["a-hot"]} == {"default"}

    # The report compares them: reference = first variant, one comparison per other arm.
    stats: RunStats = stats_of(run_dir)
    assert [v.variant_id for v in stats.variants] == ["gpt-b", "a-hot", "a-v1"]
    assert means(stats) == pytest.approx({"gpt-b": 1.0, "a-hot": 0.5, "a-v1": 1.0})
    assert {(c.baseline_variant, c.candidate_variant) for c in stats.comparisons} == {
        ("gpt-b", "a-hot"), ("gpt-b", "a-v1"),
    }
    html: str = (run_dir / "report.html").read_text(encoding="utf-8")
    assert all(v in html for v in ("gpt-b", "a-hot", "a-v1"))
    assert "Variant comparison" in result.output and "a-hot" in result.output

    # The snapshot records what each arm resolved to.
    snapshot: Dict[str, Any] = json.loads((run_dir / ".config" / "variants.json").read_text())
    resolved: Dict[str, Any] = {v["id"]: v["resolved"] for v in snapshot["variants"]}
    assert resolved["a-hot"]["model_parameters"] == {"temperature": 0.9, "max_tokens": 64}
    assert resolved["a-v1"]["prompt"] == "default:v1"
    assert resolved["gpt-b"]["prompt"] == "default:latest"
    run_log: str = (run_dir / "run.log").read_text(encoding="utf-8")
    assert "variant a-hot: model m-a + model_parameters.temperature=0.9" in run_log


# --------------------------------------------------------------------------- SC2


def test_sc2_script_env_variants_each_see_their_own_engine(
    eval_builder: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SC2 / FR-4: an external script eval whose two variants differ only in
    ``config.env.ENGINE`` runs both engines in one run; every subprocess sees its own
    ``ENGINE`` (overriding the parent's), and other parent variables are inherited."""
    monkeypatch.setenv("ENGINE", "parent")
    monkeypatch.setenv("GAVEL_ECHO_VARS", "ENGINE,GAVEL_ACCEPTANCE_PARENT")
    monkeypatch.setenv("GAVEL_ACCEPTANCE_PARENT", "inherited")
    config: Dict[str, Any] = {"command": [sys.executable, str(FIXTURE_SCRIPTS / "env_echo.py")]}
    scenarios: List[Dict[str, Any]] = [
        {"id": f"c{i}", "input": f"clip {i}", "expected": "whisper"} for i in range(3)
    ]
    fixture: Any = external_eval(
        eval_builder, "script", config,
        [{"id": "whisper", "set": {"config.env.ENGINE": "whisper"}},
         {"id": "parakeet", "set": {"config.env.ENGINE": "parakeet"}}],
        judges=[EXACT], scenarios=scenarios,
    )
    result: Result = run(fixture)
    assert result.exit_code == 0, result.output
    run_dir: Path = latest_run(fixture)

    raw: List[Dict[str, Any]] = records(run_dir)
    assert len(raw) == 6
    for record in raw:
        assert record["error"] is None
        assert record["processor_output"] == record["variant_id"]
        fields: Dict[str, Any] = record["metadata"]["result_fields"]
        assert fields["env"] == {"ENGINE": record["variant_id"], "GAVEL_ACCEPTANCE_PARENT": "inherited"}
        assert fields["variant_id"] == record["variant_id"]
        assert record["model_version"] is None
    assert means(stats_of(run_dir)) == {"whisper": 1.0, "parakeet": 0.0}
    assert "parent" not in {r["processor_output"] for r in raw}
    # The env override is masked in the run log.
    run_log: str = (run_dir / "run.log").read_text(encoding="utf-8")
    assert "variant whisper: base config + config.env.ENGINE=***" in run_log


# --------------------------------------------------------------------------- SC3


def test_sc3_external_label_variants_need_no_models(eval_builder: Any) -> None:
    """SC3 / FR-3, ADR-3: an external eval whose variants are plain labels runs with an
    empty ``agents.json``; records carry ``model_version: null`` and the label as id."""
    config: Dict[str, Any] = {"command": [sys.executable, str(FIXTURE_SCRIPTS / "success.py")]}
    fixture: Any = external_eval(eval_builder, "script", config, ["baseline", "candidate"])
    assert (fixture.eval_dir / "config" / "agents.json").read_text() == "{}"

    result: Result = run(fixture)
    assert result.exit_code == 0, result.output
    run_dir: Path = latest_run(fixture)
    raw: List[Dict[str, Any]] = records(run_dir)
    assert sorted((r["variant_id"], r["scenario_id"]) for r in raw) == [
        ("baseline", "s0"), ("baseline", "s1"), ("candidate", "s0"), ("candidate", "s1"),
    ]
    assert all(r["model_version"] is None and r["error"] is None for r in raw)
    assert all(r["test_subject"] == "sut" for r in raw)
    snapshot: Dict[str, Any] = json.loads((run_dir / ".config" / "variants.json").read_text())
    assert [(v["id"], v["kind"], v["base"], v["set"]) for v in snapshot["variants"]] == [
        ("baseline", "string", None, {}), ("candidate", "string", None, {}),
    ]
    assert [v.variant_id for v in stats_of(run_dir).variants] == ["baseline", "candidate"]


# --------------------------------------------------------------------------- SC4


SCRIPT_CONFIG: Dict[str, Any] = {"command": ["python", "sut.py"]}
REJECTIONS: List[Any] = [
    # (case id, subject, variants, expected message fragments)
    pytest.param("local", [{"id": "x", "model": "m-a", "set": {"temperature": 0.5}}],
                 ['variants[0] "x": set "temperature": not a local variant setting'],
                 id="unknown-path"),
    pytest.param("local", [{"id": "x", "model": "m-a", "set": {"promt": "default:v1"}}],
                 ['variants[0] "x": set "promt": not a local variant setting (did you mean "prompt"?)'],
                 id="unknown-path-suggestion"),
    pytest.param("local", [{"id": "x", "model": "m-a", "set": {"scenarios.name": "other.json"}}],
                 ['variants[0] "x": set "scenarios.name": not a local variant setting'],
                 id="locked-area-path"),
    pytest.param("local", [{"id": "x", "model": "m-a", "set": {"model_parameters.temprature": 1.0}}],
                 ['variants[0] "x": set "model_parameters.temprature": not a supported model parameter',
                  'did you mean "temperature"'], id="unsupported-model-parameter"),
    pytest.param("local", [{"id": "x", "model": "m-a", "set": {"model_parameters.logit_bias": {}}}],
                 ['variants[0] "x": set "model_parameters.logit_bias": not a supported model parameter'],
                 id="parameter-gavel-does-not-pass"),
    pytest.param("local", [{"id": "x", "model": "m-a", "set": {"model_parameters.temperature": "hot"}}],
                 ['variants[0] "x": set "model_parameters.temperature": temperature must be a number'],
                 id="bad-parameter-type"),
    pytest.param("local", [{"id": "x", "model": "m-a", "set": {"config.endpoint": "http://x"}}],
                 ['variants[0] "x": set "config.endpoint": config.* settings apply to external subjects only'],
                 id="external-path-on-local"),
    pytest.param("local", [{"id": "x", "agent": "ghost"}],
                 ['variants[0] "x": agent "ghost" not found in agents.json'], id="unknown-base-agent"),
    pytest.param("local", [{"id": "x", "model": "m-c"}],
                 ['variants[0] "x": model "m-c" not found in _models'], id="unknown-base-model"),
    pytest.param("local", [{"id": "x", "agent": "a", "model": "m-a"}],
                 ['variants[0] "x": "agent" and "model" are mutually exclusive'], id="agent-and-model"),
    pytest.param("local", [{"id": "x", "set": {"model_parameters.temperature": 0.5}}],
                 ['variants[0] "x": "agent" or "model" is required for local subjects'], id="no-base"),
    pytest.param("local", [{"id": "x", "model": "m-a", "set": {"model": "m-z"}}],
                 ['variants[0] "x": set "model": model "m-z" not found in _models'], id="unknown-set-model"),
    pytest.param("local", [{"id": "x", "model": "m-a", "set": {"prompt": "default:v9"}}],
                 ['variants[0] "x": set "prompt": prompt "default:v9" not found'], id="missing-prompt-version"),
    pytest.param("local", ["m-a", {"id": "same", "model": "m-a"}],
                 ['variants[0] "m-a" and variants[1] "same" resolve to the same configuration'],
                 id="identical-variants"),
    pytest.param("local", ["m-a", {"id": "m-a", "model": "m-b"}],
                 ["duplicate variants ['m-a'] in eval_config.variants"], id="duplicate-id"),
    pytest.param("local", [{"id": "x", "model": "m-a", "sett": {}}],
                 ["variants.0.VariantSpec.sett", "Extra inputs are not permitted"],
                 id="unknown-key-on-variant"),
    pytest.param("local", [{"id": "bad id!", "model": "m-a"}],
                 ["variants.0.VariantSpec.id", "variant id 'bad id!' must start with a letter or digit"],
                 id="bad-id-charset"),
    pytest.param("script", [{"id": "x", "set": {"config.endpoint": "http://x"}}],
                 ['variants[0] "x": set "config.endpoint": not a script setting (endpoint is an http setting)'],
                 id="wrong-protocol-key"),
    pytest.param("script", [{"id": "x", "set": {"config.args": ["--fast"]}}],
                 ['variants[0] "x": set "config.args": not a script setting'], id="unsupported-script-key"),
    pytest.param("script", [{"id": "x", "set": {"config.command": "python sut.py"}}],
                 ['variants[0] "x": set "config.command": command must be a non-empty list'],
                 id="command-not-a-list"),
    pytest.param("script", [{"id": "x", "set": {"config.timeout": 0}}],
                 ['variants[0] "x": set "config.timeout": timeout must be a positive number of seconds'],
                 id="non-positive-timeout"),
    pytest.param("script", [{"id": "x", "set": {"config.env.PORT": 8080}}],
                 ['variants[0] "x": set "config.env.PORT": env must map names to string values'],
                 id="non-string-env"),
    pytest.param("script", [{"id": "x", "model": "m-a", "set": {"config.timeout": 5}}],
                 ['variants[0] "x": "agent"/"model" are not allowed for external subjects'],
                 id="model-on-external"),
    pytest.param("http", [{"id": "x", "set": {"config.command": ["python"]}}],
                 ['variants[0] "x": set "config.command": not a http setting (command is a script setting)'],
                 id="script-key-on-http"),
]


@pytest.mark.parametrize("subject, variants, fragments", REJECTIONS)
def test_sc4_every_invalid_override_exits_1_before_any_call(
    eval_builder: Any, fake_llm: Any, http_capture: List[Dict[str, Any]], tmp_path: Path,
    subject: str, variants: List[Any], fragments: List[str],
) -> None:
    """SC4 / FR-1, FR-2, FR-6: every invalid override fails ``oneshot run`` with exit 1
    before any model or subject call, and the error panel names the variant and the path.

    The run directory exists (it holds ``run.log``, which the panel points to) but has no
    records, no ``variants.json`` and no report.
    """
    marker: Path = tmp_path / "subject-was-called"
    if subject == "local":
        fixture: Any = local_eval(eval_builder, variants, agents={"a": {"model_id": "m-a"}})
    else:
        config: Dict[str, Any] = (
            {"command": [sys.executable, "-c", f"open({str(marker)!r}, 'w').write('x')"]}
            if subject == "script" else {"endpoint": "http://sut.local/v1"}
        )
        fixture = external_eval(eval_builder, subject, config, variants)

    result: Result = run(fixture)
    assert result.exit_code == 1, result.output
    output: str = flat(result.output)
    assert "Run failed" in output
    for fragment in fragments:
        assert fragment in output, (fragment, output)
    assert "Traceback" not in result.output

    assert fake_llm.model_defs == []
    assert not marker.exists()
    assert http_capture == []
    (run_dir,) = runs(fixture)
    raw: Path = run_dir / "results_raw.jsonl"
    assert not raw.exists() or raw.read_text(encoding="utf-8").strip() == ""
    assert not (run_dir / ".config" / "variants.json").exists()
    assert not (run_dir / "report.html").exists()
    assert (run_dir / "run.log").exists()


def test_sc4_all_problems_are_reported_together(eval_builder: Any, fake_llm: Any) -> None:
    """SC4 / FR-2: problems across several variants are reported in one failure, in
    variant order, so one edit cycle fixes them all."""
    fixture: Any = local_eval(eval_builder, [
        "m-a",
        {"id": "hot", "model": "m-a", "set": {"model_parameters.temprature": 1.0}},
        {"id": "v9", "model": "m-a", "set": {"prompt": "default:v9"}},
    ])
    result: Result = run(fixture)
    assert result.exit_code == 1
    output: str = flat(result.output)
    first: int = output.index('variants[1] "hot": set "model_parameters.temprature"')
    second: int = output.index('variants[2] "v9": set "prompt": prompt "default:v9" not found')
    assert first < second
    assert fake_llm.model_defs == []


def test_fr6_autotune_rejects_a_prompt_override(tmp_path: Path, fake_llm: Any) -> None:
    """FR-6: ``gavel autotune run`` rejects an inline ``prompt`` override (autotune owns the
    prompt each iteration) with exit 1, naming the variant, before any model call."""
    root: Path = tmp_path / "evals"
    created: Result = runner.invoke(autotune_app, ["create", "--eval", "tune", "--eval-root", str(root)], env=ENV)
    assert created.exit_code == 0, created.output
    config_path: Path = root / "tune" / "config" / "eval_config.json"
    config: Dict[str, Any] = json.loads(config_path.read_text())
    config["variants"] = [{"id": "tuned-v1", "agent": config["variants"][0], "set": {"prompt": "tune:v1"}}]
    config_path.write_text(json.dumps(config))

    result: Result = runner.invoke(autotune_app, ["run", "--eval", "tune", "--eval-root", str(root)], env=ENV)
    assert result.exit_code == 1, result.output
    assert ('variants[0] "tuned-v1": set "prompt" is not supported in autotune evals'
            in flat(result.output))
    assert fake_llm.model_defs == []


# --------------------------------------------------------------------------- backward compatibility


def test_string_variant_eval_with_agents_is_unchanged(eval_builder: Any, fake_llm: Any) -> None:
    """SC5 / FR-3: a string-variant local eval (a ``_models`` key and an agent with
    parameter overrides) runs as before: records keyed by the string, model settings merged
    model-then-agent, ``variants.json`` with ``kind: "string"``."""
    fake_llm.output_fn = answer_by_arm
    fixture: Any = local_eval(
        eval_builder, ["m-a", "hot"],
        agents={"hot": {"model_id": "m-a", "prompt": "default:v1",
                        "model_parameters": {"temperature": 0.9}}},
    )
    result: Result = run(fixture)
    assert result.exit_code == 0, result.output
    run_dir: Path = latest_run(fixture)
    raw: List[Dict[str, Any]] = records(run_dir)
    assert {r["variant_id"] for r in raw} == {"m-a", "hot"}
    # The agent's prompt field is a label only: both arms render the subject's latest prompt.
    assert {r["test_subject"] for r in raw if r["variant_id"] == "hot"} == {"default:v1"}
    assert {d.model_parameters["temperature"] for d in fake_llm.model_defs} == {0.2, 0.9}
    snapshot: Dict[str, Any] = json.loads((run_dir / ".config" / "variants.json").read_text())
    assert [(v["id"], v["kind"], v["base"]) for v in snapshot["variants"]] == [
        ("m-a", "string", {"model": "m-a"}), ("hot", "string", {"agent": "hot"}),
    ]
    eval_config: Dict[str, Any] = json.loads((run_dir / ".config" / "eval_config.json").read_text())
    assert eval_config["variants"] == ["m-a", "hot"]


@pytest.mark.parametrize(
    "run_name", ["run-20260101-000001", "run-20260101-000002", "run-20260102-000001"]
)
def test_pre_upgrade_fixture_runs_report_and_compare(tmp_path: Path, run_name: str) -> None:
    """SC5 / FR-5: runs written before inline variants (no ``variants.json``) still report
    and compare through the CLI, with their string variant ids."""
    root: Path = tmp_path / "evals"
    shutil.copytree(FIXTURE_EVAL, root / "support-bot")
    run_dir: Path = root / "support-bot" / "runs" / run_name
    assert not (run_dir / ".config" / "variants.json").exists()
    configured: List[str] = json.loads(
        (run_dir / ".config" / "eval_config.json").read_text())["variants"]

    report: Result = cli("report", "--run", run_name, "--eval", "support-bot", "--eval-root", str(root))
    assert report.exit_code == 0, report.output
    html: str = (run_dir / "report.html").read_text(encoding="utf-8")
    assert all(str(v) in html for v in configured)

    baseline: str = "run-20260101-000001"
    if run_name == baseline:
        return
    compared: Result = cli("compare", "--eval", "support-bot", "--eval-root", str(root),
                           "--run", run_name, "--baseline", baseline, "--json", "--no-gates")
    assert compared.exit_code == 0, compared.output
    document: Dict[str, Any] = json.loads(compared.stdout)
    assert document["candidate_run"] == run_name
    # Ids are the run's own record ids (model versions in runs written before variant keys).
    seen: set = {c["candidate_variant"] for c in document["comparisons"]}
    seen |= set(document["unmatched_variants"]["candidate"])
    assert seen and seen <= {r["variant_id"] for r in records(run_dir)}


def test_old_external_scaffold_with_model_variant_still_runs(tmp_path: Path) -> None:
    """SC5 / FR-7: an external eval scaffolded before this change (``variants:
    ["claude_haiku"]`` naming an agents.json agent) still runs; the variant is now a label
    and records carry ``model_version: null``."""
    root: Path = tmp_path / "evals"
    created: Result = cli("create", "--eval", "old-ext", "--type", "external", "--eval-root", str(root))
    assert created.exit_code == 0, created.output
    eval_dir: Path = root / "old-ext"
    generate_agents_config(root, "old-ext")  # the pre-change agents.json (with agent entries)
    config_path: Path = eval_dir / "config" / "eval_config.json"
    config: Dict[str, Any] = json.loads(config_path.read_text())
    config["variants"] = ["claude_haiku"]
    config["test_subjects"][0]["judges"] = [{"name": "has_output", "type": "contains",
                                              "config": {"values": ["SUT response"]}}]
    config_path.write_text(json.dumps(config))

    result: Result = cli("run", "--eval", "old-ext", "--eval-root", str(root))
    assert result.exit_code == 0, result.output
    (run_dir,) = [p for p in (eval_dir / "runs").iterdir() if p.is_dir()]
    raw: List[Dict[str, Any]] = records(run_dir)
    assert len(raw) == 2
    assert all(r["variant_id"] == "claude_haiku" and r["model_version"] is None for r in raw)
    assert all(r["test_subject"] == "sut-script" and r["error"] is None for r in raw)
    assert means(stats_of(run_dir), "has_output") == {"claude_haiku": 1.0}


def test_new_external_scaffold_runs_with_label_variant(tmp_path: Path) -> None:
    """FR-7: ``oneshot create --type external`` then ``oneshot run`` succeeds with the
    scaffold's label variant (judge swapped for a model-free scorer), exit 0."""
    root: Path = tmp_path / "evals"
    assert cli("create", "--eval", "new-ext", "--type", "external", "--eval-root", str(root)).exit_code == 0
    eval_dir: Path = root / "new-ext"
    config_path: Path = eval_dir / "config" / "eval_config.json"
    config: Dict[str, Any] = json.loads(config_path.read_text())
    assert config["variants"] == ["baseline"]
    config["test_subjects"][0]["judges"] = [{"name": "has_output", "type": "contains",
                                              "config": {"values": ["SUT response"]}}]
    config_path.write_text(json.dumps(config))

    result: Result = cli("run", "--eval", "new-ext", "--eval-root", str(root))
    assert result.exit_code == 0, result.output
    (run_dir,) = [p for p in (eval_dir / "runs").iterdir() if p.is_dir()]
    assert {(r["variant_id"], r["model_version"]) for r in records(run_dir)} == {("baseline", None)}


# --------------------------------------------------------------------------- redaction


def test_variants_snapshot_records_configured_values_never_secrets(
    eval_builder: Any, http_capture: List[Dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """FR-5 / security: ``variants.json`` records configured values (``{{API_TOKEN}}`` stays a
    placeholder), never an environment secret, and the run log masks header values. Also
    covers an http run whose variants hit their own endpoints through the CLI."""
    secret: str = "tok-live-0123456789"
    monkeypatch.setenv("API_TOKEN", secret)
    config: Dict[str, Any] = {"endpoint": "http://sut.local/v1",
                              "headers": {"Authorization": "Bearer {{API_TOKEN}}"}}
    fixture: Any = external_eval(eval_builder, "http", config, [
        "v1",
        {"id": "v2", "set": {"config.endpoint": "http://sut.local/v2",
                             "config.headers.X-Canary": "{{CANARY_TOKEN}}"}},
    ])
    result: Result = run(fixture)
    assert result.exit_code == 0, result.output
    run_dir: Path = latest_run(fixture)

    text: str = (run_dir / ".config" / "variants.json").read_text(encoding="utf-8")
    assert secret not in text
    snapshot: Dict[str, Any] = json.loads(text)
    v2: Dict[str, Any] = snapshot["variants"][1]
    assert v2["set"] == {"config.endpoint": "http://sut.local/v2",
                         "config.headers.X-Canary": "{{CANARY_TOKEN}}"}
    assert v2["resolved"]["config"]["headers"] == {
        "Authorization": "Bearer {{API_TOKEN}}", "X-Canary": "{{CANARY_TOKEN}}"}
    for artifact in run_dir.rglob("*"):
        if artifact.is_file():
            assert secret not in artifact.read_text(encoding="utf-8", errors="ignore"), artifact

    run_log: str = (run_dir / "run.log").read_text(encoding="utf-8")
    assert "config.headers.X-Canary=***" in run_log
    assert "{{CANARY_TOKEN}}" not in run_log

    urls: Dict[str, set] = {}
    for request in http_capture:
        urls.setdefault(request["json"]["metadata"]["variant_id"], set()).add(request["url"])
    assert urls == {"v1": {"http://sut.local/v1"}, "v2": {"http://sut.local/v2"}}
    assert {r["processor_output"] for r in records(run_dir) if r["variant_id"] == "v2"} == {"from /v2"}


def test_local_snapshot_omits_provider_auth(eval_builder: Any, fake_llm: Any) -> None:
    """FR-5 / security: a local model's ``provider_auth`` (here a literal key) never reaches
    ``variants.json``."""
    fixture: Any = local_eval(eval_builder, [
        "m-a", {"id": "hot", "model": "m-a", "set": {"model_parameters.temperature": 0.9}}])
    assert run(fixture).exit_code == 0
    text: str = (latest_run(fixture) / ".config" / "variants.json").read_text(encoding="utf-8")
    assert "provider_auth" not in text and "sk-ant-acceptance-secret" not in text


# --------------------------------------------------------------------------- config_hash


def test_config_hash_changes_with_an_override_and_only_then(eval_builder: Any, fake_llm: Any) -> None:
    """FR-5: ``config_hash`` covers ``variants.json``: the same config hashes the same across
    runs, and changing one override value changes the hash."""
    variants: List[Any] = ["m-a", {"id": "hot", "model": "m-a", "set": {"model_parameters.temperature": 0.9}}]
    fixture: Any = local_eval(eval_builder, variants)

    def manifest_hash() -> str:
        result: Result = run(fixture)
        assert result.exit_code == 0, result.output
        return str(json.loads((latest_run(fixture) / "manifest.json").read_text())["config_hash"])

    first: str = manifest_hash()
    assert manifest_hash() == first
    set_config(fixture, variants=["m-a", {"id": "hot", "model": "m-a",
                                           "set": {"model_parameters.temperature": 1.0}}])
    assert manifest_hash() != first


# --------------------------------------------------------------------------- gates / reference


def test_gates_and_reference_variant_address_inline_ids(eval_builder: Any, fake_llm: Any) -> None:
    """FR-5 / FR-2: ``stats.reference_variant`` and gate rules name inline variants by id;
    a gate on an inline variant passes or fails (exit 3) on that variant's scores, and an
    unknown id is rejected before any call (exit 1)."""
    fake_llm.output_fn = answer_by_arm
    variants: List[Any] = [
        "m-a",
        {"id": "a-hot", "model": "m-a", "set": {"model_parameters.temperature": 0.9}},
        {"id": "a-v1", "model": "m-a", "set": {"prompt": "default:v1"}},
    ]
    passing: Dict[str, Any] = {"rules": [{"judge": "exact", "variant": "a-v1", "min_mean": 0.9}]}
    fixture: Any = local_eval(eval_builder, variants, extra={
        "stats": {"bootstrap_samples": 200, "permutation_samples": 500, "reference_variant": "a-v1"},
        "gates": passing,
    })
    ok: Result = run(fixture)
    assert ok.exit_code == 0, ok.output
    stats: RunStats = stats_of(latest_run(fixture))
    assert {c.baseline_variant for c in stats.comparisons} == {"a-v1"}
    assert {c.candidate_variant for c in stats.comparisons} == {"m-a", "a-hot"}
    gates: GateReport = GateReport.model_validate_json((latest_run(fixture) / "gates.json").read_text())
    assert [(g.variant_id, g.status) for g in gates.results] == [("a-v1", "pass")]

    set_config(fixture, gates={"rules": [{"judge": "exact", "variant": "a-hot", "min_mean": 0.9}]})
    failing: Result = run(fixture)
    assert failing.exit_code == 3, failing.output
    gates = GateReport.model_validate_json((latest_run(fixture) / "gates.json").read_text())
    assert [(g.variant_id, g.status) for g in gates.results] == [("a-hot", "fail")]

    calls: int = len(fake_llm.model_defs)
    set_config(fixture, gates={"rules": [{"judge": "exact", "variant": "a-hott", "min_mean": 0.9}]})
    unknown: Result = run(fixture)
    assert unknown.exit_code == 1, unknown.output
    assert "a-hott" in flat(unknown.output)
    set_config(fixture, gates=passing, stats={"reference_variant": "a-v2"})
    bad_reference: Result = run(fixture)
    assert bad_reference.exit_code == 1, bad_reference.output
    assert "a-v2" in flat(bad_reference.output)
    assert len(fake_llm.model_defs) == calls

    # --fail-under applies to every variant, inline ids included.
    set_config(fixture, gates=None, stats={"reference_variant": "a-v1"})
    under: Result = run(fixture, "--fail-under", "exact=0.9")
    assert under.exit_code == 3, under.output
    gates = GateReport.model_validate_json((latest_run(fixture) / "gates.json").read_text())
    assert {(g.variant_id, g.status) for g in gates.results} == {
        ("m-a", "fail"), ("a-hot", "fail"), ("a-v1", "pass")}


# --------------------------------------------------------------------------- --scenarios, trials


def test_scenarios_filter_with_inline_variants(eval_builder: Any, fake_llm: Any) -> None:
    """FR-4: ``--scenarios`` selects the same scenarios for every inline variant."""
    fixture: Any = local_eval(eval_builder, [
        "m-a", {"id": "hot", "model": "m-a", "set": {"model_parameters.temperature": 0.9}}])
    result: Result = run(fixture, "--scenarios", "2-3")
    assert result.exit_code == 0, result.output
    run_dir: Path = latest_run(fixture)
    assert sorted((r["variant_id"], r["scenario_id"]) for r in records(run_dir)) == [
        ("hot", "s1"), ("hot", "s2"), ("m-a", "s1"), ("m-a", "s2"),
    ]
    manifest: Dict[str, Any] = json.loads((run_dir / "manifest.json").read_text())
    assert (manifest["scenario_filter"], manifest["scenario_count"], manifest["variant_count"]) == ("2-3", 2, 2)


def test_trials_with_inline_variants(eval_builder: Any, fake_llm: Any) -> None:
    """FR-4: ``execution.trials`` runs every (scenario, inline variant) pair N times and the
    statistics aggregate per variant id."""
    fake_llm.output_fn = answer_by_arm
    fixture: Any = local_eval(
        eval_builder,
        ["m-a", {"id": "hot", "model": "m-a", "set": {"model_parameters.temperature": 0.9}}],
        execution={"trials": 3},
    )
    result: Result = run(fixture)
    assert result.exit_code == 0, result.output
    run_dir: Path = latest_run(fixture)
    raw: List[Dict[str, Any]] = records(run_dir)
    assert len(raw) == 2 * N_SCENARIOS * 3
    assert {r["trial"] for r in raw} == {0, 1, 2}
    stats: RunStats = stats_of(run_dir)
    assert stats.trials == 3
    hot = next(j for j in stats.judges if j.judge_id == "exact" and j.variant_id == "hot")
    assert (hot.n_records, hot.n_scenarios, hot.mean) == (3 * N_SCENARIOS, N_SCENARIOS, 0.5)
