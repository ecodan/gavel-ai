"""Unit tests for inline variants: VariantSpec, variant_ids() and core/variants.py."""

import copy
import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import pytest
from pydantic import ValidationError

from gavel_ai.core.exceptions import ConfigError
from gavel_ai.core.variants import (
    ExternalVariant,
    LocalVariant,
    ResolvedVariant,
    VariantConfigError,
    build_variants_snapshot,
    describe_variant,
    resolve_variants,
    variant_ids_from_snapshot,
)
from gavel_ai.models.agents import ModelDefinition
from gavel_ai.models.config import EvalConfig, VariantSpec

pytestmark = pytest.mark.unit

MODELS: Dict[str, Dict[str, Any]] = {
    "claude": {
        "model_provider": "anthropic",
        "model_family": "claude",
        "model_version": "claude-1",
        "model_parameters": {"temperature": 0.2, "max_tokens": 100},
        "provider_auth": {"api_key": "{{ANTHROPIC_API_KEY}}"},
    },
    "gpt": {
        "model_provider": "openai",
        "model_family": "gpt",
        "model_version": "gpt-1",
        "model_parameters": {"temperature": 0.7},
        "provider_auth": {"api_key": "sk-literal"},
    },
}
AGENTS: Dict[str, Any] = {
    "_models": MODELS,
    "claude-standard": {
        "model_id": "claude",
        "prompt": "assistant:v1",
        "model_parameters": {"temperature": 0.5, "seed": 3},
    },
    "orphan": {"model_id": "missing", "prompt": "assistant:v1"},
}
PROMPTS: Set[str] = {"assistant:latest", "assistant:v1", "assistant:v2", "other:latest"}


def prompt_exists(ref: str) -> bool:
    return ref in PROMPTS


def local_config(variants: List[Any], **extra: Any) -> EvalConfig:
    return EvalConfig.model_validate(
        {
            "eval_type": "oneshot",
            "eval_name": "e",
            "test_subject_type": "local",
            "test_subjects": [{"prompt_name": "assistant", "judges": []}],
            "scenarios": {"source": "file.local", "name": "scenarios.json"},
            "variants": variants,
            **extra,
        }
    )


SCRIPT_CONFIG: Dict[str, Any] = {
    "command": ["python", "sut.py"],
    "env": {"ENGINE": "base", "MODE": "fast"},
}
HTTP_CONFIG: Dict[str, Any] = {
    "endpoint": "http://sut.local/run",
    "headers": {"X-Team": "evals"},
    "auth": {"bearer_token": "{{TOKEN}}"},
}


def external_config(variants: List[Any], protocol: str = "script") -> EvalConfig:
    config: Dict[str, Any] = SCRIPT_CONFIG if protocol == "script" else HTTP_CONFIG
    return EvalConfig.model_validate(
        {
            "eval_type": "oneshot",
            "eval_name": "e",
            "test_subject_type": "external",
            "test_subjects": [
                {"system_id": "sut", "protocol": protocol, "config": copy.deepcopy(config), "judges": []}
            ],
            "scenarios": {"source": "file.local", "name": "scenarios.json"},
            "variants": variants,
        }
    )


def problems_of(config: EvalConfig, agents: Optional[Dict[str, Any]] = None) -> List[str]:
    with pytest.raises(VariantConfigError) as info:
        resolve_variants(config, agents if agents is not None else AGENTS, prompt_exists)
    return info.value.problems


# --------------------------------------------------------------------------- task 2: schema


