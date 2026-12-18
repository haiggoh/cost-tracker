"""cost-tracker tests.

The fixture matrix in fixtures/ledger_records.json is the parser's ground truth:
every real record shape the capture wrapper has ever written (2-field legacy,
3-field with baseline, 4-field with a local phantom, history rows) plus the
malformed shapes that must be quarantined rather than counted.
"""
import json
import pathlib

import pytest

from conftest import load_ct

FIXTURES = json.loads(
    (pathlib.Path(__file__).parent / "fixtures" / "ledger_records.json").read_text()
)


@pytest.mark.parametrize("fx", FIXTURES, ids=[f["name"] for f in FIXTURES])
def test_fixture_matrix(tmp_path, fx):
    ct, ledger = load_ct(tmp_path)
    sid = "11111111-1111-1111-1111-111111111111"
    (ledger / sid).write_text(fx["content"])
    recs = ct.read_ledger()
    assert len(recs) == 1
    rec = recs[0]
    exp = fx["expect"]
    assert rec.valid is exp["valid"], f"{fx['name']}: {rec.reason}"
    assert rec.reason == exp["reason"]
    assert rec.axis == exp["axis"]
    assert rec.reset_anchored is exp.get("reset_anchored", False)
    # day_usd is the spend attributable to the record's OWN day; the fixture's
    # today_usd is what a "today" report may count, which is 0 for a record dated
    # any other day. Assert both, so neither the record maths nor the period
    # filtering can regress unnoticed.
    if rec.valid and rec.day == "2026-09-03":
        assert rec.day_usd == pytest.approx(exp["today_usd"])
    else:
        assert exp["today_usd"] == 0.0
    counted = ct.collect("today")["cloud_usd"]
    # abs tolerance: collect() rounds published figures to 4dp on purpose, so a
    # fixture carrying full float precision must not be compared exactly.
    assert counted == pytest.approx(exp["today_usd"], abs=1e-4)


def test_quarantined_records_are_excluded_from_the_total(tmp_path):
    ct, ledger = load_ct(tmp_path)
    (ledger / "aaaaaaaa-0000-0000-0000-000000000001").write_text("2026-09-03 10 4")
    (ledger / "aaaaaaaa-0000-0000-0000-000000000002").write_text("2026-09-03 -5")
    data = ct.collect("today")
    assert data["cloud_usd"] == pytest.approx(6.0)
    assert len(data["quarantined"]) == 1
    assert data["quarantined"][0]["reason"] == "negative-cost"
    # a quarantined record is not a session
    assert "aaaaaaaa-0000-0000-0000-000000000002" not in data["sessions"]


def test_a_resumed_counter_is_anchored_at_the_reset_not_clamped_to_zero(tmp_path):
    """The real 2026-08-26 case. Claude Code's total_cost_usd restarts at 0 on resume,
    so the cumulative falls below the baseline carried into the day. Subtracting the
    stale baseline is negative and clamping it to 0 reported $16.07 of real spend as
    $0.00 — which is what budget-tally did, and why this needed fixing rather than
    quarantining."""
    ct, ledger = load_ct(tmp_path)
    sid = "e4d10d09-35c1-46b7-97de-56157c965fcc"
    (ledger / sid).write_text("2026-09-03 16.06745625 17.350854999999992")
    data = ct.collect("today")
    assert data["cloud_usd"] == pytest.approx(16.06745625, abs=1e-4)
    assert data["reset_anchored_sessions"] == [sid]
    assert data["sessions"][sid]["reset_anchored"] is True
    assert data["quarantined"] == []
    table = ct.render_table(data)
    assert "16.07*" in table                      # the figure is marked
    assert "FLOORS" in table                      # and named as a floor
    assert "RESET" in ct.render_doctor(data)


def test_a_reset_that_climbs_back_above_the_stale_baseline_is_still_detected(tmp_path):
    """Session 960b07ca, 2026-08-24: 0 -> 1.11 -> 3.68 -> 15.998 against a baseline of
    3.614. The FINAL record looks perfectly ordinary, so anchoring on it alone
    under-counted the day by exactly that stale $3.61. The reset is only visible in the
    row sequence, and the live ledger record must not erase what history established."""
    ct, ledger = load_ct(tmp_path)
    sid = "960b07ca-a2e8-4bb5-978c-c2b4a9f47bd7"
    pathlib.Path(ct.HISTORY_PATH).write_text(
        f"2026-09-03T00:33:07Z {sid} 2026-09-03 0 3.6144925 0\n"
        f"2026-09-03T00:34:21Z {sid} 2026-09-03 1.11415125 3.6144925 1.11415125\n"
        f"2026-09-03T00:43:16Z {sid} 2026-09-03 3.680644 3.6144925 3.680644\n"
        f"2026-09-03T09:00:00Z {sid} 2026-09-03 15.99793825 3.6144925 15.99793825\n"
    )
    (ledger / sid).write_text("2026-09-03 15.99793825 3.6144925")
    data = ct.collect("today")
    assert data["sessions"][sid]["reset_anchored"] is True
    assert data["cloud_usd"] == pytest.approx(15.99793825, abs=1e-4)  # not 15.998 - 3.614


