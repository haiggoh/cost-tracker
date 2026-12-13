"""Per-key aggregation and rendering (spec decisions 6, 7, 8): collect() splits
today's cloud spend by paying-key hint with an explicit unattributed remainder;
the statusline shows every key against its own cap; report shows per-key rows
plus the unattributed line; `cost-tracker keys` exposes the same data as JSON.
"""
import json
import os
import pathlib

import pytest

from conftest import load_ct

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _load(tmp_path):
    os.environ["COST_TRACKER_PROJECTS_DIR"] = str(tmp_path / "projects")
    os.environ["COST_TRACKER_CONFIG_DIR"] = str(tmp_path / "config")
    os.environ["COST_TRACKER_JOYIA_HOME"] = str(tmp_path / "no-joyia")
    return load_ct(tmp_path)


def _write_cap(ct, keys):
    cfg = {"contract": 2, "found": True,
           "learned_at": "2026-09-03T00:00:00Z",
           "keys": keys,
           "key": max(keys.values(), key=lambda o: o["observed_at"]),
           "team": None}
    ct.write_config(cfg)
    return cfg


def _key_obs(hint, label, cap, cost, ts):
    return {"cap_usd": cap, "cost_at_kill_usd": cost, "scope": "key",
            "label": label, "key_hint": "sk-..." + hint, "observed_at": ts,
            "source_file": "x.jsonl", "raw": "..."}


# honest fixtures: refusal cost ≈ own ledger spend x markup (list vs gateway $)
A = _key_obs("aaaa", "Fake-A", 40.0, 5.5, "2026-09-03T09:00:00Z")
B = _key_obs("bbbb", "Fake-B", 25.0, 12.0, "2026-09-02T03:00:00Z")


def _write_ledger(tmp_path, rows):
    d = pathlib.Path(os.environ["COST_TRACKER_LEDGER_DIR"])
    for name, line in rows.items():
        (d / name).write_text(line + "\n")


def test_collect_splits_by_key_with_unattributed_remainder(tmp_path):
    ct, _ = _load(tmp_path)
    _write_cap(ct, {"aaaa": A, "bbbb": B})
    _write_ledger(tmp_path, {
        "s1": "2026-09-03 7.5 2.5 k=aaaa",
        "s2": "2026-09-03 10 0 k=bbbb",
        "s3": "2026-09-03 3 1",          # legacy row: unattributed
    })
    data = ct.collect("today")
    assert data["by_key"] == {"aaaa": 5.0, "bbbb": 10.0}
    assert data["unattributed_usd"] == 2.0
    assert abs(sum(data["by_key"].values()) + data["unattributed_usd"]
               - data["cloud_usd"]) < 1e-9
    assert data["sessions"]["s1"]["key_hint"] == "aaaa"
    assert "key_hint" not in data["sessions"]["s3"] or data["sessions"]["s3"].get("key_hint") is None
    assert data["key_caps"]["aaaa"] == {"cap_usd": 40.0, "approx": False}
    assert data["key_labels"]["aaaa"] == "Fake-A"
    assert data["key_refusals"] == {"aaaa": {"cost_usd": 5.5, "at": "09:00Z",
                                             "premature": False, "serving": 0}}


def test_collect_autoregisters_new_keys(tmp_path):
    ct, _ = _load(tmp_path)
    _write_cap(ct, {"aaaa": A})
    _write_ledger(tmp_path, {"s1": "2026-09-03 7.5 2.5 k=aaaa"})
    ct.collect("today")
    ki = ct._key_identity()
    reg = ki.load_registry(ct.CONFIG_DIR)
    assert reg["keys"]["aaaa"]["apps"] == ["claude-code"]
    assert reg["keys"]["aaaa"]["first_seen"]


def test_statusline_per_key_segment(tmp_path, monkeypatch):
    ct, _ = _load(tmp_path)
    monkeypatch.setenv("COST_TRACKER_STATUSLINE_KEYS", "all")
    _write_cap(ct, {"aaaa": A, "bbbb": B})
    _write_ledger(tmp_path, {
        "s1": "2026-09-03 7.5 2.5 k=aaaa",
        "s2": "2026-09-03 10 0 k=bbbb",
        "s3": "2026-09-03 3 1",
    })
    data = ct.collect("today", fast=True)
    # the unattributed remainder ($2.00 from s3) stays visible on the budget line;
    # 0.25.0: the shared label prefix "Fake-" shortens to "key" (KEYS=all)
    assert ct.render_statusline(data) == \
        "today: keyB $10.00/$25 · keyA $5.00/$40 · unattributed $2.00"


def test_statusline_cap_reached_and_approx(tmp_path, monkeypatch):
    ct, _ = _load(tmp_path)
    monkeypatch.setenv("COST_TRACKER_STATUSLINE_KEYS", "all")
    _write_cap(ct, {"aaaa": _key_obs("aaaa", "Fake-A", 4.0, 4.1, "2026-09-03T09:00:00Z"),
                    "bbbb": B})
    _write_ledger(tmp_path, {
        "s1": "2026-09-03 7.5 2.5 k=aaaa",     # 5.00 vs cap 4 -> CAP REACHED
        "s2": "2026-09-03 4 0 k=cccc",         # no refusal of its own -> approx sibling cap
    })
    # 0.24.0: inheritance needs a shared login route (all three on one gateway here)
    (pathlib.Path(ct.CONFIG_DIR) / "keys.json").write_text(json.dumps({"keys": {
        h: {"apps": ["claude-code"], "routes": ["gw-a.example"]}
        for h in ("aaaa", "bbbb", "cccc")}}))
    data = ct.collect("today", fast=True)
    out = ct.render_statusline(data)
    assert "Fake-A $5.00/$4 CAP REACHED" in out
    # cccc has no refusal of its own: it inherits the NEWEST sibling's cap (aaaa,
    # ts 2026-09-03 > bbbb's) marked approx
    assert "sk-...cccc $4.00/≈$4" in out


