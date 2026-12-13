"""
Unit tests for ScenarioProcessorStep template rendering.

Tests:
- Template rendering with various variable formats
- Error handling for missing/invalid templates
- PromptInput creation with metadata
"""

import logging
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from gavel_ai.core.exceptions import ConfigError, ProcessorError
from gavel_ai.core.steps.scenario_processor import (
    ScenarioProcessorStep,
    build_http_inputs,
    build_script_inputs,
    script_timeout,
)
from gavel_ai.models.runtime import (
    Input,
    PromptInput,
    RemoteSystemInput,
    Scenario,
    ScriptSystemInput,
)


@pytest.fixture
def logger() -> logging.Logger:
    """Provide a logger for testing."""
    return logging.getLogger("test")


@pytest.fixture
def step(logger: logging.Logger) -> ScenarioProcessorStep:
    """Provide a ScenarioProcessorStep instance."""
    return ScenarioProcessorStep(logger)


@pytest.mark.unit
class TestScenarioProcessorStep:
    """Test ScenarioProcessorStep functionality (uses {{var}} syntax)."""

    def test_render_template_basic(self, step: ScenarioProcessorStep) -> None:
        """Test basic template rendering with dict variables."""
        template = "Extract headlines from: {{html}}"
        variables = {"html": "<h1>Breaking News</h1>"}

        result = step._render_template(template, variables)

        assert result == "Extract headlines from: <h1>Breaking News</h1>"

    def test_render_template_multiple_vars(self, step: ScenarioProcessorStep) -> None:
        """Test template rendering with multiple variables."""
        template = "Analyze {{site}}: {{content}}"
        variables = {"site": "news.com", "content": "Breaking story"}

        result = step._render_template(template, variables)

        assert "news.com" in result
        assert "Breaking story" in result

    def test_render_template_missing_variable(self, step: ScenarioProcessorStep) -> None:
        """Test that missing variable raises ProcessorError."""
        template = "Site: {{site}}, HTML: {{html}}"
        variables = {"site": "www.example.com"}  # html is missing

        with pytest.raises(ProcessorError, match="not found in scenario"):
            step._render_template(template, variables)

    def test_render_template_ignores_malformed_braces(self, step: ScenarioProcessorStep) -> None:
        """Test that single braces and braces containing spaces (not valid identifiers) are left unchanged."""
        # {{not_a_var_because_spaces are_ok}} is left unchanged: the space breaks the
        # identifier match, so the regex never matches it. Note: a syntactically valid
        # unknown placeholder like {{unknown_key}} would raise ProcessorError, not pass through.
        template = "JSON: {key: value} and {{not_a_var_because_spaces are_ok}} {{valid}}"
        variables = {"valid": "YES"}

        result = step._render_template(template, variables)

        assert "{key: value}" in result
        assert "YES" in result

    def test_render_template_empty_variables(self, step: ScenarioProcessorStep) -> None:
        """Test template rendering with no substitution markers."""
        template = "Process this static prompt"
        variables: dict = {}

        result = step._render_template(template, variables)

        assert result == "Process this static prompt"

    def test_render_template_complex_flat_vars(
        self, step: ScenarioProcessorStep
    ) -> None:
        """Test template rendering with multiple flat variables."""
        template = "Domain: {{domain}}, Topic: {{topic}}, Sentiment: {{sentiment}}"
        variables = {
            "domain": "news.com",
            "topic": "technology",
            "sentiment": "positive",
        }

        result = step._render_template(template, variables)

        assert "news.com" in result
        assert "technology" in result
        assert "positive" in result

    def test_prompt_input_creation_with_metadata(self) -> None:
        """Test PromptInput creation with preserved metadata."""
        prompt_input = PromptInput(
            id="scenario-1",
            user="Extracted prompt",
            system=None,
            metadata={
                "scenario_input": {"html": "...", "site": "example.com"},
                "template": "default:v1",
                "original_metadata_key": "value",
            },
        )

        assert prompt_input.id == "scenario-1"
        assert prompt_input.user == "Extracted prompt"
        assert prompt_input.system is None
        assert prompt_input.metadata["template"] == "default:v1"
        assert prompt_input.metadata["original_metadata_key"] == "value"

    def test_prompt_input_json_roundtrip(self) -> None:
        """Test PromptInput can be serialized and deserialized."""
        original = PromptInput(
            id="scenario-1",
            user="Extracted prompt with {{ variable }}",
            system="System instructions",
            metadata={"key": "value"},
        )

        # Serialize to dict
        data = original.model_dump()
        assert data["user"] == "Extracted prompt with {{ variable }}"
        assert data["system"] == "System instructions"

        # Deserialize from dict
        restored = PromptInput(**data)
        assert restored.id == original.id
        assert restored.user == original.user
        assert restored.system == original.system
        assert restored.metadata == original.metadata