def test_a_mid_day_reset_with_no_baseline_is_detected_from_the_sequence(tmp_path):
    """A reset needs no baseline to be visible: a cumulative that goes DOWN is one.
    superseded by counter streams (0.23.0): the pre-reset rows are recovered, so the
    day is 9.0 + 2.0, not the post-reset 2.0 alone."""
    ct, ledger = load_ct(tmp_path)
    sid = "bbbbbbbb-0000-0000-0000-000000000009"
    pathlib.Path(ct.HISTORY_PATH).write_text(
        f"2026-09-03T01:00:00Z {sid} 2026-09-03 9.0 0 9.0\n"
        f"2026-09-03T02:00:00Z {sid} 2026-09-03 2.0 0 2.0\n"
    )
    data = ct.collect("today")
    assert data["sessions"][sid]["reset_anchored"] is True
    assert data["sessions"][sid]["reset_recovered"] is True
    assert data["cloud_usd"] == pytest.approx(11.0)


def test_a_local_render_is_not_mistaken_for_a_reset(tmp_path):
    """A local render legitimately reports 0 on every row. Treating each as a
    cumulative going DOWN would flag every local session as a reset."""
    ct, ledger = load_ct(tmp_path)
    sid = "cccccccc-0000-0000-0000-000000000009"
    pathlib.Path(ct.HISTORY_PATH).write_text(
        f"2026-09-03T01:00:00Z {sid} 2026-09-03 0 0 5.0\n"
        f"2026-09-03T02:00:00Z {sid} 2026-09-03 0 0 9.0\n"
    )
    (ledger / sid).write_text("2026-09-03 0 0 9.0")
    data = ct.collect("today")
    assert data["sessions"][sid]["reset_anchored"] is False
    assert data["sessions"][sid]["axis"] == "local"
    assert data["cloud_usd"] == 0.0


def test_a_pre_field4_zero_is_reported_as_ambiguous_not_asserted_local(tmp_path):
    ct, ledger = load_ct(tmp_path)
    sid = "dddddddd-0000-0000-0000-000000000009"
    (ledger / sid).write_text("2026-09-03 0 114.25")
    data = ct.collect("today")
    assert data["sessions"][sid]["axis"] == "zero"
    assert data["zero_sessions"] == [sid]
    assert data["local_sessions"] == []
    assert data["cloud_usd"] == 0.0
    assert "cannot tell those apart" in ct.render_table(data)


def test_local_traffic_never_enters_cloud_spend(tmp_path):
    ct, ledger = load_ct(tmp_path)
    (ledger / "cloudses0-0000-0000-0000-000000000001").write_text("2026-09-03 8 3")
    (ledger / "localses0-0000-0000-0000-000000000002").write_text("2026-09-03 0 0 55.93")
    (ledger / "localses0-0000-0000-0000-000000000003").write_text("2026-09-03 0 114.25")
    data = ct.collect("today")
    assert data["cloud_usd"] == pytest.approx(5.0)
    # only the field-4 record is asserted local; the pre-field-4 zero is `zero`
    assert len(data["local_sessions"]) == 1
    assert len(data["zero_sessions"]) == 1


def test_multi_day_session_counted_once_per_day_not_lifetime(tmp_path):
    """The regression the waypoint names: a session with an entry on the current
    UTC day that has also run on earlier days must be counted EXACTLY once, at its
    daily delta — never at its lifetime cumulative."""
    ct, ledger = load_ct(tmp_path)
    sid = "bbbbbbbb-0000-0000-0000-000000000001"
    hist = pathlib.Path(ct.HISTORY_PATH)
    hist.write_text(
        "2026-09-01T10:00:00Z %s 2026-09-01 10 0 10\n"
        "2026-09-01T11:00:00Z %s 2026-09-01 25 0 25\n"
        "2026-09-02T10:00:00Z %s 2026-09-02 40 25 40\n"
        "2026-09-03T10:00:00Z %s 2026-09-03 55 40 55\n"
        "2026-09-03T11:00:00Z %s 2026-09-03 60 40 60\n" % ((sid,) * 5)
    )
    (ledger / sid).write_text("2026-09-03 60 40")
    today = ct.collect("today")
    assert today["cloud_usd"] == pytest.approx(20.0)          # 60 - 40, not 60
    assert today["sessions"][sid]["lifetime_usd"] == pytest.approx(60.0)
    week = ct.collect("week")
    # 25 + 15 + 20 = 60 across three days: the lifetime, reached by summing daily
    # deltas, and each render counted once despite five history rows.
    assert week["cloud_usd"] == pytest.approx(60.0)
    assert len(week["sessions"]) == 1


def test_history_rows_are_grouped_not_summed(tmp_path):
    ct, ledger = load_ct(tmp_path)
    sid = "cccccccc-0000-0000-0000-000000000001"
    pathlib.Path(ct.HISTORY_PATH).write_text(
        "".join(f"2026-09-03T1{i}:00:00Z {sid} 2026-09-03 {i + 1} 0 {i + 1}\n"
                for i in range(6))
    )
    data = ct.collect("today")
    assert data["cloud_usd"] == pytest.approx(6.0)   # last row wins, not 1+2+3+4+5+6


