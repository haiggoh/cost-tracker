"""`cost-tracker session-info` — the Cost panel's transcript reader (Task 9).

Drives the REAL CLI as a subprocess with a hermetic environment (own projects,
Cowork, ledger, config roots), because what is under test is the argv the panel
will build plus the transcript derivation behind it — not a function in isolation.
Every fixture is a hand-written JSONL in a tmp dir; the user's real
~/.claude/projects is never read.
"""
import datetime
import json
import os
import pathlib
import subprocess

ROOT = pathlib.Path(__file__).resolve().parent.parent
CT = ROOT / "bin" / "cost-tracker"

SID = "b3506ecc-54ee-4cc7-a79c-f050f3f1c626"
CWD = "/tmp/ct-t9-cwd"

KEYS = ["branch", "ctx_pct", "ctx_tokens", "dir", "effort", "ended_at",
        "lines_added", "lines_removed", "model", "rate_5h_pct", "rate_7d_pct",
        "session_usd", "source", "worktree"]


def _env(tmp_path, cowork=None):
    projects = tmp_path / "projects"
    projects.mkdir(parents=True, exist_ok=True)
    cowork = pathlib.Path(cowork or (tmp_path / "cowork-none"))
    cowork.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update({
        "COST_TRACKER_PROJECTS_DIR": str(projects),
        "BUDGET_TALLY_PROJECTS_DIR": str(projects),
        "COST_TRACKER_COWORK_DIR": str(cowork),
        "COST_TRACKER_CONFIG_DIR": str(tmp_path / "config"),
        "COST_TRACKER_LEDGER_DIR": str(tmp_path / "cost-ledger"),
        "COST_TRACKER_HISTORY": str(tmp_path / "history.log"),
        "COST_TRACKER_SAVINGS_CMD": "/bin/false",
        "COST_TRACKER_TODAY": "2026-12-10",
        "COST_TRACKER_JOYIA_HOME": str(tmp_path / "no-joyia"),
        "COST_TRACKER_NO_SPAWN": "1",
        "COST_TRACKER_NO_MENU": "1",
    })
    for var in ("COST_TRACKER_CAP_USD", "BUDGET_TALLY_CAP_USD",
                "COST_TRACKER_REMEMBER_DIRS", "COST_TRACKER_SG_LOG"):
        env.pop(var, None)
    return env


def _run(env, *args):
    return subprocess.run(["sh", str(CT)] + list(args),
                           capture_output=True, text=True, env=env)


