"""`cost-tracker range`: the per-day series for 7 / 30 days, cached per window (0.36.0).

Each day takes the gateway's own kept per-key record when there is one, else ledger + estimate
times the fee. The panel reads it through `--fast`, which never computes: it prints the cached
value (or a pending shape) and starts one detached rebuild when the slot is missing or stale.
"""
import io
import json
import os
import time
from contextlib import redirect_stderr, redirect_stdout

import pytest

from conftest import load_ct

TODAY = "2026-12-15"
WEEK = ["2026-12-%02d" % d for d in range(9, 16)]


def _ct(tmp_path, monkeypatch, totals=None, caps=None, markup=1.0, phantoms=None):
    ct, _ = load_ct(tmp_path, today=TODAY)
    totals = totals or {}

    def fake_daily(days):  # the real daily_totals always carries phantom_usd
        return {d: {"ours_usd": totals.get(d, (0.0, 0.0))[0],
                    "estimated_usd": totals.get(d, (0.0, 0.0))[1],
                    "phantom_usd": (phantoms or {}).get(d, 0.0)} for d in days}

    monkeypatch.setattr(ct, "daily_totals", fake_daily)
    monkeypatch.setattr(ct, "collect", lambda *a, **k: {"markup": markup, "key_caps": caps or {}})
    return ct


def _plant_gateway_days(tmp_path, days):
    cfg = tmp_path / "config"
    cfg.mkdir(parents=True, exist_ok=True)
    doc = {"contract": 1, "days": {d: {h: {"spend_usd": v, "fetched_at": 1765800000.0}
                                       for h, v in keys.items()} for d, keys in days.items()}}
    (cfg / "gateway-days.json").write_text(json.dumps(doc))