def test_cloud_then_local_keeps_the_cloud_spend(tmp_path):
    """9bc4ee06 on 2026-10-04: $4.64 on the gateway, then the session moved to a local lane and
    every later render (pre-0.10.1 capture) wrote cost 0. Last-row-wins reported $0.00."""
    ct, ledger = load_ct(tmp_path)
    sid = "abababab-0000-0000-0000-000000000001"
    pathlib.Path(ct.HISTORY_PATH).write_text(
        f"2026-09-03T11:00:00Z {sid} 2026-09-03 2.10 0 2.10\n"
        f"2026-09-03T12:06:00Z {sid} 2026-09-03 4.64 0 4.64\n"
        f"2026-09-03T12:16:00Z {sid} 2026-09-03 0 0 4.64\n"
        f"2026-09-03T23:17:00Z {sid} 2026-09-03 0 0 14.37\n"
    )
    (ledger / sid).write_text("2026-09-03 0 0 14.37")   # the old capture's local line
    data = ct.collect("today")
    assert data["cloud_usd"] == pytest.approx(4.64)
    assert data["sessions"][sid]["axis"] == "cloud"


def test_a_session_that_was_only_ever_local_stays_free(tmp_path):
    ct, ledger = load_ct(tmp_path)
    sid = "abababab-0000-0000-0000-000000000002"
    pathlib.Path(ct.HISTORY_PATH).write_text(
        f"2026-09-03T11:00:00Z {sid} 2026-09-03 0 0 3.00\n"
        f"2026-09-03T12:00:00Z {sid} 2026-09-03 0 0 9.00\n"
    )
    (ledger / sid).write_text("2026-09-03 0 0 9.00")
    data = ct.collect("today")
    assert data["cloud_usd"] == pytest.approx(0.0)
    assert data["sessions"][sid]["axis"] == "local"


def test_live_ledger_wins_over_history_for_the_same_session_day(tmp_path):
    ct, ledger = load_ct(tmp_path)
    sid = "dddddddd-0000-0000-0000-000000000001"
    pathlib.Path(ct.HISTORY_PATH).write_text(f"2026-09-03T10:00:00Z {sid} 2026-09-03 5 0 5\n")
    (ledger / sid).write_text("2026-09-03 9 0")
    assert ct.collect("today")["cloud_usd"] == pytest.approx(9.0)


def test_period_window_excludes_days_outside_it(tmp_path):
    ct, ledger = load_ct(tmp_path)
    sid = "eeeeeeee-0000-0000-0000-000000000001"
    pathlib.Path(ct.HISTORY_PATH).write_text(
        f"2026-07-01T10:00:00Z {sid} 2026-07-01 100 0 100\n"
        f"2026-09-03T10:00:00Z {sid} 2026-09-03 130 100 130\n"
    )
    assert ct.collect("today")["cloud_usd"] == pytest.approx(30.0)
    assert ct.collect("month")["cloud_usd"] == pytest.approx(30.0)   # July is outside 30 days
    assert ct.collect("today", since="2026-06-01")["cloud_usd"] == pytest.approx(130.0)


def test_statusline_labels_its_axis_and_respects_an_unset_cap(tmp_path):
    ct, ledger = load_ct(tmp_path)
    (ledger / "ffffffff-0000-0000-0000-000000000001").write_text("2026-09-03 12.40 0")
    line = ct.render_statusline(ct.collect("today"))
    assert line == "today: $12.40"          # no denominator invented
    ct, ledger = load_ct(tmp_path, cap=40)
    (ledger / "ffffffff-0000-0000-0000-000000000001").write_text("2026-09-03 30.12 0")
    assert ct.render_statusline(ct.collect("today")) == "today: $30.12/$40"


def test_savings_absent_is_reported_as_unmeasured_not_zero(tmp_path):
    ct, ledger = load_ct(tmp_path, savings_cmd="/bin/false")
    data = ct.collect("today")
    assert data["local_saved_usd"] is None
    assert "not measured" in ct.render_table(data)
    assert "local saved" not in ct.render_statusline(data)


def test_savings_present_is_appended_to_the_statusline(tmp_path):
    fake = tmp_path / "fake-savings"
    fake.write_text('#!/bin/sh\necho \'{"saved_usd": 4.8, "events": 3}\'\n')
    fake.chmod(0o755)
    ct, ledger = load_ct(tmp_path, cap=40, savings_cmd=str(fake))
    (ledger / "ffffffff-0000-0000-0000-000000000001").write_text("2026-09-03 30.12 0")
    line = ct.render_statusline(ct.collect("today"))
    # "cloud" is back HERE and only here: with a savings figure beside it the word is
    # load-bearing again — it names which of the two dollar figures is the cloud one.
    assert line == "today: cloud $30.12/$40 · local saved $4.80"