def test_refusal_far_above_own_ledger_is_not_a_shared_budget_claim(tmp_path, monkeypatch,
                                                                   capsys):
    """cost-tracker-keys-undercounts (2026-11-25): the gateway refused M4m at $40.02 while
    this machine's ledger saw $2.72 — Codex on the same key is invisible here. That gap is
    MISSING DATA, never evidence of a pooled budget (per-key caps verified 2026-11-24):
    no surface may claim one, and the denominator stays."""
    ct, _ = _load(tmp_path)
    monkeypatch.setenv("COST_TRACKER_STATUSLINE_KEYS", "all")
    pooled = _key_obs("aaaa", "Fake-A", 40.0, 40.11, "2026-09-03T09:00:00Z")
    _write_cap(ct, {"aaaa": pooled})
    _write_ledger(tmp_path, {"s1": "2026-09-03 7.5 2.5 k=aaaa"})   # own spend 5.0 << 40.11
    data = ct.collect("today", fast=True)
    assert "shared_budget" not in data
    out = ct.render_statusline(data)
    assert "Fake-A $5.00/$40" in out and "shared" not in out
    assert "share one budget" not in ct.render_table(ct.collect("today"))
    assert ct.main(["keys"]) == 0
    assert "share one budget" not in capsys.readouterr().out


def test_statusline_legacy_output_unchanged_without_hints(tmp_path):
    ct, _ = _load(tmp_path)
    _write_ledger(tmp_path, {"s1": "2026-09-03 7.5 2.5"})
    data = ct.collect("today", fast=True)
    assert ct.render_statusline(data) == "today: $5.00"


def test_render_table_has_per_key_section_and_unattributed(tmp_path):
    ct, _ = _load(tmp_path)
    _write_cap(ct, {"aaaa": A, "bbbb": B})
    _write_ledger(tmp_path, {
        "s1": "2026-09-03 7.5 2.5 k=aaaa",
        "s2": "2026-09-03 10 0 k=bbbb",
        "s3": "2026-09-03 3 1",
    })
    data = ct.collect("today")
    out = ct.render_table(data)
    assert "per key" in out
    assert "Fake-A" in out and "Fake-B" in out
    assert "$40" in out and "$25" in out
    assert "unattributed" in out and "2.00" in out


def test_multi_day_report_never_says_cap_reached(tmp_path):
    """Caps are daily: a --week sum above the cap must not print CAP REACHED."""
    ct, _ = _load(tmp_path)
    _write_cap(ct, {"aaaa": A})
    _write_ledger(tmp_path, {
        "s1": "2026-09-03 30 0 k=aaaa",
        "s2": "2026-09-02 30 0 k=aaaa",
    })
    # history supplies the older day
    import pathlib as _pl
    _pl.Path(ct.HISTORY_PATH).write_text(
        "2026-09-02T23:00:00Z s2 2026-09-02 30 0 0 k=aaaa\n")
    data = ct.collect("week")
    assert data["per_key_single_day"] is False
    assert data["key_refusals"] == {}           # a refusal is a DAILY figure
    out = ct.render_table(data)
    assert "CAP REACHED" not in out
    assert "Fake-A" in out and "60.00" in out
    # single-day still shows the denominator
    data1 = ct.collect("today")
    assert data1["per_key_single_day"] is True
    assert "30.00/$40" in ct.render_table(data1)


def test_per_key_segment_renders(tmp_path, monkeypatch):
    """The per-key segment renders from the hinted ledger rows."""
    ct, _ = _load(tmp_path)
    monkeypatch.setenv("COST_TRACKER_STATUSLINE_KEYS", "all")
    _write_cap(ct, {"aaaa": A})
    _write_ledger(tmp_path, {"s1": "2026-09-03 7.5 2.5 k=aaaa"})
    data = ct.collect("today", fast=True)
    out = ct.render_statusline(data)
    assert out.startswith("today: Fake-A $5.00/$40")


