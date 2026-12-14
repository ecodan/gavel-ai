#!/usr/bin/env bash
# Live QA runbook for variant-overrides (inline variants) against real providers.
#
# Part A (needs ANTHROPIC_API_KEY): a local eval scaffolded by `gavel oneshot create`, run with
#   three variants on the cheapest scaffolded Anthropic model (claude-haiku): the scaffold's
#   string agent variant (prompt assistant:latest = v2), an inline temperature override and
#   an inline prompt-version override (assistant:v1). 3 scenarios x 3 variants = 9 short calls (max_tokens 32): well under one cent.
# Part B (no keys needed): the external script scaffold (`--type external`) with two inline
#   variants that differ only in `config.env.ENGINE`; the scaffold's script echoes ENGINE.
#
# Judges are model-free scorers (`contains`), so no judge-model cost.
# Everything is created under a `mktemp -d` eval root (never the repo's .gavel/), and the
# commands run from inside it. Exit codes, `.config/variants.json`, `run_stats.json`,
# `report.html` and records are asserted. Key values are never printed (no `set -x`).
#
# Usage (from the repo root, with keys exported, e.g. from .env):
#   set -a; . ./.env; set +a; bash scripts/qa/variant_overrides_live.sh
# KEEP=1 keeps the temp eval root for inspection.

set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/gavel-variant-qa.XXXXXX")"
ROOT="$WORK/evals"
mkdir -p "$ROOT"
cleanup() {
  if [[ "${KEEP:-0}" == "1" ]]; then
    echo "kept: $WORK"
  else
    rm -rf "$WORK"
  fi
}
trap cleanup EXIT
cd "$WORK"

gavel() { uv run --quiet --project "$REPO" gavel "$@"; }
py() { uv run --quiet --project "$REPO" python - "$@"; }

expect_exit() {  # expect_exit <expected> <label> <command...>
  local expected="$1" label="$2" code=0
  shift 2
  "$@" >"$WORK/$label.out" 2>&1 || code=$?
  if [[ "$code" != "$expected" ]]; then
    echo "FAIL: $label exited $code (expected $expected); last output:"
    tail -n 30 "$WORK/$label.out"
    exit 1
  fi
  echo "ok   $label: exit $code"
}

latest_run() { ls -1d "$ROOT/$1"/runs/run-* | sort | tail -n 1; }

echo "== variant-overrides live QA (eval root: $ROOT)"

# --------------------------------------------------------------------------- Part A: local
if [[ -z "${ANTHROPIC_API_KEY:-}" ]]; then
  echo "SKIP part A (local, live model): ANTHROPIC_API_KEY is not set"
else
  expect_exit 0 "A.create" gavel oneshot create --eval live_local --eval-root "$ROOT"
  py "$ROOT/live_local" <<'PY'
import json, sys
from pathlib import Path
eval_dir = Path(sys.argv[1])
cfg_path = eval_dir / "config" / "eval_config.json"
agents_path = eval_dir / "config" / "agents.json"
cfg = json.loads(cfg_path.read_text())
agents = json.loads(agents_path.read_text())
agents["_models"]["claude-haiku"]["model_parameters"] = {"temperature": 0.0, "max_tokens": 32}
agents_path.write_text(json.dumps(agents, indent=2))
(eval_dir / "config" / "prompts" / "assistant.toml").write_text(
    "v1 = '''Answer with one word. {{input}}'''\n"
    "v2 = '''Reply with a single lowercase word and nothing else. {{input}}'''\n"
)
(eval_dir / "data" / "scenarios.json").write_text(json.dumps([
    {"id": "capital", "input": "What is the capital of France?", "expected": "paris"},
    {"id": "sky", "input": "What colour is a clear daytime sky?", "expected": "blue"},
    {"id": "ice", "input": "What does frozen water become?", "expected": "ice"},
]))
cfg["test_subjects"][0]["prompt_name"] = "assistant"  # latest = v2
cfg["test_subjects"][0]["judges"] = [{"name": "has_answer", "type": "contains", "config": {}}]
cfg["variants"] = [
    "claude_haiku",
    {"id": "haiku-hot", "agent": "claude_haiku", "set": {"model_parameters.temperature": 1.0}},
    {"id": "haiku-v1", "agent": "claude_haiku", "set": {"prompt": "assistant:v1"}},
]
cfg["execution"] = {"max_concurrent": 3}
cfg["async"] = {"num_workers": 3, "max_retries": 1, "task_timeout_seconds": 60}
cfg["stats"] = {"bootstrap_samples": 200, "permutation_samples": 500}
cfg_path.write_text(json.dumps(cfg, indent=2))
PY
  expect_exit 0 "A.run" gavel oneshot run --eval live_local --eval-root "$ROOT"
  RUN_A="$(latest_run live_local)"
  expect_exit 0 "A.judge" gavel oneshot judge --run "$(basename "$RUN_A")" --eval live_local --eval-root "$ROOT"
  expect_exit 0 "A.report" gavel oneshot report --run "$(basename "$RUN_A")" --eval live_local --eval-root "$ROOT"
  py "$RUN_A" <<'PY'
