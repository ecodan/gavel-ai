"""Unit tests for the built-in scorers."""

import asyncio
import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Type

import pytest

from gavel_ai.core.exceptions import ConfigError
from gavel_ai.judges import JudgeRegistry
from gavel_ai.judges.scorers import (
    ContainsScorer,
    ExactMatchScorer,
    JsonSchemaScorer,
    JsonValidScorer,
    RegexScorer,
    Scorer,
    TextSimilarityScorer,
)
from gavel_ai.models.runtime import JudgeConfig, JudgeResult, Scenario

pytestmark = pytest.mark.unit


def _create(judge_type: str, config: Optional[Dict[str, Any]] = None) -> Any:
    return JudgeRegistry.create(JudgeConfig(name="j", type=judge_type, config=config))


def _scn(**kw: Any) -> Scenario:
    return Scenario(id=kw.pop("id", "s1"), input="q", **kw)


def _eval(judge: Any, output: str, scenario: Optional[Scenario] = None) -> JudgeResult:
    return asyncio.run(judge.evaluate(scenario or _scn(), output))


class TestExactMatch:
    def test_default_case_insensitive_and_strip(self) -> None:
        r = _eval(_create("exact_match"), " Paris ", _scn(expected_output="paris"))
        assert r.score == 1.0

    def test_case_sensitive(self) -> None:
        j = _create("exact_match", {"case_sensitive": True})
        assert _eval(j, " Paris ", _scn(expected_output="paris")).score == 0.0

    def test_normalize_whitespace_and_no_strip(self) -> None:
        j = _create("exact_match", {"normalize_whitespace": True})
        assert _eval(j, "a   b\n c", _scn(expected_output="a b c")).score == 1.0
        j2 = _create("exact_match", {"strip": False})
        assert _eval(j2, " a", _scn(expected_output="a")).score == 0.0

    def test_dict_expected(self) -> None:
        j = _create("exact_match")
        assert _eval(j, '{"a": 1}', _scn(expected_output={"a": 1})).score == 1.0


class TestContains:
    def test_values_all_and_any(self) -> None:
        j = _create("contains", {"values": ["refund", "credit"], "mode": "all"})
        assert _eval(j, "refund issued").score == 0.0
        assert _eval(j, "refund and credit").score == 1.0
        j_any = _create("contains", {"values": ["refund", "credit"]})
        assert _eval(j_any, "a CREDIT note").score == 1.0
        assert _eval(j_any, "nothing").score == 0.0

    def test_case_sensitive(self) -> None:
        j = _create("contains", {"values": ["Refund"], "case_sensitive": True})
        assert _eval(j, "refund").score == 0.0
        assert _eval(j, "a Refund").score == 1.0

    def test_expected_when_no_values(self) -> None:
        j = _create("contains")
        assert j.requires_expected() is True
        assert _eval(j, "the answer is 42", _scn(expected_output="42")).score == 1.0

    @pytest.mark.parametrize(
        "cfg", [{"values": []}, {"values": "x"}, {"values": [1]}, {"values": ["a"], "mode": "some"}]
    )
    def test_bad_config(self, cfg: Dict[str, Any]) -> None:
        with pytest.raises(ConfigError):
            _create("contains", cfg)


class TestRegex:
    def test_fullmatch(self) -> None:
        j = _create("regex", {"pattern": r"^\d{3}-\d{4}$", "match": "fullmatch"})
        assert _eval(j, "555-1234").score == 1.0
        assert _eval(j, "call 555-1234").score == 0.0

    def test_search_and_must_match_false(self) -> None:
        j = _create("regex", {"pattern": "secret", "must_match": False})
        assert _eval(j, "all clear").score == 1.0
        assert _eval(j, "a secret").score == 0.0

    @pytest.mark.parametrize("flags", [["IGNORECASE"], "i", "IGNORECASE|MULTILINE", ["im"]])
    def test_flags(self, flags: Any) -> None:
        j = _create("regex", {"pattern": "abc", "flags": flags})
        assert _eval(j, "xABC").score == 1.0

    @pytest.mark.parametrize(
        "cfg",
        [
            {},
            {"pattern": "("},
            {"pattern": "a", "flags": "BOGUS"},
            {"pattern": "a", "flags": [1]},
            {"pattern": "a", "match": "start"},
        ],
    )
    def test_bad_config(self, cfg: Dict[str, Any]) -> None:
        with pytest.raises(ConfigError):
            _create("regex", cfg)

    def test_truncates_input(self) -> None:
        j = _create("regex", {"pattern": "needle"})
        assert _eval(j, "x" * 1_000_000 + "needle").score == 0.0