def test_every_figure_in_the_table_names_its_axis(tmp_path):
    """The D15 guard as a test: no dollar column may appear without a label saying
    what it aggregates."""
    ct, ledger = load_ct(tmp_path, cap=40)
    (ledger / "ffffffff-0000-0000-0000-000000000001").write_text("2026-09-03 30.12 10")
    table = ct.render_table(ct.collect("today"))
    assert "membership: all sessions with a ledger or history entry on this UTC day" in table
    assert "today $" in table and "session lifetime $" in table
    assert "TOTAL cloud" in table
    # the total must NOT fill the lifetime column: summing overlapping cumulatives
    # across sessions is a meaningless number.
    total_row = [l for l in table.splitlines() if l.startswith("TOTAL cloud")][0]
    assert total_row.rstrip().endswith("—")


def test_missing_stores_are_not_an_error(tmp_path):
    ct, _ = load_ct(tmp_path / "nonexistent", make_dirs=False)
    data = ct.collect("today")
    assert data["cloud_usd"] == 0.0
    assert data["sessions"] == {}


def test_cli_always_exits_zero_even_on_a_broken_store(tmp_path, capsys):
    ct, ledger = load_ct(tmp_path)
    (ledger / "garbage").write_text("not a record at all")
    assert ct.main(["report"]) == 0
    assert ct.main(["statusline"]) == 0
    assert ct.main(["doctor"]) == 0
    assert ct.main(["report", "--json"]) == 0
    out = capsys.readouterr().out
    assert "Traceback" not in out


def test_json_output_is_contract_stamped(tmp_path):
    ct, ledger = load_ct(tmp_path)
    (ledger / "ffffffff-0000-0000-0000-000000000001").write_text("2026-09-03 1 0")
    data = ct.collect("today")
    assert data["contract"] == 1
    json.dumps(data)          # must be serialisable, including a None cap


def test_incompatible_savings_json_is_unmeasured_not_zero(tmp_path):
    """A savings tool that RUNS but returns a shape we don't understand (a future
    contract, a renamed field) must read as unmeasured. Falling back to 0.00 there
    is the same lie as an absent ledger, and harder to spot because the command
    succeeded."""
    fake = tmp_path / "wrong-shape"
    fake.write_text('#!/bin/sh\necho \'{"contract": 99, "total_saved": 4.8}\'\n')
    fake.chmod(0o755)
    ct, ledger = load_ct(tmp_path, cap=40, savings_cmd=str(fake))
    (ledger / "ffffffff-0000-0000-0000-000000000001").write_text("2026-09-03 5 0")
    data = ct.collect("today")
    assert data["local_saved_usd"] is None
    assert "not measured" in ct.render_table(data)
    assert ct.render_statusline(data) == "today: $5.00/$40"


def test_quarantine_is_scoped_to_the_period(tmp_path):
    """Measured 2026-11-23: 58 history rows with an EMPTY timestamp (fields shifted one
    left) from 11-19..22 marked every later day INCOMPLETE. A malformed row whose day is
    recoverable and outside the period cannot change it; doctor still lists all."""
    ct, ledger = load_ct(tmp_path, today="2026-09-03", cap=40)
    (ledger / "ffffffff-0000-0000-0000-000000000003").write_text("2026-09-03 5 0")
    (tmp_path / "history.log").write_text(
        " aaaaaaaa-0000-0000-0000-000000000001 2026-09-01 4.1 0 4.1\n"   # other day
        " bbbbbbbb-0000-0000-0000-000000000001 2026-09-03 1.0 0 1.0\n"   # today
        "garbage-without-any-day\n")                                    # unattributable
    data = ct.collect("today")
    raws = [q["raw"] for q in data["quarantined"]]
    assert not any("2026-09-01" in r for r in raws)
    assert any("2026-09-03" in r for r in raws)
    assert any("garbage" in r for r in raws)
    assert len(data["quarantined_all"]) == 3
    assert "2026-09-01" in ct.render_doctor(data)


def test_quarantine_outside_period_leaves_coverage_complete(tmp_path):
    ct, ledger = load_ct(tmp_path, today="2026-09-03", cap=40)
    (ledger / "ffffffff-0000-0000-0000-000000000004").write_text("2026-09-03 5 0")
    (tmp_path / "history.log").write_text(
        " aaaaaaaa-0000-0000-0000-000000000001 2026-09-01 4.1 0 4.1\n")
    assert ct.collect("today")["quarantined"] == []


def test_non_json_savings_output_is_unmeasured(tmp_path):
    fake = tmp_path / "chatty"
    fake.write_text('#!/bin/sh\necho "savings: about five dollars"\n')
    fake.chmod(0o755)
    ct, _ = load_ct(tmp_path, savings_cmd=str(fake))
    assert ct.collect("today")["local_saved_usd"] is None


