"""Per-variant execution of inline variants (variant-overrides P2).

Each resolved variant runs with its own configuration:

- local: the variant's model definition (model, merged parameters) and prompt ref, with the
  prompt rendered and placeholder-validated once per distinct ref;
- external script: inputs built from the variant's config, ``config.env`` merged over the
  parent environment and ``config.timeout`` bounding the subprocess;
- external http: requests sent to the variant's endpoint, ``custom_config`` the variant's
  resolved config;
- external variants are labels: no ``_models`` entry, ``model_version`` null;
- the conversational step rejects inline variants.

Real tmp eval dirs and contexts; only ``ProviderFactory`` is patched, external subjects are
real fixture scripts and ``httpx.MockTransport``.
"""

import json
import logging
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional
from unittest.mock import MagicMock, patch

import httpx
import pytest

from gavel_ai.core.contexts import LocalFileSystemEvalContext, LocalRunContext
from gavel_ai.core.exceptions import ConfigError
from gavel_ai.core.steps import ConversationalProcessingStep
from gavel_ai.core.steps.scenario_processor import ScenarioProcessorStep
from gavel_ai.core.steps.validator import ValidatorStep

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

LOGGER: logging.Logger = logging.getLogger("test_variant_overrides_execution")
FIXTURES: Path = Path(__file__).parent.parent / "fixtures" / "scripts"

MODEL_A: Dict[str, Any] = {
    "model_provider": "anthropic",
    "model_family": "claude",
    "model_version": "claude-a-1",
    "model_parameters": {"temperature": 0.2, "max_tokens": 64},
    "provider_auth": {"api_key": "sk-test"},
}
MODEL_B: Dict[str, Any] = {
    "model_provider": "openai",
    "model_family": "gpt",
    "model_version": "gpt-b-1",
    "model_parameters": {"temperature": 0.7},
    "provider_auth": {"api_key": "sk-test-b"},
}
SCENARIOS: List[Dict[str, Any]] = [
    {"id": "s1", "input": "alpha", "expected_behavior": "A"},
    {"id": "s2", "input": "beta", "expected_behavior": "B"},
]
PROMPTS: Dict[str, str] = {
    "assistant": 'v1 = "v1: {{input}}"\nv2 = "v2: {{input}}"\n',
    "other": 'v1 = "other: {{input}}"\n',
}


def _write_eval(
    root: Path,
    name: str,
    eval_config: Dict[str, Any],
    agents: Dict[str, Any],
    prompts: Optional[Dict[str, str]] = None,
) -> LocalRunContext:
    config_dir: Path = root / name / "config"
    data_dir: Path = root / name / "data"
    (config_dir / "prompts").mkdir(parents=True)
    data_dir.mkdir(parents=True)
    base: Dict[str, Any] = {
        "eval_name": name,
        "eval_type": "oneshot",
        "scenarios": {"source": "file.local", "name": "scenarios.json"},
        "async": {"num_workers": 1},
    }
    (config_dir / "eval_config.json").write_text(json.dumps({**base, **eval_config}))
    (config_dir / "agents.json").write_text(json.dumps(agents))
    for prompt_name, text in (prompts or {}).items():
        (config_dir / "prompts" / f"{prompt_name}.toml").write_text(text)
    (data_dir / "scenarios.json").write_text(json.dumps(SCENARIOS))
    eval_ctx: LocalFileSystemEvalContext = LocalFileSystemEvalContext(name, eval_root=root)
    return LocalRunContext(eval_ctx, base_dir=root / "runs", run_id="run-variants", snapshot=False)


def _records(run_ctx: LocalRunContext) -> List[Dict[str, Any]]:
    lines: List[str] = (run_ctx.run_dir / "results_raw.jsonl").read_text().splitlines()
    records: List[Dict[str, Any]] = [json.loads(line) for line in lines if line.strip()]
    return sorted(records, key=lambda r: (r["variant_id"], r["scenario_id"], r["trial"]))


def _external(
    protocol: str, config: Dict[str, Any], variants: List[Any], **extra: Any
) -> Dict[str, Any]:
    return {
        "test_subject_type": "external",
        "test_subjects": [{"system_id": "sut", "protocol": protocol, "config": config, "judges": []}],
        "variants": variants,
        **extra,
    }


