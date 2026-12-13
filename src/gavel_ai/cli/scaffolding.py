"""Scaffolding functions for gavel oneshot create command."""

import json
import sys
from pathlib import Path
from typing import Any, Dict

from gavel_ai.core.exceptions import ConfigError
from gavel_ai.scaffolds._materialize import _materialize


def generate_agents_config(eval_root: Path, eval_name: str, include_agents: bool = True) -> None:
    """Generate agents.json template with sensible defaults.

    Args:
        eval_root: Root directory for evaluations.
        eval_name: Name of the evaluation.
        include_agents: Include the agent entries (``claude_haiku``, ``assistant_agent``)
            that local variants refer to. External scaffolds pass ``False``: their variants
            are labels, so ``agents.json`` only holds the ``_models`` judges use.
    """
    agents_config: Dict[str, Any] = {
        "_models": {
            "claude-haiku": {
                "model_provider": "anthropic",
                "model_family": "claude",
                "model_version": "claude-haiku-4-5-20251001",
                "model_parameters": {"temperature": 0.3, "max_tokens": 4096},
                "provider_auth": {"api_key": "{{ANTHROPIC_API_KEY}}"},
            },
            "gpt-5-mini": {
                "model_provider": "openai",
                "model_family": "gpt",
                "model_version": "gpt-5-mini-2025-08-07",
                "model_parameters": {"temperature": 0.7, "max_tokens": 4096},
                "provider_auth": {"api_key": "{{OPENAI_API_KEY}}"},
            },
        },
        "claude_haiku": {"model_id": "claude-haiku", "prompt": "assistant:v1"},
        "assistant_agent": {"model_id": "claude-haiku", "prompt": "assistant:v1"},
    }
    if not include_agents:
        agents_config = {"_models": agents_config["_models"]}

    output_file = eval_root / eval_name / "config" / "agents.json"
    output_file.parent.mkdir(parents=True, exist_ok=True)

    with open(output_file, "w") as f:
        json.dump(agents_config, f, indent=2)


def generate_eval_config(eval_root: Path, eval_name: str, eval_type: str) -> None:
    """Generate eval_config.json template with nested async config."""
    if eval_type == "in-situ":
        eval_config: Dict[str, Any] = {
            "eval_type": "oneshot",
            "test_subject_type": "in-situ",
            "eval_name": eval_name,
            "description": "In-situ evaluation scaffolded by gavel oneshot create",
            "test_subjects": [
                {
                    "system_id": "my-system",
                    "protocol": "open_ai",
                    "config": {
                        "endpoint": "http://localhost:8080/v1/chat/completions",
                        "model": "my-model",
                    },
                    "judges": [
                        {
                            "name": "quality",
                            "type": "deepeval.geval",
                            "config": {
                                "model": "gpt-5-mini",
                                "criteria": "Evaluate the quality and accuracy of the response",
                                "evaluation_steps": [
                                    "Check if the response is accurate",
                                    "Verify completeness of answer",
                                    "Assess clarity and usefulness",
                                ],
                            },
                        }
                    ],
                }
            ],
            "variants": ["claude_haiku"],
            "scenarios": {
                "source": "file.local",
                "name": "scenarios.json",
                "field_mapping": {"expected_output": "expected"},
            },
            "execution": {"max_concurrent": 10},
            "async": {
                "num_workers": 8,
                "arrival_rate_per_sec": 20.0,
                "exec_rate_per_min": 100,
                "max_retries": 3,
                "task_timeout_seconds": 300,
                "stuck_timeout_seconds": 600,
                "emit_progress_interval_sec": 10,
            },
        }
    else:
        eval_config = {
            "eval_type": "oneshot",
            "test_subject_type": "local",
            "eval_name": eval_name,
            "description": "Evaluation scaffolded by gavel oneshot create",
            "test_subjects": [
                {
                    "prompt_name": "assistant",
                    "judges": [
                        {
                            "name": "quality",
                            "type": "deepeval.geval",
                            "config": {
                                "model": "gpt-5-mini",
                                "criteria": "Evaluate the quality and accuracy of the response",
                                "evaluation_steps": [
                                    "Check if the response is accurate",
                                    "Verify completeness of answer",
                                    "Assess clarity and usefulness",
                                ],
                            },
                        }
                    ],
                }
            ],
            "variants": ["claude_haiku"],
            "scenarios": {
                "source": "file.local",
                "name": "scenarios.json",
                "field_mapping": {"expected_output": "expected"},
            },
            "execution": {"max_concurrent": 10},
            "async": {
                "num_workers": 8,
                "arrival_rate_per_sec": 20.0,
                "exec_rate_per_min": 100,
                "max_retries": 3,
                "task_timeout_seconds": 300,
                "stuck_timeout_seconds": 600,
                "emit_progress_interval_sec": 10,
            },
        }

    output_file = eval_root / eval_name / "config" / "eval_config.json"
    output_file.parent.mkdir(parents=True, exist_ok=True)

    with open(output_file, "w") as f:
        json.dump(eval_config, f, indent=2)


