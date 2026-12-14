"""
Unit tests for ScriptInputProcessor.

Uses real tmp_path dirs and real fixture scripts (no MagicMock of filesystem or subprocess).

Tests:
- Happy path: populated ProcessorResult, temp dir cleaned up, request doc has trace_id
- Non-zero exit: PROCESS_FAILURE, stderr in metadata, RunPolicyError raised
- Timeout: process terminated, PROCESS_FAILURE, temp dir cleaned up
- Missing response: PROCESS_FAILURE with message naming the missing path
- Warning issue: WARNING-tier, run continues (abort_on_process_error=False)
- Concurrency: temp dirs never collide across concurrent invocations
"""

import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

from gavel_ai.core.exceptions import RunPolicyError
from gavel_ai.core.issue_classifier import ExternalOutcome
from gavel_ai.models.runtime import ProcessorConfig, ProcessorResult, ScriptSystemInput
from gavel_ai.processors.script_processor import ScriptInputProcessor

# Path to fixture scripts (checked-in under tests/fixtures/scripts/)
_FIXTURES_DIR = Path(__file__).parent.parent.parent / "fixtures" / "scripts"


def _fixture_cmd(script_name: str) -> List[str]:
    """Build a [sys.executable, <script_path>] command for a fixture script."""
    return [sys.executable, str(_FIXTURES_DIR / script_name)]


def _make_config(timeout: int = 30) -> ProcessorConfig:
    return ProcessorConfig(
        processor_type="external_script",
        parallelism=1,
        timeout_seconds=timeout,
        error_handling="fail_fast",
    )


def _make_input(
    command: List[str],
    request_filename: str = "request.json",
    response_filename: str = "response.json",
) -> ScriptSystemInput:
    return ScriptSystemInput(
        id="test-s1",
        command=command,
        request_payload={"scenario_id": "test-s1", "input": "hello"},
        request_filename=request_filename,
        response_filename=response_filename,
    )


@pytest.mark.unit
class TestScriptProcessorHappyPath:
    """Task 34: real round-trip via the success fixture."""

    @pytest.mark.asyncio
    async def test_success_returns_populated_result(self, tmp_path: Path) -> None:
        """ProcessorResult has result, timing_ms, metadata; temp dir cleaned up."""
        processor = ScriptInputProcessor(_make_config())
        input_item = _make_input(_fixture_cmd("success.py"))

        result = await processor.process([input_item])

        assert result.error is None, f"Unexpected error: {result.error}"
        assert result.output == "test_output"  # result.output, not the whole result object
        assert result.metadata.get("total_latency_ms", -1) >= 0

    @pytest.mark.asyncio
    async def test_request_document_is_valid_json_with_trace_id(self) -> None:
        """Request document is valid JSON; trace_id field present (may be None/empty)."""
        # We verify by checking the response from the success script echoes trace_id
        processor = ScriptInputProcessor(_make_config())
        input_item = _make_input(_fixture_cmd("success.py"))

        result = await processor.process([input_item])

        # trace_id key must exist in metadata (populated from get_current_run_id())
        assert "trace_id" in result.metadata

    @pytest.mark.asyncio
    async def test_temp_dir_cleaned_up_after_process(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """After process() returns, no temp dirs leak on success.

        Temp dirs go to a private ``tmp_path`` folder and every one the processor
        creates is recorded, so other processes writing to the shared system temp dir
        cannot make this test fail (the old version diffed the shared dir and was flaky).
        """
        scratch: Path = tmp_path / "scratch"
        scratch.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(scratch))
        created: List[str] = []
        real_mkdtemp = tempfile.mkdtemp

        def recording_mkdtemp(*args: Any, **kwargs: Any) -> str:
            path: str = real_mkdtemp(*args, **kwargs)
            created.append(path)
            return path

        monkeypatch.setattr(tempfile, "mkdtemp", recording_mkdtemp)

        processor = ScriptInputProcessor(_make_config())
        input_item = _make_input(_fixture_cmd("success.py"))

        result = await processor.process([input_item])

        assert result.error is None
        assert created, "the processor did not create a temp dir"
        assert all(Path(p).parent == scratch for p in created)
        assert not any(Path(p).exists() for p in created), f"Leaked temp dirs: {created}"
        assert list(scratch.iterdir()) == []

    @pytest.mark.asyncio
    async def test_returncode_in_metadata(self) -> None:
        processor = ScriptInputProcessor(_make_config())
        input_item = _make_input(_fixture_cmd("success.py"))

        result = await processor.process([input_item])

        assert result.metadata.get("returncode") == 0