def _write(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        for rec in records:
            f.write(json.dumps(rec) + "\n")
    return path


def _assistant(model, ts, usage, cwd=CWD):
    return {"type": "assistant", "sessionId": SID, "timestamp": ts, "cwd": cwd,
            "gitBranch": "t9", "version": "2.1.332",
            "message": {"model": model, "usage": usage}}


def _api_request(ts, effort):
    return {"type": "api-request", "sessionId": SID, "timestamp": ts,
            "params": {"model": "claude-opus-5-5",
                       "output_config": {"effort": effort}}}


def _cost_state(cost, added, removed, ts):
    return {"type": "cost-state", "sessionId": SID, "startTime": ts,
            "totalCostUSD": cost, "totalLinesAdded": added,
            "totalLinesRemoved": removed}


def _local_hms(iso_z):
    """ended_at's expected value: the UTC ISO instant in LOCAL time, HH:MM:SS."""
    dt = datetime.datetime.fromisoformat(iso_z.replace("Z", "+00:00"))
    return dt.astimezone().strftime("%H:%M:%S")


def test_session_info_from_code_tab_transcript(tmp_path):
    """Full parity payload from a Code-tab-shaped transcript: the NEWEST record of
    each kind wins, not the first, and the exact key set is what the panel reads."""
    env = _env(tmp_path)
    _write(tmp_path / "projects" / "-tmp-ct-t9-cwd" / (SID + ".jsonl"), [
        _assistant("claude-sonnet-5-5", "2026-12-10T09:00:00.000Z",
                   {"input_tokens": 11, "cache_read_input_tokens": 22,
                    "cache_creation_input_tokens": 33, "output_tokens": 4}),
        _cost_state(1.75, 12, 3, 1795771285153),
        _api_request("2026-12-10T09:05:00.000Z", "high"),
        _assistant("claude-opus-5-5", "2026-12-10T12:34:56.789Z",
                   {"input_tokens": 70000, "cache_read_input_tokens": 20000,
                    "cache_creation_input_tokens": 80000, "output_tokens": 9}),
    ])
    r = _run(env, "session-info", "--session", SID, "--json")
    assert r.returncode == 0, r.stdout + r.stderr
    d = json.loads(r.stdout)
    assert sorted(d) == KEYS
    assert d["model"] == "claude-opus-5-5"
    assert d["ctx_tokens"] == 170000
    assert d["ctx_pct"] is None            # no [1m] in the model id
    assert d["effort"] == "high"
    assert d["session_usd"] == 1.75
    assert d["lines_added"] == 12
    assert d["lines_removed"] == 3
    assert d["ended_at"] == _local_hms("2026-12-10T12:34:56.789Z")
    assert d["source"] == "transcript"
    assert d["dir"] == CWD


def test_session_info_missing_fields_are_null(tmp_path):
    """Every field the transcript cannot supply is null — never 0 as a stand-in.
    A non-[1m] model keeps ctx_tokens (missing parts count 0) but drops ctx_pct."""
    env = _env(tmp_path)
    _write(tmp_path / "projects" / "-tmp-ct-t9-cwd" / (SID + ".jsonl"), [
        _assistant("claude-sonnet-5-5", "2026-12-10T09:00:00.000Z",
                   {"input_tokens": 10}),
    ])
    r = _run(env, "session-info", "--session", SID, "--json")
    assert r.returncode == 0, r.stdout + r.stderr
    d = json.loads(r.stdout)
    assert d["ctx_tokens"] == 10
    for key in ("ctx_pct", "rate_5h_pct", "rate_7d_pct", "session_usd",
                "lines_added", "lines_removed", "effort"):
        assert d[key] is None, key


def test_session_info_ctx_pct_for_1m_model(tmp_path):
    env = _env(tmp_path)
    _write(tmp_path / "projects" / "-tmp-ct-t9-cwd" / (SID + ".jsonl"), [
        _assistant("claude-opus-5-5[1m]", "2026-12-10T09:00:00.000Z",
                   {"input_tokens": 100000, "cache_read_input_tokens": 50000,
                    "cache_creation_input_tokens": 100000}),
    ])
    r = _run(env, "session-info", "--session", SID, "--json")
    assert r.returncode == 0, r.stdout + r.stderr
    d = json.loads(r.stdout)
    assert d["ctx_tokens"] == 250000
    assert d["ctx_pct"] == 25.0


def test_session_info_cowork_root(tmp_path):
    """The same id living only under the Cowork host tree still resolves —
    the roots come from budget-tally's transcript_paths(), not a re-implementation."""
    env = _env(tmp_path, cowork=tmp_path / "cowork")
    _write(tmp_path / "cowork" / "x" / ".claude" / "projects" / "p" / (SID + ".jsonl"), [
        _assistant("claude-opus-5-5", "2026-12-10T09:00:00.000Z",
                   {"input_tokens": 5, "cache_read_input_tokens": 5}),
    ])
    r = _run(env, "session-info", "--session", SID, "--json")
    assert r.returncode == 0, r.stdout + r.stderr
    assert json.loads(r.stdout)["model"] == "claude-opus-5-5"


def test_session_info_unknown_session_exits_nonzero(tmp_path):
    env = _env(tmp_path)
    r = _run(env, "session-info", "--session", "no-such-session", "--json")
    assert r.returncode == 1
    assert r.stdout.strip() == ""
    assert "no-such-session" in r.stderr


def test_session_info_help():
    r = _run(dict(os.environ), "session-info", "--help")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "--session" in r.stdout


def test_session_info_text_output_skips_null_fields(tmp_path):
    env = _env(tmp_path)
    _write(tmp_path / "projects" / "-tmp-ct-t9-cwd" / (SID + ".jsonl"), [
        _assistant("claude-opus-5-5", "2026-12-10T09:00:00.000Z",
                   {"input_tokens": 4}),
    ])
    r = _run(env, "session-info", "--session", SID)
    assert r.returncode == 0, r.stdout + r.stderr
    lines = [ln for ln in r.stdout.splitlines() if ln]
    assert "model: claude-opus-5-5" in lines
    assert "source: transcript" in lines
    assert not any(ln.startswith("effort:") or ln.startswith("session_usd:")
                   for ln in lines), lines


def test_session_info_default_picks_newest_matching_cwd(tmp_path):
    """No --session: the newest transcript whose records carry --cwd wins, so a
    newer transcript from another directory is skipped, not merely deprioritised."""
    env = _env(tmp_path)
    older = tmp_path / "projects" / "-tmp-ct-t9-cwd" / (SID + ".jsonl")
    _write(older, [_assistant("claude-opus-5-5", "2026-12-10T09:00:00.000Z",
                              {"input_tokens": 7})])
    other = tmp_path / "projects" / "-tmp-elsewhere" / ("f" * 36 + ".jsonl")
    _write(other, [_assistant("claude-sonnet-5-5", "2026-12-10T13:00:00.000Z",
                              {"input_tokens": 7}, cwd="/tmp/elsewhere")])
    import time
    os.utime(older, (time.time() - 100, time.time() - 100))
    os.utime(other, (time.time(), time.time()))
    r = _run(env, "session-info", "--cwd", CWD, "--json")
    assert r.returncode == 0, r.stdout + r.stderr
    d = json.loads(r.stdout)
    assert d["model"] == "claude-opus-5-5"
    assert d["dir"] == CWD


def test_session_info_no_cwd_match_exits_nonzero(tmp_path):
    """A transcript in another directory is not a fallback: resolving by cwd misses
    and exits, rather than silently reporting somebody else's session."""
    env = _env(tmp_path)
    _write(tmp_path / "projects" / "-tmp-elsewhere" / (SID + ".jsonl"),
           [_assistant("claude-opus-5-5", "2026-12-10T09:00:00.000Z",
                       {"input_tokens": 7}, cwd="/tmp/elsewhere")])
    r = _run(env, "session-info", "--cwd", "/tmp/ct-t9-cwd", "--json")
    assert r.returncode == 1
    assert r.stdout.strip() == ""
    assert "no transcript" in r.stderr

def test_the_newest_cost_state_and_effort_win(tmp_path):
    """Deferred minor (M5 R3): with one record of each kind, 'newest wins' was untested —
    reading the FIRST cost-state / api-request would have stayed green."""
    env = _env(tmp_path)
    _write(tmp_path / "projects" / "-tmp-ct-t9-cwd" / (SID + ".jsonl"), [
        _cost_state(0.10, 1, 1, 1795771200000),
        _api_request("2026-12-10T09:00:00.000Z", "low"),
        _assistant("claude-opus-5-5", "2026-12-10T09:01:00.000Z", {"input_tokens": 5}),
        _cost_state(1.75, 12, 3, 1795771285153),
        _api_request("2026-12-10T09:05:00.000Z", "high"),
    ])
    r = _run(env, "session-info", "--session", SID, "--json")
    assert r.returncode == 0, r.stdout + r.stderr
    d = json.loads(r.stdout)
    assert (d["session_usd"], d["lines_added"], d["effort"]) == (1.75, 12, "high")