def test_a_cloud_session_that_switches_to_local_mid_day_is_not_a_reset(tmp_path):
    """The case that actually exposes the guard: a session bills on cloud, then the
    endpoint switches to localhost and every later render reports 0. Reading that drop
    as a cumulative going DOWN would flag a normal endpoint switch as a counter reset
    and re-anchor the day on the local zero."""
    ct, ledger = load_ct(tmp_path)
    sid = "eeeeeeee-0000-0000-0000-000000000009"
    pathlib.Path(ct.HISTORY_PATH).write_text(
        f"2026-09-03T01:00:00Z {sid} 2026-09-03 5.0 0 5.0\n"
        f"2026-09-03T02:00:00Z {sid} 2026-09-03 0 0 7.5\n"
        f"2026-09-03T03:00:00Z {sid} 2026-09-03 0 0 9.0\n"
    )
    data = ct.collect("today")
    assert data["sessions"][sid]["reset_anchored"] is False
    # 0.10.1: this used to assert axis == "local", which pinned the bug — the $5.00 billed on
    # cloud before the switch vanished. The cloud figure reached is kept, frozen at the switch.
    assert data["sessions"][sid]["axis"] == "cloud"
    assert data["cloud_usd"] == pytest.approx(5.0)


def test_a_small_day_figure_beside_a_large_lifetime_is_correct_not_a_lost_day(tmp_path):
    """The 2026-09-08 false alarm, locked in as behaviour rather than fixed as a bug.

    A session that began 17:46Z on day N and crossed midnight reported $0.1164 for
    day N+1 while its lifetime cumulative stood at $20.596. That was read as the
    day-boundary logic losing $20.48, and a waypoint was filed against it. It is not
    a defect: $0.1164 is the spend that accrued AFTER the baseline carried into day
    N+1, and the remaining $20.48 belongs to day N, where it is counted. The two
    figures answer different questions and the report prints both on labelled axes.

    Conservation is the assertion that matters: the per-day deltas must sum to the
    lifetime. A test that only checked the day figure would pass for a genuinely
    lossy implementation too."""
    ct, ledger = load_ct(tmp_path, today="2026-09-08")
    sid = "3065c2cf-0000-0000-0000-000000000001"
    pathlib.Path(ct.HISTORY_PATH).write_text(
        f"2026-09-07T17:46:00Z {sid} 2026-09-07 0 0 0\n"
        f"2026-09-07T23:59:00Z {sid} 2026-09-07 20.4796692 0 20.4796692\n"
        f"2026-09-08T04:00:00Z {sid} 2026-09-08 20.596069250000003 20.4796692 20.596069250000003\n"
    )
    (ledger / sid).write_text("2026-09-08 20.596069250000003 20.4796692")

    today = ct.collect("today")
    assert today["cloud_usd"] == pytest.approx(0.1164, abs=1e-4)
    assert today["sessions"][sid]["lifetime_usd"] == pytest.approx(20.5961, abs=1e-4)

    # the $20.48 is not lost — it is day N's, and summing the two days recovers the
    # lifetime exactly. This is the assertion that would fail if a day were dropped.
    prior = ct.collect("today", since=None, days=["2026-09-07"])
    assert prior["cloud_usd"] == pytest.approx(20.4797, abs=1e-4)
    assert prior["cloud_usd"] + today["cloud_usd"] == pytest.approx(20.5961, abs=1e-4)


def test_a_transient_mid_crossing_baseline_self_heals_at_the_next_render(tmp_path):
    """Why the false alarm was transient and could not be reproduced afterwards.

    The capture wrapper sets day N+1's baseline from the prior record's cumulative.
    A render that lands mid-crossing can therefore write a baseline that momentarily
    over-states what carried in, making the day figure too SMALL. The next render
    re-reads its own record, takes the same-day branch and keeps the established
    baseline — so the figure corrects itself and the anomalous state is gone before
    anyone can inspect it. Asserted here so the self-heal is a guarantee rather than
    an accident, since it is the reason the reported symptom vanished."""
    ct, ledger = load_ct(tmp_path, today="2026-09-08")
    sid = "3065c2cf-0000-0000-0000-000000000002"

    # the anomalous render: baseline over-states the carry-in, day looks near-free
    (ledger / sid).write_text("2026-09-08 20.60 20.48")
    assert ct.collect("today")["cloud_usd"] == pytest.approx(0.12, abs=1e-2)

    # the healed render: same day, true carry-in restored, full day visible again
    (ledger / sid).write_text("2026-09-08 33.007983750000015 0.679908")
    assert ct.collect("today")["cloud_usd"] == pytest.approx(32.328, abs=1e-3)


# --- the gateway markup -------------------------------------------------------
# The compatibility requirement is the load-bearing one: a normal Claude Code user has no
# gateway, no refusals, and must see EXACTLY what they saw before. So these tests assert
# byte-identical output at the default as carefully as they assert the adjustment works.

def test_no_markup_is_the_default_and_output_is_unchanged(tmp_path):
    """The first-party case. No config, no env, no evidence — identity."""
    ct, ledger = load_ct(tmp_path, cap=40)
    (ledger / "ffffffff-0000-0000-0000-000000000001").write_text("2026-09-03 30.12 0")
    assert ct.markup_factor() == 1.0
    data = ct.collect("today")
    assert data["markup"] == 1.0
    # The pre-markup strings, character for character.
    assert ct.render_statusline(data) == "today: $30.12/$40"
    table = ct.render_table(data)
    assert "billed" not in table and "eff. cap" not in table and "×" not in table
    # The additive keys exist but say nothing new, so a consumer reading either is right.
    assert data["billed_usd"] == pytest.approx(data["cloud_usd"])
    assert data["effective_cap_usd"] == pytest.approx(40.0)


