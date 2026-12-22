"""0.40.0: the SessionStart hook's persistent scan cache (directory listings keyed by mtime, per-
transcript partial results up to a byte offset). Each phase loads a FRESH module, as a new hook
process would, and compares every figure the tally derives from transcripts against the plain
read (cache off) — cold, after appends (a partial last line completed, a new file in an old
directory), and after an in-place rewrite that keeps the inode and grows the file. The warm phase
also pins the point of the cache: an unchanged file is never opened, an unchanged dir never listed."""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import sys
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parent.parent
# the real UTC day: the hook pre-filters transcripts by mtime, so the fixture must be "today"
DAY = datetime.now(timezone.utc).date().isoformat()
PREV = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
_N = [0]


def _load(tmp_path, monkeypatch, cached):
    monkeypatch.setenv("BUDGET_TALLY_PROJECTS_DIR", str(tmp_path / "projects"))
    monkeypatch.setenv("BUDGET_TALLY_LEDGER_DIR", str(tmp_path / "ledger"))
    monkeypatch.setenv("BUDGET_TALLY_TODAY", DAY)
    monkeypatch.setenv("COST_TRACKER_HISTORY", str(tmp_path / "history.log"))
    monkeypatch.setenv("COST_TRACKER_COWORK_DIR", str(tmp_path / "no-cowork"))
    monkeypatch.setenv("BUDGET_TALLY_SCAN_CACHE", str(tmp_path / "scan-cache.json"))
    (tmp_path / "no-cowork").mkdir(exist_ok=True)
    _N[0] += 1
    name = "bt_scan_cache_%d" % _N[0]
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / "bin" / "budget-tally.py"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = mod
    loader.exec_module(mod)
    if cached:
        mod.scan_cache_load()
    return mod


def _asst(t, mid, inp, model="claude-opus-5", tools=(), day=DAY):
    content = [{"type": "tool_use", "id": tid, "name": name} for tid, name in tools]
    return {"type": "assistant", "timestamp": "%sT%sZ" % (day, t),
            "message": {"id": mid, "model": model, "content": content,
                        "usage": {"input_tokens": inp, "output_tokens": 3,
                                  "cache_read_input_tokens": 100,
                                  "cache_creation_input_tokens": 50}}}


def _line(r):
    return json.dumps(r) + "\n"


def _fixture(tmp_path):
    p = tmp_path / "projects"
    (p / "proj" / "s1" / "subagents").mkdir(parents=True)
    (p / "other").mkdir()
    s1 = p / "proj" / "s1.jsonl"
    s1.write_text(
        _line({"type": "user", "entrypoint": "claude-desktop-3p", "permissionMode": "auto",
               "timestamp": DAY + "T01:00:00Z", "message": {"content": [{"type": "text", "text": "hi"}]}})
        + _line(_asst("01:00:01", "msg_bdrk_1", 1000, tools=[("tu1", "Bash"), ("tu2", "Read")]))
        + _line(_asst("01:00:02", "msg_bdrk_1", 1000, tools=[("tu1", "Bash")]))        # same response
        + _line(_asst("23:59:00", "msg_bdrk_0", 7, day=PREV))
        + '{"type": "assistant", "timestamp": "' + DAY + 'T02:00:00Z", "mess')        # partial line
    (p / "proj" / "s1" / "subagents" / "agent-x.jsonl").write_text(
        _line(_asst("03:00:00", "msg_bdrk_sub", 40, tools=[("tu9", "Edit")])))
    (p / "other" / "s2.jsonl").write_text(
        _line({"type": "user", "entrypoint": "cli", "message": {"content": "do it"}})
        + _line({"type": "system", "sessionId": "s2", "continuedInSessionId": "s1"})
        + _line(_asst("04:00:00", "chatcmpl-local", 99999)))
    # Cowork: the cached walk + _COWORK_RE must list exactly what glob's
    # `**/.claude/projects/**/*.jsonl` lists (minus audit.jsonl).
    cw = tmp_path / "no-cowork"
    for rel in ("vm1/.claude/projects/x/a.jsonl",                  # yes
                "vm1/.claude/projects/audit.jsonl",                # name excluded
                "vm1/.claude/other/b.jsonl",                       # not under projects
                ".hidden/.claude/projects/c.jsonl",                # dot dir inside **
                "vm2/sub/.claude/projects/p/.dot/d.jsonl",         # dot dir after projects
                "vm2/.claude/projects/e.jsonl",                    # yes
                "vm2/.claude/projects/p/.claude/projects/f.jsonl",  # nested: glob says no
                "vm3/.claude/projects/.g.jsonl"):                  # dot file
        f = cw / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(_line(_asst("10:00:00", "msg_bdrk_cw_" + f.stem, 3)))
    return p