def test_keys_subcommand_json(tmp_path, capsys):
    ct, _ = _load(tmp_path)
    _write_cap(ct, {"aaaa": A})
    _write_ledger(tmp_path, {"s1": "2026-09-03 7.5 2.5 k=aaaa"})
    assert ct.main(["keys", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["by_key"] == {"aaaa": 5.0}
    assert out["caps"]["aaaa"]["cap_usd"] == 40.0
    assert out["labels"]["aaaa"] == "Fake-A"
    assert out["registry"]["keys"]["aaaa"]["apps"] == ["claude-code"]
    assert "shared_budget" not in out


def test_keys_labels_the_ledger_floor_and_shows_todays_refusal(tmp_path, capsys):
    """cost-tracker-keys-undercounts (2026-11-25): M4m read $2.72 from this machine's
    ledger while the gateway refused it at $40.02. Every per-key figure must say it is a
    floor, and where the key was refused TODAY the gateway's Current cost stands beside
    it — and is the cap verdict. A refusal from another day shows nothing."""
    ct, _ = _load(tmp_path)
    _write_cap(ct, {"aaaa": _key_obs("aaaa", "Fake-A", 40.0, 40.02, "2026-09-03T09:15:00Z"),
                    "bbbb": B})                     # B was refused YESTERDAY
    _write_ledger(tmp_path, {"s1": "2026-09-03 2.72 0 k=aaaa", "s2": "2026-09-03 10 0 k=bbbb"})
    assert ct.main(["keys"]) == 0
    for out in (capsys.readouterr().out, ct.render_table(ct.collect("today"))):
        assert "floor" in out and "other clients" in out
        a = next(ln for ln in out.splitlines() if "Fake-A" in ln)
        assert "$   2.72/$40 CAP REACHED" in a and "refused at $40.02 (09:15Z)" in a
        b = next(ln for ln in out.splitlines() if "Fake-B" in ln)
        assert "$  10.00/$25" in b and "refused" not in b and "CAP REACHED" not in b
    assert ct.main(["keys", "--json"]) == 0
    js = json.loads(capsys.readouterr().out)
    assert js["refusals_today"] == {"aaaa": {"cost_usd": 40.02, "at": "09:15Z",
                                             "premature": False, "serving": 0}}


def test_key_rows_are_on_the_gateway_axis(tmp_path):
    """The cap and the refusal are gateway dollars, so the per-key figure beside them is
    list x markup — the statusline's axis (report/keys printed list until 0.26.0)."""
    ct, _ = _load(tmp_path)
    rows = ct.render_key_rows({"by_key": {"aaaa": 10.0}, "markup": 1.1, "period_days_utc": ["d"],
                               "key_caps": {"aaaa": {"cap_usd": 40.0, "approx": False}},
                               "key_labels": {"aaaa": "Fake-A"}, "unattributed_usd": 2.0})
    assert any("Fake-A" in r and "$  11.00/$40" in r for r in rows)
    assert any("unattributed" in r and "2.20" in r for r in rows)


def _inferred_day(real, inferred, codex=0.0):
    """One key: `real` tagged + `inferred` untagged-prefix spend in by_key (ledger), plus Codex
    spend that lives ONLY in by_key_inferred (never in by_key)."""
    return {"by_key": {"aaaa": real + inferred}, "markup": 1.0, "period_days_utc": ["d"],
            "by_key_inferred": {"aaaa": inferred + codex},
            "by_key_inferred_ledger": {"aaaa": inferred},
            "key_caps": {"aaaa": {"cap_usd": 40.0, "approx": False}},
            "key_labels": {"aaaa": "Fake-A"}, "unattributed_usd": 0.0, "cloud_usd": real + inferred,
            "cap_usd": None, "period": "today", "local_saved_usd": 0.0}


# 2026-12-11 (user: "keep inferred spend out of the cap verdict"): inferred is a guess about an
# untagged prefix — shown, never the reason a key reads CAP REACHED
def test_inferred_spend_is_shown_but_never_reaches_the_cap_verdict(tmp_path, monkeypatch):
    ct, _ = _load(tmp_path)
    monkeypatch.setenv("COST_TRACKER_STATUSLINE_KEYS", "all")
    data = _inferred_day(real=33.0, inferred=10.0)
    assert ct.key_verdict_total(data, "aaaa") == pytest.approx(33.0)
    out = ct.render_statusline(data)
    assert "$43.00/$40" in out and "≈$10.00 inferred" in out and "CAP REACHED" not in out
    rows = ct.render_key_rows(data)
    assert any("$  43.00/$40" in r for r in rows) and not any("CAP REACHED" in r for r in rows)
    # real spend over the cap still says so
    over = _inferred_day(real=41.0, inferred=1.0)
    assert "CAP REACHED" in ct.render_statusline(over)
    assert any("CAP REACHED" in r for r in ct.render_key_rows(over))


def test_codex_inferred_is_never_subtracted_from_a_total_it_is_not_in(tmp_path):
    ct, _ = _load(tmp_path)
    data = _inferred_day(real=41.0, inferred=0.0, codex=5.0)
    assert ct.key_verdict_total(data, "aaaa") == pytest.approx(41.0)
    assert any("CAP REACHED" in r for r in ct.render_key_rows(data))


def _desktop_day(ledger, estimated, gateway=None):
    d = _inferred_day(real=ledger, inferred=0.0)
    d["by_key_estimated"] = {"aaaa": estimated}
    if gateway is not None:
        d["by_key_gateway"] = {"aaaa": gateway}
    return d


# 2026-12-12: the desktop transcript estimate ran 1.66x the gateway's own figure (Joyia-Code3 est
# $49.34 vs gateway $29.66, nothing else on the key; dedupe and pricing proven against the CLI
# ledger to within 3%). It is a guess like the inferred part: where the gateway answers for the key
# its figure — which already holds the desktop and Codex spend — decides the verdict.
def test_desktop_estimate_never_decides_the_verdict_when_the_gateway_answers(tmp_path, monkeypatch):
    ct, _ = _load(tmp_path)
    monkeypatch.setenv("COST_TRACKER_STATUSLINE_KEYS", "all")
    data = _desktop_day(ledger=5.0, estimated=40.0, gateway=20.0)
    assert ct.key_row_total(data, "aaaa") == pytest.approx(45.0)        # still SHOWN in the figure
    assert ct.key_verdict_total(data, "aaaa") == pytest.approx(5.0)
    assert "CAP REACHED" not in ct.render_statusline(data)
    assert not any("CAP REACHED" in r for r in ct.render_key_rows(data))
    # the gateway itself over the cap is still the verdict
    over = _desktop_day(ledger=5.0, estimated=40.0, gateway=41.0)
    assert "CAP REACHED" in ct.render_statusline(over)
    assert any("CAP REACHED" in r for r in ct.render_key_rows(over))


def test_desktop_estimate_still_counts_where_no_gateway_figure_exists(tmp_path, monkeypatch):
    ct, _ = _load(tmp_path)
    monkeypatch.setenv("COST_TRACKER_STATUSLINE_KEYS", "all")
    data = _desktop_day(ledger=5.0, estimated=40.0)                      # another gateway, no /user/info
    assert ct.key_verdict_total(data, "aaaa") == pytest.approx(45.0)
    assert "CAP REACHED" in ct.render_statusline(data)
    assert any("CAP REACHED" in r for r in ct.render_key_rows(data))


def test_early_kill_warning_follows_the_gateway_figure_when_the_estimate_is_left_out(tmp_path, monkeypatch):
    ct, _ = _load(tmp_path)
    monkeypatch.setenv("COST_TRACKER_STATUSLINE_KEYS", "all")
    near = _desktop_day(ledger=5.0, estimated=30.0, gateway=38.5)
    near.update(key_recent_sessions={"aaaa": 2}, premature_margin_usd=3.0)
    assert "Several sessions are using this key close to its limit" in ct.render_statusline(near)
    far = _desktop_day(ledger=5.0, estimated=30.0, gateway=20.0)
    far.update(key_recent_sessions={"aaaa": 2}, premature_margin_usd=3.0)
    assert "Several sessions" not in ct.render_statusline(far)


def test_fast_path_splits_resumed_session_across_keys(tmp_path):
    """A session resumed under a NEW key: its ledger file holds only the last render
    (k=bbbb), but history shows $10 billed under aaaa before the switch. The fast
    path (keys, statusline) must split the day like the full path, never book the
    whole day to the last key (2026-11-26: Code4 $51.46 vs $24.02 on the full path)."""
    ct, _ = _load(tmp_path)
    pathlib.Path(ct.HISTORY_PATH).write_text(
        "2026-09-03T08:00:00Z s1 2026-09-03 4 0 4 k=aaaa p=1\n"
        "2026-09-03T09:00:00Z s1 2026-09-03 10 0 10 k=aaaa p=1\n"
        "2026-09-03T10:00:00Z s1 2026-09-03 10 0 10 k=bbbb p=2\n"
        "2026-09-03T11:00:00Z s1 2026-09-03 13 0 13 k=bbbb p=2\n")
    _write_ledger(tmp_path, {"s1": "2026-09-03 13 0 k=bbbb"})
    fast = ct.collect("today", fast=True)["by_key"]
    full = ct.collect("today")["by_key"]
    assert fast == pytest.approx({"aaaa": 10.0, "bbbb": 3.0})
    assert fast == pytest.approx(full)


# --- 0.24.0: a cap is inherited only within one login route (user, 2026-11-26) ------
R_A = _key_obs("aaaa", "Fake-A", 25.0, 25.3, "2026-09-03T09:00:00Z")


def test_new_key_inherits_cap_from_same_route_only(tmp_path):
    ct, _ = _load(tmp_path)
    caps = ct.caps_for_hints({"keys": {"aaaa": R_A}}, hints_with_spend={"aaaa", "bbbb", "cccc"},
                             routes={"aaaa": {"gw-a.example"}, "bbbb": {"gw-a.example"},
                                     "cccc": {"gw-b.example"}})
    assert caps["aaaa"] == {"cap_usd": 25.0, "approx": False}
    assert caps["bbbb"]["cap_usd"] == 25.0 and caps["bbbb"]["approx"] is True
    assert "cccc" not in caps


def test_own_refusal_beats_route_sibling(tmp_path):
    ct, _ = _load(tmp_path)
    own = _key_obs("bbbb", "Fake-B", 60.0, 60.2, "2026-09-02T09:00:00Z")
    caps = ct.caps_for_hints({"keys": {"aaaa": R_A, "bbbb": own}}, hints_with_spend={"bbbb"},
                             routes={"aaaa": {"gw-a.example"}, "bbbb": {"gw-a.example"}})
    assert caps["bbbb"] == {"cap_usd": 60.0, "approx": False}


def test_unknown_route_inherits_nothing(tmp_path):
    ct, _ = _load(tmp_path)
    caps = ct.caps_for_hints({"keys": {"aaaa": R_A}}, hints_with_spend={"bbbb"},
                             routes={"aaaa": {"gw-a.example"}})
    assert "bbbb" not in caps


def test_collect_reads_routes_from_the_registry(tmp_path, monkeypatch):
    ct, _ = _load(tmp_path)
    monkeypatch.setenv("COST_TRACKER_STATUSLINE_KEYS", "all")
    _write_cap(ct, {"aaaa": R_A})
    (pathlib.Path(ct.CONFIG_DIR) / "keys.json").write_text(json.dumps({"keys": {
        "aaaa": {"apps": ["claude-code"], "routes": ["gw-a.example"]},
        "bbbb": {"apps": ["claude-code"], "routes": ["gw-a.example"]},
        "cccc": {"apps": ["claude-code"], "routes": ["gw-b.example"]}}}))
    _write_ledger(tmp_path, {"s1": "2026-09-03 3 0 k=bbbb", "s2": "2026-09-03 2 0 k=cccc"})
    out = ct.render_statusline(ct.collect("today", fast=True))
    assert "sk-...bbbb $3.00/≈$25" in out
    assert "sk-...cccc $2.00" in out and "sk-...cccc $2.00/" not in out


def test_no_literal_cap_in_bin():
    """No cap value is ever hardcoded (user, 2026-11-26): caps come from refusals."""
    import ast
    import re
    dollar40 = re.compile(r"\$40\b")
    hits = []
    for p in sorted((ROOT / "bin").iterdir()):
        if not p.is_file() or p.suffix == ".pyc":
            continue
        src = p.read_text(errors="ignore")
        if src.startswith("#!") and "python" in src.splitlines()[0] or p.suffix == ".py":
            tree = ast.parse(src)
            docs = {id(n.body[0].value) for n in ast.walk(tree)
                    if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef))
                    and n.body and isinstance(n.body[0], ast.Expr)
                    and isinstance(n.body[0].value, ast.Constant)}
            for n in ast.walk(tree):
                if isinstance(n, ast.Constant) and id(n) not in docs:
                    v = n.value
                    if (type(v) in (int, float) and v == 40) or \
                            (isinstance(v, str) and dollar40.search(v)):
                        hits.append(f"{p.name}:{n.lineno}: {v!r}")
        else:
            for i, line in enumerate(src.splitlines(), 1):
                code = re.sub(r"(^|\s)#.*$", "", line)
                # a cap in shell would be written 40.0 / $40 — a bare 40 is a count (tail -n 40)
                if re.search(r"(?<![\d.])40\.0+(?![\d])|\$40\b", code):
                    hits.append(f"{p.name}:{i}: {line.strip()}")
    assert hits == []


