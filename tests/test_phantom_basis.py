"""The phantom's price (0.38.0): Sonnet 5.5 with the caching a real run would have had.

The stored figure (ledger field 4, `local_phantom_usd`) is the client's own: uncached Opus 5.5 list
price, measured 2026-12-15 over 90 free sessions (booked / re-priced median 1.03; 1 of 90 reports any
cache read). What is DISPLAYED is stored x phantom_basis_factor(): basis (opus 1.0, sonnet 0.5, which
is exact: Sonnet 5.5 is half of Opus 5.5 in budget-tally's table) x cache (0.095, the median ratio of
a caching run's cost to the uncached one over those 90 sessions).
"""
import json

import pytest

from conftest import load_ct

DEFAULT = 0.5 * 0.095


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
    ("opus", None, 0.095, "Opus 5.5, caching assumed"),
    ("sonnet", "none", 0.5, "Sonnet 5.5, uncached"),
    ("sonnet", "uncached", 0.5, "Sonnet 5.5, uncached"),
    ("sonnet", "0.2", 0.1, "Sonnet 5.5, caching ×0.2"),
    ("sonnet", "1", 0.5, "Sonnet 5.5, uncached"),
    ("0.3", "off", 0.3, "custom ×0.3, uncached"),
    ("sonnet", "no", 0.5, "Sonnet 5.5, uncached"),               # every spelling of off
    ("0.3", None, 0.3 * 0.095, "custom ×0.3, caching assumed"),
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


def test_an_invalid_cache_in_the_config_warns_and_uses_the_default(tmp_path, monkeypatch, capfd):
    ct, _ = _ct(tmp_path, monkeypatch)
    ct.write_config({"contract": 1, "phantom": {"cache": "bogus"}})
    assert ct.phantom_basis_factor() == pytest.approx(DEFAULT)
    assert "phantom.cache" in capfd.readouterr().err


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
