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


def _load(tmp_path, monkeypatch, *, token: "str | None" = "sk-fixture-0000abcd", ledger=None,
          cap_usd=40.0, extra_env=None):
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
                "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "COST_TRACKER_PROXY_PRICES_URL",
                # key-resolution inputs: never inherit this machine's real Desktop/keyswitch state
                "CLAUDE_CODE_ENTRYPOINT", "JOYIA_KEYSWITCH_SESSION", "KEYSWITCH_CONFIG_DIR",
                "COST_TRACKER_DESKTOP_CONFIG_LIBRARY", "COST_TRACKER_JOYIA_HOME"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://llmgw.joyia.p7s1.io")
    if token is not None:
        monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", token)
    for k, v in (extra_env or {}).items():
        monkeypatch.setenv(k, v)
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


def test_no_hinted_rows_at_all_gets_no_cap_verdict(tmp_path, monkeypatch, capsys):
    """2026-12-14 change: without any key attribution there is nothing to split, but on a
    PER-KEY cap the all-sessions aggregate is NOT one key's verdict (a multi-key gateway's
    unattributed rows span every key — observed live as '$194.87 of $40 cap, ~$0.00 left').
    The aggregate is still SHOWN (never a silent $0) but carries no denominator: pct None."""
    bt = _load(tmp_path, monkeypatch, ledger={"sid-legacy": TODAY + " 42.0 0.0"})
    bt.compute()
    assert bt.LAST_BY_KEY == {}
    assert bt.LAST_CAP_TOTAL == pytest.approx(42.0)   # the aggregate is still the shown figure
    total, pct, remaining, *_ = bt.compute()
    assert pct is None and remaining is None           # ...but no cap verdict against one key
    line = _line(bt, monkeypatch, capsys)
    assert "no cap verdict" in line and "of $40 cap" not in line, line


def test_gateway_figure_preferred_for_the_key_verdict(tmp_path, monkeypatch, capsys):
    """2026-12-14 (0.35.4): when the GATEWAY's own cache is fresh, the per-key verdict uses
    the gateway's figure, not the local ledger slice — the local ledger+recon undercounts
    real spend (observed 2026-12-14: local $194.87 vs the gateway's $202.40 across 5 keys).
    key_spend() reads a cache only; no network here."""
    import time as _t
    bt = _load(tmp_path, monkeypatch, ledger=TWO_KEYS)
    assert bt.CURRENT_KEY_HINT == "abcd"
    (tmp_path / "config" / "gateway-spend.json").write_text(json.dumps(
        {"llmgw.joyia.p7s1.io": {"fetched_at": _t.time(),
                                 "keys": {"abcd": {"spend_usd": 40.44, "cap_usd": 40.0,
                                                   "reset_at": "2026-11-30T00:00:00Z"}}}}))
    bt.compute()
    assert bt.LAST_CAP_TOTAL == pytest.approx(40.44)      # the gateway's figure, not local $30
    total, pct, remaining, *_ = bt.compute()
    assert pct == pytest.approx(40.44 / 40.0)             # gateway-$ vs the gateway's cap directly
    line = _line(bt, monkeypatch, capsys)
    assert "gateway" in line and "$40.44" in line, line
    assert "fee" not in line, line                         # gateway figure is already gateway-$


def test_hinted_key_with_no_attributed_rows_gets_no_cap_verdict(tmp_path, monkeypatch, capsys):
    """The 2026-12-14 false alarm, pinned: the cap is PER KEY and this session's key is
    known, but today's rows carry no key hint at all — so the aggregate may span OTHER
    keys' spend (a multi-key gateway) and is NOT this key's verdict. Before the fix that
    aggregate was judged against this key's own cap ('$194.87 of $40 cap, ~$0.00 left',
    a ~487% false alarm, seen live). Now: no denominator, no verdict — the same rule the
    2026-11-29 key-unknown case already honours."""
    bt = _load(tmp_path, monkeypatch, ledger={"sid-legacy": TODAY + " 194.87 0.0"})
    assert bt.CURRENT_KEY_HINT == "abcd"          # the key IS known...
    bt.compute()
    assert bt.LAST_BY_KEY == {}                   # ...but no row today carries a key hint
    total, pct, remaining, *_ = bt.compute()
    assert pct is None and remaining is None
    line = _line(bt, monkeypatch, capsys)
    assert "no cap verdict" in line, line
    assert "of $40 cap" not in line, line          # no single-key denominator anywhere