def test_statusline_omits_a_zero_spend_key(tmp_path):
    """A key with $0.00 today is noise on the statusline (user, 2026-11-27)."""
    ct, _ = _load(tmp_path)
    _write_ledger(tmp_path, {"s1": "2026-09-03 5 0 k=aaaa", "s2": "2026-09-03 2 2 k=zero"})
    out = ct.render_statusline(ct.collect("today", fast=True))
    assert "sk-...aaaa $5.00" in out
    assert "zero" not in out


# --- 0.25.0: the statusline shows the CURRENT key by default; similar labels shortened ----
def _labelled(ct, tmp_path):
    _write_cap(ct, {
        # yesterday's refusals: they teach the caps without counting as today's refusal
        "aaaa": _key_obs("aaaa", "Joyia-Code4", 40.0, 40.1, "2026-09-02T09:00:00Z"),
        "bbbb": _key_obs("bbbb", "Joyia-Code-M4m", 40.0, 40.2, "2026-09-02T08:00:00Z"),
        "cccc": _key_obs("cccc", "Joyia-Code", 40.0, 40.3, "2026-09-02T07:00:00Z")})
    _write_ledger(tmp_path, {"s1": "2026-09-03 12 0 k=aaaa", "s2": "2026-09-03 7 0 k=bbbb",
                             "s3": "2026-09-03 3 0 k=cccc"})