def test_a_markup_moves_the_denominator_and_never_our_measured_total(tmp_path):
    """The whole design in one assertion: our figure is untouched, the cap shrinks."""
    ct, ledger = load_ct(tmp_path, cap=40)
    (ledger / "ffffffff-0000-0000-0000-000000000001").write_text("2026-09-03 30.12 0")
    import os
    os.environ["COST_TRACKER_MARKUP"] = "1.25"
    ct, ledger = load_ct(tmp_path, cap=40)
    os.environ["COST_TRACKER_MARKUP"] = "1.25"
    (ledger / "ffffffff-0000-0000-0000-000000000001").write_text("2026-09-03 30.12 0")
    data = ct.collect("today")
    assert data["cloud_usd"] == pytest.approx(30.12)      # UNCHANGED — the point
    assert data["markup"] == pytest.approx(1.25)
    assert data["billed_usd"] == pytest.approx(37.65)
    assert data["effective_cap_usd"] == pytest.approx(32.0)
    # The SEGMENT shows one axis, the GATEWAY's, because that is the cap the user is
    # measured against and the figure its refusal message quotes. Showing $30.12/$32
    # was arithmetically equivalent but read as an unexplained second cap: the refusal
    # says $40, so anything else on the denominator confuses. The list-price figure and
    # the effective cap remain in the DATA (asserted above) and in `report`.
    line = ct.render_statusline(data)
    assert line == "today: $37.65/$40"
    assert "$32" not in line and "eff" not in line
    # 94% of the effective cap, not the reassuring 75% of the raw one.
    assert data["billed_pct_of_cap"] == pytest.approx(37.65 / 40, abs=1e-4)
    os.environ.pop("COST_TRACKER_MARKUP", None)


def test_a_markup_is_refused_when_the_per_day_ratios_are_not_a_single_rate(tmp_path):
    """A scattered ratio is not a rate. Learning nothing is the correct outcome."""
    ct, _ = load_ct(tmp_path)
    steady = {"days": [{"verdict": "ok", "ours_usd": 10.0, "gateway_usd": 12.3}
                       for _ in range(8)]}
    m = ct.measure_markup(steady)
    assert m["reason"] is None and m["factor"] == pytest.approx(1.23)
    # Same mean, wild spread.
    scattered = {"days": [{"verdict": "ok", "ours_usd": 10.0, "gateway_usd": g}
                          for g in (5.0, 25.0, 6.0, 22.0, 8.0, 19.0, 30.0, 4.0)]}
    s = ct.measure_markup(scattered)
    assert s["reason"] and "scatter" in s["reason"]
    # Too few days, however steady.
    few = {"days": [{"verdict": "ok", "ours_usd": 10.0, "gateway_usd": 12.3}
                    for _ in range(2)]}
    assert "calibrated day" in ct.measure_markup(few)["reason"]
    # Ours already at or above the gateway is not a discount to apply.
    over = {"days": [{"verdict": "ok", "ours_usd": 12.0, "gateway_usd": 10.0}
                     for _ in range(8)]}
    assert "nothing to mark up" in ct.measure_markup(over)["reason"]
    # A no-data day contributes no ratio.
    assert ct.measure_markup({"days": [{"verdict": "no-data", "ours_usd": 0,
                                        "gateway_usd": 40.0}]})["n_days"] == 0


def test_the_fee_command_explains_the_absence_on_a_first_party_account(tmp_path):
    """The empty state must carry the finding, or the next user re-derives it."""
    import os
    ct, _ = load_ct(tmp_path)
    os.environ.pop("ANTHROPIC_BASE_URL", None)
    os.environ["ANTHROPIC_API_KEY"] = "sk-test-not-real"
    try:
        out = ct.render_fee(ct.connection())
    finally:
        os.environ.pop("ANTHROPIC_API_KEY", None)
        os.environ["ANTHROPIC_BASE_URL"] = "https://gw.example.test"
    assert "NONE (×1.0)" in out and "list price" in out
    assert "correct and expected state" in out
    assert "API key" in out                       # names the connection it decided on
    assert "measured gap: none recorded" in out


def test_fee_and_gap_render_as_two_separate_blocks(tmp_path):
    import os
    ct, _ = load_ct(tmp_path)
    ct.write_config({"contract": 1, "fee": {"factor": 1.05, "source": "llmgateway.io/pricing"},
                     "gap": {"factor": 1.047, "n_days": 7, "cv": 0.02}})
    os.environ["ANTHROPIC_BASE_URL"] = "https://api.llmgateway.io"
    try:
        ct2, _ = load_ct(tmp_path)
        os.environ["ANTHROPIC_BASE_URL"] = "https://api.llmgateway.io"
        out = ct2.render_fee(ct2.connection())
    finally:
        os.environ["ANTHROPIC_BASE_URL"] = "https://gw.example.test"
    assert "gateway fee: ×1.0500 (+5.00%)" in out
    assert "measured gap: ×1.0470" in out and "CAUSE UNKNOWN" in out
    assert out.index("gateway fee") < out.index("measured gap")