class TestTextSimilarity:
    def test_token_f1(self) -> None:
        j = _create("text_similarity", {"method": "token_f1"})
        s = _scn(expected_output="the cat sat")
        assert _eval(j, "the cat sat", s).score == 1.0
        assert _eval(j, "dog", s).score == 0.0
        partial = _eval(j, "a cat ran", s).score
        assert 0.0 < partial < 1.0

    def test_token_f1_empty(self) -> None:
        j = _create("text_similarity", {"method": "token_f1"})
        assert _eval(j, "the", _scn(expected_output="a")).score == 1.0

    def test_ratio_partial(self) -> None:
        j = _create("text_similarity", {"method": "ratio"})
        assert 0.0 < _eval(j, "hello world", _scn(expected_output="hello there")).score < 1.0

    def test_bad_method(self) -> None:
        with pytest.raises(ConfigError):
            _create("text_similarity", {"method": "cosine"})


class TestJsonValid:
    def test_extract(self) -> None:
        j = _create("json_valid", {"extract": True})
        assert _eval(j, '```json\n{"a": 1}\n```').score == 1.0
        assert _eval(j, "{a: 1}").score == 0.0
        assert _eval(j, "no json here").score == 0.0

    def test_strict(self) -> None:
        j = _create("json_valid")
        assert _eval(j, '{"a": 1}').score == 1.0
        assert _eval(j, 'x {"a": 1}').score == 0.0


SCHEMA: Dict[str, Any] = {
    "type": "object",
    "required": ["id", "qty"],
    "properties": {"id": {"type": "string"}, "qty": {"type": "integer"}},
}


class TestJsonSchema:
    def test_inline(self) -> None:
        j = _create("json_schema", {"schema": SCHEMA})
        assert _eval(j, '{"id": "a", "qty": 2}').score == 1.0
        r = _eval(j, '{"id": "a", "qty": "x"}')
        assert r.score == 0.0 and "$.qty" in (r.reasoning or "")
        assert _eval(j, "nope").score == 0.0
        assert _eval(j, "{bad json}").score == 0.0

    def test_extract_false(self) -> None:
        j = _create("json_schema", {"schema": SCHEMA, "extract": False})
        assert _eval(j, 'x {"id": "a", "qty": 2}').score == 0.0
        assert _eval(j, "{bad").score == 0.0

    def test_schema_path_and_limits(self, tmp_path: Path) -> None:
        (tmp_path / "schemas").mkdir()
        (tmp_path / "schemas" / "order.json").write_text(json.dumps(SCHEMA))
        j = _create(
            "json_schema", {"schema_path": "schemas/order.json", "_gavel_eval_dir": str(tmp_path)}
        )
        assert _eval(j, '{"id": "a", "qty": 2}').score == 1.0
        many = _create(
            "json_schema",
            {"schema": {"type": "array", "items": {"type": "integer"}}},
        )
        r = _eval(many, '["a", "b", "c", "d", "e"]')
        assert r.score == 0.0 and "$[0]" in (r.reasoning or "") and "+2 more" in (r.reasoning or "")

    def test_traversal_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="eval directory"):
            _create(
                "json_schema",
                {"schema_path": "../../etc/passwd", "_gavel_eval_dir": str(tmp_path)},
            )

    @pytest.mark.parametrize(
        "cfg",
        [
            {},
            {"schema": {}, "schema_path": "x"},
            {"schema_path": "x.json"},
            {"schema": 5},
            {"schema": {"type": "bogus"}},
        ],
    )
    def test_bad_config(self, cfg: Dict[str, Any]) -> None:
        with pytest.raises(ConfigError):
            _create("json_schema", cfg)

    def test_missing_and_invalid_file(self, tmp_path: Path) -> None:
        base = {"_gavel_eval_dir": str(tmp_path)}
        with pytest.raises(ConfigError, match="cannot load"):
            _create("json_schema", {**base, "schema_path": "nope.json"})
        (tmp_path / "bad.json").write_text("{not json")
        with pytest.raises(ConfigError, match="cannot load"):
            _create("json_schema", {**base, "schema_path": "bad.json"})

    def test_remote_ref_not_retrieved(self) -> None:
        schema = {"$ref": "http://127.0.0.1:9/schema.json"}
        j = _create("json_schema", {"schema": schema})
        r = _eval(j, '{"a": 1}')
        assert r.score == 0.0 and "could not be resolved" in (r.reasoning or "")


