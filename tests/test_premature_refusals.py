"""tests/test_premature_refusals.py — premature refusal detection and handling.

A refusal is PREMATURE when, later the same UTC day, a cumulative on the same key
hint rose (any session). The last refusal of a day not followed by such spend is
the real wall. Premature refusals are shown as "early refusal — key still serving",
never as walled / CAP REACHED. They are excluded from gateway_totals (no $40
reference for a premature-only day). key_reconstruct rule 1 closes a key only
when no later delta on that hint exists the same day; otherwise the refusal is an
anchor only (rule 3).
"""
import importlib.machinery
import importlib.util
import pathlib

import pytest

from conftest import load_ct

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _load_ct():
    spec = importlib.util.spec_from_loader(
        "cost_tracker",
        importlib.machinery.SourceFileLoader("cost_tracker", str(ROOT / "bin" / "cost-tracker.py")),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_kr():
    spec = importlib.util.spec_from_loader(
        "key_reconstruct",
        importlib.machinery.SourceFileLoader("key_reconstruct", str(ROOT / "bin" / "key_reconstruct.py")),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


D = "2026-09-03"


def _deltas_from(ct, day, items):
    """Build delta list from (hhmm, sid, usd, hint) tuples."""
    return [
        {
            "ts": f"{day}T{hhmm}:00Z",
            "sid": sid,
            "pid": None,
            "stream": 0,
            "usd": usd,
            "hint": hint,
        }
        for hhmm, sid, usd, hint in items
    ]


def _refusal(ct, day, hhmm, hint, cost, cap, sid="s1"):
    return {
        "ts": f"{day}T{hhmm}:00Z",
        "sid": sid,
        "hint": hint,
        "cost_at_kill_usd": cost,
        "cap_usd": cap,
        "scope": "key",
        "label": "Test-Key",
        "key_hint": hint,
        "observed_at": f"{day}T{hhmm}:00Z",
    }


def test_refusal_followed_by_same_key_spend_is_premature():
    """A refusal followed by a later delta on the same hint same day is premature."""
    ct = _load_ct()
    deltas = _deltas_from(ct, D, [
        ("10:00", "s1", 35.0, "aaaa"),
        ("10:05", "s2", 2.0, "aaaa"),   # same key, later, usd > 0
    ])
    ref = _refusal(ct, D, "10:00", "aaaa", 40.0, 40.0)
    assert ct.is_premature(ref, deltas) is True


def test_refusals_on_survives_a_non_string_observed_at():
    """A malformed observed_at (a non-str whose str() names the day — e.g. a date object
    from hand-edited config) used to TypeError: _norm_ts passes non-str through unchanged,
    then ref_n[:10] (is_premature) and d_n <= ref_n (_compute_premature_and_serving)
    subscript/compare it. A non-str time now behaves like an unparseable string: not
    premature, not serving (found by pyright, fixed pre-0.39.3)."""
    from datetime import date
    ct = _load_ct()
    ref = _refusal(ct, D, "10:00", "aaaa", 40.0, 40.0)
    ref["observed_at"] = date(2026, 9, 3)     # non-str; str()[:10] still names D
    deltas = _deltas_from(ct, D, [("10:05", "s1", 2.0, "aaaa")])
    deltas[0]["ts"] = date(2026, 9, 3)        # review finding: pin the DELTA side too
    out = ct.refusals_on({"keys": {"aaaa": ref}}, D, deltas)
    assert "aaaa" in out                       # classified, not crashed
    assert out["aaaa"]["premature"] is False   # no comparable refusal time -> not premature
    assert out["aaaa"]["serving"] == 0


def test_last_refusal_of_day_is_the_wall():
    """The last refusal of a day with no later same-key spend is NOT premature."""
    ct = _load_ct()
    deltas = _deltas_from(ct, D, [
        ("10:00", "s1", 35.0, "aaaa"),
        ("10:05", "s1", 3.0, "aaaa"),
    ])
    ref = _refusal(ct, D, "10:05", "aaaa", 40.0, 40.0)  # at the wall
    assert ct.is_premature(ref, deltas) is False


def _key_row_data(refusal):
    return {"by_key": {"aaaa": 39.10}, "markup": 1.0, "period_days_utc": [D],
            "per_key_single_day": True,
            "key_caps": {"aaaa": {"cap_usd": 40.0, "approx": False}},
            "key_labels": {}, "key_refusals": {"aaaa": refusal},
            "by_key_inferred": {"aaaa": 7.08}, "unattributed_usd": 0.0}


def test_premature_not_rendered_as_cap_reached():
    """Key rows render a premature refusal as 'early refusal — key still in use by N
    session(s)', never as CAP REACHED — even with inferred spend on top (the
    user-reported $46.18/$40 shape: floor 39.10 + 7.08 inferred must not reach the cap)."""
    ct = _load_ct()
    prem = {"cost_usd": 40.0, "at": "10:00Z", "premature": True, "serving": 2}
    text = "\n".join(ct.render_key_rows(_key_row_data(prem)))
    assert "early refusal — key still in use by 2 session(s)" in text
    assert "CAP REACHED" not in text
    assert "46.18" not in text
    # the real wall (no later same-key spend) still renders CAP REACHED
    wall = {"cost_usd": 40.0, "at": "23:59Z", "premature": False, "serving": 0}
    text = "\n".join(ct.render_key_rows(_key_row_data(wall)))
    assert "CAP REACHED" in text


def test_gateway_totals_skip_premature_only_day():
    """A day whose only refusals are premature has no gateway_totals entry (no $40 reference)."""
    ct = _load_ct()
    obs = [{"scope": "key", "key_hint": "sk-...aaaa", "observed_at": f"{D}T10:00:00Z",
            "cost_at_kill_usd": 40.0, "cap_usd": 40.0, "label": "T", "source_file": "x",
            "raw": "..."}]
    later = [{"ts": f"{D}T10:05:00Z", "sid": "s2", "pid": None, "stream": 0,
              "usd": 2.0, "hint": "aaaa"}]
    # with deltas threaded in, the premature refusal is excluded -> no entry for the day
    assert D not in ct.gateway_totals(obs, deltas=later)
    # without deltas the legacy behaviour is unchanged (compat path)
    assert D in ct.gateway_totals(obs)


def test_statusline_premature_refusal_and_inferred_overshoot(tmp_path, monkeypatch):
    """The user-reported 2026-12-07 shape: key at floor $39.10 + $7.08 inferred on a $40
    cap with a premature refusal must render 'early refusal', never $46.18 / CAP REACHED."""
    ct, _ = load_ct(tmp_path, today=D)
    obs = {"cap_usd": 40.0, "cost_at_kill_usd": 40.0, "scope": "key", "label": "T-aaaa",
           "key_hint": "sk-...aaaa", "observed_at": f"{D}T10:00:00Z",
           "source_file": "x.jsonl", "raw": "..."}
    ct.write_config({"contract": 2, "found": True, "learned_at": f"{D}T09:00:00Z",
                     "keys": {"aaaa": obs}, "key": obs, "team": None})
    _hist(ct,
          f"{D}T09:00:00Z s1 {D} 37.0 0 37.0 k=aaaa p=1",
          f"{D}T10:05:00Z s2 {D} 2.0 0 2.0 k=aaaa p=2")    # later same-key spend -> premature
    out = _statusline(ct, monkeypatch, "aaaa")
    assert "early refusal — key still in use by 1 session(s)" in out
    assert "CAP REACHED" not in out
    assert "46.18" not in out


def test_reconstruct_rule1_does_not_close_on_premature():
    """key_reconstruct rule 1: a premature refusal does NOT close the key; later spend stays on that key."""
    kr = _load_kr()
    deltas = [
        kr.Delta(ts=f"{D}T10:00:00Z", sid="s1", pid=None, stream=0, usd=35.0, hint="aaaa"),
        kr.Delta(ts=f"{D}T10:05:00Z", sid="s2", pid=None, stream=0, usd=2.0, hint="aaaa"),
    ]
    refusals = [
        kr.Refusal(ts=f"{D}T10:00:00Z", sid="s1", hint="aaaa", cost=40.0, cap=40.0),
    ]
    # Refusal quotes 40.0 >= 40.0 but there IS a later delta on aaaaa
    res = kr.reconstruct(D, deltas, refusals, caps={})
    # The later delta should stay on aaaa, not be pushed to unattributed
    assert res.by_key.get("aaaa", 0) == pytest.approx(37.0)
    assert res.unattributed == pytest.approx(0.0)


def _kill_transcript(tmp_path, text, ts):
    import json
    proj = tmp_path / "projects" / "-Users-someone"
    proj.mkdir(parents=True, exist_ok=True)
    rec = {"type": "assistant", "timestamp": ts,
           "message": {"model": "claude-opus-5", "content": [{"type": "text", "text": text}]},
           "isApiErrorMessage": True, "apiErrorIsTransient": False, "error": "rate_limit"}
    (proj / "session-a.jsonl").write_text(json.dumps(rec) + "\n")


KILL = ("API Error: Request rejected (429) · Budget has been exceeded! "
        "Key=Joyia-Code-M4m (sk-...YxHg) Current cost: {cost}, Max budget: 40.0")


def test_cap_learn_unaffected_by_premature(tmp_path):
    """cap --learn reads Max budget — a premature refusal (later same-key spend exists)
    still teaches the right cap."""
    ct, _ = load_ct(tmp_path, today=D)
    _kill_transcript(tmp_path, KILL.format(cost="40.0"), f"{D}T10:00:00Z")
    pathlib.Path(ct.HISTORY_PATH).write_text(f"{D}T10:05:00Z s2 {D} 2 0 2 k=YxHg p=1\n")
    learned = ct.learn_cap()
    assert learned["keys"]["YxHg"]["cap_usd"] == 40.0


def _cap40(ct, hint):
    obs = {"cap_usd": 40.0, "cost_at_kill_usd": 40.0, "scope": "key", "label": "T-" + hint,
           "key_hint": "sk-..." + hint, "observed_at": f"{D}T09:00:00Z",
           "source_file": "x.jsonl", "raw": "..."}
    ct.write_config({"contract": 2, "found": True, "learned_at": f"{D}T09:00:00Z",
                     "keys": {hint: obs}, "key": obs, "team": None})


def _hist(ct, *rows):
    pathlib.Path(ct.HISTORY_PATH).write_text("".join(r + "\n" for r in rows))


def _statusline(ct, monkeypatch, hint):
    monkeypatch.delenv("COST_TRACKER_STATUSLINE_KEYS", raising=False)
    monkeypatch.setattr(ct, "_current_key_hint", lambda: hint)
    return ct.render_statusline(ct.collect("today", fast=True))


def test_early_kill_warning_two_sessions_near_cap(tmp_path, monkeypatch):
    """>=2 sessions on the same hint in the last 10 min AND day total >= cap - margin
    (default 3.0) -> the warning is appended to the statusline."""
    ct, _ = load_ct(tmp_path, today=D)
    _cap40(ct, "aaaa")
    _hist(ct,
          f"{D}T10:00:00Z s1 {D} 20 0 20 k=aaaa p=1",
          f"{D}T10:05:00Z s2 {D} 18 0 18 k=aaaa p=2")
    out = _statusline(ct, monkeypatch, "aaaa")
    assert "Several sessions are using this key close to its limit" in out


def test_early_kill_warning_silent_single_session(tmp_path, monkeypatch):
    """One session on the key near the cap alone does not warn."""
    ct, _ = load_ct(tmp_path, today=D)
    _cap40(ct, "aaaa")
    _hist(ct, f"{D}T10:00:00Z s1 {D} 38 0 38 k=aaaa p=1")
    out = _statusline(ct, monkeypatch, "aaaa")
    assert "close to its limit" not in out


def test_early_kill_margin_invalid_aborts_loudly(tmp_path, monkeypatch):
    ct, _ = load_ct(tmp_path, today=D)
    _cap40(ct, "aaaa")
    _hist(ct, f"{D}T10:00:00Z s1 {D} 38 0 38 k=aaaa p=1",
          f"{D}T10:05:00Z s2 {D} 1 0 1 k=aaaa p=2")
    monkeypatch.setenv("COST_TRACKER_EARLY_KILL_MARGIN_USD", "abc")
    with pytest.raises(ValueError, match="COST_TRACKER_EARLY_KILL_MARGIN_USD"):
        ct.collect("today", fast=True)


def test_ledger_line_format_pinned():
    """Pin the shared ledger line shape: '<date> <cum> <baseline> k=<hint4>' -> (cum, hint)."""
    ct = _load_ct()
    rec = ct.parse_ledger_line("s1", "2026-12-07 5.0794504 0 k=HzPw")
    assert rec.valid
    assert rec.cum == pytest.approx(5.0794504)
    assert rec.key_hint == "HzPw"


# Five resume regression cases from spec §5.3 (PRE rows: s1 spends 30 on aaaa p=1;
# the resumed process on bbbb must not re-book the restored $30 — only new spend lands
# on bbbb. Expected {"aaaa":30,"bbbb":3} for the CLI-resume cases, bbbb 3.4 in-app.)
def _resume_case(tmp_path, rows):
    ct, _ = load_ct(tmp_path, today=D)
    _hist(ct, *rows)
    return ct.collect("today")["by_key"]


def test_resume_zero_then_restore(tmp_path):
    """claude --resume <id> + key switch; resumed process renders $0 first, then the
    restored total, then new spend: only the new spend is bbbb."""
    by_key = _resume_case(tmp_path, [
        f"{D}T09:00:00Z s1 {D} 30 0 30 k=aaaa p=1",
        f"{D}T10:00:00Z s1 {D} 0 30 0 k=bbbb p=2",
        f"{D}T10:30:00Z s1 {D} 30 30 30 k=bbbb p=2",
        f"{D}T11:00:00Z s1 {D} 33 30 33 k=bbbb p=2",
    ])
    assert by_key == pytest.approx({"aaaa": 30.0, "bbbb": 3.0})


def test_resume_restore_first(tmp_path):
    """Resumed process's FIRST row is the restored total."""
    by_key = _resume_case(tmp_path, [
        f"{D}T09:00:00Z s1 {D} 30 0 30 k=aaaa p=1",
        f"{D}T10:00:00Z s1 {D} 25 30 25 k=bbbb p=2",   # FIRST row of p=2: restored mid-stream
        f"{D}T11:00:00Z s1 {D} 28 30 28 k=bbbb p=2",
    ])
    assert by_key == pytest.approx({"aaaa": 30.0, "bbbb": 3.0})


def test_resume_first_row_has_new_spend(tmp_path):
    """Resumed process's first row is already above the restored total."""
    by_key = _resume_case(tmp_path, [
        f"{D}T09:00:00Z s1 {D} 30 0 30 k=aaaa p=1",
        f"{D}T10:00:00Z s1 {D} 33 30 33 k=bbbb p=2",
    ])
    assert by_key == pytest.approx({"aaaa": 30.0, "bbbb": 3.0})


def test_inapp_resume_restore_first(tmp_path):
    """Fresh session s2 on bbbb /resumes s1 in-app; restored total first."""
    by_key = _resume_case(tmp_path, [
        f"{D}T09:00:00Z s1 {D} 30 0 30 k=aaaa p=1",
        f"{D}T10:00:00Z s1 {D} 30 30 30 k=bbbb p=1",
        f"{D}T11:00:00Z s1 {D} 33.4 30 33.4 k=bbbb p=1",
    ])
    assert by_key == pytest.approx({"aaaa": 30.0, "bbbb": 3.4})


def test_inapp_resume_first_row_has_new_spend(tmp_path):
    """Fresh session s2 on bbbb /resumes s1 in-app; first row already has new spend."""
    by_key = _resume_case(tmp_path, [
        f"{D}T09:00:00Z s1 {D} 30 0 30 k=aaaa p=1",
        f"{D}T10:00:00Z s1 {D} 33.4 30 33.4 k=bbbb p=1",
    ])
    assert by_key == pytest.approx({"aaaa": 30.0, "bbbb": 3.4})


# --- M4 strengtheners (out-of-family QC review, GLM 5.3 Flash, 2026-12-08) ---

def test_is_premature_negative_cases():
    """The three guards are load-bearing: other hint, next UTC day, usd == 0."""
    ct = _load_ct()
    ref = _refusal(ct, D, "10:00", "aaaa", 40.0, 40.0)
    assert ct.is_premature(ref, _deltas_from(ct, D, [("10:05", "s2", 2.0, "bbbb")])) is False
    assert ct.is_premature(ref, [{"ts": "2026-09-04T10:05:00Z", "sid": "s2", "pid": None,
                                  "stream": 0, "usd": 2.0, "hint": "aaaa"}]) is False
    assert ct.is_premature(ref, _deltas_from(ct, D, [("10:05", "s2", 0.0, "aaaa")])) is False


def test_refusals_on_serving_counts_distinct_sids():
    ct = _load_ct()
    obs = {"cap_usd": 40.0, "cost_at_kill_usd": 40.0, "scope": "key", "label": "T",
           "key_hint": "sk-...aaaa", "observed_at": f"{D}T10:00:00Z",
           "source_file": "x", "raw": "..."}
    cfg = {"keys": {"aaaa": obs}}
    same_sid = _deltas_from(ct, D, [("10:05", "s2", 1.0, "aaaa"), ("10:06", "s2", 1.0, "aaaa")])
    two_sids = _deltas_from(ct, D, [("10:05", "s2", 1.0, "aaaa"), ("10:06", "s3", 1.0, "aaaa")])
    assert ct.refusals_on(cfg, D, same_sid)["aaaa"]["serving"] == 1
    assert ct.refusals_on(cfg, D, two_sids)["aaaa"]["serving"] == 2


def test_gateway_totals_keeps_real_walls_on_other_days():
    ct = _load_ct()
    obs = [
        {"scope": "key", "key_hint": "sk-...aaaa", "observed_at": f"{D}T10:00:00Z",
         "cost_at_kill_usd": 40.0, "cap_usd": 40.0, "label": "T", "source_file": "x", "raw": "p"},
        {"scope": "key", "key_hint": "sk-...bbbb", "observed_at": "2026-09-04T09:00:00Z",
         "cost_at_kill_usd": 25.0, "cap_usd": 40.0, "label": "T", "source_file": "x", "raw": "r"},
    ]
    gw = ct.gateway_totals(obs, deltas=_deltas_from(ct, D, [("10:05", "s2", 2.0, "aaaa")]))
    assert D not in gw                 # premature-only day: no $40 reference
    assert "2026-09-04" in gw          # a real wall on another day survives the filter


def test_cap_learn_reads_max_budget_not_current_cost(tmp_path):
    """The OVERSTATE case: Current cost 41.5 > Max budget 40.0 must still teach 40.0."""
    ct, _ = load_ct(tmp_path, today=D)
    _kill_transcript(tmp_path, KILL.format(cost="41.5"), f"{D}T10:00:00Z")
    assert ct.learn_cap()["keys"]["YxHg"]["cap_usd"] == 40.0


def test_ledger_line_format_pinned_negatives():
    ct = _load_ct()
    assert not ct.parse_ledger_line("s1", "not a ledger line").valid
    assert not ct.parse_ledger_line("s1", "2026-12-07 abc 0 k=HzPw").valid
    # column swap: the hint must come from the k= token, not from a bare position
    swapped = ct.parse_ledger_line("s1", "2026-12-07 HzPw 0")
    assert swapped.key_hint is None


def test_early_kill_warning_boundary_and_full_text(tmp_path, monkeypatch):
    ct, _ = load_ct(tmp_path, today=D)
    _cap40(ct, "aaaa")
    # 11 min before the latest record -> only one recent session -> silent
    _hist(ct, f"{D}T09:54:00Z s1 {D} 19 0 19 k=aaaa p=1",
             f"{D}T10:05:00Z s2 {D} 19 0 19 k=aaaa p=2")
    assert "close to its limit" not in _statusline(ct, monkeypatch, "aaaa")
    # 9 min -> warns, and the FULL plan sentence is rendered
    _hist(ct, f"{D}T09:56:00Z s1 {D} 19 0 19 k=aaaa p=1",
             f"{D}T10:05:00Z s2 {D} 19 0 19 k=aaaa p=2")
    out = _statusline(ct, monkeypatch, "aaaa")
    assert ("Several sessions are using this key close to its limit, so one may be stopped "
            "early. Moving one of them to another key would avoid that.") in out


def test_premature_margins_ladder_and_recording(tmp_path, monkeypatch):
    ct, _ = load_ct(tmp_path, today=D)
    obs = {"cap_usd": 40.0, "cost_at_kill_usd": 40.0, "scope": "key", "label": "T-aaaa",
           "key_hint": "sk-...aaaa", "observed_at": f"{D}T10:00:00Z",
           "source_file": "x", "raw": "..."}
    base = {"contract": 2, "found": True, "learned_at": f"{D}T09:00:00Z",
            "keys": {"aaaa": obs}, "key": obs, "team": None}
    monkeypatch.setenv("COST_TRACKER_EARLY_KILL_MARGIN_USD", "8")
    ct.write_config({**base, "premature_margins": [1.0, 1.5, 2.0]})
    assert ct._early_kill_margin(ct.read_config()) == 2.0    # >=3 recorded -> max observed
    ct.write_config({**base, "premature_margins": [1.0]})
    assert ct._early_kill_margin(ct.read_config()) == 8.0    # <3 -> env value
    # a premature refusal during collect records cap - key day total into keys.json
    ct.write_config(base)
    _hist(ct, f"{D}T09:00:00Z s1 {D} 37 0 37 k=aaaa p=1",
             f"{D}T10:05:00Z s2 {D} 2 0 2 k=aaaa p=2")
    ct.collect("today", fast=True)
    margins = [round(m, 4) for m in (ct.read_config() or {}).get("premature_margins", [])]
    assert round(40.0 - 39.0, 4) in margins


def test_codex_spend_lands_in_inferred_never_in_by_key(tmp_path):
    """The producer half of the 2026-12-07 $46.18/$40 report: Codex spend on an UNREGISTERED
    hint must join by_key_inferred, leaving the gateway-axis floor (and the cap comparison)
    untouched. (0.29: a REGISTERED hint now counts — see test_per_key_render.)"""
    ct = _load_ct()
    ct.CONFIG_DIR = str(tmp_path)  # own empty key registry; the env one is another test's
    data = {"by_key": {"aaaa": 39.10}, "by_key_inferred": {}}
    ct._merge_codex_into_keys(data, {"codex_key_hint": "aaaa", "codex_usd": 7.08})
    assert data["by_key"]["aaaa"] == pytest.approx(39.10)
    assert data["by_key_inferred"]["aaaa"] == pytest.approx(7.08)
    data.update({"markup": 1.0, "period_days_utc": [D], "per_key_single_day": True,
                 "key_caps": {"aaaa": {"cap_usd": 40.0, "approx": False}}, "key_labels": {},
                 "key_refusals": {}})
    text = "\n".join(ct.render_key_rows(data))
    assert "CAP REACHED" not in text and "46.18" not in text and "7.08" in text


def test_is_premature_mixed_ts_formats():
    """Transcript refusals carry milliseconds, ledger deltas are second-precision 'Z':
    raw string compare misorders them ('.' < 'Z'); _norm_ts must compare instants."""
    ct = _load_ct()
    ref = _refusal(ct, D, "10:00", "aaaa", 40.0, 40.0)
    ref["observed_at"] = f"{D}T10:00:00.500Z"   # refusal mid-second
    # a delta in the SAME whole second but before the refusal (.000 < .500) -> not later
    same_sec = [{"ts": f"{D}T10:00:00Z", "sid": "s2", "pid": None, "stream": 0,
                 "usd": 2.0, "hint": "aaaa"}]
    assert ct.is_premature(ref, same_sec) is False
    # one second later -> premature
    later = [{"ts": f"{D}T10:00:01Z", "sid": "s2", "pid": None, "stream": 0,
              "usd": 2.0, "hint": "aaaa"}]
    assert ct.is_premature(ref, later) is True
    # '+00:00' offset form must compare as the same instant, not as a smaller string
    offset = [{"ts": f"{D}T10:00:01+00:00", "sid": "s2", "pid": None, "stream": 0,
               "usd": 2.0, "hint": "aaaa"}]
    assert ct.is_premature(ref, offset) is True


def test_delta_usd_guards():
    ct = _load_ct()
    ref = _refusal(ct, D, "10:00", "aaaa", 40.0, 40.0)
    null_usd = [{"ts": f"{D}T10:05:00Z", "sid": "s2", "pid": None, "stream": 0,
                 "usd": None, "hint": "aaaa"}]
    assert ct.is_premature(ref, null_usd) is False      # no TypeError, no spend
    bool_usd = [{"ts": f"{D}T10:05:00Z", "sid": "s2", "pid": None, "stream": 0,
                 "usd": True, "hint": "aaaa"}]
    assert ct.is_premature(ref, bool_usd) is False      # bool is not $1 of spend


def test_margin_recorded_on_gateway_axis():
    """The early-kill warning compares on the markup-scaled axis, so the recorded margin
    must be cap - by_key*markup, not cap - by_key (fee-charging gateways)."""
    ct = _load_ct()
    cfg = {"keys": {}}
    refusals = {"aaaa": {"cost_usd": 40.0, "at": "10:00Z", "premature": True, "serving": 1}}
    caps = {"aaaa": {"cap_usd": 40.0, "approx": False}}
    ct._record_premature_margins(cfg, refusals, caps, {"aaaa": 30.0}, markup=1.1)
    assert cfg["premature_margins"] == [round(40.0 - 30.0 * 1.1, 4)]   # 7.0, not 10.0


def test_recent_sessions_window_spans_midnight():
    """Recency is a real 600-second window on parsed datetimes, not minutes-into-each-
    row's-own-UTC-day: 23:58 and 00:03 next day are 5 minutes apart."""
    ct = _load_ct()
    deltas = [
        {"ts": f"{D}T23:58:00Z", "sid": "s1", "pid": None, "stream": 0, "usd": 1.0, "hint": "aaaa"},
        {"ts": "2026-09-04T00:03:00Z", "sid": "s2", "pid": None, "stream": 0, "usd": 1.0, "hint": "aaaa"},
    ]
    rec = ct._recent_sessions_by_hint(deltas, {D, "2026-09-04"})
    assert rec["aaaa"] == 2


def test_codex_only_hint_still_renders_a_row():
    """A hint with ONLY inferred spend gets a $0.00 gateway row ('of which inferred'),
    never a cap comparison — and never vanishes from the text surfaces."""
    ct = _load_ct()
    data = {"by_key": {"aaaa": 5.0}, "by_key_inferred": {"bbbb": 7.08}, "markup": 1.0,
            "period_days_utc": [D], "per_key_single_day": True,
            "key_caps": {"aaaa": {"cap_usd": 40.0, "approx": False}}, "key_labels": {},
            "key_refusals": {}}
    text = "\n".join(ct.render_key_rows(data))
    assert "bbbb" in text and "0.00" in text and "of which inferred $7.08" in text
    assert "CAP REACHED" not in text


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
