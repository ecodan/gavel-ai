"""Variant resolution: one resolver for validation, execution and the run snapshot.

An entry of ``EvalConfig.variants`` is a string (a ``_models`` or agent key; for external
subjects, a label) or an inline ``VariantSpec`` (``id``, optional base ``agent``/``model``
and a ``set`` map of overrides). ``resolve_variants`` turns every entry into a
``LocalVariant`` (model definition, prompt ref, record label) or an ``ExternalVariant``
(subject config, record label), or raises ``VariantConfigError`` listing every problem.

``set`` paths are interpreted against a closed per-variant view (ADR-1), never against the
whole ``EvalConfig``:

- local: ``model``, ``model_parameters.<name>`` (``SUPPORTED_MODEL_SETTINGS``), ``prompt``;
- external: ``config.<key>`` and, for map-valued keys, ``config.<key>.<subkey>``, with the
  keys the subject's transport actually reads.

So scenarios, judges, stats, gates and run settings are unreachable by construction.
String variants resolve exactly as ``ScenarioProcessorStep`` resolved them before inline
variants existed (``_models`` first, then agents, shallow parameter merge).

Messages name the variant index, id and path; they never echo values set under
``headers``, ``auth`` or ``env`` (which may hold tokens).
"""

import copy
import difflib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Tuple, Union

from pydantic import ValidationError as PydanticValidationError

from gavel_ai.core.exceptions import ConfigError
from gavel_ai.models.agents import ModelDefinition
from gavel_ai.models.config import EvalConfig, TestSubject, VariantEntry, VariantSpec
from gavel_ai.providers.factory import SUPPORTED_MODEL_SETTINGS

VARIANTS_SNAPSHOT_FILE: str = "variants.json"
VARIANTS_SNAPSHOT_SCHEMA_VERSION: int = 1

MODEL_PARAMETERS_PREFIX: str = "model_parameters."
LOCAL_PATHS: Tuple[str, ...] = ("model", "prompt")

# Per transport: config key -> True when the key holds a map (subkey paths allowed).
EXTERNAL_KEYS: Dict[str, Dict[str, bool]] = {
    "http": {
        "endpoint": False,
        "method": False,
        "trace_header": False,
        "headers": True,
        "auth": True,
    },
    "script": {
        "command": False,
        "request_filename": False,
        "response_filename": False,
        "timeout": False,
        "env": True,
    },
}
# Values under these keys may be secrets: messages and logs name the path, never the value.
SECRET_KEYS: FrozenSet[str] = frozenset({"headers", "auth", "env"})
HTTP_METHODS: FrozenSet[str] = frozenset({"GET", "POST", "PUT", "DELETE", "PATCH"})


class VariantConfigError(ConfigError):
    """Every variant problem found, each naming the variant index, id and path."""

    def __init__(self, problems: List[str]) -> None:
        self.problems: List[str] = list(problems)
        super().__init__("; ".join(self.problems))


@dataclass(frozen=True)
class LocalVariant:
    """A variant of a local (prompt-based) subject, ready to execute."""

    id: str
    model_key: str  # _models key the variant's model comes from
    model_def: ModelDefinition
    model_version: Optional[str]
    prompt_ref: str  # "name:version" or "name:latest"
    label: str  # record test_subject
    source: VariantEntry
    base_agent: Optional[str] = None  # agent whose model_parameters were merged


@dataclass(frozen=True)
class ExternalVariant:
    """A variant of an external subject: a label plus its resolved subject config."""

    id: str
    config: Dict[str, Any]  # resolved test_subjects[0].config
    label: str  # record test_subject (system_id)
    source: VariantEntry


ResolvedVariant = Union[LocalVariant, ExternalVariant]


# --------------------------------------------------------------------------- helpers


def _prefix(index: int, variant_id: str) -> str:
    return f'variants[{index}] "{variant_id}"'


def _suggest(word: str, candidates: List[str]) -> str:
    close: List[str] = difflib.get_close_matches(word, candidates, n=1, cutoff=0.6)
    return f' (did you mean "{close[0]}"?)' if close else ""