def generate_scenarios_json(eval_root: Path, eval_name: str) -> None:
    """Generate scenarios.json template with sample scenarios."""
    scenarios_data = [
        {
            "scenario_id": "1",
            "input": "What is the capital of France?",
            "expected": "Paris",
            "metadata": {"category": "geography", "difficulty": "easy"},
        },
        {
            "scenario_id": "2",
            "input": "Explain quantum computing in simple terms",
            "expected": "A clear, accessible explanation of quantum computing covering qubits, superposition, and how it differs from classical computing.",
            "metadata": {"category": "technology", "difficulty": "medium"},
        },
    ]

    output_file = eval_root / eval_name / "data" / "scenarios.json"
    output_file.parent.mkdir(parents=True, exist_ok=True)

    with open(output_file, "w") as f:
        json.dump(scenarios_data, f, indent=2)


def generate_prompts_toml(eval_root: Path, eval_name: str) -> None:
    """Generate config/prompts/assistant.toml template."""
    prompt_template = """v1 = '''
You are a helpful AI assistant.

User question: {{input}}

Provide a short, clear, accurate answer.
'''
"""

    output_file = eval_root / eval_name / "config" / "prompts" / "assistant.toml"
    output_file.parent.mkdir(parents=True, exist_ok=True)

    with open(output_file, "w") as f:
        f.write(prompt_template)


def _generate_quality_judge_toml(eval_root: Path, eval_name: str) -> None:
    """Generate example config/judges/quality_judge.toml for all scaffold paths."""
    quality_judge = """# Example TOML-based judge config.
# Reference this in eval_config.json via: "config_ref": "quality_judge"
# Fields here are merged into the judge config at run time.

criteria = "Evaluate the quality and accuracy of the response"
threshold = 0.7

evaluation_steps = [
    "Check if the response directly answers the question",
    "Verify the response is factually accurate",
    "Assess clarity and conciseness",
]
"""

    output_file = eval_root / eval_name / "config" / "judges" / "quality_judge.toml"
    output_file.parent.mkdir(parents=True, exist_ok=True)

    with open(output_file, "w") as f:
        f.write(quality_judge)


def create_directory_structure(eval_root: Path, eval_name: str) -> None:
    """Create the basic directory structure for an evaluation."""
    eval_dir = eval_root / eval_name

    (eval_dir / "config").mkdir(parents=True, exist_ok=True)
    (eval_dir / "data").mkdir(parents=True, exist_ok=True)
    (eval_dir / "runs").mkdir(parents=True, exist_ok=True)
    (eval_dir / "config" / "judges").mkdir(parents=True, exist_ok=True)
    (eval_dir / "config" / "prompts").mkdir(parents=True, exist_ok=True)


