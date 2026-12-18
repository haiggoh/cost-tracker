"""The phantom's price (0.38.0): Sonnet 5.5 with the caching a real run would have had.

The stored figure (ledger field 4, `local_phantom_usd`) is the client's own: uncached Opus 5.5 list
price, measured 2026-12-15 over 90 free sessions (booked / re-priced median 1.03; 1 of 90 reports any
cache read). What is DISPLAYED is stored x phantom_basis_factor(): basis (opus 1.0, sonnet 0.5, which
is exact: Sonnet 5.5 is half of Opus 5.5 in budget-tally's table) x cache (0.134 since 0.39.0, measured from paid sessions; 0.38.0's 0.095 was the median ratio of
a caching run's cost to the uncached one over those 90 sessions).
"""
import json

import pytest

from conftest import load_ct

CACHE = 0.134   # the built-in share, pinned in tests/test_phantom_cache_calibrate.py
DEFAULT = 0.5 * CACHE


def _savings_stub(tmp_path, payload):
    """A COST_TRACKER_SAVINGS_CMD printing a known payload, so collect() takes its real path."""
    stub = tmp_path / "savings-stub.sh"
    stub.write_text("#!/bin/sh\ncat <<'JSON'\n" + json.dumps(payload) + "\nJSON\n")
    stub.chmod(0o700)
    return str(stub)


def _ct(tmp_path, monkeypatch, basis=None, cache=None, savings_cmd="/bin/false"):
    """The module with the phantom env as the test says: None = unset (the real default)."""
    ct, ledger = load_ct(tmp_path, savings_cmd=savings_cmd)
    for var, val in (("COST_TRACKER_PHANTOM_BASIS", basis), ("COST_TRACKER_PHANTOM_CACHE", cache)):
        if val is None:
            monkeypatch.delenv(var, raising=False)
        else:
            monkeypatch.setenv(var, val)
    return ct, ledger


def test_default_is_sonnet_with_caching_assumed(tmp_path, monkeypatch):
    ct, _ = _ct(tmp_path, monkeypatch)
    assert ct.phantom_basis_factor() == pytest.approx(DEFAULT)
    assert ct.phantom_basis_name() == "Sonnet 5.5, caching assumed"


@pytest.mark.parametrize("basis,cache,factor,name", [
    ("opus", "off", 1.0, "Opus 5.5 (as recorded)"),       # the stored figure, unchanged
    ("sonnet", "off", 0.5, "Sonnet 5.5, uncached"),
    ("opus", None, CACHE, "Opus 5.5, caching assumed"),
    ("sonnet", "none", 0.5, "Sonnet 5.5, uncached"),
    ("sonnet", "uncached", 0.5, "Sonnet 5.5, uncached"),
    ("sonnet", "0.2", 0.1, "Sonnet 5.5, caching ×0.2"),
    ("sonnet", "1", 0.5, "Sonnet 5.5, uncached"),
    ("0.3", "off", 0.3, "custom ×0.3, uncached"),
    ("sonnet", "no", 0.5, "Sonnet 5.5, uncached"),               # every spelling of off
    ("0.3", None, 0.3 * CACHE, "custom ×0.3, caching assumed"),
    ("0.3", "0.2", 0.06, "custom ×0.3, caching ×0.2"),
    ("opus", "0.4", 0.4, "Opus 5.5, caching ×0.4"),               # the share is formatted, not hardcoded
    ("sonnet", "0.4", 0.2, "Sonnet 5.5, caching ×0.4"),
])
def test_factor_and_name_table(tmp_path, monkeypatch, basis, cache, factor, name):
    ct, _ = _ct(tmp_path, monkeypatch, basis=basis, cache=cache)
    assert ct.phantom_basis_factor() == pytest.approx(factor)
    assert ct.phantom_basis_name() == name