def prompt_ref_of(name: str) -> str:
    """``name`` -> ``name:latest``; ``name:version`` unchanged."""
    return name if ":" in name else f"{name}:latest"


def _agent_entries(agents: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {k: v for k, v in agents.items() if k != "_models" and isinstance(v, dict)}


def _model_definition(
    model_key: str, model_data: Dict[str, Any], prefix: str, problems: List[str]
) -> Optional[ModelDefinition]:
    try:
        return ModelDefinition.model_validate(model_data)
    except PydanticValidationError as e:
        fields: str = ", ".join(sorted({".".join(str(p) for p in err["loc"]) for err in e.errors()}))
        problems.append(f'{prefix}: model "{model_key}" in _models is invalid ({fields})')
        return None


# --------------------------------------------------------------------------- local


def _agent_model(
    agent_key: str, models: Dict[str, Any], agents: Dict[str, Dict[str, Any]], message: str,
    problems: List[str],
) -> Optional[Tuple[str, Optional[str]]]:
    model_id: Any = agents[agent_key].get("model_id")
    if not model_id or model_id not in models:
        problems.append(message.format(model_id=model_id))
        return None
    return str(model_id), agent_key


def _string_base(
    entry: str, prefix: str, models: Dict[str, Any], agents: Dict[str, Dict[str, Any]],
    problems: List[str],
) -> Optional[Tuple[str, Optional[str]]]:
    """Today's lookup: ``_models`` first, then agents."""
    if entry in models:
        return entry, None
    if entry in agents:
        message: str = f"{prefix}: agent model_id '{{model_id}}' not found in _models"
        return _agent_model(entry, models, agents, message, problems)
    problems.append(f"{prefix}: not found in _models or agents")
    return None


def _inline_base(
    entry: VariantSpec, prefix: str, models: Dict[str, Any], agents: Dict[str, Dict[str, Any]],
    problems: List[str],
) -> Optional[Tuple[str, Optional[str]]]:
    if entry.agent is not None and entry.model is not None:
        problems.append(f'{prefix}: "agent" and "model" are mutually exclusive')
        return None
    if entry.model is not None:
        if entry.model in models:
            return entry.model, None
        problems.append(
            f'{prefix}: model "{entry.model}" not found in _models'
            f"{_suggest(entry.model, list(models))}"
        )
        return None
    if entry.agent is None:
        problems.append(f'{prefix}: "agent" or "model" is required for local subjects')
        return None
    if entry.agent not in agents:
        problems.append(
            f'{prefix}: agent "{entry.agent}" not found in agents.json'
            f"{_suggest(entry.agent, list(agents))}"
        )
        return None
    message: str = f"{prefix}: agent '{entry.agent}' model_id '{{model_id}}' not found in _models"
    return _agent_model(entry.agent, models, agents, message, problems)


def _is_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float))


def _is_int(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, int)


# model_parameters.<name> -> (check, message suffix); the provider fails late otherwise.
_PARAMETER_CHECKS: Dict[str, Tuple[Callable[[Any], bool], str]] = {
    "temperature": (_is_number, "temperature must be a number"),
    "top_p": (_is_number, "top_p must be a number"),
    "presence_penalty": (_is_number, "presence_penalty must be a number"),
    "frequency_penalty": (_is_number, "frequency_penalty must be a number"),
    "max_tokens": (_is_int, "max_tokens must be an integer"),
    "seed": (_is_int, "seed must be an integer"),
    "timeout": (
        lambda v: _is_number(v) and v > 0, "timeout must be a positive number of seconds"
    ),
    "stop_sequences": (
        lambda v: isinstance(v, list) and all(isinstance(s, str) for s in v),
        "stop_sequences must be a list of strings",
    ),
}


@dataclass
class _LocalView:
    """The mutable local view that ``set`` paths apply to."""

    model_key: str
    prompt_ref: str
    param_overrides: Dict[str, Any]