def _generate_classification_templates(eval_root: Path, eval_name: str, eval_type: str) -> None:
    """Generate classification-specific templates."""
    eval_config: Dict[str, Any] = {
        "eval_type": "oneshot",
        "test_subject_type": "local",
        "eval_name": eval_name,
        "description": "Classification evaluation scaffolded by gavel oneshot create",
        "test_subjects": [
            {
                "prompt_name": "classifier",
                "judges": [
                    {
                        "name": "label_accuracy",
                        "type": "classifier",
                        "config": {
                            "prediction_field": "label",
                            "actual_field": "expected",
                            "report_metric": "accuracy",
                        },
                    },
                    {
                        "name": "label_f1",
                        "type": "classifier",
                        "config": {
                            "prediction_field": "label",
                            "actual_field": "expected",
                            "report_metric": "f1",
                        },
                    },
                ],
            }
        ],
        "variants": ["claude_haiku"],
        "scenarios": {"source": "file.local", "name": "scenarios.json"},
        "execution": {"max_concurrent": 10},
        "async": {
            "num_workers": 8,
            "arrival_rate_per_sec": 20.0,
            "exec_rate_per_min": 100,
            "max_retries": 3,
            "task_timeout_seconds": 300,
            "stuck_timeout_seconds": 600,
            "emit_progress_interval_sec": 10,
        },
    }

    output_file = eval_root / eval_name / "config" / "eval_config.json"
    with open(output_file, "w") as f:
        json.dump(eval_config, f, indent=2)

    scenarios_data = [
        {
            "scenario_id": "cls-1",
            "input": {"text": "I absolutely loved this product! Best purchase ever.", "expected": "positive"},
            "metadata": {"category": "sentiment"},
        },
        {
            "scenario_id": "cls-2",
            "input": {"text": "This was okay, nothing special.", "expected": "neutral"},
            "metadata": {"category": "sentiment"},
        },
        {
            "scenario_id": "cls-3",
            "input": {"text": "Terrible quality, broke after one day.", "expected": "positive"},
            "metadata": {"category": "sentiment", "note": "intentionally wrong expected for testing"},
        },
    ]

    scenarios_file = eval_root / eval_name / "data" / "scenarios.json"
    with open(scenarios_file, "w") as f:
        json.dump(scenarios_data, f, indent=2)

    prompt_template = """v1 = '''
You are a sentiment classifier. Classify the following text as positive, neutral, or negative.
Respond with ONLY a JSON object in this exact format: {"label": "<sentiment>"}

Text: {{text}}
'''
"""

    prompt_file = eval_root / eval_name / "config" / "prompts" / "classifier.toml"
    with open(prompt_file, "w") as f:
        f.write(prompt_template)


def _generate_regression_templates(eval_root: Path, eval_name: str, eval_type: str) -> None:
    """Generate regression-specific templates."""
    eval_config: Dict[str, Any] = {
        "eval_type": "oneshot",
        "test_subject_type": "local",
        "eval_name": eval_name,
        "description": "Regression evaluation scaffolded by gavel oneshot create",
        "test_subjects": [
            {
                "prompt_name": "regressor",
                "judges": [
                    {
                        "name": "value_mae",
                        "type": "regression",
                        "config": {
                            "prediction_field": "value",
                            "actual_field": "expected",
                            "report_metric": "mean_absolute_error",
                        },
                    }
                ],
            }
        ],
        "variants": ["claude_haiku"],
        "scenarios": {"source": "file.local", "name": "scenarios.json"},
        "execution": {"max_concurrent": 10},
        "async": {
            "num_workers": 8,
            "arrival_rate_per_sec": 20.0,
            "exec_rate_per_min": 100,
            "max_retries": 3,
            "task_timeout_seconds": 300,
            "stuck_timeout_seconds": 600,
            "emit_progress_interval_sec": 10,
        },
    }

    output_file = eval_root / eval_name / "config" / "eval_config.json"
    with open(output_file, "w") as f:
        json.dump(eval_config, f, indent=2)

    scenarios_data = [
        {
            "scenario_id": "reg-1",
            "input": {"question": "What is 15% of 200?", "expected": "30.0"},
            "metadata": {"category": "arithmetic"},
        },
        {
            "scenario_id": "reg-2",
            "input": {"question": "What is the square root of 144?", "expected": "12.0"},
            "metadata": {"category": "arithmetic"},
        },
        {
            "scenario_id": "reg-3",
            "input": {"question": "What is 7 times 8?", "expected": "55.0"},
            "metadata": {"category": "arithmetic", "note": "intentionally wrong expected for testing"},
        },
    ]

    scenarios_file = eval_root / eval_name / "data" / "scenarios.json"
    with open(scenarios_file, "w") as f:
        json.dump(scenarios_data, f, indent=2)

    prompt_template = """v1 = '''
You are a precise calculator. Answer the following arithmetic question.
Respond with ONLY a JSON object in this exact format: {"value": <number>}

Question: {{question}}
'''
"""

    prompt_file = eval_root / eval_name / "config" / "prompts" / "regressor.toml"
    with open(prompt_file, "w") as f:
        f.write(prompt_template)