# --- 0.29.0 Task 4: desktop Code-tab and Cowork estimates count on the desktop key ---------

import os as _os
from datetime import datetime as _dt, timezone as _tz


def _transcript(path, entrypoint, sid, mid, inp=1000, out=100):
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {"type": "assistant", "entrypoint": entrypoint, "sessionId": sid,
           "timestamp": TODAY + "T10:00:00Z",
           "message": {"id": mid, "model": "claude-sonnet-5-5",
                       "usage": {"input_tokens": inp, "output_tokens": out}}}
    path.write_text(json.dumps({"type": "user", "entrypoint": entrypoint, "sessionId": sid})
                    + "\n" + json.dumps(rec) + "\n")
    noon = _dt.fromisoformat(TODAY + "T12:00:00+00:00").timestamp()
    _os.utime(path, (noon, noon))
    return path


def _three_surfaces(tmp_path, monkeypatch):
    """One Code-tab, one Cowork and one SDK transcript, each with its own spend."""
    cowork = tmp_path / "cowork"
    monkeypatch.setenv("COST_TRACKER_COWORK_DIR", str(cowork))
    code = _transcript(tmp_path / "projects" / "-Users-x-p" / "c0de0000.jsonl",
                       "claude-desktop-3p", "c0de0000", "msg_bdrk_code", inp=1000)
    cw = _transcript(cowork / "a" / "b" / "c" / ".claude" / "projects" / "session" / "c0c0.jsonl",
                     "local-agent", "c0c0", "msg_bdrk_cowork", inp=2000)
    sdk = _transcript(tmp_path / "projects" / "-Users-x-p" / "5d50000.jsonl",
                      "sdk-cli", "5d50000", "msg_bdrk_sdk", inp=4000)
    return code, cw, sdk


def _usd(bt, path):
    return bt._price(bt.tally([str(path)], day=TODAY)[0])[0]


def test_desktop_estimate_lands_on_desktop_hint(tmp_path, monkeypatch):
    bt = _load(tmp_path, monkeypatch)
    code, cw, sdk = _three_surfaces(tmp_path, monkeypatch)
    monkeypatch.setattr(bt, "desktop_key_periods", lambda: [(float("-inf"), "6fWQ")])
    by_hint, unattributed = bt.estimate_by_key(bt.paths_for_day(TODAY), day=TODAY)
    assert set(by_hint) == {"6fWQ"}
    assert by_hint["6fWQ"] == pytest.approx(_usd(bt, code) + _usd(bt, cw), abs=1e-4)
    assert unattributed == pytest.approx(_usd(bt, sdk), abs=1e-4)      # SDK: never guessed
    assert _usd(bt, sdk) > 0 and _usd(bt, code) > 0 and _usd(bt, cw) > 0


def test_estimate_split_invariant(tmp_path, monkeypatch):
    bt = _load(tmp_path, monkeypatch)
    _three_surfaces(tmp_path, monkeypatch)
    monkeypatch.setattr(bt, "desktop_key_periods", lambda: [(float("-inf"), "6fWQ")])
    e = bt.estimate_day(TODAY, set())
    assert e["uncovered_usd"] > 0
    assert (sum(e["uncovered_by_key"].values()) + e["uncovered_unattributed_usd"]
            == pytest.approx(e["uncovered_usd"], abs=1e-4))


def test_desktop_hint_unknown_all_unattributed(tmp_path, monkeypatch):
    bt = _load(tmp_path, monkeypatch)
    _three_surfaces(tmp_path, monkeypatch)
    monkeypatch.setattr(bt, "desktop_key_periods", lambda: [])
    e = bt.estimate_day(TODAY, set())
    assert e["uncovered_by_key"] == {}
    assert e["uncovered_unattributed_usd"] == pytest.approx(e["uncovered_usd"], abs=1e-4)