def _apply_prompt(
    view: _LocalView,
    value: Any,
    where: str,
    prompt_exists: Callable[[str], bool],
    autotune: bool,
) -> Optional[str]:
    if autotune:
        return (
            f"{where} is not supported in autotune evals "
            "(autotune sets the prompt each iteration)"
        )
    if not isinstance(value, str) or not value:
        return f'{where}: must be "name" or "name:version"'
    if not prompt_exists(prompt_ref_of(value)):
        return f'{where}: prompt "{prompt_ref_of(value)}" not found'
    view.prompt_ref = prompt_ref_of(value)
    return None


def _apply_local_override(
    view: _LocalView,
    path: str,
    value: Any,
    where: str,
    models: Dict[str, Any],
    prompt_exists: Callable[[str], bool],
    autotune: bool,
) -> Optional[str]:
    """Apply one ``set`` entry to the local view; return a problem, or None."""
    if path == "model":
        if isinstance(value, str) and value in models:
            view.model_key = value
            return None
        shown: str = value if isinstance(value, str) else type(value).__name__
        return f'{where}: model "{shown}" not found in _models{_suggest(str(value), list(models))}'
    if path == "prompt":
        return _apply_prompt(view, value, where, prompt_exists, autotune)
    if path.startswith(MODEL_PARAMETERS_PREFIX):
        name: str = path[len(MODEL_PARAMETERS_PREFIX):]
        if name not in SUPPORTED_MODEL_SETTINGS:
            return (
                f"{where}: not a supported model parameter"
                f"{_suggest(name, sorted(SUPPORTED_MODEL_SETTINGS))}"
            )
        check: Optional[Tuple[Callable[[Any], bool], str]] = _PARAMETER_CHECKS.get(name)
        if check is not None and not check[0](value):
            return f"{where}: {check[1]}"
        view.param_overrides[name] = value
        return None
    if path == "model_parameters":
        return f"{where}: set one parameter per path, as model_parameters.<name>"
    if path.startswith("config."):
        return f"{where}: config.* settings apply to external subjects only"
    allowed: List[str] = list(LOCAL_PATHS) + sorted(
        f"{MODEL_PARAMETERS_PREFIX}{name}" for name in SUPPORTED_MODEL_SETTINGS
    )
    return f"{where}: not a local variant setting{_suggest(path, allowed)}"


def _resolve_local(
    index: int,
    entry: VariantEntry,
    subject: TestSubject,
    models: Dict[str, Any],
    agents: Dict[str, Dict[str, Any]],
    prompt_exists: Callable[[str], bool],
    autotune: bool,
    problems: List[str],
) -> Optional[LocalVariant]:
    variant_id: str = entry if isinstance(entry, str) else entry.id
    prefix: str = _prefix(index, variant_id)
    base: Optional[Tuple[str, Optional[str]]] = (
        _string_base(entry, prefix, models, agents, problems)
        if isinstance(entry, str)
        else _inline_base(entry, prefix, models, agents, problems)
    )
    if base is None:
        return None
    base_agent: Optional[str] = base[1]
    agent: Dict[str, Any] = agents[base_agent] if base_agent else {}
    label: str = (agent.get("prompt") if base_agent else None) or subject.prompt_name or "unknown"
    view: _LocalView = _LocalView(
        model_key=base[0],
        prompt_ref=prompt_ref_of(subject.prompt_name or "unknown"),
        param_overrides={},
    )
    overrides: Dict[str, Any] = {} if isinstance(entry, str) else entry.overrides
    found: List[str] = [
        problem
        for path, value in overrides.items()
        if (
            problem := _apply_local_override(
                view, path, value, f'{prefix}: set "{path}"', models, prompt_exists, autotune
            )
        )
        is not None
    ]
    if found:
        problems.extend(found)
        return None
    if "prompt" in overrides:
        # An inline prompt override labels its records with the prompt it runs, as
        # configured (like an agent's ``prompt`` field); string variants are unchanged.
        label = str(overrides["prompt"])

    # Precedence: model, then agent model_parameters, then set (shallow merge, as before).
    model_data: Dict[str, Any] = dict(models[view.model_key])
    if base_agent or view.param_overrides:
        model_data["model_parameters"] = {
            **(models[view.model_key].get("model_parameters") or {}),
            **(agent.get("model_parameters") or {}),
            **view.param_overrides,
        }
    model_def: Optional[ModelDefinition] = _model_definition(
        view.model_key, model_data, prefix, problems
    )
    if model_def is None:
        return None
    return LocalVariant(
        id=variant_id,
        model_key=view.model_key,
        model_def=model_def,
        model_version=model_data.get("model_version"),
        prompt_ref=view.prompt_ref,
        label=label,
        source=entry,
        base_agent=base_agent,
    )