class TestVariantSpecSchema:
    def test_accepts_strings_and_inline_objects(self) -> None:
        config = local_config(
            ["claude", {"id": "hot", "agent": "claude-standard", "set": {"model_parameters.temperature": 0.9}}]
        )
        assert config.variant_ids() == ["claude", "hot"]
        inline = config.variants[1]
        assert isinstance(inline, VariantSpec)
        assert inline.overrides == {"model_parameters.temperature": 0.9}

    def test_set_defaults_to_empty(self) -> None:
        spec = VariantSpec.model_validate({"id": "a", "model": "claude"})
        assert spec.overrides == {}

    def test_dump_uses_set_alias_and_round_trips(self) -> None:
        config = local_config([{"id": "hot", "model": "claude", "set": {"prompt": "assistant:v2"}}])
        dumped: Dict[str, Any] = config.model_dump(mode="json")
        assert dumped["variants"][0]["set"] == {"prompt": "assistant:v2"}
        assert "overrides" not in dumped["variants"][0]
        assert EvalConfig.model_validate(dumped).variant_ids() == ["hot"]

    @pytest.mark.parametrize(
        "entry",
        [
            {"id": "a", "model": "claude", "sett": {}},  # typo of set
            {"id": "a", "overrides": {}, "model": "claude", "extra": 1},
            {"model": "claude"},  # id missing
            {"id": "", "model": "claude"},
            {"id": "has space", "model": "claude"},
            {"id": "-leading", "model": "claude"},
            {"id": "a/b", "model": "claude"},
        ],
    )
    def test_rejects_unknown_keys_and_bad_ids(self, entry: Dict[str, Any]) -> None:
        with pytest.raises(ValidationError):
            local_config([entry])

    @pytest.mark.parametrize("variant_id", ["a", "sonnet-t0.9", "v_2:x", "9lives"])
    def test_accepts_conservative_ids(self, variant_id: str) -> None:
        assert local_config([{"id": variant_id, "model": "claude"}]).variant_ids() == [variant_id]

    def test_string_variants_keep_existing_rules(self) -> None:
        # Existing model keys with "/" or "@" still work as string variants.
        assert local_config(["org/model@2024"]).variant_ids() == ["org/model@2024"]


# --------------------------------------------------------------------------- task 4: strings


def legacy_lookup(variant: str, prompt_name: str) -> Dict[str, Any]:
    """Today's ScenarioProcessorStep lookup (pre variant-overrides), for comparison."""
    models = AGENTS["_models"]
    if variant in models:
        model_data = models[variant]
        label = prompt_name
    else:
        agent = AGENTS[variant]
        model_id = agent["model_id"]
        model_data = {
            **models[model_id],
            "model_parameters": {
                **(models[model_id].get("model_parameters") or {}),
                **(agent.get("model_parameters") or {}),
            },
        }
        label = agent.get("prompt") or prompt_name
    return {
        "model_def": ModelDefinition.model_validate(model_data),
        "model_version": model_data.get("model_version"),
        "label": label,
    }


class TestStringResolution:
    @pytest.mark.parametrize("variant", ["claude", "gpt", "claude-standard"])
    def test_local_strings_match_legacy_lookup(self, variant: str) -> None:
        (resolved,) = resolve_variants(local_config([variant]), AGENTS, prompt_exists)
        legacy = legacy_lookup(variant, "assistant")
        assert isinstance(resolved, LocalVariant)
        assert resolved.id == variant
        assert resolved.model_def == legacy["model_def"]
        assert resolved.model_version == legacy["model_version"]
        assert resolved.label == legacy["label"]
        assert resolved.prompt_ref == "assistant:latest"

    def test_models_take_precedence_over_agents(self) -> None:
        agents = {**AGENTS, "claude": {"model_id": "gpt", "prompt": "x:v1"}}
        (resolved,) = resolve_variants(local_config(["claude"]), agents, prompt_exists)
        assert isinstance(resolved, LocalVariant)
        assert resolved.model_version == "claude-1"
        assert resolved.base_agent is None

    def test_agent_parameters_merge_over_model(self) -> None:
        (resolved,) = resolve_variants(local_config(["claude-standard"]), AGENTS, prompt_exists)
        assert isinstance(resolved, LocalVariant)
        assert resolved.model_def.model_parameters == {"temperature": 0.5, "max_tokens": 100, "seed": 3}
        assert resolved.model_key == "claude"
        assert resolved.base_agent == "claude-standard"

    def test_versioned_prompt_name_is_kept(self) -> None:
        config = local_config(["claude"])
        config.test_subjects[0].prompt_name = "assistant:v1"
        (resolved,) = resolve_variants(config, AGENTS, prompt_exists)
        assert isinstance(resolved, LocalVariant)
        assert resolved.prompt_ref == "assistant:v1"

    def test_two_string_variants_on_same_model_are_allowed(self) -> None:
        agents = {**AGENTS, "plain": {"model_id": "claude", "prompt": "assistant:v1"}}
        resolved = resolve_variants(local_config(["claude", "plain"]), agents, prompt_exists)
        assert [v.id for v in resolved] == ["claude", "plain"]

    @pytest.mark.parametrize(
        "variant, fragment",
        [
            ("nope", 'variants[0] "nope": not found in _models or agents'),
            ("orphan", "variants[0] \"orphan\": agent model_id 'missing' not found in _models"),
        ],
    )
    def test_unknown_string_variants(self, variant: str, fragment: str) -> None:
        assert problems_of(local_config([variant])) == [fragment]

    @pytest.mark.parametrize("protocol", ["script", "http"])
    def test_external_strings_are_labels(self, protocol: str) -> None:
        # Neither a _models nor an agent key, and no _models at all: still resolves.
        config = external_config(["whisper", "claude"], protocol)
        resolved = resolve_variants(config, {}, prompt_exists)
        assert [v.id for v in resolved] == ["whisper", "claude"]
        for variant in resolved:
            assert isinstance(variant, ExternalVariant)
            assert variant.label == "sut"
            assert variant.config == config.test_subjects[0].config
            assert variant.config is not config.test_subjects[0].config


