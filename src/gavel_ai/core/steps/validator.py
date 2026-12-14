"""
Validator step for OneShot workflow.

Validates all configurations before execution:
- eval_config loadable and valid
- agents.json exists (and has _models for local evals)
- scenarios list not empty
- variants resolve through core/variants.py (the resolver the processor uses)
- prompts exist for referenced test_subjects

Per Tech Spec 3.9: Extracted from run() lines 126-143.
"""

import difflib
import json
import logging
from collections import Counter
from typing import Any, Dict, List, Optional, cast

from gavel_ai.core.contexts import RunContext
from gavel_ai.core.exceptions import ConfigError, ValidationError
from gavel_ai.core.judge_specs import build_judge_specs
from gavel_ai.core.steps.base import Step, StepPhase, ValidationResult
from gavel_ai.core.steps.judge_runner import find_varying_placeholders, prepare_judge_configs
from gavel_ai.core.variants import (
    LocalVariant,
    ResolvedVariant,
    VariantConfigError,
    resolve_variants,
)
from gavel_ai.judges.judge_registry import JudgeRegistry
from gavel_ai.models.config import EvalConfig, get_trials


class ValidatorStep(Step):
    """
    Validates all configurations before workflow execution.

    Sets context.validation_result with validation outcome.
    """

    def __init__(self, logger: logging.Logger):
        super().__init__(logger)

    @property
    def phase(self) -> StepPhase:
        return StepPhase.VALIDATION

    def _fail(
        self,
        context: RunContext,
        errors: List[str],
        warnings: List[str],
        message: str,
        hint: str,
    ) -> None:
        """Record a validation failure on the context and raise ConfigError."""
        errors.append(message)
        context.validation_result = ValidationResult(
            is_valid=False, errors=errors, warnings=warnings
        )
        raise ConfigError(f"Validation failed: {message} - {hint}")

    def _check_identity_uniqueness(
        self,
        eval_config: EvalConfig,
        context: RunContext,
        errors: List[str],
        warnings: List[str],
    ) -> None:
        """Reject duplicate variant ids and duplicate judge ids across all test_subjects."""
        dup_variants: List[str] = sorted(
            v for v, n in Counter(eval_config.variant_ids()).items() if n > 1
        )
        if dup_variants:
            self._fail(
                context, errors, warnings,
                f"duplicate variants {dup_variants} in eval_config.variants",
                "List each variant once; variant ids identify records",
            )
        judge_ids: Counter = Counter(
            judge.judge_id
            for subject in eval_config.test_subjects
            for judge in (subject.judges or [])
        )
        dup_judges: List[str] = sorted(j for j, n in judge_ids.items() if n > 1)
        if dup_judges:
            self._fail(
                context, errors, warnings,
                f"duplicate judge ids {dup_judges} across test_subjects",
                "Give each judge a unique name (external judges use system_id or name)",
            )

    def _warn_unknown_top_level_keys(self, context: RunContext, warnings: List[str]) -> None:
        """WARN (with a closest-match suggestion) for top-level keys EvalConfig would ignore."""
        path = context.eval_context.config_dir / "eval_config.json"
        try:
            raw: Any = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return
        if not isinstance(raw, dict):
            return
        known: List[str] = []
        for name, field in EvalConfig.model_fields.items():
            known.append(name)
            if field.alias:
                known.append(field.alias)
        for key in raw:
            if key in known or key.startswith("_") or key == "$schema":
                continue
            close: List[str] = difflib.get_close_matches(key, known, n=1, cutoff=0.7)
            hint: str = f" Did you mean '{close[0]}'?" if close else ""
            msg = f"eval_config.json: unknown key '{key}' is ignored.{hint}"
            warnings.append(msg)
            self.logger.warning(msg)

    def _validate_gates(
        self,
        eval_config: EvalConfig,
        context: RunContext,
        errors: List[str],
        warnings: List[str],
    ) -> None:
        """Check gate rules against the configured judges and variants (JSON-path messages)."""
        gates = eval_config.gates
        if gates is None or not gates.rules:
            return
        judge_ids: List[str] = [
            judge.judge_id for subject in eval_config.test_subjects for judge in (subject.judges or [])
        ]
        thresholds: Dict[str, Optional[float]] = {}
        if any(rule.min_pass_rate is not None for rule in gates.rules):
            prepared = prepare_judge_configs(context, run_preflight=False)
            specs = build_judge_specs(prepared, context.eval_context.eval_dir)
            thresholds = {spec.judge_id: spec.threshold for spec in specs}
        for i, rule in enumerate(gates.rules):
            path: str = f"gates.rules[{i}]"
            if rule.judge != "*" and rule.judge not in judge_ids:
                self._fail(
                    context, errors, warnings,
                    f"{path}.judge: unknown judge '{rule.judge}' (configured: {', '.join(judge_ids) or 'none'})",
                    "Use the judge's name (external judges: system_id)",
                )
            if rule.variant is not None and rule.variant not in eval_config.variant_ids():
                self._fail(
                    context, errors, warnings,
                    f"{path}.variant: '{rule.variant}' is not in variants {eval_config.variant_ids()}",
                    "Use one of the configured variant ids",
                )
            if rule.min_pass_rate is not None and thresholds.get(rule.judge) is None:
                self._fail(
                    context, errors, warnings,
                    f"{path}.min_pass_rate: judge '{rule.judge}' has no effective threshold",
                    "Set a threshold on the judge, or use min_mean instead",
                )

    def _warn_trials_with_seed(
        self, eval_config: EvalConfig, resolved: List[ResolvedVariant], warnings: List[str]
    ) -> None:
        """Warn when trials > 1 and a variant's resolved model_parameters pins a seed."""
        if get_trials(eval_config) <= 1:
            return
        for variant in resolved:
            if isinstance(variant, LocalVariant) and "seed" in variant.model_def.model_parameters:
                msg = (
                    f"Variant '{variant.id}' sets model_parameters.seed with trials > 1 - "
                    "trials may return identical samples, understating run-to-run variance"
                )
                warnings.append(msg)
                self.logger.warning(msg)

    def _resolve_variants(
        self,
        eval_config: EvalConfig,
        agents_config: Dict[str, Any],
        context: RunContext,
        errors: List[str],
        warnings: List[str],
    ) -> List[ResolvedVariant]:
        """Resolve every variant with the processor's resolver; report all problems at once."""

        def prompt_exists(prompt_ref: str) -> bool:
            try:
                context.eval_context.get_prompt(prompt_ref)
            except Exception:  # noqa: BLE001 - any lookup failure means "not found"
                return False
            return True

        try:
            return resolve_variants(eval_config, agents_config, prompt_exists)
        except VariantConfigError as e:
            for problem in e.problems:
                self.logger.error(problem)
            errors.extend(e.problems)
            context.validation_result = ValidationResult(
                is_valid=False, errors=errors, warnings=warnings
            )
            raise ConfigError(
                f"Validation failed: {'; '.join(e.problems)} - "
                "Fix the variants in eval_config.json (see docs/specs/schema-configs.md)"
            ) from e

    def _validate_judges(
        self,
        eval_config: EvalConfig,
        context: RunContext,
        scenarios: List[Any],
        errors: List[str],
        warnings: List[str],
    ) -> None:
        """Construct every in-process judge and run its preflight; no model is called.

        Raises:
            ConfigError: Naming the judge's config path for an unregistered type, a
                constructor error, a failing ``preflight``, or a ``{{key}}`` criteria
                placeholder whose value differs across scenarios.
        """
        locations: List[str] = [
            f"test_subjects[{i}].judges[{j}]"
            for i, subject in enumerate(eval_config.test_subjects)
            for j in range(len(subject.judges or []))
        ]
        if not locations:
            return
        prepared = prepare_judge_configs(context, run_preflight=False)
        for location, cfg in zip(locations, prepared.configs, strict=True):
            if cfg.protocol in ("http", "script"):
                continue
            if JudgeRegistry.get_class(cfg.type) is None:
                self._fail(
                    context, errors, warnings,
                    f"{location}: judge type '{cfg.type}' is not registered "
                    f"(available: {', '.join(JudgeRegistry.list_available())})",
                    "Check the type spelling or install the plugin that provides it",
                )
            try:
                instance = JudgeRegistry.create(cfg)
                preflight = getattr(instance, "preflight", None)
                if callable(preflight):
                    preflight(scenarios)
            except Exception as e:  # noqa: BLE001 - re-raised as a located ConfigError
                self._fail(
                    context, errors, warnings,
                    f"{location} ('{cfg.name}', type '{cfg.type}'): {e}",
                    "Fix the judge configuration or the scenarios it refers to",
                )
        for location, cfg in zip(locations, prepared.resolved, strict=True):
            varying = find_varying_placeholders(cfg, scenarios)
            if varying:
                detail = "; ".join(f"{{{{{k}}}}} in {', '.join(w)}" for k, w in varying.items())
                self._fail(
                    context, errors, warnings,
                    f"{location} ('{cfg.name}'): placeholder(s) differ across scenarios ({detail}) "
                    "but criteria are rendered once per judge",
                    "Use scenarios.field_mapping to give the judge per-scenario values",
                )

    async def execute(self, context: RunContext) -> None:
        """
        Validate all configs.

        Args:
            context: RunContext for reading configs and writing validation result

        Raises:
            ConfigError: If config loading fails
            ValidationError: If validation fails
        """
        errors: List[str] = []
        warnings: List[str] = []

        self.logger.info(f"Validating configuration for '{context.eval_context.eval_name}'")

        # 1. Validate eval_config loadable
        try:
            eval_config = context.eval_context.eval_config.read()
            self.logger.debug(
                f"eval_config loaded: test_subject_type={eval_config.test_subject_type}"
            )
        except ConfigError as e:
            errors.append(f"Failed to load eval_config: {e}")
            context.validation_result = ValidationResult(
                is_valid=False, errors=errors, warnings=warnings
            )
            raise ConfigError(
                f"Validation failed: {errors[0]} - Check eval_config.json exists and is valid"
            ) from e

        # 2. Validate agents.json exists and has required sections
        try:
            agents_config = context.eval_context.agents.read()
            self.logger.debug("agents.json loaded")
        except ConfigError as e:
            errors.append(f"Failed to load agents.json: {e}")
            context.validation_result = ValidationResult(
                is_valid=False, errors=errors, warnings=warnings
            )
            raise ConfigError(
                f"Validation failed: {errors[0]} - Check agents.json exists and is valid"
            ) from e

        # 3. Validate _models section exists (external variants are labels: no model needed)
        models = agents_config.get("_models", {})
        if not models and eval_config.test_subject_type == "local":
            errors.append("agents.json missing '_models' section")
            context.validation_result = ValidationResult(
                is_valid=False, errors=errors, warnings=warnings
            )
            raise ConfigError(
                "Validation failed: agents.json missing '_models' section - "
                "Add '_models' with model definitions"
            )

        # 4. Validate test_subjects exist and not empty
        if not eval_config.test_subjects:
            errors.append("eval_config missing 'test_subjects' or empty")
            context.validation_result = ValidationResult(
                is_valid=False, errors=errors, warnings=warnings
            )
            raise ConfigError(
                "Validation failed: eval_config missing 'test_subjects' - "
                "Add at least one test subject"
            )

        # 5. Validate variants exist and not empty
        if not eval_config.variants:
            errors.append("eval_config missing 'variants' or empty")
            context.validation_result = ValidationResult(
                is_valid=False, errors=errors, warnings=warnings
            )
            raise ConfigError(
                "Validation failed: eval_config missing 'variants' - Add at least one variant"
            )

        # 5b. Variant ids and judge ids must be unique (they are record identity)
        self._check_identity_uniqueness(eval_config, context, errors, warnings)

        # 5b'. The statistics reference variant must be one of the variant ids
        reference: Optional[str] = eval_config.stats.reference_variant
        if reference is not None and reference not in eval_config.variant_ids():
            self._fail(
                context,
                errors,
                warnings,
                f"stats.reference_variant '{reference}' is not in variants "
                f"{eval_config.variant_ids()}",
                "Set stats.reference_variant to one of the configured variant ids",
            )

        # 6. Variants resolve (paths, values, bases, identical arms; autotune prompt guard)
        #    through the same resolver the processor uses, before any model is called.
        resolved: List[ResolvedVariant] = self._resolve_variants(
            cast(EvalConfig, eval_config), agents_config, context, errors, warnings
        )

        # 6b. Seeded variants repeat identical samples across trials
        self._warn_trials_with_seed(eval_config, resolved, warnings)

        # 7. Validate prompts exist for each test_subject (local evals only)
        if eval_config.test_subject_type == "local":
            for subject in eval_config.test_subjects:
                if subject.prompt_name:
                    try:
                        context.eval_context.get_prompt(f"{subject.prompt_name}:latest")
                    except Exception:
                        errors.append(f"Prompt '{subject.prompt_name}' not found in config/prompts/")
                        context.validation_result = ValidationResult(
                            is_valid=False, errors=errors, warnings=warnings
                        )
                        raise ConfigError(
                            f"Validation failed: prompt '{subject.prompt_name}' not found - "
                            f"Add config/prompts/{subject.prompt_name}.toml"
                        )

        # 9. Validate scenarios not empty and IDs are unique
        scenarios: List[Any] = []
        try:
            scenarios = context.eval_context.scenarios.read()
            if not scenarios:
                errors.append("No scenarios found")
                context.validation_result = ValidationResult(
                    is_valid=False, errors=errors, warnings=warnings
                )
                raise ValidationError(
                    "Validation failed: No scenarios found - "
                    "Add scenarios to data/scenarios.json"
                )
            ids = [s.scenario_id for s in scenarios]
            seen: set[str] = set()
            duplicates: List[str] = []
            for sid in ids:
                if sid in seen:
                    duplicates.append(sid)
                seen.add(sid)
            if duplicates:
                errors.append(f"Duplicate scenario IDs: {duplicates}")
                context.validation_result = ValidationResult(
                    is_valid=False, errors=errors, warnings=warnings
                )
                raise ConfigError(
                    f"Validation failed: duplicate scenario IDs {duplicates} - "
                    f"Each scenario must have a unique id"
                )
        except (ValidationError, ConfigError):
            raise
        except Exception:
            pass  # Scenarios may not be present for all workflow types

        # 10. Judges: constructible, registered, scenario data satisfies each preflight
        self._validate_judges(eval_config, context, scenarios, errors, warnings)

        # 11. Gates refer to configured judges/variants; unknown top-level keys are flagged
        self._validate_gates(eval_config, context, errors, warnings)
        self._warn_unknown_top_level_keys(context, warnings)

        # All validations passed
        context.validation_result = ValidationResult(is_valid=True, errors=[], warnings=warnings)

        self.logger.info("Validation passed")