def test_surface_of_reads_the_entrypoint(tmp_path, monkeypatch):
    bt = _load(tmp_path, monkeypatch)
    code, cw, sdk = _three_surfaces(tmp_path, monkeypatch)
    assert (bt.surface_of(str(code)), bt.surface_of(str(cw)), bt.surface_of(str(sdk))) == \
        ("desktop", "desktop", "other")


def test_budget_tally_cap_total_includes_estimate_for_current_hint(tmp_path, monkeypatch):
    bt = _load(tmp_path, monkeypatch, ledger=TWO_KEYS)
    code, cw, _sdk = _three_surfaces(tmp_path, monkeypatch)
    monkeypatch.setattr(bt, "desktop_key_periods", lambda: [(float("-inf"), "abcd")])      # desktop pays with abcd
    bt.compute()
    assert bt.LAST_CAP_TOTAL == pytest.approx(30.0 + _usd(bt, code) + _usd(bt, cw), abs=1e-4)


# --- 2026-12-12: inferred (untagged-prefix) spend is shown, never in the cap verdict -------------
def test_inferred_split_never_reaches_the_cap_total(tmp_path, monkeypatch, capsys):
    bt = _load(tmp_path, monkeypatch, ledger=TWO_KEYS)
    import types
    rec = types.SimpleNamespace(valid=True, day_usd=30.0, key_split={"abcd": 30.0},
                                key_split_inferred={"abcd": 8.0})
    fake = types.SimpleNamespace(_merged_records=lambda fast=False: ({("sid-aaaa", TODAY): rec}, [], []))
    monkeypatch.setattr(bt, "_load_cost_tracker", lambda: fake)
    bt.compute()
    assert bt.LAST_BY_KEY == {"abcd": 30.0}                  # still shown in full
    assert bt.LAST_INFERRED_BY_KEY == {"abcd": 8.0}
    assert bt.LAST_CAP_TOTAL == pytest.approx(22.0)          # judged without the guess
    # the hook line names the guess beside the key, as the status line does
    assert "$30.00 (≈$8.00 inferred)" in _line(bt, monkeypatch, capsys)


# --- 2026-12-12: each desktop record is booked to the key active at ITS time ---------------------
# A mid-day switch used to put the whole day's desktop estimate on the newest key (Code4 ≈ $60/$40
# while the gateway said ≈ $30). keyswitch >= 0.4.2 logs switch times; key_identity turns them into periods.
def _at(hhmm):
    return _dt.fromisoformat(TODAY + "T" + hhmm + ":00+00:00").timestamp()


def test_desktop_estimate_is_split_at_each_logged_switch(tmp_path, monkeypatch):
    bt = _load(tmp_path, monkeypatch)
    path = tmp_path / "projects" / "-Users-x-p" / "d0d0.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"type": "user", "entrypoint": "claude-desktop-3p", "sessionId": "d0d0"})]
    for hhmm, mid, inp in (("08:00", "msg_bdrk_a", 1000), ("10:00", "msg_bdrk_b", 2000),
                           ("14:00", "msg_bdrk_c", 4000)):
        lines.append(json.dumps({"type": "assistant", "entrypoint": "claude-desktop-3p", "sessionId": "d0d0",
                                 "timestamp": TODAY + "T" + hhmm + ":00Z",
                                 "message": {"id": mid, "model": "claude-sonnet-5-5",
                                             "usage": {"input_tokens": inp, "output_tokens": 0}}}))
    path.write_text("\n".join(lines) + "\n")
    monkeypatch.setattr(bt, "desktop_key_periods", lambda: [(_at("09:00"), "aaaa"), (_at("12:00"), "bbbb")])
    by_hint, unattributed = bt.estimate_by_key([str(path)], day=TODAY)
    from collections import defaultdict
    per_k = bt._price({"claude-sonnet-5-5": defaultdict(int, input=1000)})[0]
    assert per_k > 0
    assert by_hint == {"aaaa": pytest.approx(2 * per_k, abs=1e-4), "bbbb": pytest.approx(4 * per_k, abs=1e-4)}
    assert unattributed == pytest.approx(per_k, abs=1e-4)       # before the first known switch: no key


