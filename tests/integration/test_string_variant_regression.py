"""Regression guard: string variants execute exactly as before variant-overrides.

Written before any variant-overrides execution change (P1 task 1) and expected to pass
unchanged after P2. It pins, for string-only ``variants`` configs:

- external ``script``: the request payload each subprocess receives (``request.json``);
- external ``http``: the method, URL, headers and JSON body of every request
  (``httpx.MockTransport``);
- local: the ``ModelDefinition`` handed to the provider and the rendered prompt of every
  call (``ProviderFactory`` patched, the only mock);
- the ``results_raw.jsonl`` records of each run, minus timestamps and timings.

The one field deliberately not pinned for external runs is ``model_version``: ADR-3 makes
external variants labels without a model, so it becomes ``null`` in P2 (release-noted).
"""

import json
import logging
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional
from unittest.mock import MagicMock, patch

import httpx
import pytest

from gavel_ai.core.contexts import LocalFileSystemEvalContext, LocalRunContext
from gavel_ai.core.steps.scenario_processor import ScenarioProcessorStep

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

LOGGER: logging.Logger = logging.getLogger("test_string_variant_regression")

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
    {"id": "s1", "input": {"text": "alpha"}, "expected_behavior": "A", "metadata": {"lang": "en"}},
    {"id": "s2", "input": "plain beta", "expected_behavior": "B"},
]

# Record fields that vary between runs and are not part of the contract pinned here.
VOLATILE_RECORD_FIELDS: frozenset = frozenset({"timestamp", "timing_ms"})
VOLATILE_METADATA_KEYS: frozenset = frozenset({"total_latency_ms", "latency_ms", "duration_ms"})

CAPTURE_SCRIPT: str = '''
import json
import sys
from pathlib import Path

request = json.loads(Path("request.json").read_text(encoding="utf-8"))
with open(CAPTURE, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(request, sort_keys=True) + "\\n")
variant = request.get("metadata", {}).get("variant_id")
Path("response.json").write_text(
    json.dumps({"status": "ok", "result": {"output": f"out-{request['scenario_id']}-{variant}"},
                "metadata": {}, "trace_id": request.get("trace_id")}),
    encoding="utf-8",
)
'''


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
    return LocalRunContext(eval_ctx, base_dir=root / "runs", run_id="run-regression", snapshot=False)


def _normalized_records(run_ctx: LocalRunContext, drop: frozenset = frozenset()) -> List[Dict[str, Any]]:
    """results_raw.jsonl as dicts, minus volatile fields, sorted by (variant, scenario, trial)."""
    path: Path = run_ctx.run_dir / "results_raw.jsonl"
    records: List[Dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record: Dict[str, Any] = json.loads(line)
        for key in VOLATILE_RECORD_FIELDS | drop:
            record.pop(key, None)
        metadata: Dict[str, Any] = record.get("metadata") or {}
        record["metadata"] = {k: v for k, v in metadata.items() if k not in VOLATILE_METADATA_KEYS}
        records.append(record)
    return sorted(records, key=lambda r: (r["variant_id"], r["scenario_id"], r["trial"]))


# ----------------------------------------------------------------------------- script


def _script_payload(scenario: Dict[str, Any], config: Dict[str, Any], variant: str) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "scenario_id": scenario["id"],
        "scenario_input": scenario["input"],
        "rendered_prompt": str(scenario["input"]),
        "custom_config": config,
        "metadata": {**(scenario.get("metadata") or {}), "variant_id": variant},
    }
    return payload