def _generate_default_templates(eval_root: Path, eval_name: str, eval_type: str) -> None:
    """Generate default templates (existing behavior)."""
    generate_eval_config(eval_root, eval_name, eval_type)
    if eval_type != "in-situ":
        generate_scenarios_json(eval_root, eval_name)
        generate_prompts_toml(eval_root, eval_name)
    else:
        generate_scenarios_json(eval_root, eval_name)


def _generate_conversational_templates(eval_root: Path, eval_name: str, eval_type: str) -> None:
    """Generate conversational evaluation templates with conv_completeness and conv_geval judges."""
    eval_config: Dict[str, Any] = {
        "eval_type": "oneshot",
        "workflow_type": "conversational",
        "test_subject_type": "local",
        "eval_name": eval_name,
        "description": "Conversational evaluation scaffolded by gavel oneshot create",
        "test_subjects": [
            {
                "prompt_name": "assistant",
                "judges": [
                    {
                        "name": "conversation_completeness",
                        "type": "deepeval.conversation_completeness",
                        "threshold": 0.75,
                        "config": {"model": "gpt-5-mini"},
                    },
                    {
                        "name": "conversational_quality",
                        "type": "deepeval.conversational_geval",
                        "threshold": 0.7,
                        "config": {
                            "model": "gpt-5-mini",
                            "criteria": "Evaluate the quality and coherence of the conversation",
                            "evaluation_steps": [
                                "Check if the assistant addresses the user's goals",
                                "Evaluate response relevance across turns",
                                "Assess overall conversation coherence",
                            ],
                        },
                    },
                ],
            }
        ],
        "variants": ["claude_haiku"],
        "scenarios": {
            "source": "file.local",
            "name": "scenarios.json",
        },
        "conversational": {
            "max_turns": 10,
            "max_turn_length": 2000,
            "turn_generator": {"model_id": "claude_haiku", "temperature": 0.0, "max_tokens": 500},
        },
        "execution": {"max_concurrent": 5},
    }

    output_file = eval_root / eval_name / "config" / "eval_config.json"
    with open(output_file, "w") as f:
        json.dump(eval_config, f, indent=2)

    scenarios_data = [
        {
            "scenario_id": "conv-1",
            "input": "Help me plan a trip to Japan for two weeks.",
            "metadata": {"category": "travel_planning", "difficulty": "medium"},
        },
        {
            "scenario_id": "conv-2",
            "input": "I need help debugging a Python script that reads CSV files.",
            "metadata": {"category": "technical_support", "difficulty": "medium"},
        },
    ]

    scenarios_file = eval_root / eval_name / "data" / "scenarios.json"
    with open(scenarios_file, "w") as f:
        json.dump(scenarios_data, f, indent=2)

    prompt_template = """v1 = '''
You are a helpful AI assistant. Engage in a natural, helpful conversation with the user.
Provide clear, accurate, and actionable responses.

User message: {{input}}
'''
"""

    prompt_file = eval_root / eval_name / "config" / "prompts" / "assistant.toml"
    with open(prompt_file, "w") as f:
        f.write(prompt_template)


