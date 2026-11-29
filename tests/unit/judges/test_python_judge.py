"""Unit tests for PythonJudge (file and module plugins)."""

import asyncio
import sys
import textwrap
from pathlib import Path
from typing import Any, Dict, Optional

import pytest

from gavel_ai.core.exceptions import ConfigError, JudgeError
from gavel_ai.judges import JudgeRegistry, PythonJudge
from gavel_ai.judges.python_judge import coerce_result, parse_callable
from gavel_ai.models.runtime import JudgeConfig, JudgeResult, Scenario

pytestmark = pytest.mark.unit

SCN = Scenario(id="s1", input="q")


def _create(tmp_path: Path, callable_spec: Any, extra: Optional[Dict[str, Any]] = None) -> Any:
    cfg: Dict[str, Any] = {"_gavel_eval_dir": str(tmp_path), **(extra or {})}
    if callable_spec is not None:
        cfg["callable"] = callable_spec
    return JudgeRegistry.create(JudgeConfig(name="p", type="python", config=cfg))


def _run(judge: Any, output: str = "out") -> JudgeResult:
    return asyncio.run(judge.evaluate(SCN, output))


def _write(tmp_path: Path, rel: str, body: str) -> None:
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(body))


def test_classvars() -> None:
    assert PythonJudge.kind == "plugin" and PythonJudge.needs_model is False


def test_file_function_float(tmp_path: Path) -> None:
    _write(tmp_path, "judges/rules.py", "def score(s, o, c):\n    return 0.75\n")
    assert _run(_create(tmp_path, "judges/rules.py:score")).score == 0.75


def test_async_function_and_config_passed(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "a.py",
        """
        async def score(s, o, c):
            return {"score": 0.5, "reasoning": c["note"] + s.id + o}
        """,
    )
    r = _run(_create(tmp_path, "a.py:score", {"note": "n"}), "X")
    assert r.score == 0.5 and r.reasoning == "ns1X"


def test_judge_result_passthrough(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "r.py",
        """
        from gavel_ai.models.runtime import JudgeResult
        def score(s, o, c):
            return JudgeResult(score=0.2, reasoning="hi")
        """,
    )
    assert _run(_create(tmp_path, "r.py:score")).reasoning == "hi"


@pytest.mark.parametrize("ret", ["1.5", "-0.1", "float('nan')", "{'score': 2}", "'text'", "True"])
def test_bad_returns_raise_judge_error(tmp_path: Path, ret: str) -> None:
    _write(tmp_path, "b.py", f"def score(s, o, c):\n    return {ret}\n")
    with pytest.raises(JudgeError):
        _run(_create(tmp_path, "b.py:score"))


def test_out_of_range_message_mentions_range(tmp_path: Path) -> None:
    _write(tmp_path, "b.py", "def score(s, o, c):\n    return 1.5\n")
    with pytest.raises(JudgeError, match=r"\[0, 1\]"):
        _run(_create(tmp_path, "b.py:score"))


def test_function_exception_wrapped(tmp_path: Path) -> None:
    _write(tmp_path, "e.py", "def score(s, o, c):\n    raise ValueError('bad')\n")
    with pytest.raises(JudgeError, match="raised"):
        _run(_create(tmp_path, "e.py:score"))


def test_confinement_and_load_errors(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="outside the eval directory"):
        _create(tmp_path, "../outside.py:score")
    with pytest.raises(ConfigError, match="not found"):
        _create(tmp_path, "missing.py:score")
    _write(tmp_path, "syn.py", "def score(:\n")
    with pytest.raises(ConfigError, match="importing 'syn.py' failed"):
        _create(tmp_path, "syn.py:score")
    _write(tmp_path, "ok.py", "X = 1\ndef f(s, o, c):\n    return 1.0\n")
    with pytest.raises(ConfigError, match="no symbol 'nope'"):
        _create(tmp_path, "ok.py:nope")
    with pytest.raises(ConfigError, match="not callable"):
        _create(tmp_path, "ok.py:X")
    with pytest.raises(ConfigError, match="no eval directory"):
        JudgeRegistry.create(
            JudgeConfig(name="p", type="python", config={"callable": "ok.py:f"})
        )


@pytest.mark.parametrize("spec", [None, "nocolon", ":sym", "mod:", 5])
def test_malformed_callable(tmp_path: Path, spec: Any) -> None:
    with pytest.raises(ConfigError):
        _create(tmp_path, spec)


def test_parse_callable() -> None:
    assert parse_callable("a/b.py:fn") == ("a/b.py", "fn")


def test_module_cache_and_namespaced_name(tmp_path: Path) -> None:
    _write(tmp_path, "c.py", "COUNT = []\nCOUNT.append(1)\ndef f(s, o, c):\n    return 1.0\n")
    j1 = _create(tmp_path, "c.py:f")
    j2 = _create(tmp_path, "c.py:f")
    assert j1._func.__module__ == j2._func.__module__
    assert j1._func.__module__.startswith("gavel_user_judges.")
    assert len(sys.modules[j1._func.__module__].COUNT) == 1


def test_package_judge_subclass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(tmp_path, "plugin_pkg_x/__init__.py", "")
    _write(
        tmp_path,
        "plugin_pkg_x/judges.py",
        """
        from gavel_ai.judges.base import Judge
        from gavel_ai.models.runtime import JudgeResult

        class RulesJudge(Judge):
            def preflight(self, scenarios):
                self.seen = len(scenarios)
                return None

            async def evaluate(self, scenario, subject_output):
                return JudgeResult(score=0.25, reasoning="delegated")
        """,
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    j = _create(tmp_path, "plugin_pkg_x.judges:RulesJudge")
    r = _run(j)
    assert r.score == 0.25 and r.reasoning == "delegated"
    j.preflight([SCN])
    assert j._delegate.seen == 1  # type: ignore[union-attr]


def test_package_function_and_no_preflight_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, "plugin_pkg_y/__init__.py", "def fn(s, o, c):\n    return 0.5\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    j = _create(tmp_path, "plugin_pkg_y:fn")
    assert _run(j).score == 0.5
    assert j.preflight([SCN]) is None


def test_module_import_failure_and_non_judge_class(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ConfigError, match="cannot import module 'no_such_mod_zz'"):
        _create(tmp_path, "no_such_mod_zz:f")
    _write(tmp_path, "plugin_pkg_z/__init__.py", "class Plain:\n    pass\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    with pytest.raises(ConfigError, match="not a Judge subclass"):
        _create(tmp_path, "plugin_pkg_z:Plain")


def test_coerce_result_direct() -> None:
    assert coerce_result(1).score == 1.0
    assert coerce_result({"score": 0.1}).score == 0.1