def test_statusline_shows_only_the_current_key_by_default(tmp_path, monkeypatch):
    ct, _ = _load(tmp_path)
    _labelled(ct, tmp_path)
    monkeypatch.delenv("COST_TRACKER_STATUSLINE_KEYS", raising=False)
    monkeypatch.setattr(ct, "_current_key_hint", lambda: "bbbb")
    out = ct.render_statusline(ct.collect("today", fast=True))
    assert "key-M4m $7.00/$40" in out
    assert "key4" not in out and "$12.00" not in out


def test_statusline_all_mode_lists_every_key_shortened(tmp_path, monkeypatch):
    ct, _ = _load(tmp_path)
    _labelled(ct, tmp_path)
    monkeypatch.setenv("COST_TRACKER_STATUSLINE_KEYS", "all")
    monkeypatch.setattr(ct, "_current_key_hint", lambda: "bbbb")
    out = ct.render_statusline(ct.collect("today", fast=True))
    assert "key4 $12.00/$40" in out and "key-M4m $7.00/$40" in out and "key $3.00/$40" in out
    assert "Joyia" not in out


def test_statusline_unknown_current_key_says_so_without_a_cap_verdict(tmp_path, monkeypatch):
    """cost-tracker-keys-undercounts (user, 2026-11-29): never a cap verdict for a key
    that is not known to be in use. Live key unresolvable -> 'key unknown', every key's
    figure still shown (the segment never blanks), but no denominator, no CAP REACHED."""
    ct, _ = _load(tmp_path)
    _labelled(ct, tmp_path)
    _write_ledger(tmp_path, {"s1": "2026-09-03 45 0 k=aaaa"})      # over aaaa's $40
    monkeypatch.delenv("COST_TRACKER_STATUSLINE_KEYS", raising=False)
    monkeypatch.setattr(ct, "_current_key_hint", lambda: None)
    out = ct.render_statusline(ct.collect("today", fast=True))
    assert out.startswith("today: key unknown · ")
    assert "key4 $45.00" in out and "key $3.00" in out
    assert "/$40" not in out and "CAP REACHED" not in out


def test_statusline_current_key_shown_even_at_zero(tmp_path, monkeypatch):
    ct, _ = _load(tmp_path)
    _labelled(ct, tmp_path)
    monkeypatch.setattr(ct, "_current_key_hint", lambda: "dddd")   # fresh key, no spend yet
    out = ct.render_statusline(ct.collect("today", fast=True))
    assert "sk-...dddd $0.00" in out


def test_statusline_invalid_keys_setting_is_visible_not_silent(tmp_path, monkeypatch):
    ct, _ = _load(tmp_path)
    _labelled(ct, tmp_path)
    monkeypatch.setenv("COST_TRACKER_STATUSLINE_KEYS", "everything")
    out = ct.render_statusline(ct.collect("today", fast=True))
    assert "COST_TRACKER_STATUSLINE_KEYS" in out and "current|all" in out


@pytest.mark.parametrize("labels,expected", [
    ({"a": "Joyia-Code4", "b": "Joyia-Code-M4m", "c": "Joyia-Code"},
     {"a": "key4", "b": "key-M4m", "c": "key"}),
    ({"a": "Joyia-Code4"}, {"a": "Joyia-Code4"}),                       # one label: unchanged
    ({"a": "Work", "b": "Home"}, {"a": "Work", "b": "Home"}),             # nothing shared
    ({"a": "Joyia-Code4", "b": "sk-...mote"}, {"a": "Joyia-Code4", "b": "sk-...mote"}),
])
def test_short_labels_strip_only_a_shared_prefix(tmp_path, labels, expected):
    ct, _ = _load(tmp_path)
    assert ct.short_key_labels(labels) == expected


# --- 0.29.0 Task 4: the estimated slice is COUNTED on its key, in every renderer -----------

def _est_data(**over):
    d = {"by_key": {"6fWQ": 2.0}, "by_key_estimated": {"6fWQ": 1.0}, "markup": 1.1,
         "period_days_utc": ["d"], "key_caps": {"6fWQ": {"cap_usd": 40.0, "approx": False}},
         "key_labels": {"6fWQ": "Joyia-Code3"}, "unattributed_usd": 0.0}
    d.update(over)
    return d


def test_key_row_shows_estimated_slice(tmp_path):
    ct, _ = _load(tmp_path)
    rows = ct.render_key_rows(_est_data())
    assert any("Joyia-Code3" in r and "$   3.30/$40" in r for r in rows), rows
    assert any("of which estimated $1.10" in r for r in rows), rows


def test_key_row_total_sums_ledger_and_estimate(tmp_path):
    ct, _ = _load(tmp_path)
    assert ct.key_row_total(_est_data(), "6fWQ") == pytest.approx(3.0)
    assert ct.key_row_total({"by_key_estimated": {"zzzz": 1.5}}, "zzzz") == pytest.approx(1.5)


def test_cap_reached_counts_estimated(tmp_path):
    ct, _ = _load(tmp_path)
    rows = ct.render_key_rows(_est_data(by_key={"6fWQ": 30.0}, by_key_estimated={"6fWQ": 11.0},
                                        markup=1.0))
    assert any("CAP REACHED" in r for r in rows), rows


def test_statusline_per_key_matches_report_rows(tmp_path, monkeypatch):
    import re
    ct, _ = _load(tmp_path)
    monkeypatch.setenv("COST_TRACKER_STATUSLINE_KEYS", "all")
    _write_cap(ct, {"aaaa": A})
    _write_ledger(tmp_path, {"s1": "2026-09-03 7.5 2.5 k=aaaa"})
    data = ct.collect("today", fast=True)
    data["by_key_estimated"] = {"aaaa": 1.25}
    line = ct.render_statusline(data)
    rows = ct.render_key_rows(data)
    sl = float(re.search(r"Fake-A \$([0-9.]+)", line).group(1))
    rk = float(re.search(r"Fake-A\s+\$\s*([0-9.]+)", "\n".join(rows)).group(1))
    assert sl == rk == pytest.approx(round((5.0 + 1.25) * float(data["markup"]), 2))