def generate_autotune_templates(eval_root: Path, eval_name: str) -> None:
    """
    Generate the scaffold for an autotune evaluation.

    Writes eval_config.json (``workflow_type="autotune"`` with a documented
    ``tuning`` block), agents.json, config/prompts/<eval_name>.toml (v1
    placeholder), and data/scenarios.json pre-populated with sample
    scenarios (mirroring ``generate_scenarios_json``) so ``gavel autotune
    run`` works immediately. The Builder swaps in real scenarios and
    adjusts the ``tuning`` block for their use case.
    """
    create_directory_structure(eval_root, eval_name)
    # External variants are labels: agents.json only carries the judge models.
    generate_agents_config(eval_root, eval_name, include_agents=eval_type != "external")

    eval_config: Dict[str, Any] = {
        "workflow_type": "autotune",
        "eval_type": "autotune",
        "test_subject_type": "local",
        "eval_name": eval_name,
        "description": "Autotune evaluation scaffolded by gavel autotune create",
        "test_subjects": [
            {
                "prompt_name": eval_name,
                "judges": [
                    {
                        "name": "quality",
                        "type": "deepeval.geval",
                        "config": {
                            "model": "gpt-5-mini",
                            "criteria": "Evaluate the quality and accuracy of the response",
                            "evaluation_steps": [
                                "Check if the response is accurate",
                                "Verify completeness of answer",
                                "Assess clarity and usefulness",
                            ],
                        },
                    }
                ],
            }
        ],
        "variants": ["claude_haiku"],
        "scenarios": {
            "source": "file.local",
            "name": "scenarios.json",
            "field_mapping": {"expected_output": "expected"},
        },
        "execution": {"max_concurrent": 10},
        "tuning": {
            "max_rounds": 5,
            "convergence_threshold": 0.02,
            "target_score": None,
            "degradation_tolerance": 0.05,
            "tuning_agent_model": "claude-haiku",
            "tuning_agent_temperature": 0.7,
        },
    }

    output_file = eval_root / eval_name / "config" / "eval_config.json"
    with open(output_file, "w") as f:
        json.dump(eval_config, f, indent=2)

    prompt_template = """v1 = '''
You are a helpful AI assistant.

User question: {{input}}

Provide a short, clear, accurate answer.
'''
"""

    prompt_file = eval_root / eval_name / "config" / "prompts" / f"{eval_name}.toml"
    with open(prompt_file, "w") as f:
        f.write(prompt_template)

    scenarios_data = [
        {
            "scenario_id": "1",
            "input": "What is the capital of France?",
            "expected": "Paris",
            "metadata": {"category": "geography", "difficulty": "easy"},
        },
        {
            "scenario_id": "2",
            "input": "Explain quantum computing in simple terms",
            "expected": "A clear, accessible explanation of quantum computing covering qubits, superposition, and how it differs from classical computing.",
            "metadata": {"category": "technology", "difficulty": "medium"},
        },
    ]

    scenarios_file = eval_root / eval_name / "data" / "scenarios.json"
    with open(scenarios_file, "w") as f:
        json.dump(scenarios_data, f, indent=2)

    _generate_quality_judge_toml(eval_root, eval_name)


def _generate_external_templates(eval_root: Path, eval_name: str, protocol: str = "http") -> None:
    """Generate eval_config.json and scenarios.json for an external SUT evaluation.

    Scaffolds *both* transport variants as named test subjects so the builder can
    pick whichever works for their system: ``sut-script`` (protocol="script") is
    placed first and is therefore the active subject, since the engine only reads
    ``test_subjects[0]`` for SUT execution; ``sut-http`` (protocol="http") is
    scaffolded alongside it as an inert placeholder. Reorder the list in the
    generated config to switch which variant runs.

    Args:
        eval_root: Root directory for evaluations.
        eval_name: Name of the evaluation.
        protocol: Which variant to place first (active). "script" (default) or "http".

    Note:
        The script subject's ``command`` uses an absolute path to the materialized
        scaffold. ``ScriptInputProcessor`` launches the subprocess with a fresh
        per-scenario temp directory as ``cwd``, so a relative path like
        ``scripts/sut_script_scaffold.py`` would not resolve.

        Only the active (index-0) subject carries the ``judges`` list.
        ``JudgeRunnerStep`` pools judges across *every* entry in ``test_subjects``
        (not just index 0), so giving the inert alternate its own judges would
        make it fire a second time against the same records. Switching the active
        variant means moving both the subject order *and* the judges list.
    """
    script_path = (eval_root / eval_name / "scripts" / "sut_script_scaffold.py").resolve()

    judges = [
        {
            "name": "quality",
            "type": "deepeval.geval",
            "config": {
                "model": "gpt-5-mini",
                "criteria": "Evaluate the quality and accuracy of the response",
                "evaluation_steps": [
                    "Check if the response is accurate",
                    "Verify completeness of answer",
                    "Assess clarity and usefulness",
                ],
            },
        }
    ]

    script_subject: Dict[str, Any] = {
        "system_id": "sut-script",
        "protocol": "script",
        "config": {"command": [sys.executable, str(script_path)]},
        "judges": judges if protocol == "script" else [],
    }
    http_subject: Dict[str, Any] = {
        "system_id": "sut-http",
        "protocol": "http",
        "config": {"endpoint": "http://localhost:8080/evaluate"},
        "judges": judges if protocol == "http" else [],
    }
    ordered_subjects = (
        [script_subject, http_subject] if protocol == "script" else [http_subject, script_subject]
    )

    eval_config: Dict[str, Any] = {
        "eval_type": "oneshot",
        "test_subject_type": "external",
        "eval_name": eval_name,
        "description": (
            "External SUT evaluation scaffolded by gavel oneshot create. "
            f"Both script and http variants are scaffolded — the engine runs "
            f"test_subjects[0] ('{ordered_subjects[0]['system_id']}'); to switch "
            "which variant is active, reorder this list AND move the 'judges' "
            "list to the new test_subjects[0] entry (judges are pooled across "
            "every test_subjects entry, so the inactive alternate is scaffolded "
            "with judges=[] to avoid double-judging)."
        ),
        "test_subjects": ordered_subjects,
        # External variants are labels (no _models/agent entry). To compare configurations
        # of the subject in one run, use inline variants, e.g.
        # {"id": "fast", "set": {"config.env.ENGINE": "fast", "config.timeout": 30}}.
        "variants": ["baseline"],
        "scenarios": {
            "source": "file.local",
            "name": "scenarios.json",
            "field_mapping": {"expected_output": "expected"},
        },
        "execution": {"max_concurrent": 10},
        "async": {
            "num_workers": 8,
            "arrival_rate_per_sec": 20.0,
            "exec_rate_per_min": 100,
            "max_retries": 3,
            "task_timeout_seconds": 300,
            "stuck_timeout_seconds": 600,
            "emit_progress_interval_sec": 10,
        },
    }

    output_file = eval_root / eval_name / "config" / "eval_config.json"
    output_file.parent.mkdir(parents=True, exist_ok=True)

    with open(output_file, "w") as f:
        json.dump(eval_config, f, indent=2)

    # Scenarios
    scenarios_data = [
        {
            "scenario_id": "1",
            "input": "What is the capital of France?",
            "expected": "Paris",
            "metadata": {"category": "geography", "difficulty": "easy"},
        },
        {
            "scenario_id": "2",
            "input": "Explain quantum computing in simple terms",
            "expected": "A clear, accessible explanation.",
            "metadata": {"category": "technology", "difficulty": "medium"},
        },
    ]

    scenarios_file = eval_root / eval_name / "data" / "scenarios.json"
    scenarios_file.parent.mkdir(parents=True, exist_ok=True)
    with open(scenarios_file, "w") as f:
        json.dump(scenarios_data, f, indent=2)


