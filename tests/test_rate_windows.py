"""(C) claude.ai subscription / apps-gateway users: the hook lines speak rolling windows.

The windows (5h / 7d / spend_limit, resets_at in epoch seconds) reach only the status line's
payload; each render saves them in <config>/rate-limits.json. The SessionStart line and the Stop
warning read them back — a subscription has no daily dollar cap, so without this the Stop warning
could never fire, even at 91% of the 5-hour window (user 2026-12-11)."""
import json
import time

from test_shared_scope_removed import _load_bt


def _save(bt, windows):
    import os
    os.makedirs(bt.CONFIG_DIR, exist_ok=True)
    with open(os.path.join(bt.CONFIG_DIR, "rate-limits.json"), "w") as f:
        json.dump({"at": time.time(), "rate_limits": windows}, f)


def test_saved_windows_drop_a_window_that_already_reset(tmp_path, monkeypatch):
    bt = _load_bt(tmp_path, monkeypatch)
    now = time.time()
    _save(bt, {"five_hour": {"used_percentage": 91, "resets_at": now + 3600},
               "seven_day": {"used_percentage": 40, "resets_at": now - 1}})
    assert list(bt.saved_windows()) == ["five_hour"]


def test_window_line_names_each_window_and_its_reset(tmp_path, monkeypatch):
    bt = _load_bt(tmp_path, monkeypatch)
    now = time.time()
    w = {"five_hour": {"used_percentage": 91.4, "resets_at": now + 3600},
         "seven_day": {"used_percentage": 40, "resets_at": now + 5 * 86400}}
    text = bt.windows_text(w)
    hm = time.strftime("%H:%M", time.localtime(now + 3600))
    assert text.startswith(f"5h 91% (resets {hm}) · 7d 40% (resets ")
    assert time.strftime("%a", time.localtime(now + 5 * 86400)) in text


def test_stop_check_warns_once_per_window_and_band(tmp_path, monkeypatch, capsys):
    bt = _load_bt(tmp_path, monkeypatch)
    monkeypatch.setattr(bt, "CAP_USD", None)
    now = time.time()
    _save(bt, {"five_hour": {"used_percentage": 91, "resets_at": now + 3600}})
    bt.window_check()
    msg = json.loads(capsys.readouterr().out)["systemMessage"]
    assert msg.startswith("⚠️ WARNING — 5h window 91% used · resets ")
    bt.window_check()
    assert capsys.readouterr().out == ""                       # same window, same band: once
    _save(bt, {"five_hour": {"used_percentage": 91, "resets_at": now + 7200}})   # a NEW window
    bt.window_check()
    assert "5h window 91%" in capsys.readouterr().out
    _save(bt, {"five_hour": {"used_percentage": 20, "resets_at": now + 9000}})
    bt.window_check()
    assert capsys.readouterr().out == ""                       # below every band: silent


def _quiet_spawns(bt, monkeypatch):
    for fn in ("spawn_proxy_price_refresh", "spawn_price_sync"):
        monkeypatch.setattr(bt, fn, lambda *a, **k: None)


def test_session_start_entry_point_speaks_windows_when_no_cap(tmp_path, monkeypatch, capsys):
    """2026-12-12 review of 0.30.3: the (C) routing inside main_session_start was unpinned —
    deleting it left every window test green. Drive the real entry point."""
    bt = _load_bt(tmp_path, monkeypatch)
    _quiet_spawns(bt, monkeypatch)
    monkeypatch.setattr(bt, "CAP_USD", None)
    _save(bt, {"five_hour": {"used_percentage": 42, "resets_at": time.time() + 3600}})
    bt.main_session_start()
    out = capsys.readouterr().out
    assert out.startswith("budget-tally: 5h 42% (resets ")
    assert "API-equivalent, not billed" in out


def test_stop_entry_point_routes_to_the_window_check_when_no_cap(tmp_path, monkeypatch, capsys):
    bt = _load_bt(tmp_path, monkeypatch)
    _quiet_spawns(bt, monkeypatch)
    monkeypatch.setattr(bt, "CAP_USD", None)
    monkeypatch.setattr(bt, "is_free_session", lambda: False)
    _save(bt, {"five_hour": {"used_percentage": 91, "resets_at": time.time() + 3600}})
    bt.main_check()
    msg = json.loads(capsys.readouterr().out)["systemMessage"]
    assert msg.startswith("⚠️ WARNING — 5h window 91% used")
