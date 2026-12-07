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

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _load_ct():
    spec = importlib.util.spec_from_loader(
        "cost_tracker",
        importlib.machinery.SourceFileLoader("cost_tracker", str(ROOT / "bin" / "cost-tracker")),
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


def test_last_refusal_of_day_is_the_wall():
    """The last refusal of a day with no later same-key spend is NOT premature."""
    ct = _load_ct()
    deltas = _deltas_from(ct, D, [
        ("10:00", "s1", 35.0, "aaaa"),
        ("10:05", "s1", 3.0, "aaaa"),
    ])
    ref = _refusal(ct, D, "10:05", "aaaa", 40.0, 40.0)  # at the wall
    assert ct.is_premature(ref, deltas) is False


def test_premature_not_rendered_as_cap_reached():
    """Key rows render premature refusal as 'early refusal — key still in use by N session(s)'."""
    # This test will be fleshed out after implementation
    pass


def test_gateway_totals_skip_premature_only_day():
    """A day with only premature refusals has no gateway_totals entry (no $40 reference)."""
    # This test will be fleshed out after implementation
    pass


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


def test_cap_learn_unaffected_by_premature():
    """cap --learn still learns the correct cap from a premature refusal."""
    # This test will be fleshed out after implementation
    pass


def test_early_kill_warning_two_sessions_near_cap():
    """Statusline warns when >=2 sessions on same hint in last 10min AND key day total >= cap - margin."""
    # This test will be fleshed out after implementation
    pass


def test_early_kill_warning_silent_single_session():
    """No warning when only one session on the key."""
    # This test will be fleshed out after implementation
    pass


def test_ledger_line_format_pinned():
    """The ledger line format is pinned: <date> <cum> [<baseline>] [<local_phantom_cum> [<phantom_baseline>]] k=<hint>"""
    # This will test the parsing in cost-tracker and free-agents
    pass


# Five resume regression cases from spec §5.3
def test_resume_zero_then_restore():
    """claude --resume <id> + key switch with the resumed process's first render at $0, at the restored total."""
    # PRE rows: s1 0 then 30 on aaaa p=1; expected {"aaaa":30,"bbbb":3} and 3.4
    pass


def test_resume_restore_first():
    """Resumed process's first render at the restored total."""
    pass


def test_resume_first_row_has_new_spend():
    """Resumed process's first render already above the restored total."""
    pass


def test_inapp_resume_restore_first():
    """Fresh session on new key that /resumes earlier session of other key in-app, restored first."""
    pass


def test_inapp_resume_first_row_has_new_spend():
    """Fresh session on new key that /resumes earlier session of other key in-app, with new spend in first row."""
    pass


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