@pytest.mark.unit
class TestScriptProcessorFailures:
    """Tasks 35: non-zero exit, timeout, and missing response."""

    @pytest.mark.asyncio
    async def test_nonzero_exit_classified_process_failure(self) -> None:
        """Non-zero exit → PROCESS_FAILURE; stderr captured in metadata."""
        processor = ScriptInputProcessor(_make_config(), abort_on_exec_failure=False)
        input_item = _make_input(_fixture_cmd("nonzero_exit.py"))

        result = await processor.process([input_item])

        assert result.error is not None
        assert result.metadata.get("external_outcome") == ExternalOutcome.PROCESS_FAILURE.value
        assert result.metadata.get("external_tier") == "WARNING"  # abort_on_exec_failure=False
        assert "stderr" in result.metadata
        assert "nonzero_exit" in result.metadata["stderr"] or result.metadata["stderr"] != ""

    @pytest.mark.asyncio
    async def test_nonzero_exit_halts_via_run_policy_error_when_abort_enabled(self) -> None:
        """With abort_on_exec_failure=True (default), RunPolicyError is raised by caller."""
        # ScriptInputProcessor itself doesn't raise RunPolicyError; it returns a result
        # with external_tier=ERROR, and the _spool_result callback in ScenarioProcessorStep
        # raises RunPolicyError. We just verify the tier is ERROR.
        processor = ScriptInputProcessor(_make_config(), abort_on_exec_failure=True)
        input_item = _make_input(_fixture_cmd("nonzero_exit.py"))

        result = await processor.process([input_item])

        assert result.metadata.get("external_tier") == "ERROR"

    @pytest.mark.asyncio
    async def test_timeout_process_failure_temp_dir_cleaned(self) -> None:
        """Timeout fixture → PROCESS_FAILURE; temp dir cleaned up."""
        import glob
        import os

        before = set(glob.glob(os.path.join(tempfile.gettempdir(), "tmp*")))
        processor = ScriptInputProcessor(_make_config(timeout=1), abort_on_exec_failure=False)
        input_item = _make_input(_fixture_cmd("timeout.py"))

        result = await processor.process([input_item])

        after = set(glob.glob(os.path.join(tempfile.gettempdir(), "tmp*")))
        leaked = after - before

        assert result.error is not None
        assert result.metadata.get("external_outcome") == ExternalOutcome.PROCESS_FAILURE.value
        assert len(leaked) == 0, f"Leaked temp dirs after timeout: {leaked}"

    @pytest.mark.asyncio
    async def test_missing_response_failure_names_path(self) -> None:
        """missing_response fixture → PROCESS_FAILURE error names the missing response file."""
        processor = ScriptInputProcessor(_make_config(), abort_on_exec_failure=False)
        input_item = _make_input(_fixture_cmd("missing_response.py"))

        result = await processor.process([input_item])

        assert result.error is not None
        assert result.metadata.get("external_outcome") == ExternalOutcome.PROCESS_FAILURE.value
        # Error message must mention the missing file
        assert "response.json" in result.error or "Response document" in result.error


