"""0.39.0: the phantom's caching share is MEASURED from paid sessions, not simulated.

0.38.0 applied 0.095, a simulation of ideal caching. Measured 2026-12-18 on 141 paid Opus 5.5 sessions
that really cached, real runs cost a cost-weighted 0.134 of their uncached price (median 0.125): the
simulation under-counted saved totals by ~29%. `calibrate --phantom-cache` measures the share from this
machine's own transcripts; `--learn-phantom-cache` stores it as the default.

Fixture arithmetic, in units of the input price (Opus 5.5: cache write 1.25x, cache read 0.05x, output 5x):
  caching session A, per message: actual 10 + 100*1.25 + 1000*0.05 + 50*5 = 435; uncached 10+100+1000+250 = 1360
  caching session B, per message: actual 4000*0.05 + 20*5 = 300;                uncached 4000 + 100 = 4100
  one-hour session, per message: actual 10 + 60*1.25 + 40*2.0 + 1000*0.05 + 50*5 = 465;
                                  uncached 10 + 60 + 40 + 1000 + 250 = 1360
"""
import io
import json
import os
import time
from contextlib import redirect_stderr, redirect_stdout

import pytest

from conftest import load_ct

A = {"input_tokens": 10, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 1000, "output_tokens": 50}
B = {"input_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 4000, "output_tokens": 20}
BARELY = {"input_tokens": 1000, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 10, "output_tokens": 10}
# The flat total is the 5m+1h SUM; the breakdown splits it. Measured over 296,917 real records the
# two always sum to the total, and `ephemeral_1h_input_tokens` never once exceeded zero here.
ONEOH = {"input_tokens": 10, "cache_creation_input_tokens": 100,
         "cache_creation": {"ephemeral_5m_input_tokens": 60, "ephemeral_1h_input_tokens": 40},
         "cache_read_input_tokens": 1000, "output_tokens": 50}


def _ct(tmp_path, monkeypatch):
    ct, _ = load_ct(tmp_path)
    for var in ("COST_TRACKER_PHANTOM_BASIS", "COST_TRACKER_PHANTOM_CACHE"):
        monkeypatch.delenv(var, raising=False)
    return ct


def _session(tmp_path, sid, usage, n, model="claude-opus-5-5", age_days=0, dup_first=False):
    d = tmp_path / "projects" / "-w"
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{sid}.jsonl"
    lines = []
    for i in range(n):
        rec = {"type": "assistant", "timestamp": "2026-12-18T00:00:00Z",
               "message": {"id": f"{sid}-m{i}", "model": model, "usage": usage}}
        lines.append(json.dumps(rec))
        if dup_first and i == 0:
            lines.append(json.dumps(rec))           # a streamed record written twice: one message
    f.write_text("\n".join(lines) + "\n")
    if age_days:
        t = time.time() - age_days * 86400
        os.utime(f, (t, t))
    return f


def _run(ct, *argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            rc = ct.main(list(argv))
        except SystemExit as e:
            rc = e.code
    return rc, out.getvalue(), err.getvalue()


def test_the_built_in_share_is_the_measured_cost_weighted_one(tmp_path, monkeypatch):
    ct = _ct(tmp_path, monkeypatch)
    assert ct.PHANTOM_CACHE_FACTOR == 0.134
    assert ct.phantom_cache_factor() == 0.134


def test_measure_weights_by_cost_and_counts_only_sessions_that_really_cached(tmp_path, monkeypatch):
    ct = _ct(tmp_path, monkeypatch)
    _session(tmp_path, "aaaa", A, 25, dup_first=True)
    _session(tmp_path, "bbbb", B, 30)
    _session(tmp_path, "cccc", BARELY, 25)                    # read 1% of its input from cache
    _session(tmp_path, "dddd", A, 10)                         # too short to say anything
    _session(tmp_path, "eeee", B, 25, age_days=60)            # outside the window
    _session(tmp_path, "ffff", A, 25, model="glm-5.3")        # not a Claude session
    m = ct.measure_phantom_cache(days=30, min_sessions=1)
    assert m["sessions"] == 2 and m["excluded"] == 1
    assert m["share"] == pytest.approx((25 * 435 + 30 * 300) / (25 * 1360 + 30 * 4100), abs=1e-4)  # 0.1266
    assert m["median"] == pytest.approx((435 / 1360 + 300 / 4100) / 2, abs=1e-4)
    assert m["window_days"] == 30 and "reason" not in m


def test_a_one_hour_cache_write_is_split_out_of_the_flat_total(tmp_path, monkeypatch):
    """`cache_creation_input_tokens` is the 5m+1h TOTAL, so c5 is the total minus the 1h part.

    Measured over 296,917 real records: where a breakdown exists it sums to the flat total
    exactly (98,122 records), and `ephemeral_1h_input_tokens` never exceeded zero on this machine.
    A review proposed dropping the subtraction and using the flat total for c5; that prices the
    1-hour tokens at the 1.25x five-minute rate AND bills them a second time in `act` while adding
    them again to `unc`, giving 515/1400 = 0.3679 instead of 465/1360 = 0.3419.
    """
    ct = _ct(tmp_path, monkeypatch)
    _session(tmp_path, "oooo", ONEOH, 25)
    m = ct.measure_phantom_cache(days=30, min_sessions=1)
    assert m["sessions"] == 1
    assert m["share"] == pytest.approx(465 / 1360, abs=1e-4)      # 60 at 1.25x + 40 at 2.0x


def test_too_few_sessions_is_a_reason_not_a_share(tmp_path, monkeypatch):
    ct = _ct(tmp_path, monkeypatch)
    _session(tmp_path, "bbbb", B, 30)
    m = ct.measure_phantom_cache(days=30)
    assert m["sessions"] == 1 and "20" in m["reason"]


def test_calibrate_phantom_cache_prints_the_measurement_and_what_is_in_use(tmp_path, monkeypatch):
    ct = _ct(tmp_path, monkeypatch)
    for i in range(20):
        _session(tmp_path, f"b{i:03d}", B, 30)
    rc, out, _ = _run(ct, "calibrate", "--phantom-cache", "--json")
    doc = json.loads(out)
    assert rc == 0 and doc["measured"]["sessions"] == 20
    assert doc["measured"]["share"] == pytest.approx(300 / 4100, abs=1e-4)
    assert doc["in_use"] == 0.134 and doc["in_use_source"] == "built-in"


def test_learn_stores_the_share_and_it_becomes_the_default(tmp_path, monkeypatch):
    ct = _ct(tmp_path, monkeypatch)
    for i in range(20):
        _session(tmp_path, f"b{i:03d}", B, 30)
    rc, out, _ = _run(ct, "calibrate", "--learn-phantom-cache")
    assert rc == 0 and "recorded" in out
    slot = ct.read_config()["phantom"]["cache_measured"]
    assert slot["share"] == pytest.approx(300 / 4100, abs=1e-4) and slot["sessions"] == 20
    assert ct.phantom_cache_factor() == pytest.approx(slot["share"])
    assert ct.phantom_basis_name() == "Sonnet 5.5, caching assumed"


def test_learn_with_too_few_sessions_records_nothing_and_says_why(tmp_path, monkeypatch):
    ct = _ct(tmp_path, monkeypatch)
    _session(tmp_path, "bbbb", B, 30)
    rc, out, _ = _run(ct, "calibrate", "--learn-phantom-cache")
    assert rc == 0 and "no caching share recorded" in out
    assert "cache_measured" not in ((ct.read_config() or {}).get("phantom") or {})


@pytest.mark.parametrize("env,config,want", [
    ({"COST_TRACKER_PHANTOM_CACHE": "0.2"}, {"cache": "off"}, 0.2),     # the environment wins
    ({}, {"cache": "off"}, 1.0),                                        # then an explicit config value
    ({}, {"cache": "0.3"}, 0.3),
    ({}, {}, 0.0732),                                                    # then the measured share
])
def test_explicit_settings_still_beat_the_measured_share(tmp_path, monkeypatch, env, config, want):
    ct = _ct(tmp_path, monkeypatch)
    ct.write_config({"contract": 1, "phantom": {**config, "cache_measured": {"share": 0.0732, "sessions": 20}}})
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert ct.phantom_cache_factor() == pytest.approx(want)


@pytest.mark.parametrize("bad", [5, 0, -0.1, "x", None])
def test_an_unusable_stored_share_falls_back_to_the_built_in(tmp_path, monkeypatch, bad):
    ct = _ct(tmp_path, monkeypatch)
    ct.write_config({"contract": 1, "phantom": {"cache_measured": {"share": bad}}})
    assert ct.phantom_cache_factor() == 0.134
    rc, _, _ = _run(ct, "report", "--json")
    assert rc == 0                                 # tool-written state, not a user override: never blocks


def test_phantom_days_widens_the_window(tmp_path, monkeypatch):
    ct = _ct(tmp_path, monkeypatch)
    _session(tmp_path, "bbbb", B, 30)
    _session(tmp_path, "eeee", A, 25, age_days=60)
    def sessions(*extra):
        return json.loads(_run(ct, "calibrate", "--phantom-cache", "--json", *extra)[1])["measured"]
    assert sessions()["sessions"] == 1 and sessions()["window_days"] == 30
    wide = sessions("--phantom-days", "90")
    assert wide["sessions"] == 2 and wide["window_days"] == 90
    assert sessions("--since-days", "365")["window_days"] == 30   # the gap check's flag is not ours