def _run(ct, *argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            rc = ct.main(list(argv))
        except SystemExit as e:
            rc = e.code
    return rc, out.getvalue(), err.getvalue()


def test_gateway_day_wins_and_estimate_fills_the_rest(tmp_path, monkeypatch):
    # days 1-4 only have the ledger; days 5-7 also have the gateway's own record
    totals = {d: (10.0, 2.0) for d in WEEK}
    ct = _ct(tmp_path, monkeypatch, totals=totals, markup=1.5)
    _plant_gateway_days(tmp_path, {WEEK[4]: {"aaaa": 30.0, "bbbb": 5.0},
                                   WEEK[5]: {"aaaa": 40.0},
                                   WEEK[6]: {"aaaa": 1.25, "bbbb": 0.75}})
    v = ct.range_days(7)
    assert set(v) == {"contract", "n", "generated_at", "days", "cap_usd", "total_usd", "avg_usd",
                      "peak_day"}
    assert isinstance(v["generated_at"], int) and abs(v["generated_at"] - time.time()) < 5
    assert v["contract"] == 1 and v["n"] == 7
    assert [r["day"] for r in v["days"]] == WEEK
    assert [r["source"] for r in v["days"]] == ["estimate"] * 4 + ["gateway"] * 3
    assert [r["usd"] for r in v["days"]] == [18.0] * 4 + [35.0, 40.0, 2.0]
    assert v["total_usd"] == pytest.approx(18.0 * 4 + 77.0)
    assert v["avg_usd"] == pytest.approx((18.0 * 4 + 77.0) / 7)
    assert v["peak_day"] == WEEK[5]


def test_kept_day_missing_a_key_is_labelled_gateway_floor(tmp_path, monkeypatch):
    # the ledger says more was spent, on a key the gateway record lacks: the kept sum stands
    ct = _ct(tmp_path, monkeypatch, totals={WEEK[6]: (90.0, 10.0)})
    _plant_gateway_days(tmp_path, {WEEK[6]: {"aaaa": 12.5}})
    row = ct.range_days(7)["days"][-1]
    assert row == {"day": WEEK[6], "usd": 12.5, "source": "gateway", "phantom_usd": 0.0}


def test_summed_cap_null_with_one_key(tmp_path, monkeypatch):
    none = _ct(tmp_path, monkeypatch, caps={})
    assert none.range_days(7)["cap_usd"] is None
    one = _ct(tmp_path, monkeypatch, caps={"aaaa": {"cap_usd": 40.0, "approx": False}})
    assert one.range_days(7)["cap_usd"] is None
    two = _ct(tmp_path, monkeypatch, caps={"aaaa": {"cap_usd": 40.0, "approx": False},
                                           "bbbb": {"cap_usd": 40.0, "approx": True}})
    assert two.range_days(7)["cap_usd"] == 80.0


def test_days_other_than_7_or_30_refused(tmp_path, monkeypatch):
    ct = _ct(tmp_path, monkeypatch)
    rc, out, err = _run(ct, "range", "--days", "14", "--json")
    assert rc == 2 and out == ""
    assert "usage:" in err and "--days" in err


def test_pending_shape(tmp_path, monkeypatch):
    ct = _ct(tmp_path, monkeypatch)
    before = time.time()
    rc, out, _ = _run(ct, "range", "--days", "30", "--fast", "--json")
    assert rc == 0
    doc = json.loads(out)
    assert set(doc) == {"contract", "n", "pending", "since"}
    assert doc["contract"] == 1 and doc["n"] == 30 and doc["pending"] is True
    assert before - 1 <= doc["since"] <= time.time() + 1


def test_writing_30_does_not_evict_7(tmp_path, monkeypatch):
    ct = _ct(tmp_path, monkeypatch, totals={WEEK[0]: (3.0, 0.0)})
    assert _run(ct, "range", "--days", "7", "--json")[0] == 0
    assert _run(ct, "range", "--days", "30", "--json")[0] == 0
    rc, out, _ = _run(ct, "range", "--days", "7", "--fast", "--json")
    doc = json.loads(out)
    assert rc == 0 and "pending" not in doc
    assert doc["n"] == 7 and len(doc["days"]) == 7 and doc["days"][0]["usd"] == 3.0


def _record_spawns(ct, monkeypatch):
    spawns = []
    monkeypatch.delenv("COST_TRACKER_NO_SPAWN", raising=False)
    monkeypatch.setattr(ct.subprocess, "Popen", lambda argv, **kw: spawns.append((argv, kw)))
    return spawns


def test_stale_slot_spawns_one_rebuild(tmp_path, monkeypatch):
    ct = _ct(tmp_path, monkeypatch, totals={WEEK[6]: (4.0, 0.25)})
    assert _run(ct, "range", "--days", "7", "--json")[0] == 0
    cache = tmp_path / "config" / "range-cache-v1.json"
    doc = json.loads(cache.read_text())
    doc["7"]["at"] -= ct.RANGE_TTL_S[7] + 5                       # the slot is now stale
    cache.write_text(json.dumps(doc))
    spawns = _record_spawns(ct, monkeypatch)
    for _ in range(2):
        rc, out, _ = _run(ct, "range", "--days", "7", "--fast", "--json")
        doc = json.loads(out)
        assert rc == 0 and "pending" not in doc                   # the stale value, not pending
        assert doc["days"][-1]["usd"] == 4.25
    assert len(spawns) == 1
    argv, kw = spawns[0]
    assert argv[-3:] == ["--days", "7", "--refresh"]
    assert kw["start_new_session"] is True                        # detached: outlives the panel
    assert all(kw[s] is ct.subprocess.DEVNULL for s in ("stdin", "stdout", "stderr"))
    assert (tmp_path / "config" / "range-cache-v1.7.lock").exists()


def test_refresh_writes_the_slot_and_drops_the_lock(tmp_path, monkeypatch):
    """The spawned child's own argv, fed back through main (the spawn seam)."""
    ct = _ct(tmp_path, monkeypatch, totals={WEEK[6]: (1.0, 1.0)})
    spawns = _record_spawns(ct, monkeypatch)
    _run(ct, "range", "--days", "7", "--fast", "--json")
    argv = spawns[0][0]
    assert _run(ct, *argv[argv.index("range"):]) == (0, "", "")   # the child prints nothing
    assert not (tmp_path / "config" / "range-cache-v1.7.lock").exists()
    rc, out, _ = _run(ct, "range", "--days", "7", "--fast", "--json")
    assert json.loads(out)["days"][-1]["usd"] == 2.0


def test_locks_are_per_window(tmp_path, monkeypatch):
    ct = _ct(tmp_path, monkeypatch)
    spawns = _record_spawns(ct, monkeypatch)
    for n in ("7", "30", "7", "30"):                               # cold cache: both pending
        assert json.loads(_run(ct, "range", "--days", n, "--fast", "--json")[1])["pending"] is True
    assert [a[a.index("--days") + 1] for a, _ in spawns] == ["7", "30"]


def test_a_crashed_rebuild_stops_blocking_after_the_lock_timeout(tmp_path, monkeypatch):
    """A killed 30-day rebuild leaves its lock behind: the lock may only block a respawn for as
    long as a rebuild could take (RANGE_LOCK_S), never for the slot's hour-long TTL."""
    ct = _ct(tmp_path, monkeypatch)
    assert ct.RANGE_LOCK_S < ct.RANGE_TTL_S[30]
    spawns = _record_spawns(ct, monkeypatch)
    lock = tmp_path / "config" / "range-cache-v1.30.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.touch()
    young = time.time() - ct.RANGE_LOCK_S + 60
    os.utime(lock, (young, young))
    doc = json.loads(_run(ct, "range", "--days", "30", "--fast", "--json")[1])
    assert spawns == [] and doc["since"] == int(young)            # a live rebuild: wait for it
    old = time.time() - ct.RANGE_LOCK_S - 60
    os.utime(lock, (old, old))
    doc = json.loads(_run(ct, "range", "--days", "30", "--fast", "--json")[1])
    assert len(spawns) == 1 and doc["since"] >= int(time.time()) - 2   # respawned, clock restarts


def test_no_spawn_env_disables_the_rebuild(tmp_path, monkeypatch):
    ct = _ct(tmp_path, monkeypatch)
    spawns = _record_spawns(ct, monkeypatch)
    monkeypatch.setenv("COST_TRACKER_NO_SPAWN", "1")
    assert json.loads(_run(ct, "range", "--days", "7", "--fast", "--json")[1])["pending"] is True
    assert spawns == [] and not (tmp_path / "config" / "range-cache-v1.7.lock").exists()


def test_plain_output_is_a_table(tmp_path, monkeypatch):
    ct = _ct(tmp_path, monkeypatch, totals={WEEK[6]: (1.0, 0.5)})
    rc, out, _ = _run(ct, "range", "--days", "7")
    lines = out.splitlines()
    assert rc == 0 and len(lines) == 8
    assert lines[6].split() == [WEEK[6], "$", "1.50", "estimate"]
    assert lines[7] == "total $1.50   avg $0.21/day   peak %s" % WEEK[6]


def test_range_days_carry_phantom(tmp_path, monkeypatch):
    """What free sessions saved that day, list price: on a gateway day and an estimate day alike,
    and it never changes the day's spend or its source."""
    ct = _ct(tmp_path, monkeypatch, totals={d: (10.0, 2.0) for d in WEEK}, markup=1.5,
             phantoms={WEEK[2]: 3.25, WEEK[6]: 0.5})
    _plant_gateway_days(tmp_path, {WEEK[6]: {"aaaa": 7.0}})
    rows = {r["day"]: r for r in ct.range_days(7)["days"]}
    assert rows[WEEK[2]]["phantom_usd"] == 3.25 and rows[WEEK[2]]["source"] == "estimate"
    assert rows[WEEK[6]]["phantom_usd"] == 0.5 and rows[WEEK[6]]["source"] == "gateway"
    assert rows[WEEK[6]]["usd"] == 7.0 and rows[WEEK[2]]["usd"] == 18.0
    assert [r["phantom_usd"] for d, r in rows.items() if d not in (WEEK[2], WEEK[6])] == [0.0] * 5


def test_range_phantom_rounds_to_four_places(tmp_path, monkeypatch):
    ct = _ct(tmp_path, monkeypatch, phantoms={WEEK[2]: 3.25006})
    rows = {r["day"]: r for r in ct.range_days(7)["days"]}
    assert rows[WEEK[2]]["phantom_usd"] == 3.2501


def test_range_phantom_end_to_end_through_a_real_ledger_the_cli_and_the_cache(tmp_path):
    """No fake: a ledger line carrying 16.73 of one day's phantom reaches `range --json`, and the
    panel's `--fast` read of the cache returns the same figure (the M1 review's cache gap)."""
    ct, ledger = load_ct(tmp_path, today=TODAY)
    (ledger / "cccccccc-0000-0000-0000-000000000009").write_text("2026-12-14 0 0 90.5 73.77")
    rc, out, _ = _run(ct, "range", "--days", "7", "--json")
    assert rc == 0
    rows = {r["day"]: r["phantom_usd"] for r in json.loads(out)["days"]}
    assert rows["2026-12-14"] == pytest.approx(16.73)
    assert [v for d, v in rows.items() if d != "2026-12-14"] == [0.0] * 6
    rc, cached, _ = _run(ct, "range", "--days", "7", "--fast", "--json")
    assert rc == 0 and json.loads(cached)["days"] == json.loads(out)["days"]


def test_range_phantom_is_shown_at_the_phantom_basis(tmp_path, monkeypatch):
    """The ledger's 16.73 of one day's phantom is the STORED figure; the day row shows it at the
    basis (Sonnet 5.5, caching assumed by default), scaled once."""
    ct, ledger = load_ct(tmp_path, today=TODAY)
    (ledger / "cccccccc-0000-0000-0000-000000000009").write_text("2026-12-14 0 0 90.5 73.77")
    for var in ("COST_TRACKER_PHANTOM_BASIS", "COST_TRACKER_PHANTOM_CACHE"):
        monkeypatch.delenv(var, raising=False)
    rows = {r["day"]: r["phantom_usd"] for r in ct.range_days(7)["days"]}
    assert rows["2026-12-14"] == pytest.approx(16.73 * 0.5 * 0.134, abs=1e-4)      # 1.1209
    assert [v for d, v in rows.items() if d != "2026-12-14"] == [0.0] * 6
    monkeypatch.setenv("COST_TRACKER_PHANTOM_BASIS", "opus")
    monkeypatch.setenv("COST_TRACKER_PHANTOM_CACHE", "off")
    assert {r["day"]: r["phantom_usd"] for r in ct.range_days(7)["days"]}["2026-12-14"] == pytest.approx(16.73)