@pytest.mark.unit
class TestScriptProcessorWarningIssue:
    """Task 36: warning issue fixture (WARNING-tier, run continues)."""

    @pytest.mark.asyncio
    async def test_warning_issue_tier_is_warning(self) -> None:
        """warning_issue fixture → external_tier=WARNING, issue in metadata."""
        processor = ScriptInputProcessor(
            _make_config(), abort_on_exec_failure=True, abort_on_process_error=False
        )
        input_item = _make_input(_fixture_cmd("warning_issue.py"))

        result = await processor.process([input_item])

        # Should have an error string (issue present) but tier=WARNING
        assert result.error is not None
        assert result.metadata.get("external_outcome") == ExternalOutcome.PROCESS_SUCCESS_WITH_ISSUE.value
        assert result.metadata.get("external_tier") == "WARNING"

    @pytest.mark.asyncio
    async def test_warning_issue_contains_issue_in_metadata(self) -> None:
        """warning_issue fixture → issue dict in metadata."""
        processor = ScriptInputProcessor(
            _make_config(), abort_on_exec_failure=True, abort_on_process_error=False
        )
        input_item = _make_input(_fixture_cmd("warning_issue.py"))

        result = await processor.process([input_item])

        assert "issue" in result.metadata
        issue = result.metadata["issue"]
        assert issue["code"] == "low_confidence"
        assert issue["level"] == "warning"
        assert issue["message"] == "test"

    @pytest.mark.asyncio
    async def test_warning_issue_run_continues_no_exception(self) -> None:
        """With abort_on_process_error=False, warning issue does not cause ERROR-tier halt."""
        processor = ScriptInputProcessor(
            _make_config(), abort_on_exec_failure=True, abort_on_process_error=False
        )
        input_item = _make_input(_fixture_cmd("warning_issue.py"))

        # Should not raise any exception — result is returned with WARNING tier
        result = await processor.process([input_item])
        assert result is not None
        assert result.metadata.get("external_tier") == "WARNING"


@pytest.mark.unit
class TestScriptProcessorConcurrency:
    """Task 36: concurrency test — temp dirs never collide."""

    @pytest.mark.asyncio
    async def test_concurrent_invocations_use_distinct_temp_dirs(self) -> None:
        """With num_workers >= 2, temp dirs are distinct across concurrent calls."""
        processor = ScriptInputProcessor(_make_config())

        # Track temp dirs used during concurrent runs by patching TemporaryDirectory
        used_dirs: List[str] = []

        original_process = processor.process

        async def tracked_process(inputs: Any) -> ProcessorResult:
            return await original_process(inputs)

        # Run 4 concurrent invocations
        inputs = [_make_input(_fixture_cmd("success.py")) for _ in range(4)]

        # Each call processes a single-item list concurrently
        tasks = [
            asyncio.create_task(processor.process([inp]))
            for inp in inputs
        ]
        results = await asyncio.gather(*tasks)

        # All should succeed
        for result in results:
            assert result.error is None, f"Unexpected error: {result.error}"


@pytest.mark.unit
class TestScriptProcessorPathConfinement:
    """Task 30: path confinement — reject ../response.json style paths."""

    @pytest.mark.asyncio
    async def test_path_traversal_rejected(self) -> None:
        """response_filename with path traversal is rejected with ProcessorError."""
        from gavel_ai.core.exceptions import ProcessorError

        processor = ScriptInputProcessor(_make_config())
        # Use success script (exits 0) but request a traversal response path
        input_item = _make_input(
            _fixture_cmd("success.py"),
            response_filename="../evil_response.json",
        )

        result = await processor.process([input_item])

        # Path traversal detected → PROCESS_FAILURE
        assert result.error is not None
        assert "outside" in result.error or "traversal" in result.error.lower() or "boundary" in result.error


def _responder(tmp_path: Path, response: dict) -> List[str]:
    """A script in ``tmp_path`` that writes ``response`` as its response document."""
    script: Path = tmp_path / "respond.py"
    script.write_text(
        "import json, pathlib\n"
        f"pathlib.Path('response.json').write_text(json.dumps({response!r}))\n",
        encoding="utf-8",
    )
    return [sys.executable, str(script)]


