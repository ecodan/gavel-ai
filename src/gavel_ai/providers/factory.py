"""
Provider factory for creating and calling Pydantic-AI agents.

Abstracts provider-specific configuration and provides unified interface for LLM calls.
"""

import logging
import os
import time
from typing import Any, Dict, FrozenSet, Optional, Set, Tuple, cast

from pydantic import BaseModel, ConfigDict
from pydantic_ai import Agent, models
from pydantic_ai.providers import Provider
from pydantic_ai.settings import ModelSettings

from gavel_ai.core.exceptions import ProcessorError
from gavel_ai.models.agents import ModelDefinition
from gavel_ai.telemetry import get_current_run_id, get_metadata_collector, get_tracer

# Import provider classes for passing API keys
try:
    from pydantic_ai.providers.anthropic import AnthropicProvider
    from pydantic_ai.providers.google import GoogleProvider
    from pydantic_ai.providers.ollama import OllamaProvider
    from pydantic_ai.providers.openai import OpenAIProvider
except ImportError:
    AnthropicProvider = None  # type: ignore
    OpenAIProvider = None  # type: ignore
    GoogleProvider = None  # type: ignore
    OllamaProvider = None  # type: ignore

# pydantic-ai ≥1.100 splits Vertex AI into a dedicated GoogleCloudProvider.
# Fall back to GoogleProvider on older installs where the split hasn't happened yet.
try:
    from pydantic_ai.providers.google_cloud import GoogleCloudProvider
except ImportError:
    GoogleCloudProvider = None  # type: ignore

tracer = get_tracer(__name__)
logger = logging.getLogger(__name__)

# model_parameters keys forwarded to pydantic-ai ModelSettings. Providers read settings with
# dict.get(), so a key a given provider does not use (e.g. ``seed`` on Anthropic) is ignored
# rather than raising; no per-provider filtering is needed (ADR-9 spike).
SUPPORTED_MODEL_SETTINGS: FrozenSet[str] = frozenset(
    {
        "temperature",
        "max_tokens",
        "top_p",
        "seed",
        "presence_penalty",
        "frequency_penalty",
        "stop_sequences",
        "timeout",
    }
)

_WARNED_UNSUPPORTED: Set[Tuple[str, str]] = set()


def to_model_settings(
    model_parameters: Optional[Dict[str, Any]], model_id: str = "unknown"
) -> ModelSettings:
    """Map a ``model_parameters`` dict to pydantic-ai ``ModelSettings``.

    Keys outside ``SUPPORTED_MODEL_SETTINGS`` are dropped with one WARNING per
    (model_id, key) per process.
    """
    settings: Dict[str, Any] = {}
    for key, value in (model_parameters or {}).items():
        if key in SUPPORTED_MODEL_SETTINGS:
            settings[key] = value
            continue
        if (model_id, key) not in _WARNED_UNSUPPORTED:
            _WARNED_UNSUPPORTED.add((model_id, key))
            logger.warning(
                f"Unsupported model parameter '{key}' for model '{model_id}' ignored - "
                f"Supported: {sorted(SUPPORTED_MODEL_SETTINGS)}"
            )
    return cast(ModelSettings, settings)


def usage_tokens(response: Any) -> Tuple[int, int]:
    """Return ``(input_tokens, output_tokens)`` from a pydantic-ai run result.

    ``AgentRunResult.usage`` is a method returning ``RunUsage``; reading it as an
    attribute (as gavel used to) yields a bound method with no token fields,
    so every local record reported 0 tokens. A result without usage yields ``(0, 0)``.
    """
    usage: Any = getattr(response, "usage", None)
    if callable(usage):
        usage = usage()
    if usage is None:
        return 0, 0
    input_tokens: int = int(getattr(usage, "input_tokens", 0) or 0)
    output_tokens: int = int(getattr(usage, "output_tokens", 0) or 0)
    return input_tokens, output_tokens


class ProviderResult(BaseModel):
    """Result from provider LLM call."""

    model_config = ConfigDict(extra="ignore")

    output: str
    metadata: Dict[str, Any] = {}