# --------------------------------------------------------------------------- task 3/4: inline


class TestInlineLocal:
    def test_agent_base_with_parameter_override(self) -> None:
        config = local_config(
            [{"id": "hot", "agent": "claude-standard", "set": {"model_parameters.temperature": 0.9}}]
        )
        (resolved,) = resolve_variants(config, AGENTS, prompt_exists)
        assert isinstance(resolved, LocalVariant)
        # Precedence: model, then agent model_parameters, then set.
        assert resolved.model_def.model_parameters == {"temperature": 0.9, "max_tokens": 100, "seed": 3}
        assert resolved.label == "assistant:v1"
        assert resolved.model_version == "claude-1"

    def test_model_base_with_prompt_and_model_override(self) -> None:
        config = local_config(
            [{"id": "v2", "model": "claude", "set": {"prompt": "assistant:v2", "model": "gpt"}}]
        )
        (resolved,) = resolve_variants(config, AGENTS, prompt_exists)
        assert isinstance(resolved, LocalVariant)
        assert resolved.prompt_ref == "assistant:v2"
        assert resolved.model_key == "gpt"
        assert resolved.model_version == "gpt-1"
        assert resolved.model_def.model_parameters == {"temperature": 0.7}
        # An inline prompt override labels records with the prompt it runs, as configured.
        assert resolved.label == "assistant:v2"

    def test_model_override_keeps_agent_parameters(self) -> None:
        config = local_config([{"id": "x", "agent": "claude-standard", "set": {"model": "gpt"}}])
        (resolved,) = resolve_variants(config, AGENTS, prompt_exists)
        assert isinstance(resolved, LocalVariant)
        assert resolved.model_def.model_parameters == {"temperature": 0.5, "seed": 3}

    def test_prompt_override_label_wins_over_agent_prompt(self) -> None:
        config = local_config(
            [{"id": "x", "agent": "claude-standard", "set": {"prompt": "other"}}]
        )
        (resolved,) = resolve_variants(config, AGENTS, prompt_exists)
        assert isinstance(resolved, LocalVariant)
        assert resolved.label == "other"
        assert resolved.prompt_ref == "other:latest"

    def test_labels_without_prompt_override_are_unchanged(self) -> None:
        config = local_config(
            [
                "claude",
                "claude-standard",
                {"id": "hot", "model": "claude", "set": {"model_parameters.temperature": 1.0}},
            ]
        )
        labels: List[str] = [
            v.label for v in resolve_variants(config, AGENTS, prompt_exists)
        ]
        assert labels == ["assistant", "assistant:v1", "assistant"]

    @pytest.mark.parametrize(
        "name, value",
        [
            ("temperature", 0),
            ("temperature", 1.5),
            ("top_p", 0.9),
            ("presence_penalty", -0.5),
            ("frequency_penalty", 1),
            ("max_tokens", 256),
            ("seed", 0),
            ("timeout", 2.5),
            ("stop_sequences", ["END", "STOP"]),
            ("stop_sequences", []),
        ],
    )
    def test_model_parameter_values_accepted(self, name: str, value: Any) -> None:
        config = local_config(
            [{"id": "x", "model": "claude", "set": {f"model_parameters.{name}": value}}]
        )
        (resolved,) = resolve_variants(config, AGENTS, prompt_exists)
        assert isinstance(resolved, LocalVariant)
        assert resolved.model_def.model_parameters[name] == value

    @pytest.mark.parametrize(
        "name, value, message",
        [
            ("temperature", "hot", "temperature must be a number"),
            ("temperature", True, "temperature must be a number"),
            ("top_p", None, "top_p must be a number"),
            ("presence_penalty", "0.1", "presence_penalty must be a number"),
            ("frequency_penalty", [1], "frequency_penalty must be a number"),
            ("max_tokens", 1.5, "max_tokens must be an integer"),
            ("max_tokens", "100", "max_tokens must be an integer"),
            ("seed", False, "seed must be an integer"),
            ("timeout", 0, "timeout must be a positive number of seconds"),
            ("timeout", -3, "timeout must be a positive number of seconds"),
            ("timeout", "30", "timeout must be a positive number of seconds"),
            ("stop_sequences", "END", "stop_sequences must be a list of strings"),
            ("stop_sequences", ["END", 3], "stop_sequences must be a list of strings"),
        ],
    )
    def test_model_parameter_value_rejections(self, name: str, value: Any, message: str) -> None:
        config = local_config(
            [{"id": "x", "model": "claude", "set": {f"model_parameters.{name}": value}}]
        )
        assert problems_of(config) == [
            f'variants[0] "x": set "model_parameters.{name}": {message}'
        ]

    def test_model_parameter_problems_are_all_reported(self) -> None:
        config = local_config(
            [
                {
                    "id": "x",
                    "model": "claude",
                    "set": {
                        "model_parameters.temperature": "hot",
                        "model_parameters.max_tokens": "many",
                    },
                }
            ]
        )
        assert problems_of(config) == [
            'variants[0] "x": set "model_parameters.temperature": temperature must be a number',
            'variants[0] "x": set "model_parameters.max_tokens": max_tokens must be an integer',
        ]

    def test_prompt_name_without_version_means_latest(self) -> None:
        config = local_config([{"id": "o", "model": "claude", "set": {"prompt": "other"}}])
        (resolved,) = resolve_variants(config, AGENTS, prompt_exists)
        assert isinstance(resolved, LocalVariant)
        assert resolved.prompt_ref == "other:latest"

    def test_empty_set_is_base_unchanged(self) -> None:
        (resolved,) = resolve_variants(
            local_config([{"id": "same", "model": "claude"}]), AGENTS, prompt_exists
        )
        (string,) = resolve_variants(local_config(["claude"]), AGENTS, prompt_exists)
        assert isinstance(resolved, LocalVariant) and isinstance(string, LocalVariant)
        assert resolved.model_def == string.model_def
        assert resolved.prompt_ref == string.prompt_ref

    @pytest.mark.parametrize(
        "entry, expected",
        [
            (
                {"id": "x", "agent": "claude-standard", "model": "claude"},
                'variants[0] "x": "agent" and "model" are mutually exclusive',
            ),
            ({"id": "x"}, 'variants[0] "x": "agent" or "model" is required for local subjects'),
            (
                {"id": "x", "model": "claud"},
                'variants[0] "x": model "claud" not found in _models (did you mean "claude"?)',
            ),
            (
                {"id": "x", "agent": "claude-standrd"},
                'variants[0] "x": agent "claude-standrd" not found in agents.json '
                '(did you mean "claude-standard"?)',
            ),
            (
                {"id": "x", "agent": "orphan"},
                "variants[0] \"x\": agent 'orphan' model_id 'missing' not found in _models",
            ),
            (
                {"id": "x", "model": "claude", "set": {"model_parameters.temprature": 0.9}},
                'variants[0] "x": set "model_parameters.temprature": not a supported model '
                'parameter (did you mean "temperature"?)',
            ),
            (
                {"id": "x", "model": "claude", "set": {"model_parameters.logit_bias": {}}},
                'variants[0] "x": set "model_parameters.logit_bias": not a supported model parameter',
            ),
            (
                {"id": "x", "model": "claude", "set": {"model_parameters": {"temperature": 1}}},
                'variants[0] "x": set "model_parameters": set one parameter per path, '
                "as model_parameters.<name>",
            ),
            (
                {"id": "x", "model": "claude", "set": {"prompt": "assistant:v9"}},
                'variants[0] "x": set "prompt": prompt "assistant:v9" not found',
            ),
            (
                {"id": "x", "model": "claude", "set": {"prompt": 3}},
                'variants[0] "x": set "prompt": must be "name" or "name:version"',
            ),
            (
                {"id": "x", "model": "claude", "set": {"model": "nope"}},
                'variants[0] "x": set "model": model "nope" not found in _models',
            ),
            (
                {"id": "x", "model": "claude", "set": {"config.endpoint": "http://x"}},
                'variants[0] "x": set "config.endpoint": config.* settings apply to external '
                "subjects only",
            ),
            (
                {"id": "x", "model": "claude", "set": {"scenarios.name": "other.json"}},
                'variants[0] "x": set "scenarios.name": not a local variant setting',
            ),
            (
                {"id": "x", "model": "claude", "set": {"modle": "gpt"}},
                'variants[0] "x": set "modle": not a local variant setting (did you mean "model"?)',
            ),
        ],
    )
    def test_rejections(self, entry: Dict[str, Any], expected: str) -> None:
        assert problems_of(local_config([entry])) == [expected]

    @pytest.mark.parametrize(
        "path", ["judges", "stats.seed", "gates.rules", "execution.trials", "async.num_workers"]
    )
    def test_locked_areas_are_unreachable(self, path: str) -> None:
        (problem,) = problems_of(local_config([{"id": "x", "model": "claude", "set": {path: 1}}]))
        assert f'set "{path}": not a local variant setting' in problem

    def test_autotune_rejects_prompt_override(self) -> None:
        config = local_config(
            [{"id": "x", "model": "claude", "set": {"prompt": "assistant:v2"}}],
            workflow_type="autotune",
        )
        assert problems_of(config) == [
            'variants[0] "x": set "prompt" is not supported in autotune evals '
            "(autotune sets the prompt each iteration)"
        ]

    def test_autotune_allows_model_and_parameter_overrides(self) -> None:
        config = local_config(
            [{"id": "x", "model": "claude", "set": {"model": "gpt", "model_parameters.seed": 1}}],
            workflow_type="autotune",
        )
        (resolved,) = resolve_variants(config, AGENTS, prompt_exists)
        assert isinstance(resolved, LocalVariant)
        assert resolved.model_def.model_parameters == {"temperature": 0.7, "seed": 1}

    def test_invalid_model_definition_is_reported(self) -> None:
        agents = {"_models": {"bad": {"model_provider": "x"}}}
        (problem,) = problems_of(local_config(["bad"]), agents)
        assert problem.startswith('variants[0] "bad": model "bad" in _models is invalid (')
        assert "model_version" in problem