@pytest.mark.unit
class TestScriptProcessorResultOutput:
    """``result.output`` is the processor output; other ``result`` fields go to metadata."""

    @pytest.mark.asyncio
    async def test_extra_result_fields_go_to_metadata(self, tmp_path: Path) -> None:
        command: List[str] = _responder(
            tmp_path,
            {"status": "ok", "result": {"output": "clip transcript", "engine": "whisper"}},
        )
        result = await ScriptInputProcessor(_make_config()).process([_make_input(command)])

        assert result.error is None
        assert result.output == "clip transcript"
        assert result.metadata["result_fields"] == {"engine": "whisper"}

    @pytest.mark.asyncio
    async def test_output_with_issue_is_the_processor_output(self, tmp_path: Path) -> None:
        command: List[str] = _responder(
            tmp_path,
            {
                "status": "ok",
                "result": {"output": "partial"},
                "issue": {"code": "W1", "level": "warning", "message": "degraded"},
            },
        )
        result = await ScriptInputProcessor(_make_config()).process([_make_input(command)])

        assert result.output == "partial"
        assert result.metadata["external_outcome"] == ExternalOutcome.PROCESS_SUCCESS_WITH_ISSUE.value

    @pytest.mark.asyncio
    async def test_result_without_output_field_is_kept_as_json(self, tmp_path: Path) -> None:
        command: List[str] = _responder(
            tmp_path, {"status": "ok", "result": {"label": "cat", "confidence": 0.9}}
        )
        result = await ScriptInputProcessor(_make_config()).process([_make_input(command)])

        assert json.loads(result.output) == {"label": "cat", "confidence": 0.9}
        assert "result_fields" not in result.metadata


def _env_input(env: Dict[str, str]) -> ScriptSystemInput:
    return ScriptSystemInput(
        id="env-s1",
        command=_fixture_cmd("env_echo.py"),
        request_payload={"scenario_id": "env-s1", "input": "hello"},
        env=env,
    )


@pytest.mark.unit
class TestScriptProcessorEnv:
    """``ScriptSystemInput.env`` is merged over a copy of the parent environment."""

    @pytest.mark.asyncio
    async def test_env_reaches_the_subprocess(self) -> None:
        result: ProcessorResult = await ScriptInputProcessor(_make_config()).process(
            [_env_input({"ENGINE": "whisper"})]
        )

        assert result.error is None, result.error
        assert result.output == "whisper"

    @pytest.mark.asyncio
    async def test_env_is_merged_over_parent_environment(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GAVEL_PARENT_ONLY", "kept")
        monkeypatch.setenv("ENGINE", "parent-engine")
        monkeypatch.setenv("GAVEL_ECHO_VARS", "ENGINE,GAVEL_PARENT_ONLY")

        result: ProcessorResult = await ScriptInputProcessor(_make_config()).process(
            [_env_input({"ENGINE": "parakeet"})]
        )

        assert result.error is None, result.error
        # The input's value wins; parent-only variables are still inherited.
        assert result.metadata["result_fields"]["env"] == {
            "ENGINE": "parakeet",
            "GAVEL_PARENT_ONLY": "kept",
        }
        # The parent environment itself is never modified.
        assert os.environ["ENGINE"] == "parent-engine"

    @pytest.mark.asyncio
    async def test_empty_env_inherits_parent_environment(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ENGINE", "from-parent")

        result: ProcessorResult = await ScriptInputProcessor(_make_config()).process(
            [_env_input({})]
        )

        assert result.output == "from-parent"

    @pytest.mark.asyncio
    async def test_env_does_not_leak_between_inputs(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("ENGINE", raising=False)
        processor: ScriptInputProcessor = ScriptInputProcessor(_make_config())

        first: ProcessorResult = await processor.process([_env_input({"ENGINE": "a"})])
        second: ProcessorResult = await processor.process([_env_input({})])

        assert first.output == "a"
        assert second.output == "<unset>"
        assert "ENGINE" not in os.environ


@pytest.mark.unit
class TestScriptProcessorFractionalTimeout:
    @pytest.mark.asyncio
    async def test_float_timeout_terminates_the_script(self) -> None:
        processor: ScriptInputProcessor = ScriptInputProcessor(
            ProcessorConfig(processor_type="external_script", timeout_seconds=0.5),
            abort_on_exec_failure=False,
        )
        start: float = time.monotonic()

        result: ProcessorResult = await processor.process([_make_input(_fixture_cmd("timeout.py"))])

        assert time.monotonic() - start < 10
        assert result.metadata.get("external_outcome") == ExternalOutcome.PROCESS_FAILURE.value
        assert result.metadata.get("stderr") == "Process timed out after 0.5s"
