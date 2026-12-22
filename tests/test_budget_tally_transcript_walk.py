"""2026-12-22: transcript_paths() globbed PROJECTS/**/*.jsonl, which scans every directory about three
times. On a machine whose directory metadata is cold (60+ concurrent sessions evict it) that was 10.5 s of a
19.3 s SessionStart hook run (cProfile: 4561 posix.scandir calls over 1479 dirs), against a 10 s hook cap.
The default is now ONE os.scandir pass; the glob stays as an opt-in (`mode="glob"`, `--glob-paths`,
BUDGET_TALLY_TRANSCRIPT_WALK=glob). glob.glob is the ORACLE for the semantics: same set, dot-dirs and
dot-files skipped, symlinked dirs followed."""
import glob
import importlib.machinery
import importlib.util
import os
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "bin" / "budget-tally.py"


def _load_bt(tmp_path, monkeypatch, name="bt_walk_under_test"):
    monkeypatch.setenv("BUDGET_TALLY_PROJECTS_DIR", str(tmp_path / "projects"))
    monkeypatch.setenv("BUDGET_TALLY_LEDGER_DIR", str(tmp_path / "ledger"))
    monkeypatch.setenv("BUDGET_TALLY_TODAY", "2026-12-22")
    monkeypatch.setenv("COST_TRACKER_HISTORY", str(tmp_path / "history.log"))
    monkeypatch.setenv("COST_TRACKER_COWORK_DIR", str(tmp_path / "no-cowork"))
    monkeypatch.delenv("BUDGET_TALLY_TRANSCRIPT_WALK", raising=False)
    (tmp_path / "no-cowork").mkdir(exist_ok=True)
    loader = importlib.machinery.SourceFileLoader(name, str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = mod
    loader.exec_module(mod)
    return mod


def _touch(p):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{}\n")
    return p


def _tree(tmp_path):
    p = tmp_path / "projects"
    for rel in ("p1/a.jsonl", "p1/sub/b.jsonl", "p1/sub/deeper/c.jsonl", "p2/d.jsonl", "p4/audit.jsonl",
                ".hidden/e.jsonl", "p3/.f.jsonl", "p2/notes.txt", "p2/readme.jsonl.bak"):
        _touch(p / rel)
    os.symlink(p / "p2", p / "link-to-p2")                 # a symlinked directory
    return p


def test_walk_returns_exactly_the_set_glob_returns(tmp_path, monkeypatch):
    bt = _load_bt(tmp_path, monkeypatch)
    p = _tree(tmp_path)
    want = set(glob.glob(os.path.join(str(p), "**", "*.jsonl"), recursive=True))
    assert len(want) >= 6, want                              # the fixture really has several files
    assert any("link-to-p2" in w for w in want)              # glob follows the symlinked dir...
    assert not any(".hidden" in w or ".f.jsonl" in w for w in want)   # ...and skips dot dirs / dot files
    got = set(bt.transcript_paths(mode="walk"))
    assert got == want, (sorted(got ^ want))
    assert set(bt.transcript_paths(mode="glob")) == want


def test_walk_is_the_default_and_glob_is_opt_in(tmp_path, monkeypatch):
    bt = _load_bt(tmp_path, monkeypatch)
    _tree(tmp_path)
    real = glob.glob
    seen = []

    def spy(pattern, *a, **k):
        seen.append(pattern)
        return real(pattern, *a, **k)
    monkeypatch.setattr(bt.glob, "glob", spy)
    bt._clear_scan_memos()
    default = bt.transcript_paths()
    assert not [x for x in seen if x.startswith(str(tmp_path / "projects")) and "**" in x], seen    # default never globs the projects tree
    bt._clear_scan_memos()
    opted = bt.transcript_paths(mode="glob")
    assert [x for x in seen if x.startswith(str(tmp_path / "projects")) and "**" in x], seen        # the opt-in does
    assert set(default) == set(opted)


def test_walk_scans_each_directory_once_glob_scans_it_several_times(tmp_path, monkeypatch):
    bt = _load_bt(tmp_path, monkeypatch)
    _tree(tmp_path)
    n_dirs = sum(1 for _r, _d, _f in os.walk(str(tmp_path / "projects"), followlinks=True))
    real = os.scandir
    counts = {"n": 0}

    def counting(*a, **k):
        counts["n"] += 1
        return real(*a, **k)
    monkeypatch.setattr(os, "scandir", counting)
    bt._clear_scan_memos()
    bt.transcript_paths(mode="walk")
    walk_calls = counts["n"]
    counts["n"] = 0
    bt._clear_scan_memos()
    bt.transcript_paths(mode="glob")
    glob_calls = counts["n"]
    assert walk_calls <= n_dirs, (walk_calls, n_dirs)
    assert glob_calls > walk_calls, (glob_calls, walk_calls)


def test_the_two_modes_do_not_share_a_memo(tmp_path, monkeypatch):
    bt = _load_bt(tmp_path, monkeypatch)
    p = _tree(tmp_path)
    bt._clear_scan_memos()
    first = set(bt.transcript_paths(mode="walk"))
    _touch(p / "p1" / "late.jsonl")                          # appears after the walk was memoized
    assert set(bt.transcript_paths(mode="glob")) == first | {str(p / "p1" / "late.jsonl")}
    assert set(bt.transcript_paths(mode="walk")) == first    # the walk memo is its own


def test_env_selects_the_mode_and_an_invalid_value_fails_loudly(tmp_path, monkeypatch):
    bt = _load_bt(tmp_path, monkeypatch)
    _tree(tmp_path)
    monkeypatch.setenv("BUDGET_TALLY_TRANSCRIPT_WALK", "glob")
    real = glob.glob
    seen = []
    monkeypatch.setattr(bt.glob, "glob", lambda pat, *a, **k: (seen.append(pat), real(pat, *a, **k))[1])
    bt._clear_scan_memos()
    bt.transcript_paths()
    assert [x for x in seen if x.startswith(str(tmp_path / "projects")) and "**" in x], seen
    monkeypatch.setenv("BUDGET_TALLY_TRANSCRIPT_WALK", "bogus")
    bt._clear_scan_memos()
    with pytest.raises(ValueError, match="BUDGET_TALLY_TRANSCRIPT_WALK"):
        bt.transcript_paths()
    with pytest.raises(ValueError, match="mode"):
        bt.transcript_paths(mode="nonsense")


def test_a_symlink_cycle_terminates(tmp_path, monkeypatch):
    bt = _load_bt(tmp_path, monkeypatch)
    p = tmp_path / "projects"
    _touch(p / "p6" / "only.jsonl")
    os.symlink(p / "p6", p / "p6" / "loop")                  # p6/loop -> p6 (glob itself cannot be the oracle here)
    bt._clear_scan_memos()
    got = bt.transcript_paths(mode="walk")
    assert got == [str(p / "p6" / "only.jsonl")], got          # exactly once: the loop link is not followed


def test_a_missing_projects_dir_is_empty_not_an_error(tmp_path, monkeypatch):
    bt = _load_bt(tmp_path, monkeypatch)
    bt._clear_scan_memos()
    assert bt.transcript_paths(mode="walk") == []


def test_cli_accepts_glob_paths_and_help_documents_it():
    out = subprocess.run([sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and "--glob-paths" in out.stdout and "BUDGET_TALLY_TRANSCRIPT_WALK" in out.stdout
    bad = subprocess.run([sys.executable, str(SCRIPT), "--glob-pathz"], capture_output=True, text=True, timeout=60)
    assert bad.returncode == 2 and "unrecognised option" in bad.stderr


def test_cli_flag_really_switches_the_listing_to_glob(tmp_path, monkeypatch):
    """Run the script as __main__ (the real CLI path) and observe which listing it used."""
    import runpy
    _load_bt(tmp_path, monkeypatch)                           # sets the BUDGET_TALLY_* env for the run
    (tmp_path / "ledger").mkdir(exist_ok=True)
    _tree(tmp_path)
    real = glob.glob
    seen = []
    monkeypatch.setattr(glob, "glob", lambda pat, *a, **k: (seen.append(pat), real(pat, *a, **k))[1])
    root = str(tmp_path / "projects")

    def used_glob(argv):
        seen.clear()
        monkeypatch.setattr(sys, "argv", ["budget-tally.py", *argv])
        try:
            runpy.run_path(str(SCRIPT), run_name="__main__")
        except SystemExit:
            pass
        return any(x.startswith(root) and "**" in x for x in seen)
    # The Stop-hook --check path prices the ledger and the current session only — it NEVER
    # lists the transcript tree (measured 2026-12-22: neither glob nor scandir touches the
    # projects root under --check, either flag state), so the listing mode is observable only
    # on the SessionStart path. Asserting the flag through --check asserted a vacuous False.
    assert used_glob([]) is False                             # default: the single-pass walk
    assert used_glob(["--glob-paths"]) is True                # the flag: the original glob
    assert used_glob(["--check"]) is False                    # the stop hook prices the ledger, never lists