async def test_external_script_string_variants_unchanged(tmp_path: Path) -> None:
    capture: Path = tmp_path / "captured.jsonl"
    script: Path = tmp_path / "capture_sut.py"
    script.write_text(f"CAPTURE = {str(capture)!r}\n{CAPTURE_SCRIPT}", encoding="utf-8")
    config: Dict[str, Any] = {
        "command": [sys.executable, str(script)],
        "request_filename": "request.json",
        "response_filename": "response.json",
    }
    run_ctx: LocalRunContext = _write_eval(
        tmp_path,
        "script-eval",
        {
            "test_subject_type": "external",
            "test_subjects": [
                {"system_id": "sut", "protocol": "script", "config": config, "judges": []}
            ],
            "variants": ["model-a", "model-b"],
        },
        {"_models": {"model-a": MODEL_A, "model-b": MODEL_B}},
    )

    await ScenarioProcessorStep(LOGGER).execute(run_ctx)

    captured: List[Dict[str, Any]] = sorted(
        (json.loads(line) for line in capture.read_text(encoding="utf-8").splitlines()),
        key=lambda p: (p["metadata"]["variant_id"], p["scenario_id"]),
    )
    expected_payloads: List[Dict[str, Any]] = [
        _script_payload(scenario, config, variant)
        for variant in ("model-a", "model-b")
        for scenario in SCENARIOS
    ]
    assert captured == expected_payloads

    records: List[Dict[str, Any]] = _normalized_records(run_ctx, drop=frozenset({"model_version"}))
    assert [(r["variant_id"], r["scenario_id"]) for r in records] == [
        ("model-a", "s1"), ("model-a", "s2"), ("model-b", "s1"), ("model-b", "s2"),
    ]
    for record in records:
        assert record["test_subject"] == "sut"
        assert record["trial"] == 0
        assert record["error"] is None
        assert record["processor_output"] == f"out-{record['scenario_id']}-{record['variant_id']}"
        assert record["tokens_prompt"] == 0
        assert record["tokens_completion"] == 0
        assert record["metadata"] == {"input_count": 1, "trace_id": "", "returncode": 0}
    assert run_ctx.model_variant == "model-a, model-b"
    assert run_ctx.test_subject == "sut"


# ----------------------------------------------------------------------------- http


@pytest.fixture
def http_capture(monkeypatch: pytest.MonkeyPatch) -> Iterator[List[Dict[str, Any]]]:
    """Route every httpx.AsyncClient through a MockTransport that records requests."""
    captured: List[Dict[str, Any]] = []
    ignored_headers: frozenset = frozenset(
        {"host", "accept", "accept-encoding", "connection", "user-agent", "content-length"}
    )

    def handler(request: httpx.Request) -> httpx.Response:
        body: Dict[str, Any] = json.loads(request.content.decode("utf-8"))
        captured.append(
            {
                "method": request.method,
                "url": str(request.url),
                "headers": {
                    k: v for k, v in request.headers.items() if k.lower() not in ignored_headers
                },
                "json": body,
            }
        )
        variant: str = body["metadata"]["variant_id"]
        return httpx.Response(
            200,
            json={"status": "ok", "result": {"output": f"out-{body['scenario_id']}-{variant}"}},
        )

    transport: httpx.MockTransport = httpx.MockTransport(handler)
    real_client: Callable[..., httpx.AsyncClient] = httpx.AsyncClient

    def client_factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client_factory)
    yield captured


async def test_external_http_string_variants_unchanged(
    tmp_path: Path, http_capture: List[Dict[str, Any]]
) -> None:
    config: Dict[str, Any] = {
        "endpoint": "http://sut.local/run",
        "method": "POST",
        "headers": {"X-Team": "evals"},
        "auth": {"bearer_token": "tok-123"},
    }
    run_ctx: LocalRunContext = _write_eval(
        tmp_path,
        "http-eval",
        {
            "test_subject_type": "external",
            "test_subjects": [
                {"system_id": "sut-http", "protocol": "http", "config": config, "judges": []}
            ],
            "variants": ["model-a", "model-b"],
        },
        {"_models": {"model-a": MODEL_A, "model-b": MODEL_B}},
    )

    await ScenarioProcessorStep(LOGGER).execute(run_ctx)

    captured: List[Dict[str, Any]] = sorted(
        http_capture, key=lambda c: (c["json"]["metadata"]["variant_id"], c["json"]["scenario_id"])
    )
    expected: List[Dict[str, Any]] = [
        {
            "method": "POST",
            "url": "http://sut.local/run",
            "headers": {
                "x-team": "evals",
                "authorization": "Bearer tok-123",
                "content-type": "application/json",
            },
            "json": _script_payload(scenario, config, variant),
        }
        for variant in ("model-a", "model-b")
        for scenario in SCENARIOS
    ]
    assert captured == expected

    records: List[Dict[str, Any]] = _normalized_records(run_ctx, drop=frozenset({"model_version"}))
    assert [(r["variant_id"], r["scenario_id"]) for r in records] == [
        ("model-a", "s1"), ("model-a", "s2"), ("model-b", "s1"), ("model-b", "s2"),
    ]
    for record in records:
        assert record["test_subject"] == "sut-http"
        assert record["trial"] == 0
        assert record["error"] is None
        assert record["processor_output"] == f"out-{record['scenario_id']}-{record['variant_id']}"
        assert record["metadata"] == {
            "input_count": 1,
            "endpoints": ["http://sut.local/run"],
            "trace_id": "",
            "status_code": 200,
        }
    assert run_ctx.model_variant == "model-a, model-b"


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
        result.output = f"answer to {prompt}"
        result.metadata = {"latency_ms": 10, "tokens": {"prompt": 5, "completion": 2}}
        return result