def test_collect_estimate_lands_on_desktop_key(tmp_path, monkeypatch):
    """The whole seam: a Code-tab transcript with no ledger line -> collect() -> by_key row."""
    ct, _ = _load(tmp_path)
    proj = pathlib.Path(os.environ["COST_TRACKER_PROJECTS_DIR"]) / "-Users-x-p"
    proj.mkdir(parents=True)
    (proj / "d35k0000.jsonl").write_text("\n".join(json.dumps(r) for r in (
        {"type": "user", "entrypoint": "claude-desktop-3p", "sessionId": "d35k0000"},
        {"type": "assistant", "entrypoint": "claude-desktop-3p", "sessionId": "d35k0000",
         "timestamp": "2026-09-03T10:00:00Z",
         "message": {"id": "msg_bdrk_d", "model": "claude-sonnet-5-5",
                     "usage": {"input_tokens": 100000, "output_tokens": 1000}}})) + "\n")
    bt = ct._budget_tally()
    monkeypatch.setattr(bt, "desktop_key_periods", lambda: [(float("-inf"), "6fWQ")])
    data = ct.collect("today")
    assert data["by_key_estimated"]["6fWQ"] == pytest.approx(data["estimated_uncovered_usd"])
    assert data["by_key_estimated"]["6fWQ"] > 0
    assert data["by_key"]["6fWQ"] == 0.0                 # visible row, ledger floor zero


def test_keys_json_carries_the_estimated_slice(tmp_path, capsys, monkeypatch):
    ct, _ = _load(tmp_path)
    monkeypatch.setattr(ct, "estimate_unseen", lambda *a, **k: {
        "uncovered_usd": 1.5, "uncovered_sessions": ["d"], "classifier_usd": 0.0,
        "classifier_calls": 0, "outside_usd": 0.0, "by_source": {}, "total_usd": 1.5,
        "source": "estimated", "uncovered_by_key": {"6fWQ": 1.5}})
    assert ct.main(["keys", "--json"]) == 0
    js = json.loads(capsys.readouterr().out)
    assert js["by_key_estimated"] == {"6fWQ": 1.5}
    assert js["by_key"]["6fWQ"] == 0.0


def test_estimate_only_key_gets_a_row(tmp_path):
    """A key the desktop billed but no ledger line names (M2 review): its row must render
    even when the data never set it into by_key."""
    ct, _ = _load(tmp_path)
    rows = ct.render_key_rows(_est_data(by_key={}))
    assert any("Joyia-Code3" in r and "$   1.10/$40" in r for r in rows), rows


def test_estimate_only_key_on_the_statusline(tmp_path, monkeypatch):
    ct, _ = _load(tmp_path)
    monkeypatch.setenv("COST_TRACKER_STATUSLINE_KEYS", "all")
    data = ct.collect("today", fast=True)
    data.update(by_key={}, by_key_estimated={"6fWQ": 1.0}, markup=1.1,
                key_caps={"6fWQ": {"cap_usd": 40.0, "approx": False}},
                key_labels={"6fWQ": "Joyia-Code3"})
    assert "Joyia-Code3 $1.10/$40" in ct.render_statusline(data)


# --- 0.29.0 Task 5: Codex counts on its key only when that key is a registered one --------

def test_codex_counts_on_registered_hint_only(tmp_path):
    ct, _ = _load(tmp_path)
    combined = {"codex_key_hint": "c0dx", "codex_usd": 2.0}
    ki = ct._key_identity()
    reg = ki.load_registry(ct.CONFIG_DIR)
    ki.register(reg, "c0dx", "codex")
    ki.save_registry(ct.CONFIG_DIR, reg)
    data = {"by_key": {}, "markup": 1.1, "period_days_utc": ["d"]}
    ct._merge_codex_into_keys(data, combined)
    assert data["by_key_estimated"] == {"c0dx": 2.0}
    assert (data.get("by_key_inferred") or {}).get("c0dx", 0.0) == 0.0
    assert ct.key_row_total(data, "c0dx") == pytest.approx(2.0)
    rows = ct.render_key_rows(data)
    assert any("of which Codex $2.20" in r for r in rows), rows
    assert not any("of which estimated" in r for r in rows), rows      # it is ALL Codex


def test_codex_adds_onto_desktop_estimate_and_reaches_cap(tmp_path):
    """M3: Codex on a key that already carries a desktop estimate ADDS to it (never
    overwrites), both sub-rows show, and the sum is what the cap verdict sees."""
    ct, _ = _load(tmp_path)
    ki = ct._key_identity()
    reg = ki.load_registry(ct.CONFIG_DIR)
    ki.register(reg, "6fWQ", "desktop")
    ki.save_registry(ct.CONFIG_DIR, reg)
    data = _est_data(by_key={"6fWQ": 30.0}, by_key_estimated={"6fWQ": 1.0}, markup=1.0)
    rows = ct.render_key_rows(dict(data))
    assert not any("CAP REACHED" in r for r in rows), rows          # 31 < 40 before Codex
    ct._merge_codex_into_keys(data, {"codex_key_hint": "6fWQ", "codex_usd": 9.5})
    assert data["by_key_estimated"]["6fWQ"] == pytest.approx(10.5)
    assert ct.key_row_total(data, "6fWQ") == pytest.approx(40.5)
    rows = ct.render_key_rows(data)
    assert any("of which estimated $1.00" in r for r in rows), rows
    assert any("of which Codex $9.50" in r for r in rows), rows
    assert any("CAP REACHED" in r for r in rows), rows