class TestInlineExternal:
    def test_env_subkey_override_merges(self) -> None:
        config = external_config(
            ["base", {"id": "whisper", "set": {"config.env.ENGINE": "whisper", "config.timeout": 600}}]
        )
        base, whisper = resolve_variants(config, {}, prompt_exists)
        assert isinstance(whisper, ExternalVariant)
        assert whisper.config == {
            "command": ["python", "sut.py"],
            "env": {"ENGINE": "whisper", "MODE": "fast"},
            "timeout": 600,
        }
        assert isinstance(base, ExternalVariant)
        assert base.config == SCRIPT_CONFIG  # base untouched by the override
        assert whisper.label == "sut"

    def test_whole_map_override_replaces(self) -> None:
        config = external_config([{"id": "w", "set": {"config.env": {"ENGINE": "w"}}}])
        (resolved,) = resolve_variants(config, {}, prompt_exists)
        assert isinstance(resolved, ExternalVariant)
        assert resolved.config["env"] == {"ENGINE": "w"}

    def test_http_overrides(self) -> None:
        config = external_config(
            [
                {"id": "a", "set": {"config.endpoint": "http://a.local/run"}},
                {"id": "b", "set": {"config.headers.X-Engine": "b", "config.method": "put"}},
            ],
            protocol="http",
        )
        a, b = resolve_variants(config, {}, prompt_exists)
        assert isinstance(a, ExternalVariant) and isinstance(b, ExternalVariant)
        assert a.config["endpoint"] == "http://a.local/run"
        assert b.config["headers"] == {"X-Team": "evals", "X-Engine": "b"}
        assert b.config["method"] == "put"

    @pytest.mark.parametrize(
        "protocol, overrides, expected",
        [
            (
                "script",
                {"config.endpoint": "http://x"},
                'set "config.endpoint": not a script setting (endpoint is an http setting)',
            ),
            (
                "http",
                {"config.command": ["x"]},
                'set "config.command": not a http setting (command is a script setting)',
            ),
            (
                "script",
                {"config.comand": ["x"]},
                'set "config.comand": not a script setting (did you mean "command"?)',
            ),
            ("script", {"config.args": ["x"]}, 'set "config.args": not a script setting'),
            ("script", {"config.command": "python sut.py"}, 'set "config.command": command must be a non-empty list'),
            ("script", {"config.command": []}, 'set "config.command": command must be a non-empty list'),
            ("script", {"config.timeout": 0}, 'set "config.timeout": timeout must be a positive number of seconds'),
            ("script", {"config.timeout": True}, 'set "config.timeout": timeout must be a positive number of seconds'),
            ("script", {"config.timeout": "10"}, 'set "config.timeout": timeout must be a positive number of seconds'),
            ("script", {"config.env.ENGINE": 3}, 'set "config.env.ENGINE": env must map names to string values'),
            ("script", {"config.env": ["A=1"]}, 'set "config.env": env must map names to string values'),
            ("script", {"config.request_filename": ""}, 'set "config.request_filename": request_filename must be a non-empty string'),
            ("script", {"config.command.0": "x"}, 'set "config.command.0": command has no sub-keys'),
            ("script", {"config.env.A.B": "x"}, 'set "config.env.A.B": env takes one level of sub-keys (config.env.<name>)'),
            ("script", {"model_parameters.temperature": 1}, 'set "model_parameters.temperature": not an external variant setting'),
            ("script", {"prompt": "assistant:v2"}, 'set "prompt": not an external variant setting'),
            (
                "script",
                {"config": {}},
                'set "config": not an external variant setting (did you mean "config.env"?)',
            ),
            ("http", {"config.method": "FETCH"}, 'set "config.method": method must be one of DELETE, GET, PATCH, POST, PUT'),
            ("http", {"config.headers.X-Key": 5}, 'set "config.headers.X-Key": headers must map names to string values'),
            ("http", {"config.auth": "token"}, 'set "config.auth": auth must be an object'),
            ("http", {"config.endpoint": ""}, 'set "config.endpoint": endpoint must be a non-empty string'),
        ],
    )
    def test_rejections(self, protocol: str, overrides: Dict[str, Any], expected: str) -> None:
        config = external_config([{"id": "x", "set": overrides}], protocol)
        assert problems_of(config, {}) == [f'variants[0] "x": {expected}']

    @pytest.mark.parametrize("base", [{"agent": "claude-standard"}, {"model": "claude"}])
    def test_agent_or_model_not_allowed(self, base: Dict[str, str]) -> None:
        config = external_config([{"id": "x", **base}])
        assert problems_of(config) == [
            'variants[0] "x": "agent"/"model" are not allowed for external subjects'
        ]

    def test_secret_values_never_appear_in_messages(self) -> None:
        config = external_config(
            [{"id": "x", "set": {"config.env.TOKEN": 12345678, "config.env": "sk-secret-value"}}]
        )
        problems: List[str] = problems_of(config, {})
        assert problems and not any("12345678" in p or "sk-secret-value" in p for p in problems)

    def test_external_without_protocol_rejects_config_overrides(self) -> None:
        config = external_config([{"id": "x", "set": {"config.command": ["a"]}}])
        config.test_subjects[0].protocol = None
        assert problems_of(config, {}) == [
            "variants[0] \"x\": set \"config.command\": test_subjects[0].protocol must be 'http' or 'script'"
        ]