def _desktop_session(tmp_path, sid, recs):
    path = tmp_path / "projects" / "-Users-x-p" / (sid + ".jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"type": "user", "entrypoint": "claude-desktop-3p", "sessionId": sid})]
    for hhmm, mid, inp in recs:
        lines.append(json.dumps({"type": "assistant", "entrypoint": "claude-desktop-3p", "sessionId": sid,
                                 "timestamp": TODAY + "T" + hhmm + ":00Z",
                                 "message": {"id": mid, "model": "claude-sonnet-5-5",
                                             "usage": {"input_tokens": inp, "output_tokens": 0}}}))
    path.write_text("\n".join(lines) + "\n")
    return str(path)


# 2026-12-13: a Code-tab process does not re-read its key on a switch (the gateway still billed the
# spawn-time key). 2026-12-14: the key is the APP's — refetched whenever it spawns ANY session's
# process, so every desktop record bills the key active at the latest desktop start before it
# (29/29 named gateway refusals; the per-session start matched 27).
def test_desktop_record_bills_the_key_of_the_latest_desktop_start(tmp_path, monkeypatch):
    bt = _load(tmp_path, monkeypatch)
    spawned = _desktop_session(tmp_path, "d1d1", [("10:00", "msg_bdrk_p1", 1000), ("14:00", "msg_bdrk_p2", 2000)])
    resumed = _desktop_session(tmp_path, "d2d2", [("10:00", "msg_bdrk_r1", 4000), ("14:00", "msg_bdrk_r2", 8000)])
    unknown = _desktop_session(tmp_path, "d3d3", [("14:00", "msg_bdrk_u1", 16000)])
    monkeypatch.setattr(bt, "desktop_key_periods", lambda: [(_at("09:00"), "aaaa"), (_at("12:00"), "bbbb")])
    monkeypatch.setattr(bt, "desktop_process_starts",
                        lambda: {"d1d1": [_at("09:30")], "d2d2": [_at("09:30"), _at("13:00")]})
    by_hint, unattributed = bt.estimate_by_key([spawned, resumed, unknown], day=TODAY)
    from collections import defaultdict
    k = bt._price({"claude-sonnet-5-5": defaultdict(int, input=1000)})[0]
    # desktop starts 09:30 (aaaa) and 13:00 (bbbb, d2d2's resume): every 10:00 record is aaaa, and
    # every 14:00 record is bbbb — d1d1's too, though its own process started at 09:30
    assert by_hint == {"aaaa": pytest.approx((1 + 4) * k, abs=1e-4),
                       "bbbb": pytest.approx((2 + 8 + 16) * k, abs=1e-4)}
    assert unattributed == pytest.approx(0.0, abs=1e-4)


# 98b8051d 2026-12-14: refused on M4m at 02:22, then billed on Code4 after the user opened ANOTHER
# session — one that need not be in today's estimate (it can exit, or hold no records today)
def test_a_desktop_start_outside_the_estimate_still_moves_the_key(tmp_path, monkeypatch):
    bt = _load(tmp_path, monkeypatch)
    old = _desktop_session(tmp_path, "d5d5", [("10:00", "msg_bdrk_q1", 1000), ("14:00", "msg_bdrk_q2", 2000)])
    monkeypatch.setattr(bt, "desktop_key_periods", lambda: [(_at("09:00"), "aaaa"), (_at("12:00"), "bbbb")])
    monkeypatch.setattr(bt, "desktop_process_starts", lambda: {"d5d5": [_at("09:30")]})
    monkeypatch.setattr(bt, "desktop_app_starts", lambda: [_at("09:30"), _at("13:00")])
    by_hint, unattributed = bt.estimate_by_key([old], day=TODAY)
    from collections import defaultdict
    k = bt._price({"claude-sonnet-5-5": defaultdict(int, input=1000)})[0]
    assert by_hint == {"aaaa": pytest.approx(1 * k, abs=1e-4), "bbbb": pytest.approx(2 * k, abs=1e-4)}
    assert unattributed == pytest.approx(0.0, abs=1e-4)


def test_desktop_entrypoints_are_one_list(tmp_path, monkeypatch):
    bt = _load(tmp_path, monkeypatch)
    assert tuple(bt._load_key_identity().DESKTOP_ENTRYPOINTS) == tuple(bt.DESKTOP_ENTRYPOINTS)


# 2026-12-13: records written BEFORE a session's first logged process start came from an earlier
# process whose spawn was never logged (it ended, and the live registry forgets on exit). Its key is
# unknown: pricing it on the key active at the record's own time put $22 on Joyia-Code3 while the
# gateway showed Code3 $0.00 and the real key (Code2) at its cap.
def test_records_before_the_first_logged_start_have_no_key(tmp_path, monkeypatch):
    bt = _load(tmp_path, monkeypatch)
    resumed = _desktop_session(tmp_path, "d4d4", [("10:00", "msg_bdrk_o1", 1000), ("14:00", "msg_bdrk_o2", 2000)])
    monkeypatch.setattr(bt, "desktop_key_periods", lambda: [(_at("09:00"), "aaaa"), (_at("12:00"), "bbbb")])
    monkeypatch.setattr(bt, "desktop_process_starts", lambda: {"d4d4": [_at("13:00")]})
    by_hint, unattributed = bt.estimate_by_key([resumed], day=TODAY)
    from collections import defaultdict
    k = bt._price({"claude-sonnet-5-5": defaultdict(int, input=1000)})[0]
    assert by_hint == {"bbbb": pytest.approx(2 * k, abs=1e-4)}      # the 14:00 record: process of 13:00
    assert unattributed == pytest.approx(1 * k, abs=1e-4)           # the 10:00 record: spawn unknown


def test_tally_window_is_half_open(tmp_path, monkeypatch):
    bt = _load(tmp_path, monkeypatch)
    code, _cw, _sdk = _three_surfaces(tmp_path, monkeypatch)    # one record at 10:00
    assert bt.tally([str(code)], day=TODAY, window=(_at("10:00"), _at("11:00")))[0]
    assert not bt.tally([str(code)], day=TODAY, window=(_at("09:00"), _at("10:00")))[0]


# --- 2026-12-11: a reconstructed line yields to a LIVE transcript ------------------------------
# A desktop session that ended (SessionEnd wrote its line) and was resumed kept running: its line
# is an old snapshot with no key. Preferring it put $0.00 on the desktop key in the hook line while
# the status line priced the transcript on that key ($17.40 vs $33.36/$40 for Joyia-Code4).
def test_reconstructed_line_yields_to_its_live_transcript(tmp_path, monkeypatch):
    bt = _load(tmp_path, monkeypatch, ledger=TWO_KEYS)
    code, cw, _sdk = _three_surfaces(tmp_path, monkeypatch)
    monkeypatch.setattr(bt, "desktop_key_periods", lambda: [(float("-inf"), "abcd")])
    monkeypatch.setattr(bt, "read_reconstructed_today", lambda: {"c0de0000": 0.0001})  # stale snapshot
    total = bt.compute()[0]
    assert bt.LAST_EST_BY_KEY["abcd"] == pytest.approx(_usd(bt, code) + _usd(bt, cw), abs=1e-4)
    assert bt.LAST_CAP_TOTAL == pytest.approx(30.0 + _usd(bt, code) + _usd(bt, cw), abs=1e-4)
    assert "c0de0000" not in bt.LAST_RECON_LINES          # never counted twice


def test_reconstructed_line_still_counts_when_its_transcript_is_gone(tmp_path, monkeypatch):
    bt = _load(tmp_path, monkeypatch, ledger=TWO_KEYS)
    monkeypatch.setattr(bt, "read_reconstructed_today", lambda: {"9one0000": 2.5})
    bt.compute()
    assert bt.LAST_RECON_LINES == {"9one0000": 2.5}       # the line's reason to exist: deletion


def test_a_response_split_by_a_switch_is_priced_once(tmp_path, monkeypatch):
    # One API response writes several records with the same message.id and the same cumulative
    # usage. When a switch falls between two of them, the per-window pass must not price both.
    bt = _load(tmp_path, monkeypatch)
    path = tmp_path / "projects" / "-Users-x-p" / "d1d1.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"type": "user", "entrypoint": "claude-desktop-3p", "sessionId": "d1d1"})]
    for hhmm in ("11:59", "12:01"):
        lines.append(json.dumps({"type": "assistant", "entrypoint": "claude-desktop-3p", "sessionId": "d1d1",
                                 "timestamp": TODAY + "T" + hhmm + ":00Z",
                                 "message": {"id": "msg_bdrk_split", "model": "claude-sonnet-5-5",
                                             "usage": {"input_tokens": 1000, "output_tokens": 0}}}))
    path.write_text("\n".join(lines) + "\n")
    monkeypatch.setattr(bt, "desktop_key_periods", lambda: [(_at("09:00"), "aaaa"), (_at("12:00"), "bbbb")])
    by_hint, unattributed = bt.estimate_by_key([str(path)], day=TODAY)
    from collections import defaultdict
    once = bt._price({"claude-sonnet-5-5": defaultdict(int, input=1000)})[0]
    assert once > 0
    assert sum(by_hint.values()) + unattributed == pytest.approx(once, abs=1e-4)


# --- 2026-12-12: a Desktop 3P session's key comes from the credential helper, not the env ----
# On Claude Desktop 3P the token env is EMPTY: the app injects auth through the keyswitch
# helper, so the key is the applied configLibrary entry's helper label -> state-desktop ->
# joyia.db. The old env-only _current_key_hint returned None there, CAP_IS_PER_KEY fell
# back to the all-keys aggregate, and the warning alarmed 439% against one key's $40 cap.
# The fix resolves through key_identity.probe_claude_cli — the same probe the statusline
# runs — so the hook and the statusline cannot disagree.

DESKTOP_KEY = "sk-fake-00000000HzPw"      # last-4 hint: HzPw


def _desktop_env(tmp_path, label="Joyia-Code4"):
    """Env of a Desktop 3P Code-tab session: entrypoint marker + gateway base URL, NO token
    env, applied configLibrary entry with a helper-script credential, keyswitch state file,
    and a throwaway joyia.db naming the label's key. All under tmp_path."""
    import sqlite3
    lib = tmp_path / "configLibrary"
    lib.mkdir(exist_ok=True)
    (lib / "_meta.json").write_text(json.dumps({"appliedId": "desk"}))
    (lib / "desk.json").write_text(json.dumps({
        "inferenceGatewayBaseUrl": "https://llmgw.joyia.p7s1.io",
        "inferenceCredentialKind": "helper-script",
        "inferenceCredentialHelperArgs": ["desktop"],
    }))
    ks = tmp_path / "keyswitch"
    ks.mkdir(exist_ok=True)
    (ks / "state-desktop").write_text(label + "\n")
    jhome = tmp_path / ".joyia"
    jhome.mkdir(exist_ok=True)
    conn = sqlite3.connect(str(jhome / "joyia.db"))
    conn.execute("CREATE TABLE ai_keys (id INTEGER PRIMARY KEY, name TEXT, key TEXT)")
    conn.execute("INSERT INTO ai_keys (name, key) VALUES (?, ?)", ("Joyia-Code4", DESKTOP_KEY))
    conn.commit()
    conn.close()
    return {
        "CLAUDE_CODE_ENTRYPOINT": "claude-desktop-3p",
        "COST_TRACKER_DESKTOP_CONFIG_LIBRARY": str(lib),
        "KEYSWITCH_CONFIG_DIR": str(ks),
        "COST_TRACKER_JOYIA_HOME": str(jhome),
    }


DESKTOP_KEYS = {
    "sid-aaaa": TODAY + " 30.0 0.0 k=HzPw",   # the Desktop key paid $30 today
    "sid-bbbb": TODAY + " 12.0 0.0 k=wxyz",   # another key paid $12 today
}


def test_desktop_session_warns_on_its_own_key_slice(tmp_path, monkeypatch, capsys):
    """Desktop 3P fixture: the warning measures key HzPw's slice (30 -> 82% of the cap),
    not the all-keys aggregate (42 -> 115%) the env-only hint produced."""
    bt = _load(tmp_path, monkeypatch, token=None, ledger=DESKTOP_KEYS,
               extra_env=_desktop_env(tmp_path))
    assert bt.CONNECTION["kind"] == "gateway"
    assert bt.CURRENT_KEY_HINT == "HzPw"          # resolved via the credential helper
    assert bt.CAP_IS_PER_KEY
    bt.compute()
    assert bt.LAST_CAP_TOTAL == pytest.approx(30.0)
    line = _line(bt, monkeypatch, capsys)
    assert "82%" in line, line
    assert "$33.00 of $40 cap" in line, line      # 30 x 1.10 fee, the gateway's own axis
    assert "of $40 cap" in line and "$46.20 of $40 cap" not in line, line   # not 42 x 1.10
    assert "HzPw" in line and "wxyz" in line, line


def test_desktop_unprobeable_key_reads_key_unknown_with_no_cap_verdict(tmp_path, monkeypatch, capsys):
    """Same Desktop shape, but state-desktop names a label no gateway key has -> the probe
    is None. The line must say 'key unknown' and give NO cap verdict: never a fake per-key
    % and never the all-keys aggregate against one key's cap (the statusline's rule,
    2026-11-29: a denominator is only ever said of the key known to be in use)."""
    bt = _load(tmp_path, monkeypatch, token=None, ledger=DESKTOP_KEYS,
               extra_env=_desktop_env(tmp_path, label="Joyia-Code9"))
    assert bt.CURRENT_KEY_HINT is None
    assert not bt.CAP_IS_PER_KEY
    assert bt.CAP_KIND_IS_PER_KEY                  # the cap exists and IS per key
    _total, pct, _rem, *_ = bt.compute()
    assert pct is None                             # no verdict, not 115%
    line = _line(bt, monkeypatch, capsys)
    assert "key unknown" in line and "no cap verdict" in line, line
    assert "% of daily cap" not in line and "⚠" not in line, line
    assert "of $40 cap" not in line, line


# --- 2026-12-13: the per-key line SAYS it is per-key and lists the key that holds the spend ---
# Live Desktop line, fresh cap day: "today's spend (all sessions with an entry today) ≈ $8.39 of
# $40 cap … keys today: sk-...YxHg $0.00" — the figure was k4vA's slice, but the label claimed the
# all-keys aggregate and the rows listed only ledger keys (a $0 one), never the estimated key.
def test_per_key_line_names_its_key_and_lists_the_estimated_key(tmp_path, monkeypatch, capsys):
    bt = _load(tmp_path, monkeypatch, ledger={"sid-bbbb": TODAY + " 0.0 0.0 k=wxyz"})
    code, cw, _sdk = _three_surfaces(tmp_path, monkeypatch)
    monkeypatch.setattr(bt, "desktop_key_periods", lambda: [(float("-inf"), "abcd")])
    est = _usd(bt, code) + _usd(bt, cw)
    line = _line(bt, monkeypatch, capsys)
    assert bt.LAST_CAP_TOTAL == pytest.approx(est, abs=1e-4)
    assert "all sessions with an entry today" not in line, line
    assert f"key {bt._hint_display('abcd')}" in line, line              # the scope names the key
    assert f"keys today: {bt._hint_display('abcd')} ${est:.2f}" in line, line   # estimate counted
    assert "wxyz" not in line, line                                     # a $0 other key is noise


def test_aggregate_fallback_keeps_the_all_sessions_label(tmp_path, monkeypatch, capsys):
    """PLANTED POSITIVE: no key attribution anywhere -> the figure IS the aggregate, so the
    label must keep saying so."""
    bt = _load(tmp_path, monkeypatch, ledger={"sid-legacy": TODAY + " 4.0 0.0"})
    line = _line(bt, monkeypatch, capsys)
    assert "all sessions with an entry today" in line, line