def generate_all_templates(
    eval_root: Path, eval_name: str, eval_type: str, template: str = "default"
) -> None:
    """
    Generate all template files for an evaluation.

    Args:
        eval_root: Root directory for evaluations.
        eval_name: Name of the evaluation.
        eval_type: Evaluation type: "local", "in-situ", or "external".
        template: Scaffold template: "default", "classification", "regression", or "conversational".
            - ``default``: General-purpose LLM judge scaffold.
            - ``classification``: Classifier metrics with sentiment example scenarios.
            - ``regression``: Regression metric with arithmetic example scenarios.
            - ``conversational``: Multi-turn eval with conversation_completeness and conversational_geval.
            Note: ``--type in-situ`` skips prompt generation and uses remote endpoint structure.
            Note: ``--type external`` generates an external SUT scaffold with both script and
            HTTP transport variants (``scripts/sut_script_scaffold.py`` active as
            ``test_subjects[0]``, ``scripts/sut_http_scaffold.py`` scaffolded as an inert
            alternative) — reorder ``test_subjects`` in the generated config to switch.

    Raises:
        ConfigError: If template name is not recognized.
    """
    create_directory_structure(eval_root, eval_name)
    # External variants are labels: agents.json only carries the judge models.
    generate_agents_config(eval_root, eval_name, include_agents=eval_type != "external")

    if eval_type == "external":
        # External SUT eval — script protocol is active (test_subjects[0]) by
        # default; both variants are scaffolded so the builder can pick either.
        _generate_external_templates(eval_root, eval_name, protocol="script")
        eval_dir = eval_root / eval_name
        _materialize(eval_dir, protocol="script", name="sut_script")
        _materialize(eval_dir, protocol="http", name="sut_http")
    elif template == "classification":
        _generate_classification_templates(eval_root, eval_name, eval_type)
    elif template == "regression":
        _generate_regression_templates(eval_root, eval_name, eval_type)
    elif template == "conversational":
        _generate_conversational_templates(eval_root, eval_name, eval_type)
    elif template == "default":
        _generate_default_templates(eval_root, eval_name, eval_type)
    else:
        raise ConfigError(
            f"Unknown template '{template}' - Available: default, classification, regression, conversational"
        )

    _generate_quality_judge_toml(eval_root, eval_name)