# --------------------------------------------------------------------------- identity, collection


class TestIdentityAndCollection:
    def test_duplicate_ids_across_strings_and_inline(self) -> None:
        config = local_config(["claude", {"id": "claude", "model": "gpt"}])
        assert problems_of(config) == ['variants[1] "claude": duplicate id (also variants[0])']

    def test_identical_inline_variants_rejected_naming_both(self) -> None:
        config = local_config(
            [
                "claude",
                {"id": "b", "model": "gpt"},
                {"id": "c", "model": "gpt", "set": {"model_parameters.temperature": 0.7}},
                {"id": "d", "model": "claude"},
            ]
        )
        assert problems_of(config) == [
            'variants[1] "b" and variants[2] "c" resolve to the same configuration',
            'variants[0] "claude" and variants[3] "d" resolve to the same configuration',
        ]

    def test_identical_external_inline_variants_rejected(self) -> None:
        config = external_config(
            [{"id": "a", "set": {"config.env.ENGINE": "x"}}, {"id": "b", "set": {"config.env.ENGINE": "x"}}]
        )
        assert problems_of(config, {}) == [
            'variants[0] "a" and variants[1] "b" resolve to the same configuration'
        ]

    def test_identical_string_external_labels_allowed(self) -> None:
        # Two labels on one SUT differ by the stamped metadata.variant_id (pre-existing use).
        resolved = resolve_variants(external_config(["a", "b"]), {}, prompt_exists)
        assert [v.id for v in resolved] == ["a", "b"]

    def test_all_problems_reported_together_in_variant_order(self) -> None:
        config = local_config(
            [
                {"id": "a", "model": "claude", "set": {"model_parameters.temprature": 1, "prompt": "nope:v1"}},
                "missing",
                {"id": "c", "agent": "claude-standard", "model": "gpt"},
            ]
        )
        problems: List[str] = problems_of(config)
        assert [p.split(":")[0] for p in problems] == [
            'variants[0] "a"', 'variants[0] "a"', 'variants[1] "missing"', 'variants[2] "c"'
        ]

    def test_error_is_a_config_error_listing_problems(self) -> None:
        with pytest.raises(ConfigError, match='variants\\[0\\] "nope"'):
            resolve_variants(local_config(["nope"]), AGENTS, prompt_exists)

    def test_empty_variants_and_subjects(self) -> None:
        config = local_config(["claude"])
        config.variants = []
        assert problems_of(config) == ["variants is empty: configure at least one variant"]
        config.test_subjects = []
        assert problems_of(config) == ["test_subjects is empty: variants need a test subject"]

    def test_fifty_variants_resolve_quickly(self) -> None:
        entries: List[Any] = [
            {"id": f"v{i}", "model": "claude", "set": {"model_parameters.seed": i}} for i in range(50)
        ]
        start: float = time.perf_counter()
        assert len(resolve_variants(local_config(entries), AGENTS, prompt_exists)) == 50
        assert time.perf_counter() - start < 0.5