def test_codex_on_unregistered_hint_stays_inferred(tmp_path):
    ct, _ = _load(tmp_path)
    data = {"by_key": {}, "markup": 1.1, "period_days_utc": ["d"]}
    ct._merge_codex_into_keys(data, {"codex_key_hint": "n0rg", "codex_usd": 2.0})
    assert data["by_key_inferred"] == {"n0rg": 2.0}
    assert ct.key_row_total(data, "n0rg") == 0.0                        # never cap-counted


# --- dogfood finding 2026-12-10: the estimate no key claims is PART of the total ---------------

def _stub_estimate(monkeypatch, ct, uncovered, by_key):
    monkeypatch.setattr(ct, "estimate_unseen", lambda *a, **k: {
        "uncovered_usd": uncovered, "uncovered_sessions": ["d"], "classifier_usd": 0.0,
        "classifier_calls": 0, "outside_usd": 0.0, "by_source": {}, "total_usd": uncovered,
        "source": "estimated", **({} if by_key is None else {"uncovered_by_key": by_key})})


def test_collect_no_key_estimate_is_uncovered_minus_keyed(tmp_path, monkeypatch):
    ct, _ = _load(tmp_path)
    _stub_estimate(monkeypatch, ct, 4.87, {"6fWQ": 4.42})
    data = ct.collect("today")
    assert data["estimated_no_key_usd"] == pytest.approx(0.45)
    _stub_estimate(monkeypatch, ct, 4.42, {"6fWQ": 4.42})
    assert ct.collect("today")["estimated_no_key_usd"] == pytest.approx(0.0)


def test_collect_no_key_estimate_from_a_cache_without_a_key_split(tmp_path, monkeypatch):
    """A cache written by <=0.28 has no uncovered_by_key: all of it is no-key, never dropped."""
    ct, _ = _load(tmp_path)
    _stub_estimate(monkeypatch, ct, 4.66, None)
    assert ct.collect("today")["estimated_no_key_usd"] == pytest.approx(4.66)


def test_key_rows_word_the_no_key_estimate_as_part_of_the_total(tmp_path):
    ct, _ = _load(tmp_path)
    rows = ct.render_key_rows(_est_data(estimated_no_key_usd=0.5))
    assert any("of which no key known $0.55 (estimated)" in r for r in rows), rows
    rows = ct.render_key_rows(_est_data(estimated_no_key_usd=0.0))
    assert not any("no key known" in r for r in rows), rows


def test_estimate_cache_is_its_own_file_with_a_schema(tmp_path, monkeypatch):
    """Dogfood 2026-12-10: the installed 0.28.1 and 0.29 shared estimate-cache.json, and 0.28's
    cache has no uncovered_by_key — Code3's $4.66 fell into 'no key known' and Code3 lost its
    row. 0.29 must neither read that file nor overwrite it."""
    import time
    ct, _ = _load(tmp_path)
    os.makedirs(ct.CONFIG_DIR, exist_ok=True)
    legacy = os.path.join(ct.CONFIG_DIR, "estimate-cache.json")
    with open(legacy, "w") as f:
        json.dump({"key": ct.TODAY, "at": time.time(), "value": {
            "uncovered_usd": 4.66, "uncovered_sessions": [], "classifier_usd": 0.0,
            "classifier_calls": 0, "outside_usd": 0.0, "by_source": {}, "total_usd": 4.66,
            "source": "estimated"}}, f)
    spawned = []
    monkeypatch.setattr(ct, "_spawn_estimate_refresh", lambda: spawned.append(1))
    out = ct.estimate_unseen([ct.TODAY], set(), fast=True)
    assert out["source"] == "pending" and out["uncovered_usd"] == 0.0 and spawned
    bt = ct._budget_tally()
    monkeypatch.setattr(bt, "estimate_day", lambda d, c: {
        "uncovered_usd": 1.0, "uncovered_by_key": {"6fWQ": 1.0}, "uncovered_sessions": ["d"],
        "classifier_usd": 0.0, "classifier_calls": 0, "outside_usd": 0.0, "by_source": {}})
    before = open(legacy).read()
    ct.estimate_unseen([ct.TODAY], set())                 # the 0.29 writer
    assert open(legacy).read() == before                  # 0.28's file untouched
    assert ct.estimate_unseen([ct.TODAY], set(), fast=True)["uncovered_by_key"] == {"6fWQ": 1.0}


def test_estimate_cache_from_another_ledger_is_never_served(tmp_path, monkeypatch):
    """Dogfood 2026-12-10 (0.29.0 installed): a test ran the real renderer with a temp, EMPTY
    ledger but the real config dir; its detached --refresh-estimate saw no covered sessions,
    estimated every transcript of the day and wrote the LIVE cache — 'no key known $161.27'
    double-counting every key. A cache built from another ledger must never be served."""
    ct, _ = _load(tmp_path)
    bt = ct._budget_tally()
    monkeypatch.setattr(bt, "estimate_day", lambda d, c: {
        "uncovered_usd": 150.0, "uncovered_by_key": {}, "uncovered_sessions": ["s1"],
        "classifier_usd": 0.0, "classifier_calls": 0, "outside_usd": 0.0, "by_source": {}})
    monkeypatch.setattr(ct, "LEDGER_DIR", str(tmp_path / "empty-test-ledger"))
    ct.estimate_unseen([ct.TODAY], set())                    # the polluting refresh writes
    monkeypatch.setattr(ct, "LEDGER_DIR", str(tmp_path / "real-ledger"))
    spawned = []
    monkeypatch.setattr(ct, "_spawn_estimate_refresh", lambda: spawned.append(1))
    out = ct.estimate_unseen([ct.TODAY], {"s1"}, fast=True)  # the live statusline reads
    assert out["uncovered_usd"] == 0.0 and out["source"] == "pending" and spawned, out


# --- compact panel (layout B, user 2026-12-11): the panel leads with the key the status line shows
def test_statusline_unattributed_is_on_the_gateway_axis(tmp_path, monkeypatch):
    """keys/report print unattributed x markup; the status line printed it raw (list $), so the
    same remainder read $13.85 there and $15.23 in the panel (2026-12-11)."""
    monkeypatch.setenv("COST_TRACKER_STATUSLINE_KEYS", "all")
    ct, _ = _load(tmp_path)
    data = {"by_key": {"aaaa": 10.0}, "by_key_estimated": {}, "markup": 1.1, "period_days_utc": ["d"],
            "key_caps": {}, "key_labels": {}, "unattributed_usd": 2.0, "local_saved_usd": 0.0,
            "cap_usd": None, "period": "today"}
    assert "unattributed $2.20" in ct.render_statusline(data)


