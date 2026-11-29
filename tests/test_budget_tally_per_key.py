"""On a gateway the daily cap is PER KEY (learned from the key's own refusal), but
budget-tally summed EVERY key's spend today against the current key's cap — the false
101% alarm of 2026-11-28 (waypoint budget-tally-sessionstart). The merged
ledger/history records already carry each paying key's last-4 (`k=` token,
Record.key_split), so the cap is measured against the current session's key slice
and the printed line shows the per-key rows. Legacy rows without a hint stay
`unattributed`: shown, never charged to the current key; with NO hinted rows at all
the aggregate keeps the old behaviour (no attribution, no split).

All paths are scratch: nothing here reads a real ledger, history or config.
"""
import importlib.machinery
import importlib.util
import json
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
TODAY = "2026-11-29"


def _cache_entry(markup, host="llmgw.joyia.p7s1.io", fetched_at=1792698365.0):
    """A learned gateway price table, in proxy_prices.py's own cache shape."""
    return {host: {"proxy": True, "markup": markup, "matched": 11, "custom": [],
                   "models": {}, "fetched_at": fetched_at, "checked_at": fetched_at,
                   "path": "/model/info", "official_verified_at": TODAY}}


def _load(tmp_path, monkeypatch, *, token="sk-fixture-0000abcd", ledger=None, cap_usd=40.0):
    """A budget-tally module on a gateway connection, bound to throwaway dirs.

    Every path the script and its siblings read is pinned to tmp_path — an unpinned
    one would read this machine's real learned cap/markup and pass here while
    failing on a stranger's box (the conftest.py trap).
    """
    cfg = tmp_path / "config"
    cfg.mkdir(parents=True, exist_ok=True)
    led = tmp_path / "cost-ledger"
    led.mkdir(parents=True, exist_ok=True)
    proj = tmp_path / "projects"
    proj.mkdir(parents=True, exist_ok=True)
    (cfg / "cap.json").write_text(json.dumps(
        {"contract": 2, "learned_at": TODAY,
         "key": {"cap_usd": cap_usd, "scope": "key", "label": "Joyia-Fixture",
                 "key_hint": "Joyia-Fixture (sk-...abcd)", "observed_at": TODAY + "T02:17:19Z"}}))
    (cfg / "proxy-prices.json").write_text(json.dumps(_cache_entry(1.1)))
    for sid, line in (ledger or {}).items():
        (led / sid).write_text(line + "\n")
    for var in ("COST_TRACKER_CAP_USD", "BUDGET_TALLY_CAP_USD", "COST_TRACKER_FEE",
                "COST_TRACKER_MARKUP", "COST_TRACKER_APPLY_GAP", "COST_TRACKER_PROVIDERS",
                "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
                "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "COST_TRACKER_PROXY_PRICES_URL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://llmgw.joyia.p7s1.io")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", token)
    monkeypatch.setenv("BUDGET_TALLY_TODAY", TODAY)
    monkeypatch.setenv("BUDGET_TALLY_LEDGER_DIR", str(led))
    monkeypatch.setenv("COST_TRACKER_CONFIG_DIR", str(cfg))
    # The variable budget-tally.py ACTUALLY reads is BUDGET_TALLY_PROJECTS_DIR; the
    # documented COST_TRACKER_PROJECTS_DIR name is never looked at. Pin BOTH (the
    # sibling CLI reads the latter), else tally() reads the real ~/.claude/projects
    # and reconstructs this machine's live sessions into the fixture.
    monkeypatch.setenv("BUDGET_TALLY_PROJECTS_DIR", str(proj))
    monkeypatch.setenv("COST_TRACKER_PROJECTS_DIR", str(proj))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "")
    monkeypatch.setenv("COST_TRACKER_REMEMBER_DIRS", str(tmp_path / "remember-none"))
    monkeypatch.setenv("COST_TRACKER_SG_LOG", str(tmp_path / "sg-none" / "log.txt"))
    monkeypatch.setenv("COST_TRACKER_NO_PRICE_SYNC", "1")
    monkeypatch.setenv("COST_TRACKER_NO_SPAWN", "1")
    loader = importlib.machinery.SourceFileLoader("bt_perkey", str(ROOT / "bin" / "budget-tally.py"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


TWO_KEYS = {
    "sid-aaaa": TODAY + " 30.0 0.0 k=abcd",   # this session's key paid $30 today
    "sid-bbbb": TODAY + " 12.0 0.0 k=wxyz",   # another key paid $12 today
}


def _line(bt, monkeypatch, capsys):
    monkeypatch.setattr(bt, "spawn_proxy_price_refresh", lambda: None)
    monkeypatch.setattr(bt, "spawn_price_sync", lambda *a, **k: None)
    bt.main_session_start()
    return capsys.readouterr().out


def test_cap_is_measured_against_the_current_key_slice(tmp_path, monkeypatch, capsys):
    bt = _load(tmp_path, monkeypatch, ledger=TWO_KEYS)
    assert bt.CONNECTION["kind"] == "gateway"
    assert bt.CURRENT_KEY_HINT == "abcd"
    total, pct, remaining, *_ = bt.compute()
    assert total == pytest.approx(42.0)              # the aggregate is unchanged...
    assert bt.LAST_CAP_TOTAL == pytest.approx(30.0)  # ...but the cap sees only key abcd
    assert pct == pytest.approx(30.0 / bt.EFFECTIVE_CAP_USD)
    assert remaining == pytest.approx(bt.EFFECTIVE_CAP_USD - 30.0)


def test_the_line_warns_on_the_current_key_and_shows_every_key_row(tmp_path, monkeypatch, capsys):
    bt = _load(tmp_path, monkeypatch, ledger=TWO_KEYS)
    line = _line(bt, monkeypatch, capsys)
    # 30 of the 40/1.1 list-price cap = 82.5% -> a REAL warning for this key; the old
    # all-keys figure (42 -> 115%) was the false alarm this change removes.
    assert "82%" in line, line
    assert "$33.00 of $40 cap" in line, line          # 30 x 1.10 fee, the gateway's own axis
    assert "abcd" in line and "wxyz" in line, line    # per-key rows
    assert "$30.00" in line and "$12.00" in line, line


def test_the_other_keys_token_measures_that_keys_slice(tmp_path, monkeypatch, capsys):
    """PLANTED POSITIVE: same fixture, session on key wxyz -> 12 of 40/1.1 = 33%, no warning."""
    bt = _load(tmp_path, monkeypatch, token="sk-fixture-0000wxyz", ledger=TWO_KEYS)
    assert bt.CURRENT_KEY_HINT == "wxyz"
    bt.compute()
    assert bt.LAST_CAP_TOTAL == pytest.approx(12.0)
    line = _line(bt, monkeypatch, capsys)
    assert "⚠" not in line, line
    assert "$13.20 of $40 cap" in line, line          # 12 x 1.10


def test_legacy_unhinted_rows_are_shown_unattributed_not_charged(tmp_path, monkeypatch, capsys):
    ledger = dict(TWO_KEYS)
    ledger["sid-legacy"] = TODAY + " 5.0 0.0"        # no k= token: attribution unknown
    bt = _load(tmp_path, monkeypatch, ledger=ledger)
    bt.compute()
    assert bt.LAST_CAP_TOTAL == pytest.approx(30.0)
    assert bt.LAST_UNATTRIBUTED == pytest.approx(5.0)
    line = _line(bt, monkeypatch, capsys)
    assert "unattributed" in line and "$5.00" in line, line


def test_no_hinted_rows_at_all_keeps_the_aggregate(tmp_path, monkeypatch, capsys):
    """Without any key attribution there is nothing to split: the cap falls back to the
    all-sessions aggregate (the pre-0.25.2 behaviour), never to a silent $0."""
    bt = _load(tmp_path, monkeypatch, ledger={"sid-legacy": TODAY + " 42.0 0.0"})
    bt.compute()
    assert bt.LAST_BY_KEY == {}
    assert bt.LAST_CAP_TOTAL == pytest.approx(42.0)
    total, pct, *_ = bt.compute()
    assert pct == pytest.approx(42.0 / bt.EFFECTIVE_CAP_USD)