# --------------------------------------------------------------------------- describe, snapshot


class TestDescribeAndSnapshot:
    def test_describe_local_and_external(self) -> None:
        local = resolve_variants(
            local_config(
                [
                    "claude-standard",
                    "gpt",
                    {"id": "hot", "agent": "claude-standard", "set": {"model_parameters.temperature": 0.9}},
                ]
            ),
            AGENTS,
            prompt_exists,
        )
        assert [describe_variant(v) for v in local] == [
            "variant claude-standard: agent claude-standard",
            "variant gpt: model gpt",
            "variant hot: agent claude-standard + model_parameters.temperature=0.9",
        ]
        external = resolve_variants(
            external_config(["base", {"id": "w", "set": {"config.env.TOKEN": "s3cr3t", "config.timeout": 5}}]),
            {},
            prompt_exists,
        )
        assert [describe_variant(v) for v in external] == [
            "variant base: base config",
            "variant w: base config + config.env.TOKEN=*** + config.timeout=5",
        ]

    def test_snapshot_document(self) -> None:
        variants: List[ResolvedVariant] = resolve_variants(
            local_config(
                [
                    "claude",
                    "claude-standard",
                    {"id": "hot", "agent": "claude-standard", "set": {"model_parameters.temperature": 0.9}},
                    {"id": "v2", "model": "gpt", "set": {"prompt": "assistant:v2"}},
                ]
            ),
            AGENTS,
            prompt_exists,
        )
        doc: Dict[str, Any] = build_variants_snapshot(variants)
        assert doc["schema_version"] == 1
        assert doc["variants"][0] == {
            "id": "claude",
            "kind": "string",
            "base": {"model": "claude"},
            "set": {},
            "resolved": {
                "model": "claude",
                "model_version": "claude-1",
                "model_parameters": {"temperature": 0.2, "max_tokens": 100},
                "prompt": "assistant:latest",
            },
        }
        assert doc["variants"][1]["base"] == {"agent": "claude-standard"}
        assert doc["variants"][2] == {
            "id": "hot",
            "kind": "inline",
            "base": {"agent": "claude-standard"},
            "set": {"model_parameters.temperature": 0.9},
            "resolved": {
                "model": "claude",
                "model_version": "claude-1",
                "model_parameters": {"temperature": 0.9, "max_tokens": 100, "seed": 3},
                "prompt": "assistant:latest",
            },
        }
        assert doc["variants"][3]["base"] == {"model": "gpt"}
        assert doc["variants"][3]["resolved"]["prompt"] == "assistant:v2"
        text: str = json.dumps(doc)
        assert "provider_auth" not in text and "sk-literal" not in text and "API_KEY" not in text

    def test_snapshot_external_keeps_configured_values(self) -> None:
        variants = resolve_variants(
            external_config([{"id": "w", "set": {"config.auth.bearer_token": "{{OTHER}}"}}], "http"),
            {},
            prompt_exists,
        )
        (entry,) = build_variants_snapshot(variants)["variants"]
        assert entry["kind"] == "inline" and entry["base"] is None
        assert entry["resolved"]["config"]["auth"] == {"bearer_token": "{{OTHER}}"}


class TestVariantIdsFromSnapshot:
    def _write(self, run_dir: Path, content: str) -> None:
        (run_dir / ".config").mkdir(parents=True)
        (run_dir / ".config" / "eval_config.json").write_text(content)

    @pytest.mark.parametrize(
        "variants, expected",
        [
            (["a", "b"], ["a", "b"]),
            (["a", {"id": "hot", "model": "m", "set": {}}], ["a", "hot"]),
            ([{"no_id": 1}, "b"], ["b"]),
        ],
    )
    def test_ids(self, tmp_path: Path, variants: List[Any], expected: List[str]) -> None:
        self._write(tmp_path, json.dumps({"variants": variants}))
        assert variant_ids_from_snapshot(tmp_path) == expected

    @pytest.mark.parametrize("content", ["not json", "[]", '{"variants": "a"}'])
    def test_unreadable_snapshot(self, tmp_path: Path, content: str) -> None:
        self._write(tmp_path, content)
        assert variant_ids_from_snapshot(tmp_path) == []

    def test_missing_snapshot(self, tmp_path: Path) -> None:
        assert variant_ids_from_snapshot(tmp_path) == []