def test_a_learned_markup_migrates_to_the_gap_never_to_the_fee(tmp_path):
    """0.12.0: a factor MEASURED by calibrate is an observation (the gap), not a published
    charge. It is reported and projected, but billed figures stay list x fee."""
    ct, _ = load_ct(tmp_path)
    cfg = {"contract": 1, "markup": {"factor": 1.2271, "n_days": 19, "cv": 0.0525,
                                     "basis": "median per-day ratio"}}
    ct.write_config(cfg)
    ct2, _ = load_ct(tmp_path)
    assert ct2.markup_factor() == 1.0
    assert ct2.gap_factor() == pytest.approx(1.2271)
    assert "markup" not in (ct2.read_config() or {})
    # `markup --clear` goes back to list price only: fee AND gap forgotten.
    assert ct2.main(["markup", "--clear"]) == 0
    ct3, _ = load_ct(tmp_path)
    assert ct3.markup_factor() == 1.0 and ct3.gap_factor() is None


def test_a_hand_set_markup_migrates_to_the_fee(tmp_path):
    ct, _ = load_ct(tmp_path)
    ct.write_config({"contract": 1, "markup": {"factor": 1.05, "n_days": 0,
                     "basis": "set by hand with `cost-tracker markup --set`"}})
    ct2, _ = load_ct(tmp_path)
    assert ct2.markup_factor() == pytest.approx(1.05)
    assert ct2.gap_factor() is None


def test_a_corrupt_or_absurd_markup_falls_back_to_identity_never_to_zero(tmp_path):
    """A bad factor must not silently zero or explode every reported figure."""
    ct, _ = load_ct(tmp_path)
    for bad in ({"factor": "abc"}, {"factor": 0}, {"factor": -2}, {"factor": None}, "nope"):
        ct.write_config({"contract": 1, "markup": bad})
        ct2, _ = load_ct(tmp_path)
        assert ct2.markup_factor() == 1.0


# --- 0.14.0: the phantom gets what the booked axis got on 2026-07-29 ------------------------
# Field 4 (a session's lifetime phantom anchor) fixed the BOOKED axis's multi-day bug but
# carried the same defect on its own axis: a free session spanning several UTC days dumps
# its whole anchor onto whichever day it last renders. Measured 2026-10-13: session
# c441f503 carried ~$73.77 of pre-midnight phantom into "today saved" (~$427 shown).
# Field 5 carries the phantom INTO the day, exactly as field 3 carries the booked
# cumulative, and the aggregation counts the delta — not the anchor.

def test_phantom_baseline_counts_only_todays_accrual(tmp_path):
    ct, ledger = load_ct(tmp_path)
    sid = "c441f503-0000-0000-0000-000000000001"
    (ledger / sid).write_text("2026-09-03 0 0 90.5 73.77")
    data = ct.collect("today")
    assert data["local_phantom_usd"] == pytest.approx(16.73)   # 90.5 - 73.77, not 90.5


def test_phantom_sum_mixed_rollover_and_fresh_sessions(tmp_path):
    """The live 2026-10-13 shape: one multi-day session (baseline carried in) beside one
    that started today (no baseline yet) — each contributes its own slice only."""
    ct, ledger = load_ct(tmp_path)
    (ledger / "cccccccc-0000-0000-0000-000000000002").write_text("2026-09-03 0 0 90.5 73.77")
    (ledger / "cccccccc-0000-0000-0000-000000000003").write_text("2026-09-03 0 0 4.15")
    data = ct.collect("today")
    assert data["local_phantom_usd"] == pytest.approx(20.88)   # 16.73 + 4.15


def test_phantom_baseline_clamps_at_zero_never_negative(tmp_path):
    """A resume can restart the phantom counter below the carried-in baseline — the same
    shape as the booked axis's reset-anchored case. The delta clamps to 0 (a floor),
    never a negative contribution, mirroring Record.day_usd. The parse assertions keep
    this test honest: it must pass via clamping, not via the line being quarantined."""
    ct, ledger = load_ct(tmp_path)
    sid = "cccccccc-0000-0000-0000-000000000004"
    rec = ct.parse_ledger_fields(sid, ["2026-09-03", "0", "0", "5.0", "9.0"], "raw")
    assert rec.valid and rec.axis == "local"
    (ledger / sid).write_text("2026-09-03 0 0 5.0 9.0")
    data = ct.collect("today")
    assert data["quarantined"] == []
    assert not data.get("local_phantom_usd")    # total 0 -> key suppressed, never negative


def test_legacy_four_field_line_keeps_full_phantom(tmp_path):
    """Pre-0.14.0 local lines have no field 5. Old behaviour (the full anchor counts)
    must hold so an unupgraded ledger never silently reports $0; it self-heals at the
    next UTC midnight, exactly as the 2-field legacy rule does for the booked axis."""
    ct, ledger = load_ct(tmp_path)
    (ledger / "cccccccc-0000-0000-0000-000000000005").write_text("2026-09-03 0 0 12.0")
    data = ct.collect("today")
    assert data["local_phantom_usd"] == pytest.approx(12.0)