# --------------------------------------------------------------------------- external


def _is_string_map(value: Any) -> bool:
    return isinstance(value, dict) and all(
        isinstance(k, str) and isinstance(v, str) for k, v in value.items()
    )


def _is_positive_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and value > 0


def _is_nonempty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value)


# (protocol, key) -> (check, message suffix); other keys must be non-empty strings.
_VALUE_CHECKS: Dict[Tuple[str, str], Tuple[Callable[[Any], bool], str]] = {
    ("script", "command"): (
        lambda v: isinstance(v, list) and bool(v), "command must be a non-empty list"
    ),
    ("script", "timeout"): (_is_positive_number, "timeout must be a positive number of seconds"),
    ("script", "env"): (_is_string_map, "env must map names to string values"),
    ("http", "method"): (
        lambda v: isinstance(v, str) and v.upper() in HTTP_METHODS,
        f"method must be one of {', '.join(sorted(HTTP_METHODS))}",
    ),
    ("http", "headers"): (_is_string_map, "headers must map names to string values"),
    ("http", "auth"): (lambda v: isinstance(v, dict), "auth must be an object"),
}


def _check_external_value(key: str, value: Any, protocol: str) -> Optional[str]:
    """Validate a resolved config value the way the transport uses it; never echo it."""
    check, message = _VALUE_CHECKS.get(
        (protocol, key), (_is_nonempty_string, f"{key} must be a non-empty string")
    )
    return None if check(value) else message


def _unknown_external_key(key: str, protocol: str, keys: Dict[str, bool]) -> str:
    other: Optional[str] = next(
        (p for p, ks in EXTERNAL_KEYS.items() if p != protocol and key in ks), None
    )
    if other is None:
        return f"not a {protocol} setting{_suggest(key, list(keys))}"
    article: str = "an" if other == "http" else "a"
    return f"not a {protocol} setting ({key} is {article} {other} setting)"


def _apply_external_override(
    config: Dict[str, Any], path: str, value: Any, protocol: Optional[str]
) -> Tuple[Optional[str], Optional[str]]:
    """Apply one ``set`` entry to ``config``; return (problem, touched config key)."""
    keys: Dict[str, bool] = EXTERNAL_KEYS.get(protocol or "", {})
    parts: List[str] = path.split(".")
    if parts[0] != "config" or len(parts) < 2 or not all(parts):
        allowed: List[str] = [f"config.{k}" for k in keys]
        return f"not an external variant setting{_suggest(path, allowed)}", None
    if protocol is None or not keys:
        return "test_subjects[0].protocol must be 'http' or 'script'", None
    key: str = parts[1]
    if key not in keys:
        return _unknown_external_key(key, protocol, keys), None
    if len(parts) == 2:
        config[key] = copy.deepcopy(value)
        return None, key
    if not keys[key]:
        return f"{key} has no sub-keys", None
    if len(parts) > 3:
        return f"{key} takes one level of sub-keys (config.{key}.<name>)", None
    current: Any = config.get(key)
    merged: Dict[str, Any] = dict(current) if isinstance(current, dict) else {}
    merged[parts[2]] = copy.deepcopy(value)
    config[key] = merged
    return None, key


