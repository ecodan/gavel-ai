"""
gavel-ai: LLM evaluation framework with support for OneShot, Conversational, and Autotune workflows.

This package provides a comprehensive evaluation platform for testing and comparing LLM outputs
across multiple providers (Claude, GPT, Gemini, Ollama) with DeepEval integration and Jinja2 reporting.
"""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("gavel-ai")
except PackageNotFoundError:  # running from a source tree that is not installed
    __version__ = "0.0.0+unknown"
__author__ = "gavel-ai team"
__description__ = "Evaluation framework for LLM outputs"

# Export main components for convenience (will be populated as modules are implemented)
__all__ = [
    "__version__",
    "__author__",
    "__description__",
]