def test_statusline_json_names_the_current_key_and_its_short_label(tmp_path, monkeypatch, capsys):
    ct, _ = _load(tmp_path)
    monkeypatch.setenv("COST_TRACKER_NO_SPAWN", "1")
    monkeypatch.setattr(ct, "_current_key_hint", lambda: "m4mm")
    monkeypatch.setattr(ct, "collect", lambda *a, **k: {
        "by_key": {"m4mm": 1.0, "cd33": 2.0}, "by_key_estimated": {}, "by_key_gateway": {},
        "key_labels": {"m4mm": "Org-Code-M4m", "cd33": "Org-Code3"}, "period_days_utc": ["d"],
        "quarantined": [], "reset_anchored_sessions": []})
    assert ct.main(["statusline", "--fast", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["current_key"] == "m4mm"
    assert out["key_short_labels"] == ct.short_key_labels(out["key_labels"])   # the status line's own
    assert out["key_short_labels"]["m4mm"] == "key-M4m"


# --- (C) subscription / apps-gateway users: rolling windows, not a UTC-midnight daily cap -------
def test_payload_rate_limits_reach_the_panel_json_until_they_reset(tmp_path, monkeypatch, capsys):
    """The windows live only in the status-line payload, which the panel never gets: a status
    line render saves them, the panel's --json reads them back, an already-reset window drops."""
    import time
    ct, _ = _load(tmp_path)
    monkeypatch.setenv("COST_TRACKER_NO_SPAWN", "1")
    now = time.time()
    payload = {"rate_limits": {"five_hour": {"used_percentage": 42.0, "resets_at": int(now) + 3600},
                               "seven_day": {"used_percentage": 12.0, "resets_at": int(now) - 60}}}
    ct.save_rate_limits(payload)
    got = ct.read_rate_limits()
    assert got == {"five_hour": {"used_percentage": 42.0, "resets_at": int(now) + 3600}}
    ct.save_rate_limits({"cost": {}})            # a payload without windows keeps the last ones
    assert ct.read_rate_limits() == got
    monkeypatch.setattr(ct, "_current_key_hint", lambda: None)
    monkeypatch.setattr(ct, "collect", lambda *a, **k: {
        "by_key": {}, "by_key_estimated": {}, "by_key_gateway": {}, "key_labels": {},
        "period_days_utc": ["d"], "period": "today", "quarantined": [], "reset_anchored_sessions": [],
        "cap_usd": None, "billed_usd": 3.2, "cloud_usd": 3.2, "local_saved_usd": 0.0, "markup": 1.0,
        "unattributed_usd": 3.2, "connection": "first-party"})
    assert ct.main(["statusline", "--fast", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["rate_limits"] == got
    assert out["statusline_segment"] == "today: $3.20"


def test_estimate_cache_of_the_previous_attribution_rule_is_never_served(tmp_path, monkeypatch):
    """0.31.0 books each desktop record to the key active at ITS time. A cache the <=0.30 rule
    wrote (the whole day on the desktop's CURRENT key) is the wrong answer for the same key, so the
    first render after an upgrade must not serve it (live A/B 2026-12-12: Joyia-Code $61.42 vs the
    gateway's $2.68) — and the old version's own file stays untouched for a side-by-side install."""
    import time
    ct, _ = _load(tmp_path)
    os.makedirs(ct.CONFIG_DIR, exist_ok=True)
    old = os.path.join(ct.CONFIG_DIR, "estimate-cache-v2.json")
    key = ",".join([ct.TODAY]) + f"|{ct.LEDGER_DIR}|{ct.HISTORY_PATH}"
    with open(old, "w") as f:
        json.dump({"key": key, "schema": 2, "at": time.time(), "value": {
            "uncovered_usd": 56.47, "uncovered_by_key": {"k4vA": 56.47}, "uncovered_sessions": [],
            "classifier_usd": 0.0, "classifier_calls": 0, "outside_usd": 0.0, "by_source": {},
            "total_usd": 56.47, "source": "estimated"}}, f)
    before = open(old).read()
    spawned = []
    monkeypatch.setattr(ct, "_spawn_estimate_refresh", lambda: spawned.append(1))
    out = ct.estimate_unseen([ct.TODAY], set(), fast=True)
    assert out["source"] == "pending" and out["uncovered_usd"] == 0.0 and spawned
    assert open(old).read() == before


def test_estimate_cache_that_booked_unlogged_spawns_by_record_time_is_never_served(tmp_path, monkeypatch):
    """0.33.2 leaves the records an unlogged earlier process wrote without a key. The v3 file holds
    them on the key active at record time (live 2026-12-13: Joyia-Code3 $22 estimated, gateway
    $0.00), and the fast path serves whatever file the last version wrote."""
    import time
    ct, _ = _load(tmp_path)
    os.makedirs(ct.CONFIG_DIR, exist_ok=True)
    old = os.path.join(ct.CONFIG_DIR, "estimate-cache-v3.json")
    key = ",".join([ct.TODAY]) + f"|{ct.LEDGER_DIR}|{ct.HISTORY_PATH}"
    with open(old, "w") as f:
        json.dump({"key": key, "schema": 3, "at": time.time(), "value": {
            "uncovered_usd": 22.35, "uncovered_by_key": {"6fWQ": 22.35}, "uncovered_sessions": [],
            "classifier_usd": 0.0, "classifier_calls": 0, "outside_usd": 0.0, "by_source": {},
            "total_usd": 22.35, "source": "estimated"}}, f)
    before = open(old).read()
    spawned = []
    monkeypatch.setattr(ct, "_spawn_estimate_refresh", lambda: spawned.append(1))
    out = ct.estimate_unseen([ct.TODAY], set(), fast=True)
    assert out["source"] == "pending" and out["uncovered_usd"] == 0.0 and spawned
    assert open(old).read() == before