@pytest.mark.parametrize("bad", ["0", "2", "-1", "abc", "1.5"])
def test_invalid_cache_override_warns_naming_it_and_uses_the_default(tmp_path, monkeypatch, capfd, bad):
    ct, _ = _ct(tmp_path, monkeypatch, cache=bad)
    assert ct.phantom_basis_factor() == pytest.approx(DEFAULT)
    assert "COST_TRACKER_PHANTOM_CACHE" in capfd.readouterr().err


def test_empty_cache_override_is_unset_not_an_error(tmp_path, monkeypatch, capfd):
    ct, _ = _ct(tmp_path, monkeypatch, cache="")
    assert ct.phantom_basis_factor() == pytest.approx(DEFAULT)
    assert capfd.readouterr().err == ""


def test_config_sets_both_and_the_environment_wins(tmp_path, monkeypatch):
    ct, _ = _ct(tmp_path, monkeypatch)
    ct.write_config({"contract": 1, "phantom": {"basis": "opus", "cache": "off"}})
    assert ct.phantom_basis_factor() == pytest.approx(1.0)
    monkeypatch.setenv("COST_TRACKER_PHANTOM_CACHE", "0.5")
    assert ct.phantom_basis_factor() == pytest.approx(0.5)      # config basis opus, env cache 0.5


def test_collect_exports_the_factor_and_scales_the_stored_phantom_once(tmp_path, monkeypatch):
    ct, ledger = _ct(tmp_path, monkeypatch)
    (ledger / "cccccccc-0000-0000-0000-000000000001").write_text("2026-09-03 0 0 100")
    data = ct.collect("today")
    assert data["phantom_factor"] == pytest.approx(DEFAULT)
    assert data["local_phantom_usd"] == pytest.approx(100.0)                  # stored, untouched
    assert data["local_phantom_basis_usd"] == pytest.approx(100.0 * DEFAULT)  # shown, scaled once
    assert data["phantom_basis"] == "Sonnet 5.5, caching assumed"
    monkeypatch.setenv("COST_TRACKER_PHANTOM_BASIS", "opus")
    monkeypatch.setenv("COST_TRACKER_PHANTOM_CACHE", "off")
    anchor = ct.collect("today")
    assert anchor["phantom_factor"] == 1.0 and anchor["local_phantom_basis_usd"] == pytest.approx(100.0)


def test_the_invalid_cache_warning_prints_one_line_however_often_it_is_asked(tmp_path, monkeypatch, capfd):
    ct, _ = _ct(tmp_path, monkeypatch, cache="abc")
    for _ in range(3):
        ct.phantom_basis_factor()
        ct.phantom_basis_name()
    err = capfd.readouterr().err.strip().splitlines()
    assert len(err) == 1 and "COST_TRACKER_PHANTOM_CACHE" in err[0] and "'abc'" in err[0]
    assert "phantom.cache" not in err[0], "the warning must name the source that IS set"


def test_an_invalid_cache_in_the_config_warns_and_uses_the_default(tmp_path, monkeypatch, capfd):
    ct, _ = _ct(tmp_path, monkeypatch)
    ct.write_config({"contract": 1, "phantom": {"cache": "bogus"}})
    assert ct.phantom_basis_factor() == pytest.approx(DEFAULT)
    assert "phantom.cache" in capfd.readouterr().err
    assert "COST_TRACKER_PHANTOM_CACHE" not in capfd.readouterr().err, "name the config key, not the env var"


def test_the_environment_basis_beats_the_config_basis(tmp_path, monkeypatch):
    ct, _ = _ct(tmp_path, monkeypatch)
    ct.write_config({"contract": 1, "phantom": {"basis": "opus", "cache": "off"}})
    monkeypatch.setenv("COST_TRACKER_PHANTOM_BASIS", "sonnet")        # config says opus
    assert ct.phantom_basis_factor() == pytest.approx(0.5)


