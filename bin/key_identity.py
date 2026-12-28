#!/usr/bin/env python3
"""Key identity for per-key budgets: the last-4 hint ONLY, plus read-only probes
that pair each app's live config with the gateway base URL it actually uses.

Rules (spec 2026-11-24):
- A key's identity is its last 4 chars (the gateway's own refusal format
  `sk-...xxxx`). No full key value is ever read into memory beyond the last-4
  slice, printed, logged or stored. On ~/.<gateway>/<gateway>.db only
  `substr(key,-4)` is ever selected.
- A key counts toward a GATEWAY budget only when paired with that gateway's
  base URL in the probed config. Pair by URL, never by key shape (gotcha seen
  2026-11-24: a gateway key sitting under ai.openai.api_key next to
  api.openai.com is NOT a gateway key for that app).
- Probing is read-only and best-effort: an unprobeable app yields None, and
  its spend is `unattributed` — never guessed.

Run `key_identity.py --help`.
"""
import argparse
import json
import os
import pathlib
import re
import sqlite3
import sys
from datetime import datetime, timezone
from urllib.parse import urlparse

HERE = os.path.dirname(os.path.realpath(__file__))

_CC = None


def _cc():
    """bin/cost_connection.py loaded once by path (same loader shape as
    cost-tracker._connection). The hint helpers (HINT_RE, hint_of, ...) and the
    host lists live THERE as the single home; this module aliases them so the
    key format cannot drift between the two."""
    global _CC
    if _CC is None:
        import importlib.util
        from importlib.machinery import SourceFileLoader
        path = os.path.join(HERE, "cost_connection.py")
        loader = SourceFileLoader("cost_connection_for_key_identity", path)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        if spec is None or spec.loader is None:
            raise ImportError("cannot load cost_connection.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[loader.name] = mod
        loader.exec_module(mod)
        _CC = mod
    return _CC


HINT_RE = _cc().HINT_RE
DISPLAY_PREFIX = _cc().DISPLAY_PREFIX
hint_of = _cc().hint_of
hint_display = _cc().hint_display
hint_from_display = _cc().hint_from_display


def _connection_hosts():
    return _cc()


# Well-known DIRECT-provider API hosts. Excluded even if a user maps one into
# host_map: a key paired with one of these is never a gateway key (the
# 2026-11-24 gotcha — pair by the gateway's URL, and never let a direct API
# host be classified as a gateway by config accident).
FIRST_PARTY_API_HOSTS = ("api.openai.com",)


def _host(url):
    try:
        return (urlparse(url or "").hostname or "").lower()
    except ValueError:
        return ""


def known_gateway_hosts(env=None, config_dir=None):
    """ALLOWLIST of gateway hosts: provider-registry hosts (config/providers.json,
    override COST_TRACKER_PROVIDERS), cap.json connection.host_map keys, and the
    hosts in the cached gateway price tables (proxy-prices.json). A host is a
    gateway ONLY if it is in this set — never by shape (the 2026-11-24 gotcha:
    a gateway key under api.openai.com must not be tagged)."""
    env = os.environ if env is None else env
    if config_dir is None:
        config_dir = env.get("COST_TRACKER_CONFIG_DIR") or os.path.expanduser(
            "~/.claude/cost-tracker")
    hosts = set()
    reg = env.get("COST_TRACKER_PROVIDERS") or os.path.join(
        os.path.dirname(HERE), "config", "providers.json")
    try:
        with open(reg) as f:
            doc = json.load(f)
        providers = doc.get("providers") if isinstance(doc, dict) else None
        if isinstance(providers, dict):
            for p in providers.values():
                if isinstance(p, dict):
                    hosts.update(h for h in (p.get("hosts") or [])
                                 if isinstance(h, str))
    except (OSError, ValueError, AttributeError):
        pass
    try:
        with open(os.path.join(config_dir, "cap.json")) as f:
            cap = json.load(f)
        hm = (cap.get("connection") or {}).get("host_map") or {}
        if isinstance(hm, dict):
            hosts.update(h for h in hm if isinstance(h, str))
    except (OSError, ValueError, AttributeError):
        pass
    try:
        with open(os.path.join(config_dir, "proxy-prices.json")) as f:
            pp = json.load(f)
        if isinstance(pp, dict):
            hosts.update(h for h in pp if isinstance(h, str))
    except (OSError, ValueError):
        pass
    return hosts


def is_gateway_host(host, known=None, env=None):
    """True only for a known gateway host (allowlist) that is neither local nor
    first-party Anthropic."""
    if not host:
        return False
    cc = _connection_hosts()
    if host in cc.LOCAL_HOSTS:
        return False
    for p in cc.ANTHROPIC_HOSTS:
        if host == p or host.endswith("." + p):
            return False
    for p in FIRST_PARTY_API_HOSTS:
        if host == p or host.endswith("." + p):
            return False
    if known is None:
        known = known_gateway_hosts(env)
    return host in known


_LP = None


def _lp():
    """bin/local_proxy.py loaded once by path (the same loader shape as _cc)."""
    global _LP
    if _LP is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location("local_proxy_for_key_identity",
                                                      os.path.join(HERE, "local_proxy.py"))
        if spec is None or spec.loader is None:
            raise ImportError("cannot load local_proxy.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _LP = mod
    return _LP


_PROFILE_RE = re.compile(r"^[A-Za-z][\w-]{0,63}$")   # becomes part of a path: state-<profile>


def _proxy_probe(url, env, app, keyswitch_dir=None):
    """(handled, probe) for a loopback base URL served by a LIVE local proxy (llm-proxies/<port>.json).
    handled=True means the descriptor decides: the token env then holds the PROXY's own key, never the
    paying one, so it is not consulted. handled=False: no proxy here, the caller's old path runs."""
    try:
        desc = _lp().resolve(url, env)
    except ValueError as exc:   # a set-but-invalid COST_TRACKER_PROXY_DIR: say so, never guess a key
        print(f"key_identity: {exc}", file=sys.stderr)
        return True, None
    except (ImportError, OSError):   # reader not installed beside us: the pre-descriptor behaviour
        return False, None
    if desc is None:
        return False, None
    host = _lp().upstream_host(desc)
    if not is_gateway_host(host, env=env):
        return True, None
    cred = desc.get("credential") if isinstance(desc.get("credential"), dict) else {}
    profile = cred.get("profile")
    if cred.get("kind") == "keyswitch" and isinstance(profile, str) and _PROFILE_RE.fullmatch(profile):
        hint = _keyswitch_hint(profile, env, keyswitch_dir)
        if not hint:
            return True, None
        return True, {"app": app, "host": host, "hint": hint, "basis": "local-proxy:keyswitch",
                      "periods": keyswitch_periods(profile, env, keyswitch_dir)}
    if cred.get("kind") == "hint":
        hint = str(cred.get("hint") or "")[-4:]
        if HINT_RE.match(hint):
            return True, {"app": app, "host": host, "hint": hint, "basis": "local-proxy:hint"}
    return True, None


def probe_claude_cli(env):
    """The statusline/capture process is a child of the claude process, so the
    launch env is the probe: token env + ANTHROPIC_BASE_URL."""
    handled, probe = _proxy_probe(env.get("ANTHROPIC_BASE_URL", ""), env, "claude-code")
    if handled:
        return probe
    host = _host(env.get("ANTHROPIC_BASE_URL", ""))
    if not is_gateway_host(host, env=env):
        return None
    # Slice at the call site: the env value itself is process memory (os.environ
    # already holds it), but no named local ever carries more than the last 4.
    tok = env.get("ANTHROPIC_AUTH_TOKEN") or env.get("ANTHROPIC_API_KEY") or ""
    hint = hint_of(tok)
    if hint:
        return {"app": "claude-code", "host": host, "hint": hint}
    # key-switch helper launches strip the token env and serve the key via apiKeyHelper
    # `<helper> cli`; its state-cli label names the current key.
    # shortcut: assumes the default `cli` profile, read the session's --settings helper args if a custom profile appears.
    if env.get("JOYIA_KEYSWITCH_SESSION") == "1":
        hint = _keyswitch_hint("cli", env)
        if hint:
            return {"app": "claude-code", "host": host, "hint": hint, "basis": "keyswitch-state"}
    # a Claude Desktop 3P Code-tab session: the app injects auth itself (token env empty),
    # so its own applied config names the key — only when it targets this same gateway
    if env.get("CLAUDE_CODE_ENTRYPOINT") == "claude-desktop-3p":
        d = probe_desktop(env=env)
        if d and d.get("host") == host:
            out = {"app": "claude-code", "host": host, "hint": d["hint"], "basis": d["basis"]}
            if "periods" in d:   # the switch timeline: live_key_for_session needs it
                out["periods"] = d["periods"]
            return out
    return None


def _codex_config(root):
    """config.toml via toml_compat, imported lazily inside the reader (Task 9,
    2026-12-07): works on Python 3.9 through the vendored tomli. Unreadable or no
    parser available -> None (the pre-existing unprobeable path)."""
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    try:
        from toml_compat import load_file
    except ImportError:
        return None
    return load_file(root / "config.toml")


def probe_codex(codex_home=None, env=None):
    """~/.codex/config.toml [model_providers.<active>] base_url + env_key; the
    token comes from that env var, else ~/.codex/auth.json. Override:
    COST_TRACKER_CODEX_HOME (shared with shared_costs.py)."""
    env = os.environ if env is None else env
    override = codex_home or env.get("COST_TRACKER_CODEX_HOME") or os.environ.get(
        "COST_TRACKER_CODEX_HOME")
    if override is not None and not str(override).strip():
        return None
    root = pathlib.Path(override).expanduser() if override else pathlib.Path.home() / ".codex"
    if not root.is_dir():
        return None
    config = _codex_config(root)
    if config is None:
        return None
    provider = config.get("model_provider")
    providers = config.get("model_providers") or {}
    p = providers.get(provider) or {}
    if not isinstance(p, dict):
        return None
    host = _host(p.get("base_url") or "")
    if not is_gateway_host(host, env=env):
        return None
    env_key = p.get("env_key")
    hint = hint_of(env.get(env_key, "")) if isinstance(env_key, str) and env_key else ""
    if not hint:
        try:
            auth = json.loads((root / "auth.json").read_text())
            hint = hint_of((auth.get("tokens") or {}).get("access_token") or "")
        except (OSError, ValueError, AttributeError):
            hint = ""
    if not hint:
        return None
    return {"app": "codex", "host": host, "hint": hint}


def _desktop_library(env=None):
    env = os.environ if env is None else env
    override = env.get("COST_TRACKER_DESKTOP_CONFIG_LIBRARY")
    if override:
        return pathlib.Path(override).expanduser()
    return (pathlib.Path.home() / "Library" / "Application Support"
            / "Claude-3p" / "configLibrary")


def _keyswitch_dir(env, keyswitch_dir=None):
    """The key-switch helper's config dir. KEYSWITCH_CONFIG_DIR set but not a directory fails loudly."""
    if keyswitch_dir:
        return pathlib.Path(keyswitch_dir).expanduser()
    evars = os.environ if env is None else env
    override = evars.get("KEYSWITCH_CONFIG_DIR")
    if override:
        ks = pathlib.Path(override).expanduser()
        if not ks.is_dir():
            raise ValueError("KEYSWITCH_CONFIG_DIR is not a directory: %s" % ks)
        return ks
    return pathlib.Path.home() / ".config" / "joyia-keyswitch"


def _label_hint(label, labels):
    matches = [h for h, name in labels.items() if name == label]
    return matches[0] if len(matches) == 1 else None


def _keyswitch_state(profile, env, keyswitch_dir=None):
    """(label, mtime) of state-<profile>, else (None, None)."""
    p = _keyswitch_dir(env, keyswitch_dir) / ("state-" + profile)
    try:
        label = p.read_text().split("\n", 1)[0].strip()
        return (label or None), p.stat().st_mtime
    except (OSError, ValueError):  # ValueError covers UnicodeDecodeError on a corrupted state file
        return None, None


def _keyswitch_hint(profile, env, keyswitch_dir=None):
    """The key-switch helper's current label for <profile> (state-<profile>) -> its unique key
    hint, else None."""
    label, _ = _keyswitch_state(profile, env, keyswitch_dir)
    return _label_hint(label, joyia_labels(env=env)) if label else None


def keyswitch_periods(profile, env=None, keyswitch_dir=None):
    """[(since_epoch, hint|None), …] ascending: each logged switch in history-<profile>.log
    (keyswitch >= 0.4.2: '<ISO-UTC> <label>'), then the current state from its mtime when the log
    does not already end on that label. Before the first entry no key is known."""
    from datetime import datetime
    label, mtime = _keyswitch_state(profile, env, keyswitch_dir)
    rows = []
    try:
        text = (_keyswitch_dir(env, keyswitch_dir) / ("history-" + profile + ".log")).read_text()
    except (OSError, ValueError):
        text = ""
    for line in text.splitlines():
        stamp, _, name = line.strip().partition(" ")
        try:
            rows.append((datetime.fromisoformat(stamp).timestamp(), name.strip()))
        except ValueError:
            continue
    rows.sort()
    if label and (not rows or rows[-1][1] != label):
        rows.append((mtime, label))
        rows.sort()    # a restored state file can predate the log's newest line: stay ascending
    if not rows:
        return []
    labels = joyia_labels(env=env)
    return [(t, _label_hint(n, labels) if n else None) for t, n in rows]


# A desktop Code-tab session is a long-lived `claude` process that does not re-read its key on a
# switch (measured 2026-12-13). The key is the APP's: it refetches it whenever it spawns ANY session's
# process (2026-12-14: 29/29 named gateway refusals matched the latest desktop start of any session).
# Claude Code's live registry dates each process but forgets it on exit, so its starts are copied
# into our own log ("<epoch> <session> [<entrypoint>]") whenever cost-tracker runs.
PROCESS_STARTS_LOG = "process-starts.log"
DESKTOP_ENTRYPOINTS = ("claude-desktop-3p", "local-agent")   # == budget-tally's (pinned by a test)


def _sessions_dir(env):
    """Claude Code's live-process registry. COST_TRACKER_SESSIONS_DIR set but not a directory
    fails loudly; otherwise $CLAUDE_CONFIG_DIR/sessions, else ~/.claude/sessions."""
    evars = os.environ if env is None else env
    override = evars.get("COST_TRACKER_SESSIONS_DIR")
    if override:
        p = pathlib.Path(override).expanduser()
        if not p.is_dir():
            raise ValueError("COST_TRACKER_SESSIONS_DIR is not a directory: %s" % p)
        return p
    base = evars.get("CLAUDE_CONFIG_DIR")
    return (pathlib.Path(base).expanduser() if base else pathlib.Path.home() / ".claude") / "sessions"


# {path: [mtime_ns, size, row-or-None]}: a registry file is re-read only when it changed. One tally
# called this three times, each opening ~90 files at ~30 ms apiece under the endpoint scanner (8.5 s,
# 2026-12-22). budget-tally swaps in a dict it persists across runs; entries for gone files are dropped.
REGISTRY_MEMO = {}


def _live_process_starts(env):
    """[(start_epoch_s, session_id, entrypoint)] of every live registry entry. Read only."""
    reg = _sessions_dir(env)
    out = []
    seen = set()
    for f in sorted(reg.glob("*.json")) if reg.is_dir() else []:
        key = str(f)
        try:
            st = f.stat()
        except OSError:
            continue
        seen.add(key)
        hit = REGISTRY_MEMO.get(key)
        if hit is not None and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
            if hit[2] is not None:
                out.append(tuple(hit[2]))
            continue
        row = None
        try:
            d = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(d, dict):
            sid, ms, ep = d.get("sessionId"), d.get("startedAt"), d.get("entrypoint")
            if isinstance(sid, str) and sid and isinstance(ms, (int, float)) and ms > 0:
                row = (ms / 1000.0, sid, ep if isinstance(ep, str) else "")
                out.append(row)
        REGISTRY_MEMO[key] = [st.st_mtime_ns, st.st_size, row]
    for key in [k for k in REGISTRY_MEMO if k not in seen and os.path.dirname(k) == str(reg)]:
        del REGISTRY_MEMO[key]
    return out


def _logged_process_starts(config_dir):
    """[(start_epoch_s, session_id, entrypoint)] from our log; lines before 0.35.6 carry no
    entrypoint ("")."""
    out = []
    try:
        text = (pathlib.Path(config_dir) / PROCESS_STARTS_LOG).read_text()
    except (OSError, ValueError):
        return out
    for line in text.splitlines():
        parts = line.split()
        if len(parts) not in (2, 3):
            continue
        try:
            out.append((float(parts[0]), parts[1], parts[2] if len(parts) == 3 else ""))
        except ValueError:
            continue
    return out


def record_process_starts(config_dir, env=None):
    """Append the registry's process starts this log has not seen yet; returns how many."""
    known = {(t, sid) for t, sid, _ep in _logged_process_starts(config_dir)}
    new = [r for r in _live_process_starts(env) if r[:2] not in known]
    if new:
        with open(pathlib.Path(config_dir) / PROCESS_STARTS_LOG, "a") as f:
            f.writelines(("%r %s %s" % r).rstrip() + "\n" for r in new)
    return len(new)


def _all_process_starts(config_dir, env):
    return set(_logged_process_starts(config_dir)) | set(_live_process_starts(env))


def process_starts(config_dir, env=None):
    """{session_id: [start_epoch_s, …] ascending}: every process start known for each session."""
    out = {}
    for t, sid in {r[:2] for r in _all_process_starts(config_dir, env)}:
        out.setdefault(sid, []).append(t)
    return {sid: sorted(ts) for sid, ts in out.items()}


def desktop_app_starts(config_dir, env=None):
    """[start_epoch_s, …] ascending of every DESKTOP process start known, any session: each one
    refetched the app's key. Starts logged before 0.35.6 carry no entrypoint and are not listed."""
    return sorted({t for t, _sid, ep in _all_process_starts(config_dir, env) if ep in DESKTOP_ENTRYPOINTS})


def _desktop_entry_probe(doc, env, keyswitch_dir):
    """One configLibrary entry -> probe dict, or None."""
    handled, probe = _proxy_probe(doc.get("inferenceGatewayBaseUrl") or "", env, "desktop", keyswitch_dir)
    if handled:
        return probe
    host = _host(doc.get("inferenceGatewayBaseUrl") or "")
    if not is_gateway_host(host, env=env):
        return None
    if doc.get("inferenceCredentialKind") == "helper-script":
        args = doc.get("inferenceCredentialHelperArgs")
        if not (isinstance(args, list) and args and isinstance(args[0], str) and args[0]):
            return None
        hint = _keyswitch_hint(args[0], env, keyswitch_dir)
        if hint is None:
            return None
        return {"app": "desktop", "host": host, "hint": hint,
                "basis": "keyswitch-state",
                "periods": keyswitch_periods(args[0], env, keyswitch_dir)}
    key = doc.get("inferenceGatewayApiKey")
    if isinstance(key, str):
        hint = hint_of(key)
        if hint:
            return {"app": "desktop", "host": host, "hint": hint,
                    "basis": "static-key"}
    return None


def probe_desktop(config_library=None, env=None, keyswitch_dir=None):
    """Claude Desktop 3P: the APPLIED configLibrary entry (appliedId in
    _meta.json; only without _meta.json the first gateway entry) with
    inferenceGatewayBaseUrl plus a static key or a helper-script label."""
    lib = pathlib.Path(config_library).expanduser() if config_library else _desktop_library(env)
    if not lib.is_dir():
        return None
    meta = lib / "_meta.json"
    if meta.is_file():
        try:
            applied = json.loads(meta.read_text()).get("appliedId")
        except (OSError, ValueError, AttributeError):
            return None
        if not isinstance(applied, str) or not applied:
            return None
        try:
            doc = json.loads((lib / (applied + ".json")).read_text())
        except (OSError, ValueError):
            return None
        if not isinstance(doc, dict):
            return None
        return _desktop_entry_probe(doc, env, keyswitch_dir)
    for path in sorted(lib.glob("*.json")):
        if path.name == "_meta.json":
            continue
        try:
            doc = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict):
            out = _desktop_entry_probe(doc, env, keyswitch_dir)
            if out is not None:
                return out
    return None


def _applied_entry_mtime(lib):
    """mtime when the APPLIED configLibrary entry was applied, or None (no meta / unreadable).
    A profile switch rewrites _meta.json's appliedId WITHOUT touching the target entry file,
    so the apply moment is max(_meta.json, <appliedId>.json) — checking the entry alone would
    miss a switch to a previously-created profile (QC 2026-12-13)."""
    try:
        meta = pathlib.Path(lib) / "_meta.json"
        applied = json.loads(meta.read_text()).get("appliedId")
        if not isinstance(applied, str) or not applied:
            return None
        entry = pathlib.Path(lib) / (applied + ".json")
        return max(meta.stat().st_mtime, entry.stat().st_mtime)
    except (OSError, ValueError, AttributeError, TypeError):
        return None


def live_key_for_session(env=None, session_id=None, config_dir=None, config_library=None):
    """The key hint the LONG-LIVED process behind <session_id> is actually spending.

    A desktop Code-tab process does not re-read its credential on a switch (measured
    2026-12-13); the app refetches it whenever it spawns ANY session's process (2026-12-14). So
    "the start" below is the latest of the session's own starts and every desktop start since.
    Correction, by probe basis:
    - keyswitch-state WITH periods (desktop helper-script): the newest period at or
      before the start; none covers it -> None (never guessed).
    - static-key (desktop): None when the applied entry file postdates the start.
    - keyswitch-state WITHOUT periods (CLI helper launch): the helper serves the live
      state, and a token-env probe is the spawn credential itself — both are the truth.
    No process start known for the session -> the uncorrected probe (legacy behaviour)."""
    env = os.environ if env is None else env
    probe = probe_claude_cli(env)
    if not probe or not session_id:
        return probe
    starts = process_starts(config_dir, env).get(session_id) or []
    if not starts:
        return probe
    # the app refetched its key at every desktop start since, whichever session it spawned
    start = max(starts + desktop_app_starts(config_dir, env))
    basis = probe.get("basis")
    if basis == "keyswitch-state" and probe.get("periods") is not None:
        # periods ascend (keyswitch_periods sorts; pinned by test); the LAST period at or
        # before the process start is the spawn-time credential — even when its hint is
        # None (unknown/ambiguous label at that switch): unreadable, NOT an older key
        covering = [(since, hint) for since, hint in probe["periods"] if since <= start]
        if not covering or not covering[-1][1]:
            return None       # no period covers the start, or the covering one is unnamed
        return dict(probe, hint=covering[-1][1], basis=basis + "+session")
    if basis == "static-key":
        lib = pathlib.Path(config_library).expanduser() if config_library else _desktop_library(env)
        mtime = _applied_entry_mtime(lib)
        # mtime None without _meta.json is the legacy glob fallback (no "applied" concept
        # exists there): nothing to correct against, the probe stands. With _meta.json
        # present, probe_desktop already failed closed on a broken one, so a reachable
        # static-key probe always has a readable applied entry and a real mtime.
        if mtime is not None and mtime > start:
            return None       # the applied entry postdates the process: not its credential
    return probe


def desktop_credential_helper(env=None):
    """(helper path, args, gateway host) of the APPLIED Claude Desktop 3P entry when it serves its
    key through a credential helper, else None. Names only: the helper is never run here. Only the
    entry _meta.json names counts — a credential is never sent on a guessed entry."""
    lib = _desktop_library(env)
    try:
        applied = json.loads((lib / "_meta.json").read_text()).get("appliedId")
        doc = json.loads((lib / (applied + ".json")).read_text())
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    if not isinstance(doc, dict) or doc.get("inferenceCredentialKind") != "helper-script":
        return None
    path, args = doc.get("inferenceCredentialHelper"), doc.get("inferenceCredentialHelperArgs") or []
    if not (isinstance(path, str) and path and isinstance(args, list)
            and all(isinstance(a, str) for a in args)):
        return None
    return path, list(args), _host(doc.get("inferenceGatewayBaseUrl") or "")


def _joyia_home(joyia_home=None, env=None):
    env = os.environ if env is None else env
    override = joyia_home or env.get("COST_TRACKER_JOYIA_HOME")
    if override:
        return pathlib.Path(override).expanduser()
    return pathlib.Path.home() / ".joyia"


def joyia_labels(joyia_home=None, env=None):
    """{hint: name} from the gateway CLI's native key store — read-only, last-4 only."""
    home = _joyia_home(joyia_home, env)
    db = home / "joyia.db"
    if not db.is_file():
        return {}
    try:
        conn = sqlite3.connect("file:" + str(db) + "?mode=ro", uri=True)
        try:
            rows = conn.execute("SELECT name, substr(key,-4) FROM ai_keys").fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return {}
    out = {}
    for name, hint in rows:
        if isinstance(name, str) and isinstance(hint, str) and HINT_RE.match(hint):
            out[hint] = name
    return out


def joyia_folder_links(joyia_home=None, env=None):
    """Per-folder key overrides: [{folder_path, key_name}] — a probe INPUT (a
    launch from a linked folder uses that key), not a label."""
    home = _joyia_home(joyia_home, env)
    db = home / "joyia.db"
    if not db.is_file():
        return []
    try:
        conn = sqlite3.connect("file:" + str(db) + "?mode=ro", uri=True)
        try:
            rows = conn.execute(
                "SELECT folder_path, key_name FROM ai_key_folder_links").fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    return [{"folder_path": r[0], "key_name": r[1]}
            for r in rows if isinstance(r[0], str) and isinstance(r[1], str)]


# --- key registry (keys.json in the config dir) --------------------------------

def registry_path(config_dir):
    return os.path.join(config_dir, "keys.json")


def load_registry(config_dir):
    try:
        with open(registry_path(config_dir)) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {"keys": {}}
    if not isinstance(data, dict) or not isinstance(data.get("keys"), dict):
        return {"keys": {}}
    return data


def save_registry(config_dir, data):
    os.makedirs(config_dir, exist_ok=True)
    os.chmod(config_dir, 0o700)
    path = registry_path(config_dir)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def register(data, hint, app, now=None, host=None):
    """Register a key seen on an app. `first_seen` is set once; apps dedupe.
    `host` (0.24.0) is the gateway host the probe paired the key with — its LOGIN
    ROUTE; a key's cap is only ever inherited from a key on the same route."""
    if not HINT_RE.match(hint or ""):
        raise ValueError("invalid key hint: " + repr(hint))
    now = now or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    keys = data.setdefault("keys", {})
    if not isinstance(keys, dict):
        raise ValueError("corrupt registry: keys is not a dict")
    entry = keys.setdefault(hint, {"first_seen": now, "apps": []})
    if not isinstance(entry, dict):
        raise ValueError("corrupt registry entry for " + hint)
    entry.setdefault("first_seen", now)
    apps = entry.setdefault("apps", [])
    if app not in apps:
        apps.append(app)
        apps.sort()
    if host:
        routes = entry.setdefault("routes", [])
        if isinstance(routes, list) and host not in routes:
            routes.append(host)
            routes.sort()
    return data


def resolve_labels(hints, cap_cfg=None, config_dir=None, joyia=None):
    """Display label per hint. Order (spec decision 4): the gateway CLI's native key
    store → the refusal's Key= label → key-labels.json → the bare hint."""
    jl = joyia if joyia is not None else {}
    refusal = {}
    for hint, obs in ((cap_cfg or {}).get("keys") or {}).items():
        if isinstance(obs, dict) and isinstance(obs.get("label"), str) \
                and obs["label"] not in ("(set by hand)", "(manual)"):
            refusal[hint] = obs["label"]
    file_labels = {}
    if config_dir:
        try:
            with open(os.path.join(config_dir, "key-labels.json")) as f:
                doc = json.load(f)
            if isinstance(doc, dict):
                file_labels = {str(k): str(v) for k, v in doc.items()}
        except (OSError, ValueError):
            pass
    return {h: (jl.get(h) or refusal.get(h) or file_labels.get(h) or hint_display(h))
            for h in hints}


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="key_identity",
        description="Key identity (last-4 hint) and read-only per-app config probes. "
                    "Never prints or stores a full key. Env: COST_TRACKER_CODEX_HOME, "
                    "COST_TRACKER_DESKTOP_CONFIG_LIBRARY, COST_TRACKER_JOYIA_HOME, "
                    "COST_TRACKER_CONFIG_DIR.")
    ap.add_argument("--probe", action="store_true",
                    help="run all probes against this machine's live config (hints only)")
    ap.add_argument("--probe-claude-cli", action="store_true",
                    help="print '<host> <hint>' for THIS process's env, or an empty line "
                         "when the endpoint is not a known gateway — the capture wrapper "
                         "calls this once per statusline render")
    ap.add_argument("--register", action="store_true",
                    help="with --probe-claude-cli: also record the key's login route "
                         "(its gateway host) in keys.json under COST_TRACKER_CONFIG_DIR; "
                         "written only when something changed")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.probe_claude_cli:
        out = probe_claude_cli(dict(os.environ))
        if out and HINT_RE.match(out["hint"]):
            print(out["host"] + " " + out["hint"])
            if args.register:
                try:
                    cfg = os.environ.get("COST_TRACKER_CONFIG_DIR") or os.path.expanduser(
                        "~/.claude/cost-tracker")
                    reg = load_registry(cfg)
                    before = json.dumps(reg, sort_keys=True)
                    register(reg, out["hint"], out["app"], host=out["host"])
                    if json.dumps(reg, sort_keys=True) != before:
                        save_registry(cfg, reg)
                except (OSError, ValueError):
                    pass    # the render must never break on the registry
        else:
            print("")
        return 0
    if not args.probe:
        ap.print_help()
        return 0
    out = {
        "claude_cli": probe_claude_cli(dict(os.environ)),
        "codex": probe_codex(),
        "desktop": probe_desktop(),
        "joyia_labels": joyia_labels(),
        "joyia_folder_links": joyia_folder_links(),
    }
    if args.json:
        print(json.dumps(out, indent=2, sort_keys=True))
    else:
        for k, v in out.items():
            print(k + ": " + (json.dumps(v, sort_keys=True) if v else "unprobeable"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