class ProviderFactory:
    """
    Factory for creating and calling Pydantic-AI agents.

    Per Architecture Decision 1: Pydantic-AI v1.39.0 provider abstraction.
    Supports: Anthropic (Claude), OpenAI (GPT), Google (Gemini), Ollama (local).
    """

    def __init__(self):
        """Initialize provider factory."""
        self.tracer = get_tracer(__name__)

    def create_agent(self, model_def: ModelDefinition, output_type: type = str) -> Agent:
        """
        Create Pydantic-AI agent from model definition with configurable output type.

        Args:
            model_def: Model definition with provider and configuration
            output_type: Expected output type - can be str (default), Pydantic model,
                        or built-in types. Use Pydantic models for structured outputs
                        (e.g., JudgeVerdict, EvaluationResult). Use str for raw text.

        Returns:
            Configured Pydantic-AI Agent instance

        Raises:
            ProcessorError: If provider is unsupported or configuration invalid

        Example:
            # Simple string output (default)
            agent = factory.create_agent(model_def)

            # Structured output with Pydantic model
            class JudgeVerdict(BaseModel):
                winner: Literal["subject", "baseline", "tie"]
                confidence: float
                reasoning: str

            agent = factory.create_agent(model_def, output_type=JudgeVerdict)
            result = await agent.run(prompt)
            verdict: JudgeVerdict = result.output  # Type-safe!
        """
        with self.tracer.start_as_current_span("provider.create_agent") as span:
            span.set_attribute("provider", model_def.model_provider)
            span.set_attribute("model", model_def.model_version)

            # Extract API key or base URL from provider_auth
            api_key = model_def.provider_auth.get("api_key")
            base_url = model_def.provider_auth.get("base_url")
            gcp_project = model_def.provider_auth.get("project")
            gcp_location = model_def.provider_auth.get("location")

            # Resolve environment variables in string values (supports {{VAR}} and ${VAR} formats)
            def _resolve_env_template(value: str, field_name: str) -> str:
                env_var_name: str | None = None
                if value.startswith("{{") and value.endswith("}}"):
                    env_var_name = value[2:-2]
                elif value.startswith("${") and value.endswith("}"):
                    env_var_name = value[2:-1]

                if env_var_name:
                    resolved: str | None = os.getenv(env_var_name)
                    if not resolved:
                        from gavel_ai.core.exceptions import ConfigError

                        raise ConfigError(
                            f"Environment variable '{env_var_name}' not set - "
                            f"Set {env_var_name} or provide {field_name} directly in provider_auth"
                        )
                    return resolved
                return value

            if api_key:
                api_key = _resolve_env_template(api_key, "api_key")
            if gcp_project:
                gcp_project = _resolve_env_template(gcp_project, "project")
            if gcp_location:
                gcp_location = _resolve_env_template(gcp_location, "location")

            try:
                # Build model string: "provider:model_version"
                # This is used by models.infer_model() to select the correct model
                model_string = f"{model_def.model_provider}:{model_def.model_version}"

                # Create provider_factory function that returns configured provider instances
                # Providers are created with auth credentials ONLY (no model_name parameter)
                def provider_factory(provider_name: str) -> Provider:
                    """
                    Factory function for creating provider instances with credentials.

                    NOTE: Providers do NOT take model_name parameter.
                    Model selection happens via model_string passed to models.infer_model().

                    Parameter mapping:
                    - model_def.provider_auth['api_key'] → provider api_key parameter
                    - model_def.provider_auth['base_url'] → provider base_url parameter
                    - model_def.model_version → extracted from model_string by Pydantic-AI
                    """
                    if provider_name == "anthropic":
                        if AnthropicProvider is None:
                            raise ProcessorError(
                                "Anthropic provider not available - "
                                "Install pydantic-ai with anthropic support"
                            )
                        if not api_key:
                            raise ProcessorError(
                                "Anthropic API key required - "
                                "Set 'api_key' in provider_auth or ANTHROPIC_API_KEY env var"
                            )
                        # Anthropic provider: Only api_key and base_url parameters
                        return AnthropicProvider(
                            api_key=api_key,
                            base_url=base_url,
                        )

                    elif provider_name == "openai":
                        if OpenAIProvider is None:
                            raise ProcessorError(
                                "OpenAI provider not available - "
                                "Install pydantic-ai with openai support"
                            )
                        if not api_key:
                            raise ProcessorError(
                                "OpenAI API key required - "
                                "Set 'api_key' in provider_auth or OPENAI_API_KEY env var"
                            )
                        # OpenAI provider: Only api_key and base_url parameters
                        return OpenAIProvider(
                            api_key=api_key,
                            base_url=base_url,
                        )

                    elif provider_name == "google":
                        if GoogleProvider is None:
                            raise ProcessorError(
                                "Google provider not available - "
                                "Install pydantic-ai with google support"
                            )
                        is_vertex = bool(gcp_project or gcp_location)
                        # pydantic-ai ≥1.100: Vertex AI args moved to GoogleCloudProvider.
                        # Fall back to GoogleProvider (with vertexai=True) on older installs.
                        if is_vertex and GoogleCloudProvider is not None:
                            return GoogleCloudProvider(
                                project=gcp_project or None,
                                location=gcp_location or None,
                            )
                        # AI Studio path, or Vertex fallback for older pydantic-ai.
                        kwargs: Dict[str, Any] = {"api_key": api_key or None}
                        if is_vertex:
                            kwargs["project"] = gcp_project or None
                            kwargs["location"] = gcp_location or None
                        if base_url:
                            kwargs["base_url"] = base_url
                        return GoogleProvider(**kwargs)

                    elif provider_name == "ollama":
                        if OllamaProvider is None:
                            raise ProcessorError(
                                "Ollama provider not available - "
                                "Install pydantic-ai with ollama support"
                            )
                        # Ollama provider: Only base_url parameter (no API key required)
                        return OllamaProvider(
                            base_url=base_url or "http://localhost:11434",
                        )

                    else:
                        raise ProcessorError(
                            f"Unsupported provider '{provider_name}' - "
                            f"Supported providers: anthropic, openai, google, ollama"
                        )

                # Create model using infer_model with custom provider_factory
                # This creates the correct Model subclass (AnthropicModel, OpenAIModel, etc.)
                # with the provider instance and model name combined
                model = models.infer_model(model_string, provider_factory=provider_factory)

                # Create agent with the configured model and output type
                # output_type can be str (default) for raw text or a Pydantic model for structured data
                model_settings = to_model_settings(
                    model_def.model_parameters, model_def.model_version
                )
                agent = Agent(model=model, output_type=output_type, model_settings=model_settings)

                return agent

            except ProcessorError:
                raise
            except Exception as e:
                raise ProcessorError(
                    f"Failed to create agent for provider '{model_def.model_provider}': {e} - "
                    f"Check provider_auth configuration and model version"
                ) from e

    async def call_agent(self, agent: Agent, prompt: str) -> ProviderResult:
        """
        Call agent with prompt and return result with metadata.

        Args:
            agent: Pydantic-AI Agent instance
            prompt: Prompt text to send to LLM

        Returns:
            ProviderResult with output and metadata

        Raises:
            ProcessorError: On LLM call failures
        """
        with self.tracer.start_as_current_span("provider.call_agent") as span:
            start_time = time.time()

            try:
                # Call agent
                response = await agent.run(prompt)

                # Extract output (use .output, not deprecated .data)
                output = str(response.output)

                # Extract metadata
                metadata: Dict[str, Any] = {}

                # Tokens (0 when the provider reports no usage)
                prompt_tokens: int
                completion_tokens: int
                prompt_tokens, completion_tokens = usage_tokens(response)
                metadata["tokens"] = {
                    "prompt": prompt_tokens,
                    "completion": completion_tokens,
                    "total": prompt_tokens + completion_tokens,
                }

                # Provider info
                # Extract provider from agent model
                model_str = str(agent.model) if hasattr(agent, "model") else "unknown"
                provider = model_str.split(":")[0] if ":" in model_str else "unknown"
                metadata["provider"] = provider
                metadata["model"] = model_str

                # Latency
                duration_ms = int((time.time() - start_time) * 1000)
                metadata["latency_ms"] = duration_ms

                # Record LLM call in metadata collector
                metadata_collector = get_metadata_collector()
                metadata_collector.record_llm_call(
                    model=model_str,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                )

                # Set comprehensive span attributes per telemetry spec
                run_id = get_current_run_id()
                if run_id:
                    span.set_attribute("run_id", run_id)
                span.set_attribute("llm.provider", metadata["provider"])
                span.set_attribute("llm.model", metadata["model"])
                span.set_attribute("llm.tokens.prompt", prompt_tokens)
                span.set_attribute("llm.tokens.completion", completion_tokens)
                span.set_attribute("llm.tokens.total", metadata["tokens"]["total"])
                span.set_attribute("llm.latency_ms", duration_ms)

                return ProviderResult(output=output, metadata=metadata)

            except TimeoutError as e:
                raise ProcessorError(
                    "LLM call timed out - Increase timeout_seconds or check provider status"
                ) from e
            except Exception as e:
                raise ProcessorError(
                    f"LLM call failed: {e} - Check provider configuration and API key"
                ) from e