def test_dispatch_savings_keep_their_stored_figure_and_are_scaled_once(tmp_path, monkeypatch):
    payload = {"saved_usd": 50.0, "events": 2,
               "by_session": [{"session": "sess-a", "saved_usd": 50.0, "events": 2}]}
    ct, ledger = _ct(tmp_path, monkeypatch, savings_cmd=_savings_stub(tmp_path, payload))
    (ledger / "cccccccc-0000-0000-0000-000000000001").write_text("2026-09-03 0 0 100")
    data = ct.collect("today")
    assert data["local_saved_usd"] == pytest.approx(50.0)                         # stored, untouched
    assert data["local_saved_basis_usd"] == pytest.approx(50.0 * DEFAULT)         # shown, once
    assert data["dispatch_by_session"]["sess-a"] == pytest.approx(50.0 * DEFAULT)
    assert data["local_phantom_usd"] == pytest.approx(100.0)
    assert data["local_phantom_basis_usd"] == pytest.approx(100.0 * DEFAULT)


def test_the_fast_path_still_honors_the_savings_cmd_override(tmp_path, monkeypatch):
    """The statusline renders from collect(fast=True); a SET override must not be silently
    ignored there — a set-but-ignored var runs the wrong target while every command succeeds."""
    payload = {"saved_usd": 40.0, "events": 1}
    ct, ledger = _ct(tmp_path, monkeypatch, savings_cmd=_savings_stub(tmp_path, payload))
    (ledger / "cccccccc-0000-0000-0000-000000000002").write_text("2026-09-03 0 0 100")
    data = ct.collect("today", fast=True)
    assert data["local_saved_usd"] == pytest.approx(40.0)
    assert data["local_saved_basis_usd"] == pytest.approx(40.0 * DEFAULT)


def test_the_report_renders_the_dispatch_row_scaled_once_at_the_default_basis(tmp_path, monkeypatch):
    """Every OTHER suite is pinned on opus+off (the regression anchor), so the report's dispatch
    row was only ever drawn at x1. This draws it at the default basis: 50 x 0.067 = 3.35, and a
    second scaling somewhere between collect() and the rendered row would print 0.11."""
    payload = {"saved_usd": 50.0, "events": 2,
               "by_session": [{"session": "sess-a", "saved_usd": 50.0, "events": 2}]}
    ct, ledger = _ct(tmp_path, monkeypatch, savings_cmd=_savings_stub(tmp_path, payload))
    sid = "cccccccc-0000-0000-0000-000000000003"
    (ledger / sid).write_text("2026-09-03 0 0 100")
    data = ct.collect("today")
    assert data["savings_by_session"][sid] == pytest.approx(100.0 * DEFAULT)
    assert data["dispatch_by_session"]["sess-a"] == pytest.approx(50.0 * DEFAULT)
    out = ct.render_breakdown(data)
    assert "3.35" in out, "the dispatch row is pre-scaled once: 50 x 0.067"
    assert "0.11" not in out, "0.11 would be a second scaling of an already-scaled figure"


def test_a_multi_day_free_session_donates_only_its_day_slice_scaled(tmp_path, monkeypatch):
    """A free session spanning midnight carries its phantom CUMULATIVE (field 4) with the
    phantom CARRIED INTO the day as field 5, so today's saving is the delta (60), never the
    160 anchor — and the per-day range row is that slice at the default basis (60 x 0.067
    = 2.85). The 2026-10-13 c441f503 defect re-donated ~$73.77 of pre-midnight phantom."""
    ct, ledger = _ct(tmp_path, monkeypatch)
    sid = "cccccccc-0000-0000-0000-000000000004"
    (ledger / sid).write_text("2026-09-03 0 0 160 100")
    data = ct.collect("today")
    assert data["local_phantom_usd"] == pytest.approx(60.0)              # the delta, not 160
    assert data["local_phantom_basis_usd"] == pytest.approx(60.0 * DEFAULT)
    assert data["savings_by_session"][sid] == pytest.approx(60.0 * DEFAULT)
    assert data["quarantined"] == []
    totals = ct.daily_totals(["2026-09-03"])
    assert totals["2026-09-03"]["phantom_usd"] == pytest.approx(60.0)
    rows = {r["day"]: r["phantom_usd"] for r in ct.range_days(7)["days"]}
    assert rows["2026-09-03"] == pytest.approx(round(60.0 * DEFAULT, 4))     # 4.02
