"""A loopback ANTHROPIC_BASE_URL is not always a free lane: a local PROXY (e.g. a broker) may forward
to a paid gateway. Such a proxy publishes ${XDG_STATE_HOME:-~/.local/state}/llm-proxies/<port>.json
(schema 1); local_proxy.resolve() reads it, and only while the proxy that wrote it is still alive."""
import importlib.util
import json
import os
import pathlib
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent


def load_lp():
    spec = importlib.util.spec_from_file_location("local_proxy", ROOT / "bin" / "local_proxy.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def own_start():
    out = subprocess.run(["ps", "-o", "lstart=", "-p", str(os.getpid())], capture_output=True, text=True,
                         env={**os.environ, "LC_ALL": "C"}).stdout
    return "_".join(out.split())


def write_desc(d, port=4135, **over):
    desc = {"schema": 1, "name": "test proxy", "port": port, "pid": os.getpid(), "proc_start": own_start(),
            "upstream": {"base_url": "https://gw.example.invalid/v1"},
            "credential": {"kind": "keyswitch", "profile": "desktop"},
            "free_models": ["claude-free-abc"]}
    desc.update(over)
    (d / f"{port}.json").write_text(json.dumps(desc))
    return desc


@pytest.fixture
def env(tmp_path):
    return {"COST_TRACKER_PROXY_DIR": str(tmp_path)}


def test_a_live_descriptor_resolves_to_its_upstream(tmp_path, env):
    lp = load_lp()
    write_desc(tmp_path)
    d = lp.resolve("http://127.0.0.1:4135", env)
    assert d is not None
    assert lp.upstream_host(d) == "gw.example.invalid"
    assert d["credential"] == {"kind": "keyswitch", "profile": "desktop"}
    assert lp.is_free_model(d, "claude-free-abc") and not lp.is_free_model(d, "claude-opus-5-5")


def test_localhost_spelling_resolves_too(tmp_path, env):
    write_desc(tmp_path)
    assert load_lp().resolve("http://localhost:4135/", env) is not None


def test_no_descriptor_is_none(tmp_path, env):
    assert load_lp().resolve("http://127.0.0.1:4135", env) is None


@pytest.mark.parametrize("over", [{"schema": 2}, {"port": 9999}, {"pid": 2 ** 22 + 7}, {"proc_start": "Mon_Jan_1_00:00:00_2001"}])
def test_wrong_schema_port_dead_pid_or_reused_pid_is_none(tmp_path, env, over):
    write_desc(tmp_path, **over)
    assert load_lp().resolve("http://127.0.0.1:4135", env) is None


@pytest.mark.parametrize("payload", ["null", "[]", "{not json", '{"schema": 1}'])
def test_a_malformed_descriptor_is_none_never_a_crash(tmp_path, env, payload):
    (tmp_path / "4135.json").write_text(payload)
    assert load_lp().resolve("http://127.0.0.1:4135", env) is None


def test_a_non_loopback_url_never_touches_disk(tmp_path):
    lp = load_lp()
    env = {"COST_TRACKER_PROXY_DIR": str(tmp_path / "does-not-exist")}  # would raise if read
    assert lp.resolve("https://gw.example.invalid", env) is None
    assert lp.resolve("", env) is None
    assert lp.resolve("http://127.0.0.1", env) is None  # no port: nothing to look up


def test_proxy_dir_override_set_but_invalid_raises(tmp_path):
    lp = load_lp()
    for bad in (str(tmp_path / "missing"), ""):
        with pytest.raises(ValueError, match="COST_TRACKER_PROXY_DIR"):
            lp.resolve("http://127.0.0.1:4135", {"COST_TRACKER_PROXY_DIR": bad})


def test_default_dir_is_xdg_state(tmp_path):
    (tmp_path / "llm-proxies").mkdir()
    write_desc(tmp_path / "llm-proxies")
    assert load_lp().resolve("http://127.0.0.1:4135", {"XDG_STATE_HOME": str(tmp_path)}) is not None


# --- M2 QC (out-of-family review, 2026-12-28) -----------------------------------------------------

@pytest.mark.parametrize("up", ["http://127.0.0.1:9", "http://localhost:8000/v1", "file:///etc/passwd", "gw.example.invalid"])
def test_a_loopback_or_non_http_upstream_is_rejected(tmp_path, env, up):
    write_desc(tmp_path, upstream={"base_url": up})
    assert load_lp().resolve("http://127.0.0.1:4135", env) is None


def test_a_zombie_proxy_is_not_alive(tmp_path, env, monkeypatch):
    lp = load_lp()
    write_desc(tmp_path)
    real = lp.subprocess.run

    def fake(argv, **kw):
        r = real(argv, **kw)
        if "stat=" in " ".join(argv):
            r.stdout = "Z" + r.stdout.lstrip()[1:] if r.stdout.strip() else r.stdout
        return r
    monkeypatch.setattr(lp.subprocess, "run", fake)
    assert lp.resolve("http://127.0.0.1:4135", env) is None


def test_another_users_live_proxy_counts_as_alive(tmp_path, env, monkeypatch):
    lp = load_lp()
    write_desc(tmp_path)

    def eperm(pid, sig):
        raise PermissionError
    monkeypatch.setattr(lp.os, "kill", eperm)
    assert lp.resolve("http://127.0.0.1:4135", env) is not None


def test_a_query_or_fragment_does_not_change_the_port(tmp_path, env):
    write_desc(tmp_path)
    assert load_lp().resolve("http://127.0.0.1:4135/v1?x=1#f", env) is not None
