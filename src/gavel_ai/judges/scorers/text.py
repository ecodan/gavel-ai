"""Text scorers: exact_match, contains, regex, text_similarity."""

import difflib
import re
import string
from collections import Counter
from typing import Any, ClassVar, Dict, List, Optional

from gavel_ai.core.exceptions import ConfigError
from gavel_ai.judges._fields import to_text
from gavel_ai.judges.scorers.base import Scorer
from gavel_ai.models.runtime import JudgeConfig, JudgeResult, Scenario

MAX_REGEX_INPUT_CHARS: int = 1_000_000
_ARTICLES_RE: "re.Pattern[str]" = re.compile(r"\b(a|an|the)\b")
_FLAG_LETTERS: Dict[str, "re.RegexFlag"] = {
    "i": re.IGNORECASE,
    "m": re.MULTILINE,
    "s": re.DOTALL,
    "x": re.VERBOSE,
    "a": re.ASCII,
}


def _normalize(text: str, case_sensitive: bool, strip: bool, ws: bool) -> str:
    if strip:
        text = text.strip()
    if ws:
        text = " ".join(text.split())
    if not case_sensitive:
        text = text.casefold()
    return text


class ExactMatchScorer(Scorer):
    """1.0 when output equals the expected value."""

    needs_expected: ClassVar[bool] = True

    def score_value(self, output: str, expected: Optional[Any], scenario: Scenario) -> JudgeResult:
        case: bool = bool(self.options.get("case_sensitive", False))
        strip: bool = bool(self.options.get("strip", True))
        ws: bool = bool(self.options.get("normalize_whitespace", False))
        got: str = _normalize(output, case, strip, ws)
        want: str = _normalize(to_text(expected), case, strip, ws)
        if got == want:
            return JudgeResult(score=1.0, reasoning="output matches expected value")
        return JudgeResult(
            score=0.0, reasoning=f"output {output[:80]!r} != expected {to_text(expected)[:80]!r}"
        )


class ContainsScorer(Scorer):
    """1.0 when the output contains any/all of ``values`` (or the expected value)."""

    def __init__(self, config: JudgeConfig) -> None:
        super().__init__(config)
        values: Any = self.options.get("values")
        if values is not None and (
            not isinstance(values, list) or not values or not all(isinstance(v, str) for v in values)
        ):
            raise ConfigError("contains: 'values' must be a non-empty list of strings")
        self.values: Optional[List[str]] = values
        mode: str = self.options.get("mode", "any")
        if mode not in ("any", "all"):
            raise ConfigError(f"contains: mode must be 'any' or 'all', got '{mode}'")
        self.mode: str = mode

    def requires_expected(self) -> bool:
        return self.values is None

    def score_value(self, output: str, expected: Optional[Any], scenario: Scenario) -> JudgeResult:
        case: bool = bool(self.options.get("case_sensitive", False))
        needles: List[str] = self.values if self.values is not None else [to_text(expected)]
        hay: str = output if case else output.casefold()
        found: List[str] = [n for n in needles if (n if case else n.casefold()) in hay]
        ok: bool = len(found) == len(needles) if self.mode == "all" else bool(found)
        missing: List[str] = [n for n in needles if n not in found]
        reasoning: str = (
            f"found {found}" if ok else f"mode '{self.mode}' not satisfied; missing {missing}"
        )
        return JudgeResult(score=1.0 if ok else 0.0, reasoning=reasoning)


class RegexScorer(Scorer):
    """1.0 when ``pattern`` matches (inverted with ``must_match: false``)."""

    def __init__(self, config: JudgeConfig) -> None:
        super().__init__(config)
        pattern: Any = self.options.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise ConfigError("regex: 'pattern' is required")
        flags: int = self._parse_flags(self.options.get("flags"))
        try:
            self.regex: "re.Pattern[str]" = re.compile(pattern, flags)
        except re.error as exc:
            raise ConfigError(f"regex: invalid pattern {pattern!r}: {exc}") from exc
        self.match_mode: str = self.options.get("match", "search")
        if self.match_mode not in ("search", "fullmatch"):
            raise ConfigError("regex: match must be 'search' or 'fullmatch'")
        self.must_match: bool = bool(self.options.get("must_match", True))

    @staticmethod
    def _parse_flags(raw: Any) -> int:
        if raw is None:
            return 0
        names: List[str] = list(raw) if isinstance(raw, list) else [raw]
        result: int = 0
        for item in names:
            if not isinstance(item, str):
                raise ConfigError("regex: flags must be strings")
            tokens: List[str] = [t for t in item.replace("|", " ").split() if t]
            for token in tokens:
                if token.upper() in re.RegexFlag.__members__:
                    result |= re.RegexFlag[token.upper()]
                elif all(ch.lower() in _FLAG_LETTERS for ch in token):
                    for ch in token:
                        result |= _FLAG_LETTERS[ch.lower()]
                else:
                    raise ConfigError(f"regex: unknown flag '{token}'")
        return result

    def score_value(self, output: str, expected: Optional[Any], scenario: Scenario) -> JudgeResult:
        text: str = output[:MAX_REGEX_INPUT_CHARS]
        matcher = self.regex.fullmatch if self.match_mode == "fullmatch" else self.regex.search
        matched: bool = matcher(text) is not None
        ok: bool = matched == self.must_match
        verb: str = "matched" if matched else "did not match"
        return JudgeResult(
            score=1.0 if ok else 0.0,
            reasoning=f"pattern {self.regex.pattern!r} {verb} ({self.match_mode})"
            + ("" if self.must_match else "; must_match is false"),
        )


def _tokens(text: str) -> List[str]:
    text = text.lower()
    text = "".join(ch for ch in text if ch not in set(string.punctuation))
    text = _ARTICLES_RE.sub(" ", text)
    return text.split()


class TextSimilarityScorer(Scorer):
    """Continuous similarity to the expected value (``ratio`` or ``token_f1``)."""

    needs_expected: ClassVar[bool] = True
    default_threshold: ClassVar[Optional[float]] = None

    def __init__(self, config: JudgeConfig) -> None:
        super().__init__(config)
        self.method: str = self.options.get("method", "ratio")
        if self.method not in ("ratio", "token_f1"):
            raise ConfigError("text_similarity: method must be 'ratio' or 'token_f1'")

    def score_value(self, output: str, expected: Optional[Any], scenario: Scenario) -> JudgeResult:
        want: str = to_text(expected)
        if self.method == "ratio":
            value: float = difflib.SequenceMatcher(None, output, want).ratio()
        else:
            value = self._token_f1(output, want)
        return JudgeResult(score=value, reasoning=f"{self.method} similarity {value:.3f}")

    @staticmethod
    def _token_f1(output: str, expected: str) -> float:
        a: List[str] = _tokens(output)
        b: List[str] = _tokens(expected)
        if not a and not b:
            return 1.0
        common: int = sum((Counter(a) & Counter(b)).values())
        if common == 0:
            return 0.0
        precision: float = common / len(a)
        recall: float = common / len(b)
        return 2 * precision * recall / (precision + recall)
