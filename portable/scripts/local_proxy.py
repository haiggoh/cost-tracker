#!/usr/bin/env python3
"""Local-proxy descriptor reader: is this loopback base URL really a free lane, or a proxy to a paid gateway?

A loopback proxy (e.g. a broker that forwards paid traffic) may publish
${XDG_STATE_HOME:-~/.local/state}/llm-proxies/<port>.json, schema 1:
  {"schema": 1, "name", "port", "pid", "proc_start", "upstream": {"base_url"},
   "credential": {"kind": "keyswitch", "profile"} | {"kind": "hint", "hint"} | {"kind": "unknown"},
   "free_models": [...]}
It never holds a key value. resolve() returns it only while the proxy that wrote it is alive (pid alive AND
the same process start time, so a reused pid does not count); otherwise None, which keeps today's behaviour.

Usage: local_proxy.py <base_url>   print the live descriptor for that URL as JSON (exit 1 when none)
Env: COST_TRACKER_PROXY_DIR  read descriptors here instead (set but empty or not a directory: exit 2)
     XDG_STATE_HOME          default root of llm-proxies/
"""
import json
import os
import pathlib
import subprocess
import sys
from urllib.parse import urlparse

LOOPBACK = ("localhost", "127.0.0.1", "::1")


def _dir(env):
    if "COST_TRACKER_PROXY_DIR" in env:  # an explicit override that is set but invalid aborts, never falls through
        raw = env["COST_TRACKER_PROXY_DIR"]
        if not raw.strip() or not pathlib.Path(raw).expanduser().is_dir():
            raise ValueError(f"COST_TRACKER_PROXY_DIR={raw!r} is not a directory")
        return pathlib.Path(raw).expanduser()
    return pathlib.Path(env.get("XDG_STATE_HOME") or (pathlib.Path.home() / ".local/state")) / "llm-proxies"


def _proc_start(pid):
    """`LC_ALL=C ps -o lstart=` with whitespace runs as "_" — the writer's recipe, byte for byte.
    None for a zombie: it answers kill(0) and keeps its start time, but forwards nothing."""
    try:
        out = subprocess.run(["ps", "-o", "stat=,lstart=", "-p", str(pid)], capture_output=True, text=True,
                             timeout=5, env={**os.environ, "LC_ALL": "C"}).stdout.split()
    except (OSError, subprocess.SubprocessError):
        return None
    if len(out) < 2 or out[0].startswith("Z"):
        return None
    return "_".join(out[1:])


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # exists, another user's
        return True
    except (OSError, OverflowError):
        return False
    return True


def resolve(base_url, env=None):
    """The live descriptor for a loopback base URL, else None. Raises ValueError for a bad override only."""
    env = os.environ if env is None else env
    try:
        u = urlparse(base_url or "")
        host, port = (u.hostname or "").lower(), u.port
    except ValueError:
        return None
    if host not in LOOPBACK or not port:
        return None  # not a local proxy: never touch the disk
    f = _dir(env) / f"{port}.json"
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict) or d.get("schema") != 1 or d.get("port") != port:
        return None
    pid = d.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or not _alive(pid):
        return None
    if not d.get("proc_start") or _proc_start(pid) != d.get("proc_start"):
        return None  # a reused pid: the proxy that wrote this is gone
    if not isinstance(d.get("upstream"), dict) or not upstream_host(d):
        return None
    return d


def upstream_host(desc):
    """The paid upstream's host; "" unless it is an http(s) URL to a NON-loopback host."""
    try:
        u = urlparse(str(desc["upstream"].get("base_url") or ""))
        host = (u.hostname or "").lower()
    except (ValueError, AttributeError, KeyError, TypeError):
        return ""
    return host if u.scheme in ("http", "https") and host and host not in LOOPBACK else ""


def is_free_model(desc, model):
    fm = desc.get("free_models")
    return isinstance(fm, list) and isinstance(model, str) and model in fm


def main(argv):
    if argv in (["-h"], ["--help"]):
        print((__doc__ or "").strip())
        return 0
    if len(argv) != 1 or argv[0].startswith("-"):
        print("usage: local_proxy.py <base_url>  (--help for details)", file=sys.stderr)
        return 2
    try:
        d = resolve(argv[0])
    except ValueError as exc:
        print(f"local_proxy: {exc}", file=sys.stderr)
        return 2
    if d is None:
        return 1
    print(json.dumps(d, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