def _figures(mod):
    paths = sorted(mod.transcript_paths())
    usage, unknown = mod.tally(paths)
    return {
        "paths": paths,
        "usd": round(mod._price(usage)[0], 9),
        "usage": {m: dict(v) for m, v in usage.items()},
        "unknown": sorted(unknown),
        "cls": mod.classifier_calls(paths),
        "cls_prev": mod.classifier_calls(paths, day=PREV),
        "surface": [mod.surface_of(x) for x in paths],
        "prompt": [mod._first_user_prompt(x) for x in paths],
        "pairs": sorted(mod._find_continued_in_pairs({"s1", "s2"})),
    }


def _phase(tmp_path, monkeypatch):
    plain = _figures(_load(tmp_path, monkeypatch, cached=False))
    mod = _load(tmp_path, monkeypatch, cached=True)
    got = _figures(mod)
    mod.scan_cache_save()
    assert got == plain
    return plain, mod


def test_cached_figures_equal_plain_read_across_runs(tmp_path, monkeypatch):
    p = _fixture(tmp_path)
    plain, _ = _phase(tmp_path, monkeypatch)                       # cold
    assert plain["pairs"] == [("s2", "s1")] and plain["cls"][0] == 1 and plain["usd"] > 0
    assert plain["surface"][plain["paths"].index(str(p / "proj" / "s1.jsonl"))] == "desktop"
    cw = sorted(os.path.relpath(x, tmp_path / "no-cowork") for x in plain["paths"] if "no-cowork" in x)
    assert cw == ["vm1/.claude/projects/x/a.jsonl", "vm2/.claude/projects/e.jsonl"]
    s1 = p / "proj" / "s1.jsonl"
    with open(s1, "a") as f:                                         # appends
        f.write('sage": {"id": "msg_bdrk_2", "model": "claude-opus-5", "usage": {"input_tokens": 5}}}\n')
        f.write(_line(_asst("05:00:00", "msg_bdrk_3", 300, tools=[("tu3", "Write"), ("tu1", "Bash")])))
    (p / "other" / "s3.jsonl").write_text(_line(_asst("06:00:00", "msg_bdrk_4", 11)))
    before = plain
    plain, _ = _phase(tmp_path, monkeypatch)
    assert plain["usd"] > before["usd"] and len(plain["paths"]) == len(before["paths"]) + 1
    old = s1.stat()                                                  # in-place rewrite, same inode
    s1.write_text(_line(_asst("07:00:00", "msg_bdrk_9", 1)) * 40)
    assert s1.stat().st_ino == old.st_ino and s1.stat().st_size > old.st_size
    _phase(tmp_path, monkeypatch)
    (p / "other" / "s2.jsonl").write_text(_line(_asst("08:00:00", "msg_bdrk_t", 2)))  # truncated
    _phase(tmp_path, monkeypatch)