async def test_local_string_variants_unchanged(tmp_path: Path) -> None:
    agents: Dict[str, Any] = {
        "_models": {"model-a": MODEL_A, "model-b": MODEL_B},
        "agent-b-hot": {
            "model_id": "model-b",
            "prompt": "assistant:v1",
            "model_parameters": {"temperature": 1.1, "seed": 7},
        },
    }
    run_ctx: LocalRunContext = _write_eval(
        tmp_path,
        "local-eval",
        {
            "test_subject_type": "local",
            "test_subjects": [{"prompt_name": "assistant", "judges": []}],
            "variants": ["model-a", "agent-b-hot"],
            "execution": {"trials": 2},
        },
        agents,
        prompts={"assistant": 'v1 = "old {{input}}"\nv2 = "Q: {{text}}{{input}} [{{lang}}]"\n'},
    )
    # Dict scenarios with metadata: "latest" must pick v2 and fill fields from both.
    (tmp_path / "local-eval" / "data" / "scenarios.json").write_text(
        json.dumps(
            [
                {"id": "s1", "input": {"text": "alpha", "input": ""}, "metadata": {"lang": "en"}},
                {"id": "s2", "input": {"text": "beta", "input": "!"}, "metadata": {"lang": "fr"}},
            ]
        )
    )
    llm: CapturingLLM = CapturingLLM()
    with patch("gavel_ai.processors.prompt_processor.ProviderFactory", return_value=llm):
        await ScenarioProcessorStep(LOGGER).execute(run_ctx)

    model_a: Dict[str, Any] = dict(MODEL_A)
    model_b_hot: Dict[str, Any] = {
        **MODEL_B,
        "model_parameters": {"temperature": 1.1, "seed": 7},
    }
    expected_calls: List[Dict[str, Any]] = [
        {"model_def": model, "prompt": prompt}
        for model in (model_a, model_b_hot)
        for _trial in range(2)
        for prompt in ("Q: alpha [en]", "Q: beta! [fr]")
    ]
    assert sorted(llm.calls, key=json.dumps) == sorted(expected_calls, key=json.dumps)

    records: List[Dict[str, Any]] = _normalized_records(run_ctx)
    assert [(r["variant_id"], r["scenario_id"], r["trial"]) for r in records] == [
        ("agent-b-hot", "s1", 0), ("agent-b-hot", "s1", 1),
        ("agent-b-hot", "s2", 0), ("agent-b-hot", "s2", 1),
        ("model-a", "s1", 0), ("model-a", "s1", 1),
        ("model-a", "s2", 0), ("model-a", "s2", 1),
    ]
    for record in records:
        if record["variant_id"] == "model-a":
            assert record["test_subject"] == "assistant"
            assert record["model_version"] == "claude-a-1"
        else:
            # An agent variant's record label is the agent's prompt field, as before.
            assert record["test_subject"] == "assistant:v1"
            assert record["model_version"] == "gpt-b-1"
        assert record["error"] is None
        assert record["tokens_prompt"] == 5
        assert record["tokens_completion"] == 2
        assert record["metadata"] == {
            "total_tokens": 0,
            "input_count": 1,
            "tokens": {"prompt": 5, "completion": 2},
        }
        prompt: str = "Q: alpha [en]" if record["scenario_id"] == "s1" else "Q: beta! [fr]"
        assert record["processor_output"] == f"answer to {prompt}"
    assert run_ctx.model_variant == "model-a, agent-b-hot"
    assert run_ctx.test_subject == "assistant"