def _resolve_external(
    index: int, entry: VariantEntry, subject: TestSubject, problems: List[str]
) -> Optional[ExternalVariant]:
    variant_id: str = entry if isinstance(entry, str) else entry.id
    prefix: str = _prefix(index, variant_id)
    config: Dict[str, Any] = copy.deepcopy(subject.config or {})
    label: str = subject.system_id or "unknown"
    if isinstance(entry, str):
        return ExternalVariant(id=variant_id, config=config, label=label, source=entry)

    found: List[str] = []
    if entry.agent is not None or entry.model is not None:
        found.append(f'{prefix}: "agent"/"model" are not allowed for external subjects')
    touched: Dict[str, str] = {}  # config key -> path that last set it (for messages)
    for path, value in entry.overrides.items():
        problem, key = _apply_external_override(config, path, value, subject.protocol)
        if problem is not None:
            found.append(f'{prefix}: set "{path}": {problem}')
        elif key is not None:
            touched[key] = path
    for key, path in touched.items():
        invalid: Optional[str] = _check_external_value(key, config[key], str(subject.protocol))
        if invalid is not None:
            found.append(f'{prefix}: set "{path}": {invalid}')
    if found:
        problems.extend(found)
        return None
    return ExternalVariant(id=variant_id, config=config, label=label, source=entry)


# --------------------------------------------------------------------------- resolver


def effective_config(variant: ResolvedVariant) -> Dict[str, Any]:
    """The configuration a variant runs with (used for the identity check and snapshot)."""
    if isinstance(variant, ExternalVariant):
        return {"config": variant.config}
    return {
        "model": variant.model_key,
        "model_version": variant.model_version,
        "model_parameters": dict(variant.model_def.model_parameters),
        "prompt": variant.prompt_ref,
    }


def _identity(variant: ResolvedVariant) -> str:
    if isinstance(variant, ExternalVariant):
        return json.dumps(variant.config, sort_keys=True, default=str)
    view: Dict[str, Any] = {
        "model_def": variant.model_def.model_dump(mode="json"),
        "prompt": variant.prompt_ref,
    }
    return json.dumps(view, sort_keys=True, default=str)


def resolve_variants(
    eval_config: EvalConfig,
    agents: Dict[str, Any],
    prompt_exists: Callable[[str], bool],
) -> List[ResolvedVariant]:
    """Resolve every configured variant, or raise ``VariantConfigError`` with all problems.

    Args:
        eval_config: The eval configuration (variants and ``test_subjects[0]``).
        agents: Parsed ``agents.json`` (``_models`` plus agent entries).
        prompt_exists: Whether a prompt ref (``name:version`` / ``name:latest``) exists;
            consulted only for inline ``prompt`` overrides.

    Returns:
        Resolved variants in config order.

    Raises:
        VariantConfigError: Listing every problem, in variant order.
    """
    if not eval_config.test_subjects:
        raise VariantConfigError(["test_subjects is empty: variants need a test subject"])
    if not eval_config.variants:
        raise VariantConfigError(["variants is empty: configure at least one variant"])
    subject: TestSubject = eval_config.test_subjects[0]
    external: bool = eval_config.test_subject_type == "external"
    autotune: bool = eval_config.workflow_type == "autotune"
    models: Dict[str, Any] = agents.get("_models") or {}
    agent_entries: Dict[str, Dict[str, Any]] = _agent_entries(agents)

    problems: List[str] = []
    resolved: List[Tuple[int, ResolvedVariant]] = []
    first_index: Dict[str, int] = {}
    for index, entry in enumerate(eval_config.variants):
        variant_id: str = entry if isinstance(entry, str) else entry.id
        if variant_id in first_index:
            problems.append(
                f"{_prefix(index, variant_id)}: duplicate id "
                f"(also variants[{first_index[variant_id]}])"
            )
            continue
        first_index[variant_id] = index
        result: Optional[ResolvedVariant] = (
            _resolve_external(index, entry, subject, problems)
            if external
            else _resolve_local(
                index, entry, subject, models, agent_entries, prompt_exists, autotune, problems
            )
        )
        if result is not None:
            resolved.append((index, result))

    # Identical arms: only when an inline variant is involved. String variants keep their
    # old meaning (two external labels may differ only by the stamped variant_id).
    seen: Dict[str, Tuple[int, ResolvedVariant]] = {}
    for index, variant in resolved:
        key: str = _identity(variant)
        if key in seen:
            other_index, other = seen[key]
            if isinstance(variant.source, VariantSpec) or isinstance(other.source, VariantSpec):
                problems.append(
                    f'variants[{other_index}] "{other.id}" and variants[{index}] "{variant.id}" '
                    "resolve to the same configuration"
                )
            continue
        seen[key] = (index, variant)

    if problems:
        raise VariantConfigError(problems)
    return [variant for _, variant in resolved]


