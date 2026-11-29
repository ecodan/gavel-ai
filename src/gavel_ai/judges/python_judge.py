"""
PythonJudge: ``type: "python"`` judges backed by a user callable or Judge subclass.

``config.callable`` is ``"<rel/path>.py:<symbol>"`` (resolved against the eval dir
and confined to it) or ``"<module>:<symbol>"`` (importable). Plugin code runs
in-process with full privileges (same trust boundary as script SUTs).
"""

import hashlib
import importlib
import importlib.util
import inspect
import math
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, ClassVar, Dict, Optional, Tuple

from pydantic import ValidationError as PydanticValidationError

from gavel_ai.core.exceptions import ConfigError, JudgeError
from gavel_ai.judges.base import Judge
from gavel_ai.models.runtime import JudgeConfig, JudgeResult, Scenario

_FILE_MODULE_PREFIX: str = "gavel_user_judges"
_file_module_cache: Dict[str, ModuleType] = {}


def parse_callable(spec: Any) -> Tuple[str, str]:
    """Split ``"<target>:<symbol>"`` into its parts."""
    if not isinstance(spec, str) or ":" not in spec:
        raise ConfigError(
            "python judge: config.callable must look like 'path/to/file.py:name' or 'module:name'"
        )
    target, _, symbol = spec.rpartition(":")
    if not target or not symbol:
        raise ConfigError(f"python judge: malformed callable '{spec}'")
    return target, symbol


def _load_file_module(rel_path: str, eval_dir_raw: Any, spec: str) -> ModuleType:
    if not eval_dir_raw:
        raise ConfigError(f"python judge: '{spec}' is a file path but no eval directory is known")
    eval_dir: Path = Path(str(eval_dir_raw)).resolve()
    path: Path = (eval_dir / rel_path).resolve()
    if not path.is_relative_to(eval_dir):
        raise ConfigError(f"python judge: '{rel_path}' is outside the eval directory {eval_dir}")
    if not path.is_file():
        raise ConfigError(f"python judge: file '{rel_path}' not found in eval directory {eval_dir}")
    key: str = str(path)
    cached: Optional[ModuleType] = _file_module_cache.get(key)
    if cached is not None:
        return cached
    mod_name: str = f"{_FILE_MODULE_PREFIX}.{hashlib.sha1(key.encode()).hexdigest()[:10]}"
    module_spec = importlib.util.spec_from_file_location(mod_name, path)
    if module_spec is None or module_spec.loader is None:
        raise ConfigError(f"python judge: cannot import '{rel_path}'")
    module: ModuleType = importlib.util.module_from_spec(module_spec)
    sys.modules[mod_name] = module
    try:
        module_spec.loader.exec_module(module)
    except Exception as exc:
        sys.modules.pop(mod_name, None)
        raise ConfigError(f"python judge: importing '{rel_path}' failed: {exc!r}") from exc
    _file_module_cache[key] = module
    return module


def load_symbol(spec: Any, eval_dir: Any) -> Any:
    """Resolve a ``callable`` spec to the user's function or class."""
    target, symbol = parse_callable(spec)
    if target.endswith(".py"):
        module: ModuleType = _load_file_module(target, eval_dir, spec)
    else:
        try:
            module = importlib.import_module(target)
        except Exception as exc:
            raise ConfigError(
                f"python judge: cannot import module '{target}' (symbol '{symbol}'): {exc!r}"
            ) from exc
    try:
        return getattr(module, symbol)
    except AttributeError as exc:
        raise ConfigError(f"python judge: '{target}' has no symbol '{symbol}'") from exc


def coerce_result(raw: Any) -> JudgeResult:
    """Coerce float / dict / JudgeResult into a JudgeResult; out-of-range raises JudgeError."""
    if isinstance(raw, JudgeResult):
        return raw
    try:
        if isinstance(raw, dict):
            return JudgeResult(**raw)
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            if math.isnan(raw) or not 0.0 <= float(raw) <= 1.0:
                raise JudgeError(f"python judge returned {raw!r}, outside [0, 1]")
            return JudgeResult(score=float(raw))
    except PydanticValidationError as exc:
        raise JudgeError(
            f"python judge returned an invalid result (scores must be in [0, 1]): {exc}"
        ) from exc
    raise JudgeError(
        f"python judge must return float, dict or JudgeResult, got {type(raw).__name__}"
    )


class PythonJudge(Judge):
    """Judge that runs a user function or delegates to a user ``Judge`` subclass."""

    kind: ClassVar[str] = "plugin"
    needs_model: ClassVar[bool] = False
    default_threshold: ClassVar[Optional[float]] = None

    def __init__(self, config: JudgeConfig) -> None:
        super().__init__(config)
        self.options: Dict[str, Any] = dict(config.config or {})
        spec: Any = self.options.get("callable")
        symbol: Any = load_symbol(spec, self.options.get("_gavel_eval_dir"))
        self._delegate: Optional[Judge] = None
        self._func: Any = None
        if isinstance(symbol, type):
            if not issubclass(symbol, Judge):
                raise ConfigError(f"python judge: '{spec}' is a class but not a Judge subclass")
            self._delegate = symbol(config)
        elif callable(symbol):
            self._func = symbol
        else:
            raise ConfigError(f"python judge: '{spec}' is not callable")

    def preflight(self, scenarios: Any) -> None:
        """Forward to a delegate's preflight, if it defines one."""
        hook: Any = getattr(self._delegate, "preflight", None)
        if callable(hook):
            hook(scenarios)

    async def evaluate(self, scenario: Scenario, subject_output: str) -> JudgeResult:
        if self._delegate is not None:
            return await self._delegate.evaluate(scenario, subject_output)
        try:
            raw: Any = self._func(scenario, subject_output, self.options)
            if inspect.isawaitable(raw):
                raw = await raw
        except JudgeError:
            raise
        except Exception as exc:
            raise JudgeError(f"python judge '{self.config.name}' raised {exc!r}") from exc
        return coerce_result(raw)
