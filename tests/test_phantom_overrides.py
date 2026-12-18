"""0.38.2: a SET but invalid phantom override fails loudly (review of 0.38.0, 2026-12-17).

A typo'd basis ("sonet") used to fall back to Opus with no message, doubling every saved figure;
an invalid cache share warned and carried on, and for `range` that warning went to the detached
rebuild child's /dev/null. Now every command except the status line render refuses with exit 2
and names the setting, the same rule `key_corrections_override_problem` already follows. The
render keeps drawing (it must never break), at the DEFAULT basis, with the warning on stderr.
"""
import io
import json
from contextlib import redirect_stderr, redirect_stdout

import pytest

from conftest import load_ct

DEFAULT = 0.5 * 0.134   # Sonnet basis x the built-in caching share (0.39.0)


def _ct(tmp_path, monkeypatch, **env):
    ct, _ = load_ct(tmp_path)
    for var in ("COST_TRACKER_PHANTOM_BASIS", "COST_TRACKER_PHANTOM_CACHE"):
        monkeypatch.delenv(var, raising=False)
    for var, val in env.items():
        monkeypatch.setenv(var, val)
    monkeypatch.setattr(ct.sys, "stdin", io.StringIO("{}"))
    return ct


def _run(ct, *argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            rc = ct.main(list(argv))
        except SystemExit as e:
            rc = e.code
    return rc, out.getvalue(), err.getvalue()


COMMANDS = [("report", "--json"), ("range", "--days", "7", "--fast", "--json"),
            ("session-info", "--json", "--session", "nope"), ("keys", "--json")]


@pytest.mark.parametrize("bad", ["sonet", "-1", "0", "opus5", "inf", "nan"])
@pytest.mark.parametrize("argv", COMMANDS, ids=lambda a: a[0])
def test_an_invalid_basis_aborts_every_command_naming_it(tmp_path, monkeypatch, bad, argv):
    ct = _ct(tmp_path, monkeypatch, COST_TRACKER_PHANTOM_BASIS=bad)
    rc, out, err = _run(ct, *argv)
    assert rc == 2 and out == ""
    assert "COST_TRACKER_PHANTOM_BASIS" in err and repr(bad) in err


@pytest.mark.parametrize("bad", ["bogus", "0", "1.5", "-0.2"])
@pytest.mark.parametrize("argv", COMMANDS, ids=lambda a: a[0])
def test_an_invalid_cache_aborts_every_command_naming_it(tmp_path, monkeypatch, bad, argv):
    ct = _ct(tmp_path, monkeypatch, COST_TRACKER_PHANTOM_CACHE=bad)
    rc, out, err = _run(ct, *argv)
    assert rc == 2 and out == ""
    assert "COST_TRACKER_PHANTOM_CACHE" in err and repr(bad) in err


def test_range_refuses_before_it_could_spawn_a_rebuild(tmp_path, monkeypatch):
    ct = _ct(tmp_path, monkeypatch, COST_TRACKER_PHANTOM_CACHE="bogus")
    monkeypatch.delenv("COST_TRACKER_NO_SPAWN", raising=False)
    spawns = []
    monkeypatch.setattr(ct.subprocess, "Popen", lambda argv, **kw: spawns.append(argv))
    assert _run(ct, "range", "--days", "30", "--fast", "--json")[0] == 2
    assert spawns == []


def test_an_invalid_config_value_is_named_by_its_config_key(tmp_path, monkeypatch):
    ct = _ct(tmp_path, monkeypatch)
    ct.write_config({"contract": 1, "phantom": {"basis": "sonet"}})
    rc, _, err = _run(ct, "report", "--json")
    assert rc == 2 and "phantom.basis" in err and "COST_TRACKER_PHANTOM_BASIS" not in err


@pytest.mark.parametrize("env", [{"COST_TRACKER_PHANTOM_BASIS": "sonet"},
                                 {"COST_TRACKER_PHANTOM_CACHE": "bogus"}], ids=["basis", "cache"])
def test_the_status_line_still_renders_at_the_default_and_says_why(tmp_path, monkeypatch, env):
    ct = _ct(tmp_path, monkeypatch, **env)
    rc, out, err = _run(ct, "statusline", "--fast", "--json")
    assert rc == 0
    doc = json.loads(out)
    assert doc["phantom_factor"] == pytest.approx(DEFAULT)      # never Opus on a typo
    assert doc["phantom_basis"] == "Sonnet 5.5, caching assumed"
    assert next(iter(env)) in err


@pytest.mark.parametrize("env", [{}, {"COST_TRACKER_PHANTOM_BASIS": "opus"},
                                 {"COST_TRACKER_PHANTOM_BASIS": "0.3", "COST_TRACKER_PHANTOM_CACHE": "off"},
                                 {"COST_TRACKER_PHANTOM_CACHE": "assumed"}, {"COST_TRACKER_PHANTOM_CACHE": ""},
                                 {"COST_TRACKER_PHANTOM_CACHE": "on"}, {"COST_TRACKER_PHANTOM_CACHE": "default"},
                                 {"COST_TRACKER_PHANTOM_BASIS": "Opus"}, {"COST_TRACKER_PHANTOM_BASIS": " sonnet "},
                                 {"COST_TRACKER_PHANTOM_BASIS": ""}])
def test_valid_or_unset_settings_still_run(tmp_path, monkeypatch, env):
    ct = _ct(tmp_path, monkeypatch, **env)
    rc, _, err = _run(ct, "report", "--json")
    assert rc == 0 and "phantom" not in err.lower()


def test_an_invalid_flag_aborts_naming_the_flag(tmp_path, monkeypatch):
    """--phantom-basis wrote the env var AFTER the check, so a typo there slipped past it."""
    ct = _ct(tmp_path, monkeypatch)
    rc, out, err = _run(ct, "report", "--json", "--phantom-basis", "sonet")
    assert rc == 2 and out == ""
    assert "--phantom-basis" in err and "sonet" in err


def test_a_valid_flag_beats_an_invalid_environment_value(tmp_path, monkeypatch):
    ct = _ct(tmp_path, monkeypatch, COST_TRACKER_PHANTOM_BASIS="sonet")
    rc, out, err = _run(ct, "report", "--json", "--phantom-basis", "opus")
    assert rc == 0 and json.loads(out)["phantom_basis"].startswith("Opus 5.5")


def test_the_flag_help_names_the_real_default(tmp_path, monkeypatch):
    ct = _ct(tmp_path, monkeypatch)
    _, out, _ = _run(ct, "report", "--help")
    assert "sonnet (the default" in " ".join(out.split())


def test_an_invalid_cache_in_the_config_is_named_by_its_config_key(tmp_path, monkeypatch):
    ct = _ct(tmp_path, monkeypatch)
    ct.write_config({"contract": 1, "phantom": {"cache": "bogus"}})
    rc, _, err = _run(ct, "report", "--json")
    assert rc == 2 and "phantom.cache" in err and "COST_TRACKER_PHANTOM_CACHE" not in err


@pytest.mark.parametrize("phantom", ["sonnet", ["opus"], 3])
def test_a_phantom_config_that_is_not_a_table_reads_as_unset(tmp_path, monkeypatch, phantom):
    ct = _ct(tmp_path, monkeypatch)
    ct.write_config({"contract": 1, "phantom": phantom})
    rc, _, err = _run(ct, "report", "--json")
    assert rc == 0 and "Traceback" not in err