import json, sys
from pathlib import Path
run = Path(sys.argv[1])
ids = ["claude_haiku", "haiku-hot", "haiku-v1"]
snap = json.loads((run / ".config" / "variants.json").read_text())
assert [v["id"] for v in snap["variants"]] == ids, snap
assert [v["kind"] for v in snap["variants"]] == ["string", "inline", "inline"]
res = {v["id"]: v["resolved"] for v in snap["variants"]}
assert res["claude_haiku"]["model_parameters"]["temperature"] == 0.0
assert res["haiku-hot"]["model_parameters"]["temperature"] == 1.0
assert res["haiku-v1"]["prompt"] == "assistant:v1" and res["claude_haiku"]["prompt"] == "assistant:latest"
text = (run / ".config" / "variants.json").read_text()
assert "provider_auth" not in text and "sk-" not in text
raw = [json.loads(l) for l in (run / "results_raw.jsonl").read_text().splitlines() if l.strip()]
assert len(raw) == 9, len(raw)
errors = [r for r in raw if r.get("error")]
assert not errors, [r["error"][:120] for r in errors]
assert {r["variant_id"] for r in raw} == set(ids)
assert {r["model_version"] for r in raw} == {"claude-haiku-4-5-20251001"}
assert {r["test_subject"] for r in raw if r["variant_id"] == "haiku-v1"} == {"assistant:v1"}
stats = json.loads((run / "run_stats.json").read_text())
assert [v["variant_id"] for v in stats["variants"]] == ids
pairs = {(c["baseline_variant"], c["candidate_variant"]) for c in stats["comparisons"]}
assert pairs == {("claude_haiku", "haiku-hot"), ("claude_haiku", "haiku-v1")}, pairs
html = (run / "report.html").read_text()
assert all(i in html for i in ids)
log = (run / "run.log").read_text()
assert "variant haiku-hot: agent claude_haiku + model_parameters.temperature=1.0" in log
means = {j["variant_id"]: j["mean"] for j in stats["judges"] if j["judge_id"] == "has_answer"}
tin = sum(r.get("tokens_prompt") or 0 for r in raw)
tout = sum(r.get("tokens_completion") or 0 for r in raw)
print(f"A    run {run.name}: 9 records, 0 errors, variants {ids}")
print(f"A    has_answer means: " + ", ".join(f"{k}={v:.2f}" for k, v in means.items()))
if tin or tout:  # claude-haiku-4-5: $1 / $5 per MTok
    print(f"A    tokens in/out {tin}/{tout}, approx cost ${tin / 1e6 * 1.0 + tout / 1e6 * 5.0:.4f}")
else:
    # Records carry no token counts when the provider usage is not captured; bound the
    # cost from the prompts (< 100 tokens each) and max_tokens (32).
    print(f"A    tokens not recorded; cost bound 9 x (100 in + 32 out) = ${9 * (100 * 1.0 + 32 * 5.0) / 1e6:.4f}")
PY
fi

# --------------------------------------------------------------------------- Part B: external
expect_exit 0 "B.create" gavel oneshot create --eval live_ext --type external --eval-root "$ROOT"
py "$ROOT/live_ext" <<'PY'
import json, sys
from pathlib import Path
eval_dir = Path(sys.argv[1])
script = eval_dir / "scripts" / "sut_script_scaffold.py"
src = script.read_text()
old = 'output = f"SUT response for scenario {request.scenario_id}"'
assert old in src, "scaffold handle() changed; update the runbook"
src = src.replace(old, 'output = f"engine={__import__(\'os\').environ.get(\'ENGINE\', \'unset\')} scenario={request.scenario_id}"')
script.write_text(src)
cfg_path = eval_dir / "config" / "eval_config.json"
cfg = json.loads(cfg_path.read_text())
assert cfg["variants"] == ["baseline"], cfg["variants"]
agents = json.loads((eval_dir / "config" / "agents.json").read_text())
assert set(agents) == {"_models"}, sorted(agents)
cfg["test_subjects"][0]["judges"] = [
    {"name": "alpha_engine", "type": "contains", "config": {"values": ["engine=alpha"]}}
]
cfg["variants"] = [
    {"id": "engine-a", "set": {"config.env.ENGINE": "alpha"}},
    {"id": "engine-b", "set": {"config.env.ENGINE": "beta", "config.timeout": 30}},
]
cfg_path.write_text(json.dumps(cfg, indent=2))
PY
expect_exit 0 "B.run" env ENGINE=parent gavel oneshot run --eval live_ext --eval-root "$ROOT"
RUN_B="$(latest_run live_ext)"
py "$RUN_B" <<'PY'
import json, sys
from pathlib import Path
run = Path(sys.argv[1])
raw = [json.loads(l) for l in (run / "results_raw.jsonl").read_text().splitlines() if l.strip()]
assert len(raw) == 4 and not any(r.get("error") for r in raw), raw
for r in raw:
    engine = {"engine-a": "alpha", "engine-b": "beta"}[r["variant_id"]]
    assert r["processor_output"].startswith(f"engine={engine} "), r["processor_output"]
    assert r["model_version"] is None and r["test_subject"] == "sut-script"
snap = json.loads((run / ".config" / "variants.json").read_text())
res = {v["id"]: v["resolved"]["config"] for v in snap["variants"]}
assert res["engine-a"]["env"] == {"ENGINE": "alpha"} and res["engine-b"]["timeout"] == 30
stats = json.loads((run / "run_stats.json").read_text())
means = {j["variant_id"]: j["mean"] for j in stats["judges"]}
assert means == {"engine-a": 1.0, "engine-b": 0.0}, means
assert [c["candidate_variant"] for c in stats["comparisons"]] == ["engine-b"]
assert "engine-a" in (run / "report.html").read_text()
log = (run / "run.log").read_text()
assert "variant engine-a: base config + config.env.ENGINE=***" in log
assert "ENGINE=alpha" not in log
print(f"B    run {run.name}: 4 records, 0 errors, outputs per variant ENGINE, means {means}")
PY

echo "PASS: variant-overrides live QA"