def test_five_field_line_parses_without_quarantine(tmp_path):
    """The old parser rejected >4 fields as too-many-fields — a 5-field line from the
    fixed capture must parse cleanly with the baseline on the record, not land in
    quarantine (which would silently drop the session from every figure)."""
    ct, ledger = load_ct(tmp_path)
    sid = "cccccccc-0000-0000-0000-000000000006"
    rec = ct.parse_ledger_fields(sid, ["2026-09-03", "0", "0", "90.5", "73.77"], "raw")
    assert rec.valid and rec.axis == "local"
    assert rec.phantom == pytest.approx(90.5)
    assert rec.phantom_base == pytest.approx(73.77)
    (ledger / sid).write_text("2026-09-03 0 0 90.5 73.77")
    data = ct.collect("today")
    assert data["quarantined"] == []


# --- the fast path must not open every ledger file ever written -----------------------------
def test_fast_merged_records_never_opens_files_older_than_today(tmp_path, monkeypatch):
    """2026-12-16 outage: `statusline --fast --json` opened ~1,450 per-session files at
    50-70 ms each (110.9 s of a 121.9 s run) and the engine kills a run at 30 s, so the
    panel showed "statusline failed". The per-session file is OVERWRITTEN every render
    with the CURRENT day's row, so a file not written since UTC midnight cannot hold a
    today row. The fast read therefore never opens one: proven by an old file whose
    content would quarantine — it stays unread on the fast path and is still read on
    the slow one."""
    import builtins
    import os
    from datetime import datetime, timezone
    ct, ledger = load_ct(tmp_path)
    (ledger / "aaaaaaaa-0000-0000-0000-000000000001").write_text("2026-09-03 12.5")
    old = ledger / "bbbbbbbb-0000-0000-0000-000000000002"
    old.write_text("NOT A LEDGER LINE")          # if opened, it is quarantined
    before_today = datetime(2026, 9, 2, 23, 59, tzinfo=timezone.utc).timestamp()
    os.utime(old, (before_today, before_today))
    # spy on the OPEN itself: quarantine-list absence alone would stay green under an
    # opens-then-discards refactor (review finding, gemini-3.8-flash 2026-12-16)
    opened = []
    real_open = builtins.open

    def spy_open(path, *a, **k):
        opened.append(os.fspath(path))
        return real_open(path, *a, **k)

    monkeypatch.setattr(builtins, "open", spy_open)
    _m, fast_bad, _d = ct._merged_records(fast=True)
    fast_opened = list(opened)
    assert all(q["session_id"] != old.name for q in fast_bad)     # never quarantined
    assert not any(p.endswith(old.name) for p in fast_opened)     # and never OPENED
    _m, slow_bad, _d = ct._merged_records(fast=False)
    assert any(q["session_id"] == old.name for q in slow_bad)     # the slow path still reads it


def test_collect_asks_for_the_fast_ledger_read_only_when_today_scoped(tmp_path, monkeypatch):
    """fast=True means 'today-scoped read': _merged_records then skips every ledger file
    not written since UTC midnight (the 2026-12-16 outage fix). A multi-day collect that
    inherited that flag would silently drop old-day rows from its aggregation, so the
    flag may only travel with a day set of exactly {TODAY} — anything else must arrive
    as the full read."""
    ct, _ledger = load_ct(tmp_path)
    seen = []
    real = ct._merged_records

    def spy(fast=False):
        seen.append(fast)
        return real(fast=fast)

    monkeypatch.setattr(ct, "_merged_records", spy)
    ct.collect("today", fast=True)
    ct.collect("week", fast=True)     # the trap: a fast multi-day read would under-report
    ct.collect("today", fast=False)
    assert seen == [True, False, False]


def test_fast_merged_records_scopes_result_to_today(tmp_path):
    """0.39.1: the guard moved inside — fast=True is today-scoped BY CONSTRUCTION, so
    the function returns only the rows its floored ledger read can vouch for. A future
    caller that wants other days must arrive as fast=False (the default), where nothing
    is skipped; before this, a direct fast=True caller for an old day silently lost the
    live-ledger overlay of that day (review finding, 2026-12-17). Quarantine stays
    diagnostic and UNscoped on both paths (review 2026-12-18, gpt-oss-120b): history is
    read in full either way, and a carry-in pop already names days absent from merged."""
    ct, ledger = load_ct(tmp_path)
    yday = "2026-09-02"
    (tmp_path / "history.log").write_text(
        "2026-09-02T10:00:00Z sid-old 2026-09-02 3.0 1.0 3.0\n"
        "2026-09-03T10:00:00Z sid-new 2026-09-03 5.0 1.0 5.0\n"
        "NOT A HISTORY LINE\n"
    )
    (ledger / "sid-new").write_text("2026-09-03 5.5")
    merged_fast, q_fast, _d = ct._merged_records(fast=True)
    assert set(merged_fast) == {("sid-new", "2026-09-03")}
    assert any(q["source"].startswith("history:") for q in q_fast)
    merged_slow, q_slow, _d = ct._merged_records(fast=False)
    assert {("sid-old", yday), ("sid-new", "2026-09-03")} <= set(merged_slow)
    assert any(q["source"].startswith("history:") for q in q_slow)