def test_warm_run_opens_no_unchanged_file_and_lists_no_unchanged_dir(tmp_path, monkeypatch):
    p = _fixture(tmp_path)
    _phase(tmp_path, monkeypatch)
    with open(p / "other" / "s2.jsonl", "a") as f:
        f.write(_line(_asst("09:00:00", "msg_bdrk_5", 8)))
    mod = _load(tmp_path, monkeypatch, cached=True)
    opened, listed = [], []
    real_open, real_scandir = open, os.scandir
    monkeypatch.setattr(mod, "open", lambda f, *a, **k: (opened.append(str(f)), real_open(f, *a, **k))[1],
                        raising=False)
    monkeypatch.setattr(mod.os, "scandir", lambda d: (listed.append(str(d)), real_scandir(d))[1])
    _figures(mod)
    monkeypatch.undo()
    assert [x for x in opened if x.endswith(".jsonl")] == [str(p / "other" / "s2.jsonl")]
    # every line is complete, so the resume point is the file's end: a mis-advanced offset would
    # still give the right totals (the tail check forces a full re-read) but re-read every run
    s2 = str(p / "other" / "s2.jsonl")
    assert mod._SCAN_CACHE["files"][s2]["off"] == os.path.getsize(s2)
    # an appended file changes no directory's mtime (the Cowork root is glob-listed, uncached)
    assert [d for d in listed if d.startswith(str(p))] == []


def test_scan_cache_off_and_bad_path(tmp_path, monkeypatch):
    mod = _load(tmp_path, monkeypatch, cached=False)
    monkeypatch.setenv("BUDGET_TALLY_SCAN_CACHE", "off")
    assert mod._scan_cache_path() is None
    monkeypatch.setenv("BUDGET_TALLY_SCAN_CACHE", str(tmp_path / "missing" / "c.json"))
    try:
        mod._scan_cache_path()
    except ValueError as e:
        assert "missing" in str(e)
    else:
        raise AssertionError("a set path in a missing dir must raise")


def test_registry_memo_rereads_only_changed_files(tmp_path, monkeypatch):
    mod = _load(tmp_path, monkeypatch, cached=False)
    ki = mod._load_key_identity()
    reg = tmp_path / "sessions"
    reg.mkdir()
    monkeypatch.setenv("COST_TRACKER_SESSIONS_DIR", str(reg))
    (reg / "1.json").write_text(json.dumps({"sessionId": "a", "startedAt": 1000, "entrypoint": "cli"}))
    (reg / "2.json").write_text("not json")
    (reg / "3.json").write_text(json.dumps({"sessionId": "c", "startedAt": 3000}))
    monkeypatch.setattr(ki, "REGISTRY_MEMO", {})
    first = ki._live_process_starts(None)
    reads = []
    real = pathlib.Path.read_text
    monkeypatch.setattr(pathlib.Path, "read_text", lambda self, *a, **k: (reads.append(self.name), real(self, *a, **k))[1])
    assert ki._live_process_starts(None) == first == [(1.0, "a", "cli"), (3.0, "c", "")]
    assert reads == ["2.json"]           # an unparseable file is never memoised: re-read, still skipped
    (reg / "3.json").write_text(json.dumps({"sessionId": "c", "startedAt": 4000, "entrypoint": "x"}))
    (reg / "1.json").unlink()
    reads.clear()
    assert ki._live_process_starts(None) == [(4.0, "c", "x")]
    assert sorted(reads) == ["2.json", "3.json"] and str(reg / "1.json") not in ki.REGISTRY_MEMO


def test_cli_hook_run_prints_the_same_line_cached_and_uncached(tmp_path, monkeypatch):
    """The seam: the real __main__ loads the cache, runs, and saves it; three runs (cold, warm,
    off) print the same line and the warm one reuses what the cold one saved."""
    import runpy
    _fixture(tmp_path)
    _load(tmp_path, monkeypatch, cached=False)           # env only
    (tmp_path / "ledger").mkdir()
    monkeypatch.setenv("COST_TRACKER_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("BUDGET_TALLY_CAP_USD", "40")
    script = str(ROOT / "bin" / "budget-tally.py")
    cache = tmp_path / "scan-cache.json"

    def run(setting, capsys=None):
        monkeypatch.setenv("BUDGET_TALLY_SCAN_CACHE", setting)
        monkeypatch.setattr(sys, "argv", ["budget-tally.py"])
        import io
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            runpy.run_path(script, run_name="__main__")
        return buf.getvalue()
    cold = run(str(cache))
    saved = json.loads(cache.read_text())
    assert any(k.endswith("s1.jsonl") for k in saved["files"]) and saved["dirs"]
    warm = run(str(cache))
    off = run("off")
    assert cold == warm == off and "budget-tally:" in cold