# --------------------------------------------------------------------------- describing


def describe_variant(variant: ResolvedVariant) -> str:
    """One-line description for the run log, e.g.
    ``variant claude-hot: agent claude-standard + model_parameters.temperature=0.9``.

    Values under ``headers``/``auth``/``env`` are masked.
    """
    source: VariantEntry = variant.source
    if isinstance(source, str):
        if isinstance(variant, ExternalVariant):
            return f"variant {variant.id}: base config"
        base: str = f"agent {source}" if variant.base_agent else f"model {source}"
        return f"variant {variant.id}: {base}"
    parts: List[str] = []
    if source.agent:
        parts.append(f"agent {source.agent}")
    elif source.model:
        parts.append(f"model {source.model}")
    else:
        parts.append("base config")
    for path, value in source.overrides.items():
        segments: List[str] = path.split(".")
        secret: bool = len(segments) >= 2 and segments[0] == "config" and segments[1] in SECRET_KEYS
        shown: str = "***" if secret else json.dumps(value, default=str)
        parts.append(f"{path}={shown}")
    return f"variant {variant.id}: " + " + ".join(parts)


# --------------------------------------------------------------------------- snapshot


def _snapshot_base(variant: ResolvedVariant) -> Optional[Dict[str, str]]:
    source: VariantEntry = variant.source
    if isinstance(variant, ExternalVariant):
        return None
    if isinstance(source, str):
        return {"agent": source} if variant.base_agent else {"model": source}
    if source.agent:
        return {"agent": source.agent}
    return {"model": str(source.model)}


def build_variants_snapshot(variants: List[ResolvedVariant]) -> Dict[str, Any]:
    """The ``.config/variants.json`` document: configured values, never resolved secrets.

    ``provider_auth`` is not part of a local variant's resolved view, so it never appears.
    """
    entries: List[Dict[str, Any]] = []
    for variant in variants:
        source: VariantEntry = variant.source
        entries.append(
            {
                "id": variant.id,
                "kind": "string" if isinstance(source, str) else "inline",
                "base": _snapshot_base(variant),
                "set": {} if isinstance(source, str) else copy.deepcopy(source.overrides),
                "resolved": effective_config(variant),
            }
        )
    return {"schema_version": VARIANTS_SNAPSHOT_SCHEMA_VERSION, "variants": entries}


def variant_ids_from_snapshot(run_dir: Path) -> List[str]:
    """Variant ids of a past run, in config order, from ``.config/eval_config.json``.

    Handles string entries (runs before inline variants) and inline objects (their
    ``id``). Returns ``[]`` when the run has no readable snapshot.
    """
    snapshot: Path = run_dir / ".config" / "eval_config.json"
    if not snapshot.exists():
        return []
    try:
        variants: Any = json.loads(snapshot.read_text(encoding="utf-8")).get("variants")
    except (OSError, ValueError, AttributeError):
        return []
    if not isinstance(variants, list):
        return []
    ids: List[str] = []
    for entry in variants:
        if isinstance(entry, dict):
            if isinstance(entry.get("id"), str):
                ids.append(entry["id"])
        else:
            ids.append(str(entry))
    return ids


__all__ = [
    "ExternalVariant",
    "LocalVariant",
    "ResolvedVariant",
    "VARIANTS_SNAPSHOT_FILE",
    "VariantConfigError",
    "build_variants_snapshot",
    "describe_variant",
    "effective_config",
    "prompt_ref_of",
    "resolve_variants",
    "variant_ids_from_snapshot",
]