# ----------------------------------------------------------------------------- local


class CapturingLLM:
    """Stand-in for ProviderFactory: records model definitions and prompts."""

    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []

    def create_agent(self, model_def: Any, *args: Any, **kwargs: Any) -> Any:
        agent: MagicMock = MagicMock()
        agent.model_def = model_def
        return agent

    async def call_agent(self, agent: Any, prompt: str, **kwargs: Any) -> Any:
        self.calls.append({"model_def": agent.model_def.model_dump(), "prompt": prompt})
        result: MagicMock = MagicMock()
        result.output = f"{agent.model_def.model_version} answered {prompt}"
        result.metadata = {"latency_ms": 1, "tokens": {"prompt": 1, "completion": 1}}
        return result


async def test_local_variants_override_model_temperature_and_prompt(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    run_ctx: LocalRunContext = _write_eval(
        tmp_path,
        "local-eval",
        {
            "test_subject_type": "local",
            "test_subjects": [{"prompt_name": "assistant", "judges": []}],
            "variants": [
                "model-a",
                {"id": "a-hot", "model": "model-a", "set": {"model_parameters.temperature": 0.9}},
                {"id": "b-v1", "model": "model-a", "set": {"model": "model-b", "prompt": "assistant:v1"}},
                {"id": "a-v1", "model": "model-a", "set": {"prompt": "assistant:v1"}},
            ],
        },
        {"_models": {"model-a": MODEL_A, "model-b": MODEL_B}},
        prompts=PROMPTS,
    )
    llm: CapturingLLM = CapturingLLM()
    caplog.set_level(logging.INFO, logger=LOGGER.name)
    with patch("gavel_ai.processors.prompt_processor.ProviderFactory", return_value=llm):
        await ScenarioProcessorStep(LOGGER).execute(run_ctx)

    expected: Dict[str, Dict[str, Any]] = {
        "model-a": {"params": MODEL_A["model_parameters"], "version": "claude-a-1", "prompt": "v2"},
        "a-hot": {
            "params": {"temperature": 0.9, "max_tokens": 64},
            "version": "claude-a-1",
            "prompt": "v2",
        },
        "b-v1": {"params": MODEL_B["model_parameters"], "version": "gpt-b-1", "prompt": "v1"},
        "a-v1": {"params": MODEL_A["model_parameters"], "version": "claude-a-1", "prompt": "v1"},
    }
    records: List[Dict[str, Any]] = _records(run_ctx)
    assert len(records) == 8
    for record in records:
        arm: Dict[str, Any] = expected[record["variant_id"]]
        prompt: str = f"{arm['prompt']}: {'alpha' if record['scenario_id'] == 's1' else 'beta'}"
        assert record["model_version"] == arm["version"]
        assert record["processor_output"] == f"{arm['version']} answered {prompt}"
        assert record["error"] is None
        # Inline prompt overrides label records with the prompt they run.
        assert record["test_subject"] == (
            "assistant:v1" if record["variant_id"] in ("b-v1", "a-v1") else "assistant"
        )

    # The provider got each variant's model settings and rendered prompt.
    calls: List[tuple] = sorted(
        (c["model_def"]["model_version"], json.dumps(c["model_def"]["model_parameters"],
                                                     sort_keys=True), c["prompt"])
        for c in llm.calls
    )
    expected_calls: List[tuple] = sorted(
        (arm["version"], json.dumps(arm["params"], sort_keys=True), f"{arm['prompt']}: {text}")
        for arm in expected.values()
        for text in ("alpha", "beta")
    )
    assert calls == expected_calls

    # Rendered once per distinct prompt ref (latest, v1), not once per variant.
    loads: List[str] = [r.getMessage() for r in caplog.records if "Loading prompt template" in r.getMessage()]
    assert loads == ["Loading prompt template: assistant:latest", "Loading prompt template: assistant:v1"]
    # One INFO line per variant describing it.
    messages: List[str] = [r.getMessage() for r in caplog.records]
    assert "variant model-a: model model-a" in messages
    assert "variant a-hot: model model-a + model_parameters.temperature=0.9" in messages
    assert run_ctx.model_variant == "model-a, a-hot, b-v1, a-v1"
    assert run_ctx.test_subject == "assistant"


async def test_every_prompt_ref_is_validated_before_any_call(tmp_path: Path) -> None:
    run_ctx: LocalRunContext = _write_eval(
        tmp_path,
        "local-bad-prompt",
        {
            "test_subject_type": "local",
            "test_subjects": [{"prompt_name": "assistant", "judges": []}],
            "variants": ["model-a", {"id": "x", "model": "model-a", "set": {"prompt": "broken"}}],
        },
        {"_models": {"model-a": MODEL_A}},
        prompts={**PROMPTS, "broken": 'v1 = "needs {{missing_field}}"\n'},
    )
    llm: CapturingLLM = CapturingLLM()
    with patch("gavel_ai.processors.prompt_processor.ProviderFactory", return_value=llm):
        with pytest.raises(ConfigError, match=r"'broken:latest' references placeholder\(s\) \['missing_field'\]"):
            await ScenarioProcessorStep(LOGGER).execute(run_ctx)
    assert llm.calls == []


# ----------------------------------------------------------------------------- script


async def test_script_variants_each_get_their_own_env(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ENGINE", "parent")
    config: Dict[str, Any] = {
        "command": [sys.executable, str(FIXTURES / "env_echo.py")],
        "env": {"ENGINE": "base"},
    }
    run_ctx: LocalRunContext = _write_eval(
        tmp_path,
        "script-env",
        _external(
            "script",
            config,
            [
                "baseline",
                {"id": "whisper", "set": {"config.env.ENGINE": "whisper"}},
                {"id": "parakeet", "set": {"config.env.ENGINE": "parakeet"}},
            ],
        ),
        {},
    )
    caplog.set_level(logging.INFO, logger=LOGGER.name)

    await ScenarioProcessorStep(LOGGER).execute(run_ctx)

    outputs: Dict[str, set] = {}
    for record in _records(run_ctx):
        assert record["error"] is None, record["error"]
        assert record["model_version"] is None
        assert record["test_subject"] == "sut"
        assert record["metadata"]["result_fields"]["variant_id"] == record["variant_id"]
        outputs.setdefault(record["variant_id"], set()).add(record["processor_output"])
    assert outputs == {"baseline": {"base"}, "whisper": {"whisper"}, "parakeet": {"parakeet"}}

    # Env values are masked in the per-variant log line.
    messages: List[str] = [r.getMessage() for r in caplog.records]
    assert "variant whisper: base config + config.env.ENGINE=***" in messages
    assert not any("parakeet" in m and "ENGINE" in m and "***" not in m for m in messages)


async def test_script_timeout_terminates_slow_script(tmp_path: Path) -> None:
    run_ctx: LocalRunContext = _write_eval(
        tmp_path,
        "script-timeout",
        _external(
            "script",
            {"command": [sys.executable, str(FIXTURES / "timeout.py")], "timeout": 1},
            [
                "base-timeout",
                {
                    "id": "fast-ok",
                    "set": {
                        "config.command": [sys.executable, str(FIXTURES / "success.py")],
                        "config.timeout": 30,
                    },
                },
            ],
            error_policy={"exit_on_error": False},
        ),
        {},
    )
    # abort_on_exec_failure defaults True: make the failure a recorded error, not a halt.
    config_path: Path = tmp_path / "script-timeout" / "config" / "eval_config.json"
    data: Dict[str, Any] = json.loads(config_path.read_text())
    data["test_subjects"][0]["abort_on_exec_failure"] = False
    config_path.write_text(json.dumps(data))

    start: float = time.monotonic()
    await ScenarioProcessorStep(LOGGER).execute(run_ctx)
    elapsed: float = time.monotonic() - start

    # Two slow scenarios at a 1 s timeout; async.task_timeout_seconds (300) never applies.
    assert elapsed < 30
    for record in _records(run_ctx):
        if record["variant_id"] == "base-timeout":
            assert record["error"] is not None
            assert record["metadata"]["stderr"] == "Process timed out after 1s"
        else:
            assert record["error"] is None
            assert record["processor_output"] == "test_output"


async def test_label_variants_run_without_models(tmp_path: Path) -> None:
    """External variants are labels: no _models/agents entry, model_version null."""
    config: Dict[str, Any] = {"command": [sys.executable, str(FIXTURES / "success.py")]}
    run_ctx: LocalRunContext = _write_eval(
        tmp_path, "labels", _external("script", config, ["engine-a", "engine-b"]), {}
    )

    await ValidatorStep(LOGGER).execute(run_ctx)
    await ScenarioProcessorStep(LOGGER).execute(run_ctx)

    records: List[Dict[str, Any]] = _records(run_ctx)
    assert [(r["variant_id"], r["scenario_id"]) for r in records] == [
        ("engine-a", "s1"), ("engine-a", "s2"), ("engine-b", "s1"), ("engine-b", "s2"),
    ]
    assert all(r["model_version"] is None and r["error"] is None for r in records)
    assert run_ctx.model_variant == "engine-a, engine-b"


# ----------------------------------------------------------------------------- http


@pytest.fixture
def http_capture(monkeypatch: pytest.MonkeyPatch) -> Iterator[List[Dict[str, Any]]]:
    """Route every httpx.AsyncClient through a MockTransport that records requests."""
    captured: List[Dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body: Dict[str, Any] = json.loads(request.content.decode("utf-8"))
        captured.append(
            {"url": str(request.url), "headers": dict(request.headers), "json": body}
        )
        return httpx.Response(
            200, json={"status": "ok", "result": {"output": f"from {request.url.path}"}}
        )

    transport: httpx.MockTransport = httpx.MockTransport(handler)
    real_client: Callable[..., httpx.AsyncClient] = httpx.AsyncClient

    def client_factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client_factory)
    yield captured


async def test_http_variants_hit_their_own_endpoint(
    tmp_path: Path, http_capture: List[Dict[str, Any]]
) -> None:
    config: Dict[str, Any] = {"endpoint": "http://sut.local/v1", "headers": {"X-Team": "evals"}}
    run_ctx: LocalRunContext = _write_eval(
        tmp_path,
        "http-endpoints",
        _external(
            "http",
            config,
            [
                "v1",
                {
                    "id": "v2",
                    "set": {"config.endpoint": "http://sut.local/v2", "config.headers.X-Arm": "two"},
                },
            ],
        ),
        {},
    )

    await ScenarioProcessorStep(LOGGER).execute(run_ctx)

    by_variant: Dict[str, List[Dict[str, Any]]] = {}
    for request in http_capture:
        by_variant.setdefault(request["json"]["metadata"]["variant_id"], []).append(request)
    assert {r["url"] for r in by_variant["v1"]} == {"http://sut.local/v1"}
    assert {r["url"] for r in by_variant["v2"]} == {"http://sut.local/v2"}
    # custom_config is each variant's resolved config.
    assert all(r["json"]["custom_config"] == config for r in by_variant["v1"])
    assert all(
        r["json"]["custom_config"]
        == {"endpoint": "http://sut.local/v2", "headers": {"X-Team": "evals", "X-Arm": "two"}}
        for r in by_variant["v2"]
    )
    assert all("x-arm" not in r["headers"] for r in by_variant["v1"])
    assert all(r["headers"]["x-arm"] == "two" for r in by_variant["v2"])

    for record in _records(run_ctx):
        assert record["model_version"] is None
        assert record["processor_output"] == f"from /{record['variant_id']}"


# ----------------------------------------------------------------------------- conversational


async def test_conversational_step_rejects_inline_variants(tmp_path: Path) -> None:
    run_ctx: LocalRunContext = _write_eval(
        tmp_path,
        "conv",
        {
            "eval_type": "conversational",
            "workflow_type": "conversational",
            "test_subject_type": "local",
            "test_subjects": [{"prompt_name": "assistant", "judges": []}],
            "conversational": {"max_turns": 2, "turn_generator": {"model_id": "model-a"}},
            "variants": ["model-a", {"id": "hot", "model": "model-a", "set": {"model_parameters.temperature": 1.0}}],
        },
        {"_models": {"model-a": MODEL_A}},
        prompts=PROMPTS,
    )

    with pytest.raises(ConfigError) as info:
        await ConversationalProcessingStep(LOGGER).execute(run_ctx)
    assert str(info.value) == (
        'variants[1] "hot": inline variants are not supported in conversational evals - '
        "Use _models or agent keys as variants"
    )
