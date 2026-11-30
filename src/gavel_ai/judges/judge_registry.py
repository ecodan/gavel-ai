"""
Judge registry and factory for gavel-ai.

Provides centralized registration and instantiation of judge implementations.
Per Epic 4 Story 4.4: Registry pattern for pluggable judge discovery.

Third-party judge types are discovered lazily from the ``gavel_ai.judges``
entry-point group (see ``_ensure_plugins_loaded``).
"""

import importlib.metadata
import logging
from typing import Any, Dict, List, Optional, Tuple, Type

from gavel_ai.core.exceptions import JudgeError
from gavel_ai.judges.base import Judge
from gavel_ai.models.runtime import JudgeConfig

logger = logging.getLogger("gavel-ai")

ENTRY_POINT_GROUP: str = "gavel_ai.judges"
BUILTIN_SOURCE: str = "built-in"


class JudgeRegistry:
    """
    Registry for judge implementations.

    Allows judges to be registered and instantiated by type name without
    modifying core code. Supports both LLM-based Judge subclasses and
    DeterministicMetric subclasses.
    """

    _registry: Dict[str, Type[Any]] = {}
    _sources: Dict[str, str] = {}
    _rejected: Dict[str, str] = {}
    _plugins_loaded: bool = False

    @classmethod
    def register(
        cls, judge_type: str, judge_class: Type[Any], source: str = BUILTIN_SOURCE
    ) -> None:
        """
        Register a judge implementation.

        Args:
            judge_type: The judge type identifier (e.g., "deepeval.similarity")
            judge_class: The Judge or DeterministicMetric class implementation
            source: Where the type comes from ("built-in" or a distribution name/version)

        Raises:
            JudgeError: If judge_type is already registered
        """
        if judge_type in cls._registry:
            raise JudgeError(
                f"Judge type '{judge_type}' is already registered - "
                f"Cannot register multiple implementations for the same type"
            )
        cls._registry[judge_type] = judge_class
        cls._sources[judge_type] = source

    @classmethod
    def create(cls, config: JudgeConfig) -> Any:
        """
        Create a judge instance from configuration.

        Raises:
            JudgeError: If judge type is not found, or was rejected at plugin load
        """
        judge_type = config.type
        cls._ensure_plugins_loaded()

        if judge_type not in cls._registry:
            if judge_type in cls._rejected:
                raise JudgeError(
                    f"Judge type '{judge_type}' is unavailable: {cls._rejected[judge_type]}"
                )
            available = ", ".join(sorted(cls._registry.keys()))
            raise JudgeError(
                f"Judge type '{judge_type}' not found in registry - "
                f"Available types: {available if available else 'none'}"
            )

        judge_class = cls._registry[judge_type]
        return judge_class(config)

    @classmethod
    def get_class(cls, judge_type: str) -> Optional[Type[Any]]:
        """Return the class registered for ``judge_type`` (None if unknown)."""
        cls._ensure_plugins_loaded()
        return cls._registry.get(judge_type)

    @classmethod
    def list_available(cls) -> list[str]:
        """List all registered judge types (sorted)."""
        cls._ensure_plugins_loaded()
        return sorted(cls._registry.keys())

    @staticmethod
    def kind_of_class(judge_class: Type[Any]) -> str:
        """Kind of a judge class: ``getattr(cls, "kind", "llm")`` with a name-based
        fallback for DeterministicMetric subclasses that predate the ``kind`` ClassVar."""
        declared: Optional[str] = getattr(judge_class, "kind", None)
        if declared is not None:
            return declared
        if any(c.__name__ == "DeterministicMetric" for c in judge_class.__mro__):
            return "deterministic"
        return "llm"

    @classmethod
    def kind_of(cls, judge_type: str) -> Optional[str]:
        """Kind for a registered type, or None if unknown."""
        judge_class = cls.get_class(judge_type)
        return None if judge_class is None else cls.kind_of_class(judge_class)

    @classmethod
    def describe(cls) -> List[Dict[str, Any]]:
        """
        Describe every type: ``type, kind, source, needs_model, status, reason``.

        Rejected plugin entries come last with ``status == "rejected"``.
        """
        cls._ensure_plugins_loaded()
        rows: List[Dict[str, Any]] = []
        for judge_type in sorted(cls._registry):
            judge_class = cls._registry[judge_type]
            kind: str = cls.kind_of_class(judge_class)
            default_needs: bool = kind != "deterministic"
            rows.append(
                {
                    "type": judge_type,
                    "kind": kind,
                    "source": cls._sources.get(judge_type, BUILTIN_SOURCE),
                    "needs_model": bool(getattr(judge_class, "needs_model", default_needs)),
                    "status": "ok",
                    "reason": None,
                }
            )
        for judge_type in sorted(cls._rejected):
            rows.append(
                {
                    "type": judge_type,
                    "kind": None,
                    "source": None,
                    "needs_model": None,
                    "status": "rejected",
                    "reason": cls._rejected[judge_type],
                }
            )
        return rows

    @classmethod
    def _ensure_plugins_loaded(cls) -> None:
        """Load ``gavel_ai.judges`` entry points once (lazily)."""
        if cls._plugins_loaded:
            return
        cls._plugins_loaded = True
        try:
            eps: List[Any] = list(importlib.metadata.entry_points(group=ENTRY_POINT_GROUP))
        except Exception as exc:  # defensive: never break runs over plugin discovery
            logger.error("Could not enumerate '%s' entry points: %s", ENTRY_POINT_GROUP, exc)
            return

        by_name: Dict[str, List[Tuple[str, Any]]] = {}
        for ep in eps:
            by_name.setdefault(ep.name, []).append((cls._dist_label(ep), ep))

        for name, offers in by_name.items():
            unique: Dict[Tuple[str, str], Tuple[str, Any]] = {
                (label, str(getattr(ep, "value", ""))): (label, ep) for label, ep in offers
            }
            labels: List[str] = sorted({label for label, _ in unique.values()})
            if "." not in name:
                cls._reject(
                    name, f"entry point '{name}' from {labels} is not namespaced (needs a '.')"
                )
                continue
            if len(labels) > 1:
                cls._reject(
                    name,
                    f"type '{name}' is offered by multiple distributions: {' and '.join(labels)}",
                )
                continue
            label, ep = next(iter(unique.values()))
            try:
                target: Any = ep.load()
            except Exception as exc:
                cls._reject(name, f"entry point '{name}' ({label}) failed to import: {exc!r}")
                continue
            if not (isinstance(target, type) and issubclass(target, Judge)):
                cls._reject(name, f"entry point '{name}' ({label}) is not a Judge subclass")
                continue
            if name in cls._registry:
                cls._reject(name, f"entry point '{name}' ({label}) collides with a registered type")
                continue
            cls.register(name, target, source=label)

    @classmethod
    def _reject(cls, name: str, reason: str) -> None:
        logger.error("Rejected judge plugin: %s", reason)
        cls._rejected[name] = reason

    @staticmethod
    def _dist_label(ep: Any) -> str:
        dist: Any = getattr(ep, "dist", None)
        if dist is None:
            return "unknown"
        name: str = getattr(dist, "name", None) or dist.metadata["Name"]
        return f"{name} {getattr(dist, 'version', '')}".strip()

    @classmethod
    def clear(cls) -> None:
        """
        Clear all registered judges and reset plugin-loaded state.

        Primarily for testing purposes.
        """
        cls._registry.clear()
        cls._sources.clear()
        cls._rejected.clear()
        cls._plugins_loaded = False