ALL_SCORERS: List[Any] = [
    ("exact_match", {}),
    ("contains", {}),
    ("regex", {"pattern": "x"}),
    ("json_valid", {}),
    ("json_schema", {"schema": {"type": "object"}}),
    ("text_similarity", {}),
]


class TestSharedBehavior:
    @pytest.mark.parametrize("judge_type,cfg", ALL_SCORERS)
    def test_classvars_and_registration(self, judge_type: str, cfg: Dict[str, Any]) -> None:
        cls: Type[Any] = JudgeRegistry.get_class(judge_type)  # type: ignore[assignment]
        assert issubclass(cls, Scorer)
        assert cls.kind == "scorer" and cls.needs_model is False

    def test_default_thresholds(self) -> None:
        assert ExactMatchScorer.default_threshold == 1.0
        assert TextSimilarityScorer.default_threshold is None
        for c in (ContainsScorer, RegexScorer, JsonValidScorer, JsonSchemaScorer):
            assert c.default_threshold == 1.0

    @pytest.mark.parametrize(
        "judge_type,cfg,needs",
        [(t, c, t in ("exact_match", "contains", "text_similarity")) for t, c in ALL_SCORERS],
    )
    def test_preflight(self, judge_type: str, cfg: Dict[str, Any], needs: bool) -> None:
        j = _create(judge_type, cfg)
        scenarios = [_scn(id="ok", expected_output="x"), _scn(id="bad1"), _scn(id="bad2")]
        if needs:
            with pytest.raises(ConfigError, match="bad1, bad2"):
                j.preflight(scenarios)
            assert j.preflight(scenarios[:1]) is None
            r = _eval(j, "anything", _scn(id="bad1"))
            assert r.score == 0.0 and (r.reasoning or "").startswith("no expected value")
        else:
            assert j.preflight(scenarios) is None

    @pytest.mark.parametrize("judge_type,cfg", ALL_SCORERS)
    def test_output_field(self, judge_type: str, cfg: Dict[str, Any]) -> None:
        j = _create(judge_type, {**cfg, "output_field": "answer"})
        r = _eval(j, '{"other": 1}', _scn(expected_output="x"))
        assert r.score == 0.0 and "output field 'answer'" in (r.reasoning or "")

    def test_output_field_scores_field(self) -> None:
        j = _create("exact_match", {"output_field": "a.b"})
        assert _eval(j, '{"a": {"b": "yes"}}', _scn(expected_output="yes")).score == 1.0

    def test_expected_field_and_field_mapping(self) -> None:
        s = _scn(expected_output="a", expected_behavior="c", metadata={"gold": "g"})
        by_field = _create("exact_match", {"expected_field": "metadata.gold"})
        assert _eval(by_field, "g", s).score == 1.0
        by_map = _create("exact_match", {"field_mapping": {"expected_output": "metadata.gold"}})
        assert _eval(by_map, "g", s).score == 1.0
        assert _eval(_create("exact_match"), "a", s).score == 1.0

    def test_sync_score(self) -> None:
        j = _create("regex", {"pattern": "a"})
        assert j.score(_scn(), "a").score == 1.0

    @pytest.mark.slow
    def test_throughput_10k_exact_match(self) -> None:
        j = _create("exact_match")
        s = _scn(expected_output="a")
        start = time.perf_counter()
        for _ in range(10_000):
            j.score(s, "a")
        assert time.perf_counter() - start < 10.0
