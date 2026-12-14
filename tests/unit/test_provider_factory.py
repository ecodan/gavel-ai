"""
Unit tests for provider factory.

Tests Pydantic-AI integration and provider abstraction.
"""

from types import SimpleNamespace
from typing import Any, List
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

from gavel_ai.core.exceptions import ProcessorError
from gavel_ai.models.agents import ModelDefinition
from gavel_ai.providers.factory import ProviderFactory, ProviderResult, usage_tokens

pytestmark = pytest.mark.unit


def _usage_agent(text: str, input_tokens: int, output_tokens: int) -> Agent:
    """A real pydantic-ai agent whose model reports the given token usage."""

    def respond(messages: List[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[TextPart(text)],
            usage=RequestUsage(input_tokens=input_tokens, output_tokens=output_tokens),
        )

    return Agent(FunctionModel(respond))


class TestProviderFactory:
    """Test provider factory initialization and configuration."""

    def test_factory_initialization(self):
        """Test factory can be initialized."""
        factory = ProviderFactory()
        assert factory is not None

    @patch("gavel_ai.providers.factory.models.infer_model")
    @patch("gavel_ai.providers.factory.Agent")
    def test_create_agent_with_anthropic_provider(self, MockAgent, mock_infer_model):
        """Test creating agent with Anthropic provider."""
        model_def = ModelDefinition(
            model_provider="anthropic",
            model_family="claude",
            model_version="claude-3-5-sonnet-latest",
            model_parameters={"temperature": 0.7, "max_tokens": 4096},
            provider_auth={"api_key": "test-key"},
        )

        mock_model = MagicMock()
        mock_infer_model.return_value = mock_model

        mock_agent = MagicMock()
        MockAgent.return_value = mock_agent

        factory = ProviderFactory()
        agent = factory.create_agent(model_def)

        assert agent is not None
        # Verify infer_model was called with correct model string
        mock_infer_model.assert_called_once()
        call_args = mock_infer_model.call_args
        assert call_args[0][0] == "anthropic:claude-3-5-sonnet-latest"
        assert "provider_factory" in call_args[1]
        # Verify Agent was created with the model from infer_model and output_type=str
        MockAgent.assert_called_once_with(
            model=mock_model, output_type=str, model_settings={"temperature": 0.7, "max_tokens": 4096}
        )

    @patch("gavel_ai.providers.factory.models.infer_model")
    @patch("gavel_ai.providers.factory.Agent")
    def test_create_agent_with_openai_provider(self, MockAgent, mock_infer_model):
        """Test creating agent with OpenAI provider."""
        model_def = ModelDefinition(
            model_provider="openai",
            model_family="gpt",
            model_version="gpt-4",
            model_parameters={"temperature": 0.7, "max_tokens": 2000},
            provider_auth={"api_key": "test-key"},
        )

        mock_model = MagicMock()
        mock_infer_model.return_value = mock_model

        mock_agent = MagicMock()
        MockAgent.return_value = mock_agent

        factory = ProviderFactory()
        agent = factory.create_agent(model_def)

        assert agent is not None
        # Verify infer_model was called with correct model string
        mock_infer_model.assert_called_once()
        call_args = mock_infer_model.call_args
        assert call_args[0][0] == "openai:gpt-4"
        assert "provider_factory" in call_args[1]
        # Verify Agent was created with the model from infer_model and output_type=str
        MockAgent.assert_called_once_with(
            model=mock_model, output_type=str, model_settings={"temperature": 0.7, "max_tokens": 2000}
        )

    def test_create_agent_with_unsupported_provider_raises_error(self):
        """Test unsupported provider raises clear error."""
        model_def = ModelDefinition(
            model_provider="unsupported-provider",
            model_family="unknown",
            model_version="v1",
            model_parameters={},
            provider_auth={},
        )

        factory = ProviderFactory()

        with pytest.raises(ProcessorError, match="Unsupported provider"):
            factory.create_agent(model_def)

    @patch("gavel_ai.providers.factory.models.infer_model")
    @patch("gavel_ai.providers.factory.Agent")
    def test_create_agent_with_custom_output_type(self, MockAgent, mock_infer_model):
        """Test creating agent with custom Pydantic output type."""
        from pydantic import BaseModel

        # Define a custom output type
        class CustomOutput(BaseModel):
            result: str
            score: int

        model_def = ModelDefinition(
            model_provider="anthropic",
            model_family="claude",
            model_version="claude-3-5-sonnet-latest",
            model_parameters={"temperature": 0.7},
            provider_auth={"api_key": "test-key"},
        )

        mock_model = MagicMock()
        mock_infer_model.return_value = mock_model

        mock_agent = MagicMock()
        MockAgent.return_value = mock_agent

        factory = ProviderFactory()
        agent = factory.create_agent(model_def, output_type=CustomOutput)

        assert agent is not None
        # Verify Agent was created with custom output_type
        MockAgent.assert_called_once_with(
            model=mock_model, output_type=CustomOutput, model_settings={"temperature": 0.7}
        )


class TestProviderExecution:
    """Test provider execution and response handling."""

    @pytest.mark.asyncio
    async def test_call_agent_with_prompt(self):
        """Test calling agent with prompt returns result."""
        factory = ProviderFactory()

        agent = _usage_agent("Test response", input_tokens=10, output_tokens=20)

        result = await factory.call_agent(agent, "Test prompt")

        assert isinstance(result, ProviderResult)
        assert result.output == "Test response"
        assert result.metadata["tokens"]["total"] == 30

    @pytest.mark.asyncio
    async def test_call_agent_extracts_metadata(self):
        """Test metadata extraction from provider response."""
        factory = ProviderFactory()

        agent = _usage_agent("Response", input_tokens=50, output_tokens=100)

        result = await factory.call_agent(agent, "Prompt")

        assert result.metadata["tokens"]["prompt"] == 50
        assert result.metadata["tokens"]["completion"] == 100
        assert result.metadata["tokens"]["total"] == 150

    @pytest.mark.asyncio
    async def test_call_agent_reports_provider_from_model_string(self):
        """The provider is the prefix of the agent's model string."""
        factory = ProviderFactory()
        mock_agent = MagicMock()
        mock_agent.model = "anthropic:claude-3-5-sonnet-latest"
        mock_agent.run = AsyncMock(return_value=SimpleNamespace(output="Response", usage=None))

        result = await factory.call_agent(mock_agent, "Prompt")

        assert result.metadata["provider"] == "anthropic"

    @pytest.mark.asyncio
    async def test_call_agent_handles_timeout_error(self):
        """Test timeout errors are wrapped properly."""
        factory = ProviderFactory()

        # Create mock agent that raises timeout
        mock_agent = MagicMock()
        mock_agent.model = "anthropic:claude-3-5-sonnet-latest"
        mock_agent.run = AsyncMock(side_effect=TimeoutError("Request timed out"))

        with pytest.raises(ProcessorError, match="timed out"):
            await factory.call_agent(mock_agent, "Prompt")

    @pytest.mark.asyncio
    async def test_call_agent_with_missing_usage_metadata(self):
        """Test handling responses without usage metadata."""
        factory = ProviderFactory()

        # Create mock agent with response missing usage
        mock_agent = MagicMock()
        mock_agent.model = "anthropic:claude-3-5-sonnet-latest"

        mock_response = MagicMock()
        mock_response.output = "Response without usage"
        mock_response.usage = None

        mock_agent.run = AsyncMock(return_value=mock_response)

        result = await factory.call_agent(mock_agent, "Prompt")

        assert result.output == "Response without usage"
        assert result.metadata["tokens"]["total"] == 0


class TestUsageTokens:
    """usage_tokens() reads pydantic-ai's RunUsage (AgentRunResult.usage is a method)."""

    @pytest.mark.asyncio
    async def test_reads_tokens_from_a_real_run_result(self) -> None:
        result: Any = await _usage_agent("ok", input_tokens=11, output_tokens=7).run("hi")

        assert callable(result.usage)  # the reason gavel reported 0 tokens before
        assert usage_tokens(result) == (11, 7)

    def test_accepts_a_usage_object_attribute(self) -> None:
        response = SimpleNamespace(usage=SimpleNamespace(input_tokens=3, output_tokens=4))

        assert usage_tokens(response) == (3, 4)

    @pytest.mark.parametrize(
        "response",
        [SimpleNamespace(), SimpleNamespace(usage=None), SimpleNamespace(usage=lambda: None)],
    )
    def test_missing_usage_is_zero(self, response: Any) -> None:
        assert usage_tokens(response) == (0, 0)

    def test_none_token_fields_are_zero(self) -> None:
        response = SimpleNamespace(usage=SimpleNamespace(input_tokens=None, output_tokens=None))

        assert usage_tokens(response) == (0, 0)
