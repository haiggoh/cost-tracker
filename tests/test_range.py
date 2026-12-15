"""`cost-tracker range`: the per-day series for 7 / 30 days, cached per window (0.36.0).

Each day takes the gateway's own kept per-key record when there is one, else ledger + estimate
times the fee. The panel reads it through `--fast`, which never computes: it prints the cached
value (or a pending shape) and starts one detached rebuild when the slot is missing or stale.
"""
import io
import json
import time
from contextlib import redirect_stderr, redirect_stdout

import pytest

from conftest import load_ct

TODAY = "2026-12-15"
WEEK = ["2026-12-%02d" % d for d in range(9, 16)]


def _ct(tmp_path, monkeypatch, totals=None, caps=None, markup=1.0):
    ct, _ = load_ct(tmp_path, today=TODAY)
    totals = totals or {}

    def fake_daily(days):
        return {d: {"ours_usd": totals.get(d, (0.0, 0.0))[0],
                    "estimated_usd": totals.get(d, (0.0, 0.0))[1]} for d in days}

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
    assert row == {"day": WEEK[6], "usd": 12.5, "source": "gateway"}


def test_summed_cap_null_with_one_key(tmp_path, monkeypatch):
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


def test_stale_slot_spawns_one_rebuild(tmp_path, monkeypatch):
    ct = _ct(tmp_path, monkeypatch)
    assert _run(ct, "range", "--days", "7", "--json")[0] == 0
    cache = tmp_path / "config" / "range-cache-v1.json"
    doc = json.loads(cache.read_text())
    doc["7"]["at"] -= ct.RANGE_TTL_S[7] + 5                       # the slot is now stale
    cache.write_text(json.dumps(doc))
    spawns = []
    monkeypatch.delenv("COST_TRACKER_NO_SPAWN", raising=False)
    monkeypatch.setattr(ct.subprocess, "Popen", lambda argv, **kw: spawns.append(argv))
    for _ in range(2):
        rc, out, _ = _run(ct, "range", "--days", "7", "--fast", "--json")
        assert rc == 0 and json.loads(out)["n"] == 7               # the stale value, not pending
    assert len(spawns) == 1
    assert spawns[0][-3:] == ["--days", "7", "--refresh"]
    assert (tmp_path / "config" / "range-cache-v1.7.lock").exists()


def test_refresh_writes_the_slot_and_drops_the_lock(tmp_path, monkeypatch):
    """The spawned child's own argv, fed back through main (the spawn seam)."""
    ct = _ct(tmp_path, monkeypatch, totals={WEEK[6]: (1.0, 1.0)})
    spawns = []
    monkeypatch.delenv("COST_TRACKER_NO_SPAWN", raising=False)
    monkeypatch.setattr(ct.subprocess, "Popen", lambda argv, **kw: spawns.append(argv))
    _run(ct, "range", "--days", "7", "--fast", "--json")
    child = spawns[0][spawns[0].index("range"):]
    assert _run(ct, *child)[0] == 0
    assert not (tmp_path / "config" / "range-cache-v1.7.lock").exists()
    rc, out, _ = _run(ct, "range", "--days", "7", "--fast", "--json")
    assert json.loads(out)["days"][-1]["usd"] == 2.0
