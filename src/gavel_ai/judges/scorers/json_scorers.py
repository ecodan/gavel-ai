"""JSON scorers: json_valid and json_schema."""

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

import jsonschema
from jsonschema import exceptions as js_exceptions
from referencing import Registry
from referencing import exceptions as ref_exceptions

from gavel_ai.core.exceptions import ConfigError
from gavel_ai.judges._fields import extract_json_block
from gavel_ai.judges.scorers.base import Scorer
from gavel_ai.models.runtime import JudgeConfig, JudgeResult, Scenario

logger = logging.getLogger("gavel-ai")

MAX_REPORTED_ERRORS: int = 3


def _no_remote_retrieval(uri: str) -> Any:
    raise ref_exceptions.NoSuchResource(ref=uri)


def _json_path(error: js_exceptions.ValidationError) -> str:
    parts: List[str] = ["$"]
    for seg in error.absolute_path:
        parts.append(f"[{seg}]" if isinstance(seg, int) else f".{seg}")
    return "".join(parts)


class JsonValidScorer(Scorer):
    """1.0 when the output parses as JSON (optionally extracting a block first)."""

    def __init__(self, config: JudgeConfig) -> None:
        super().__init__(config)
        self.extract: bool = bool(self.options.get("extract", False))

    def score_value(self, output: str, expected: Optional[Any], scenario: Scenario) -> JudgeResult:
        text: str = output
        if self.extract:
            block: Optional[str] = extract_json_block(output)
            if block is None:
                return JudgeResult(score=0.0, reasoning="no JSON block found in output")
            text = block
        try:
            json.loads(text)
        except ValueError as exc:
            return JudgeResult(score=0.0, reasoning=f"invalid JSON: {exc}")
        return JudgeResult(score=1.0, reasoning="output is valid JSON")


class JsonSchemaScorer(Scorer):
    """1.0 when the output validates against an inline or file-based JSON Schema."""

    def __init__(self, config: JudgeConfig) -> None:
        super().__init__(config)
        self.extract: bool = bool(self.options.get("extract", True))
        schema: Any = self._load_schema()
        try:
            cls = jsonschema.validators.validator_for(schema)
            cls.check_schema(schema)
        except js_exceptions.SchemaError as exc:
            raise ConfigError(f"json_schema: invalid schema: {exc.message}") from exc
        self.validator: Any = cls(schema, registry=Registry(retrieve=_no_remote_retrieval))

    def _load_schema(self) -> Dict[str, Any]:
        inline: Any = self.options.get("schema")
        rel: Any = self.options.get("schema_path")
        if (inline is None) == (rel is None):
            raise ConfigError("json_schema: exactly one of 'schema' or 'schema_path' is required")
        if inline is not None:
            if not isinstance(inline, (dict, bool)):
                raise ConfigError("json_schema: 'schema' must be an object")
            return inline  # type: ignore[no-any-return]
        eval_dir_raw: Any = self.options.get("_gavel_eval_dir")
        if not eval_dir_raw:
            raise ConfigError("json_schema: 'schema_path' needs the eval directory (_gavel_eval_dir)")
        eval_dir: Path = Path(str(eval_dir_raw)).resolve()
        path: Path = (eval_dir / str(rel)).resolve()
        if not path.is_relative_to(eval_dir):
            raise ConfigError(f"json_schema: schema_path '{rel}' escapes the eval directory")
        try:
            loaded: Any = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ConfigError(f"json_schema: cannot load schema '{rel}': {exc}") from exc
        return loaded  # type: ignore[no-any-return]

    def score_value(self, output: str, expected: Optional[Any], scenario: Scenario) -> JudgeResult:
        text: Optional[str] = extract_json_block(output) if self.extract else output
        if text is None:
            return JudgeResult(score=0.0, reasoning="no JSON block found in output")
        try:
            instance: Any = json.loads(text)
        except ValueError as exc:
            return JudgeResult(score=0.0, reasoning=f"invalid JSON: {exc}")
        try:
            errors: List[js_exceptions.ValidationError] = sorted(
                self.validator.iter_errors(instance), key=lambda e: [str(p) for p in e.absolute_path]
            )
        except ref_exceptions.Unresolvable as exc:
            logger.error("json_schema: unresolvable $ref (remote retrieval disabled): %s", exc)
            return JudgeResult(score=0.0, reasoning=f"schema $ref could not be resolved: {exc}")
        if not errors:
            return JudgeResult(score=1.0, reasoning="output conforms to schema")
        shown: List[str] = [f"{_json_path(e)}: {e.message}" for e in errors[:MAX_REPORTED_ERRORS]]
        extra: str = (
            f" (+{len(errors) - MAX_REPORTED_ERRORS} more)" if len(errors) > MAX_REPORTED_ERRORS else ""
        )
        return JudgeResult(score=0.0, reasoning="; ".join(shown) + extra)
