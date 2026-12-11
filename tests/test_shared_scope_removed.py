"""T8: the retired shared-scope snapshot model is gone from the code.

`budget-scopes.json`, the cached `shared-snapshots/` generation, `bin/shared_snapshot.py`,
`--scope`, `--refresh-shared` and every reader of them were removed — the shared-scope
budget model was retired 2026-11-24 in favour of per-key budgets. `--combined` is NOT
that: it means Claude Code + Codex spend combined (bin/shared_costs.py) and must keep
working, now computed live instead of read from a cached snapshot.

All paths are scratch: nothing here reads a real ledger, history or config.
"""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import subprocess

import pytest

from conftest import load_ct

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _load_bt(tmp_path, monkeypatch):
    """budget-tally loaded against throwaway dirs (same pinning as
    test_budget_tally_per_key._load, trimmed to what the import reads)."""
    cfg = tmp_path / "config"
    cfg.mkdir(parents=True, exist_ok=True)
    (tmp_path / "cost-ledger").mkdir(exist_ok=True)
    (tmp_path / "projects").mkdir(exist_ok=True)
    monkeypatch.setenv("BUDGET_TALLY_TODAY", "2026-12-10")
    monkeypatch.setenv("BUDGET_TALLY_LEDGER_DIR", str(tmp_path / "cost-ledger"))
    monkeypatch.setenv("COST_TRACKER_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("BUDGET_TALLY_PROJECTS_DIR", str(tmp_path / "projects"))
    monkeypatch.setenv("COST_TRACKER_PROJECTS_DIR", str(tmp_path / "projects"))
    monkeypatch.setenv("COST_TRACKER_REMEMBER_DIRS", str(tmp_path / "remember-none"))
    monkeypatch.setenv("COST_TRACKER_SG_LOG", str(tmp_path / "sg-none" / "log.txt"))
    monkeypatch.setenv("COST_TRACKER_NO_SPAWN", "1")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gw.example.test")
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "COST_TRACKER_CAP_USD",
                "BUDGET_TALLY_CAP_USD", "COST_TRACKER_MARKUP", "COST_TRACKER_FEE"):
        monkeypatch.delenv(var, raising=False)
    loader = importlib.machinery.SourceFileLoader("bt_t8", str(ROOT / "bin" / "budget-tally.py"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_no_shared_scope_reader_left(tmp_path, monkeypatch):
    bt = _load_bt(tmp_path, monkeypatch)
    assert not hasattr(bt, "LAST_SHARED_SNAP")
    assert not hasattr(bt, "_shared_snapshot_today")
    ct, _ = load_ct(tmp_path)
    for attr in ("_shared_snapshot", "_write_shared_snapshot", "_refresh_shared_snapshot",
                 "_spawn_shared_refresh", "_shared_refresh_lock_path"):
        assert not hasattr(ct, attr), attr
    assert not (ROOT / "bin" / "shared_snapshot.py").exists()


def test_refresh_shared_is_a_recognised_error(tmp_path):
    env = dict(os.environ)
    env.update({
        "HOME": str(tmp_path),
        "COST_TRACKER_TODAY": "2026-12-10",
        "COST_TRACKER_CONFIG_DIR": str(tmp_path / "config"),
        "COST_TRACKER_LEDGER_DIR": str(tmp_path / "ledger"),
        "COST_TRACKER_HISTORY": str(tmp_path / "history.log"),
        "COST_TRACKER_PROJECTS_DIR": str(tmp_path / "projects"),
        "COST_TRACKER_COWORK_DIR": str(tmp_path / "cowork"),
        "COST_TRACKER_NO_SPAWN": "1",
        "ANTHROPIC_BASE_URL": "https://gw.example.test",
    })
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "COST_TRACKER_CAP_USD"):
        env.pop(var, None)
    proc = subprocess.run(
        ["sh", str(ROOT / "bin" / "cost-tracker"), "statusline", "--refresh-shared"],
        capture_output=True, text=True, env=env, timeout=120)
    assert proc.returncode == 2, proc.stderr
    assert "removed in 0.29.0" in proc.stderr


# --- `--combined` keeps meaning Claude Code + Codex (shared_costs.combine) ---------

def _shared_costs():
    spec = importlib.util.spec_from_file_location(
        "shared_costs_t8", ROOT / "bin" / "shared_costs.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _codex_records(rid="one", stamp="2026-11-18T01:00:00Z"):
    usage = dict(input_tokens=100, cached_input_tokens=20, cache_write_input_tokens=10,
                 output_tokens=30, reasoning_output_tokens=25)
    return [dict(type="session_meta", payload=dict(id="s", model_provider="gateway")),
            dict(type="turn_context", payload=dict(model="gpt-test")),
            dict(type="token_usage_record", timestamp=stamp,
                 payload=dict(response_id=rid, usage=usage))]


def _prices(mod):
    return mod.parse_prices({"data": [dict(model_name="gpt-test", model_info=dict(
        input_cost_per_token=2e-6, output_cost_per_token=10e-6,
        cache_read_input_token_cost=0.1e-6, cache_creation_input_token_cost=2.5e-6,
        input_cost_per_token_above_272k_tokens=4e-6,
        output_cost_per_token_above_272k_tokens=15e-6,
        cache_read_input_token_cost_above_272k_tokens=0.2e-6,
        cache_creation_input_token_cost_above_272k_tokens=5e-6))]})


def test_report_combined_still_includes_codex(tmp_path, monkeypatch, capsys):
    """Pinned before AND after the snapshot removal: `report --combined` yields a
    combined figure that includes the Codex amount from this fixture rollout."""
    ct, _ = load_ct(tmp_path, today="2026-11-18")
    shared = _shared_costs()
    codex_home = tmp_path / "codex"
    (codex_home / "sessions").mkdir(parents=True)
    (codex_home / "config.toml").write_text(
        'model_provider = "gateway"\n'
        '[model_providers.gateway]\nbase_url = "https://example.test/v1"\n')
    monkeypatch.setenv("COST_TRACKER_CODEX_HOME", str(codex_home))
    (codex_home / "sessions" / "a.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in _codex_records()))
    config = tmp_path / "config"
    config.mkdir(exist_ok=True)
    (config / "proxy-prices.json").write_text(
        json.dumps({"example.test": dict(response_models=_prices(shared))}))
    monkeypatch.setattr(ct, "collect", lambda *a, **kw: dict(
        billed_usd=1.25, period_days_utc=["2026-11-18"], quarantined=[],
        reset_anchored_sessions=[]))
    pathlib.Path(ct.HISTORY_PATH).write_text("")
    assert ct.main(["report", "--combined", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)["shared"]
    assert result["codex_usd"] == pytest.approx(0.000467)
    assert result["combined_usd"] == pytest.approx(1.25 + result["codex_usd"])
    assert result["complete"]



def test_report_combined_runs_the_real_collect(tmp_path, monkeypatch, capsys):
    """Deferred minor (M5 R2): the test above mocks collect(); this one drives argv -> real
    collect() -> shared_costs.combine -> stdout, so a broken collect on --combined goes RED."""
    ct, _ = load_ct(tmp_path, today="2026-11-18")
    shared = _shared_costs()
    codex_home = tmp_path / "codex"
    (codex_home / "sessions").mkdir(parents=True)
    (codex_home / "config.toml").write_text(
        'model_provider = "gateway"\n'
        '[model_providers.gateway]\nbase_url = "https://example.test/v1"\n')
    monkeypatch.setenv("COST_TRACKER_CODEX_HOME", str(codex_home))
    (codex_home / "sessions" / "a.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in _codex_records()))
    config = tmp_path / "config"
    config.mkdir(exist_ok=True)
    (config / "proxy-prices.json").write_text(
        json.dumps({"example.test": dict(response_models=_prices(shared))}))
    pathlib.Path(ct.HISTORY_PATH).write_text("")
    assert ct.main(["report", "--combined", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert "billed_usd" in out and out["period_days_utc"] == ["2026-11-18"]
    assert out["shared"]["codex_usd"] == pytest.approx(0.000467)
    assert out["shared"]["combined_usd"] == pytest.approx(out["billed_usd"] + 0.000467)

# Deferred minor (M5 R1): the removal was pinned by exact names only, so a RENAMED reader or a
# re-added --scope stayed green. Scan every shipped source for the retired model instead.
RETIRED = ("shared_snapshot", "budget-scopes", "LAST_SHARED", "shared-snapshots", "_shared_refresh",
           "_shared_snap")


def test_no_retired_shared_scope_name_in_shipped_code():
    hits = []
    for p in sorted([*(ROOT / "bin").iterdir(), *(ROOT / "hooks").iterdir()]):
        if not p.is_file() or p.suffix == ".pyc":
            continue
        for n, line in enumerate(p.read_text(errors="replace").splitlines(), 1):
            if any(w in line for w in RETIRED):
                hits.append(f"{p.relative_to(ROOT)}:{n}: {line.strip()}")
    assert hits == []


def test_report_scope_flag_stays_removed(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path), COST_TRACKER_CONFIG_DIR=str(tmp_path / "config"),
               COST_TRACKER_LEDGER_DIR=str(tmp_path / "ledger"), COST_TRACKER_NO_SPAWN="1",
               COST_TRACKER_HISTORY=str(tmp_path / "history.log"))
    proc = subprocess.run(["sh", str(ROOT / "bin" / "cost-tracker"), "report", "--scope", "x"],
                          capture_output=True, text=True, env=env, timeout=120)
    assert proc.returncode == 2 and "--scope" in proc.stderr, proc.stderr