@pytest.mark.unit
class TestScenarioProcessorStepIntegration:
    """Integration tests for template rendering scenarios."""

    def test_render_headline_extraction_prompt(self, step: ScenarioProcessorStep) -> None:
        """Test rendering a realistic headline extraction prompt."""
        template = (
            "You are a news content analyzer. Extract headlines from the following HTML.\n"
            "Return ONLY a JSON object with a 'stories' array.\n\n"
            "HTML Content:\n{{html}}\n\n"
            "Website: {{site}}"
        )
        variables = {
            "html": "<h1>Breaking News</h1>\n<h2>Story 2</h2>",
            "site": "www.bbc.com",
        }

        result = step._render_template(template, variables)

        assert "You are a news content analyzer" in result
        assert "Breaking News" in result
        assert "www.bbc.com" in result

    def test_render_api_call_prompt(self, step: ScenarioProcessorStep) -> None:
        """Test rendering a prompt for API-based evaluation with JSON in template."""
        template = (
            "Call the following API:\n"
            "Endpoint: {{endpoint}}\n"
            "Method: {{method}}\n"
            'Body: {"text": "sample"}\n'
            "Input: {{body}}"
        )
        variables = {
            "endpoint": "https://api.example.com/analyze",
            "method": "POST",
            "body": "some input",
        }

        result = step._render_template(template, variables)

        assert "https://api.example.com/analyze" in result
        assert "POST" in result
        assert '{"text": "sample"}' in result


# --------------------------------------------------------------------------- input builders

SCENARIOS: List[Scenario] = [
    Scenario(id="s1", input={"text": "alpha"}, metadata={"lang": "en"}),
    Scenario(id="s2", input="plain beta"),
]


@pytest.mark.unit
class TestBuildHttpInputs:
    def test_one_input_per_scenario_with_variant_config(self) -> None:
        config: Dict[str, Any] = {
            "endpoint": "http://sut.local/v2",
            "headers": {"X-Team": "evals"},
            "auth": {"bearer_token": "{{TOKEN}}"},
        }
        inputs: List[Input] = build_http_inputs(config, SCENARIOS)

        assert [i.id for i in inputs] == ["s1", "s2"]
        first: Input = inputs[0]
        assert isinstance(first, RemoteSystemInput)
        assert first.endpoint == "http://sut.local/v2"
        assert first.method == "POST"
        assert first.headers == {"X-Team": "evals"}
        assert first.auth == {"bearer_token": "{{TOKEN}}"}
        assert first.body == {
            "scenario_id": "s1",
            "scenario_input": {"text": "alpha"},
            "rendered_prompt": str({"text": "alpha"}),
            "custom_config": config,
            "metadata": {"lang": "en"},
        }
        assert "metadata" not in (inputs[1].body or {})

    def test_missing_endpoint_keeps_message(self) -> None:
        with pytest.raises(ConfigError) as info:
            build_http_inputs({"method": "POST"}, SCENARIOS)
        assert str(info.value) == (
            "TestSubject.config.endpoint is required for protocol='http' - "
            "Add endpoint to test_subjects[0].config in eval_config.json"
        )


@pytest.mark.unit
class TestBuildScriptInputs:
    def test_one_input_per_scenario_with_env_and_filenames(self) -> None:
        config: Dict[str, Any] = {
            "command": ["python", "sut.py", 3],
            "env": {"ENGINE": "whisper"},
            "response_filename": "out.json",
        }
        inputs: List[Input] = build_script_inputs(config, SCENARIOS)

        first: Input = inputs[0]
        assert isinstance(first, ScriptSystemInput)
        assert first.command == ["python", "sut.py", "3"]
        assert first.env == {"ENGINE": "whisper"}
        assert first.request_filename == "request.json"
        assert first.response_filename == "out.json"
        assert first.request_payload["custom_config"] == config
        assert first.request_payload["metadata"] == {"lang": "en"}

    def test_env_defaults_to_empty(self) -> None:
        (first, _) = build_script_inputs({"command": ["python", "sut.py"]}, SCENARIOS)
        assert isinstance(first, ScriptSystemInput)
        assert first.env == {}

    @pytest.mark.parametrize("command", [None, [], "python sut.py"])
    def test_bad_command_keeps_message(self, command: Any) -> None:
        with pytest.raises(ConfigError) as info:
            build_script_inputs({"command": command}, SCENARIOS)
        assert str(info.value) == (
            "TestSubject.config.command is required and must be a list for protocol='script' - "
            "Add command to test_subjects[0].config in eval_config.json"
        )

    @pytest.mark.parametrize("env", [{"N": 1}, ["ENGINE=x"], "ENGINE=x"])
    def test_non_string_env_is_rejected(self, env: Any) -> None:
        with pytest.raises(ConfigError, match="config.env must map names to string values"):
            build_script_inputs({"command": ["python"], "env": env}, SCENARIOS)


@pytest.mark.unit
class TestScriptTimeout:
    @pytest.mark.parametrize("config, expected", [({}, 300), ({"timeout": 5}, 5), ({"timeout": 0.5}, 0.5)])
    def test_config_timeout_or_default(self, config: Dict[str, Any], expected: float) -> None:
        assert script_timeout(config, 300) == expected

    @pytest.mark.parametrize("timeout", [0, -1, "30", True])
    def test_invalid_timeout_is_rejected(self, timeout: Any) -> None:
        with pytest.raises(ConfigError, match="config.timeout must be a positive number"):
            script_timeout({"timeout": timeout}, 300)
