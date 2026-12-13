#!/usr/bin/env python3
"""gateway_spend.py — the gateway's OWN per-key spend for today (authoritative, cached).

A LiteLLM-shaped gateway answers `GET <ANTHROPIC_BASE_URL>/user/info` with every key of the
caller's user and each key's `spend` in its CURRENT budget window (`litellm_budget_table`:
`budget_duration` "24h", `budget_reset_at` the next 00:00 UTC) — probed live 2026-12-10.
That is the figure the gateway compares to the cap, so it beats this machine's ledger, which
is a floor (other clients on the same key never reach it).

Readers never touch the network: `key_spend()` reads the cache, and `spawn_refresh()` runs
`--refresh` detached when the cache is older than its TTL. Only `{last-4 hint: spend, cap,
reset}` is cached — never a key, never the hashed token the route also returns.

Usage:
  gateway_spend.py --refresh [--force] [--json]   fetch now (unless fresh) and print
  gateway_spend.py [--show] [--json]              print the cached entry for this gateway
  gateway_spend.py --help

Environment:
  ANTHROPIC_BASE_URL                 gateway to ask (local and api.anthropic.com hosts are never asked)
  ANTHROPIC_AUTH_TOKEN / ANTHROPIC_API_KEY   credential sent (via curl stdin, never argv)
  COST_TRACKER_GATEWAY_SPEND_URL     route override; `off` = never probe
  COST_TRACKER_GATEWAY_SPEND_TTL_S   refresh interval in seconds (default 60)
  COST_TRACKER_CONFIG_DIR            cache location (default ~/.claude/cost-tracker)
  COST_TRACKER_NO_SPAWN=1            never start the detached refresh
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.realpath(__file__))
# shortcut: a cached figure older than this is dropped, not shown — it would understate a key
# that kept spending; upgrade to an age label if users want the last-known figure instead.
MAX_AGE_S = 600
TIMEOUT_S = 3
HELPER_TIMEOUT_S = 5     # the desktop credential helper may itself ask the key store
# a virtual key limited to llm_api_routes gets 403 on /user/info (live 2026-12-10, Org-Code2)
ROUTE_DENIED = "this key may not read /user/info (gateway route policy)"
REFUSED = "the gateway refused /user/info"
# a route refusal names the route or the path; "forbidden"/"not allowed" alone are auth errors
ROUTE_WORDS = ("route", "/user/info")


def config_dir():
    return os.environ.get("COST_TRACKER_CONFIG_DIR", os.path.expanduser("~/.claude/cost-tracker"))


def cache_path():
    return os.path.join(config_dir(), "gateway-spend.json")


def ttl_s():
    raw = os.environ.get("COST_TRACKER_GATEWAY_SPEND_TTL_S")
    if not raw:
        return 60.0
    try:
        return float(raw)
    except ValueError:
        raise ValueError("COST_TRACKER_GATEWAY_SPEND_TTL_S is not a number: " + raw) from None


def _key_identity():
    import importlib.util
    from importlib.machinery import SourceFileLoader
    mod = sys.modules.get("key_identity")
    if mod is None:
        loader = SourceFileLoader("key_identity", os.path.join(HERE, "key_identity.py"))
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        sys.modules[loader.name] = mod
        loader.exec_module(mod)
    return mod


def _desktop_helper_token(env, host):
    """A Claude Desktop 3P session has no token in its env (the app injects auth), so it could
    never refresh this cache (2026-12-12: the panel fell back to hour-old figures). Ask the
    desktop app's own credential helper — the command the app itself runs — but only for the
    gateway that config names, and never store what it prints. "" when anything is off."""
    if env.get("CLAUDE_CODE_ENTRYPOINT") != "claude-desktop-3p" or not host:
        return ""
    try:
        helper = _key_identity().desktop_credential_helper(env)
    except Exception:
        return ""
    if not helper or helper[2] != host:
        return ""
    path, args, _ = helper
    if not (os.path.isabs(path) and os.path.isfile(path) and os.access(path, os.X_OK)):
        return ""
    try:
        r = subprocess.run([path, *args], stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=HELPER_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return ""
    out = r.stdout.decode(errors="replace").strip() if r.returncode == 0 else ""
    return out if out and not any(c.isspace() for c in out) else ""


def _proxy_prices():
    import importlib.util
    from importlib.machinery import SourceFileLoader
    mod = sys.modules.get("proxy_prices")
    if mod is None:
        loader = SourceFileLoader("proxy_prices", os.path.join(HERE, "proxy_prices.py"))
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        sys.modules[loader.name] = mod
        loader.exec_module(mod)
    return mod


def probe_target(env):
    """(host, url) to ask, or (None, None). Same host rules as the price-table probe."""
    override = env.get("COST_TRACKER_GATEWAY_SPEND_URL")
    if override and override.lower() == "off":
        return None, None
    pp = _proxy_prices()
    base = env.get("ANTHROPIC_BASE_URL", "")
    host = pp.host_of(base)
    if override:
        return host or "override", override
    if not host or host in pp.LOCAL_HOSTS or host in pp.ANTHROPIC_HOSTS:
        return None, None
    return host, base.rstrip("/") + "/user/info"


def parse_user_info(doc):
    """/user/info JSON -> {hint: {spend_usd, cap_usd, reset_at}} for keys with a 24h window,
    or None when `doc` is not a /user/info answer. Hints are the last 4 of `key_name`
    (`sk-...XXXX`), the same last-4 the ledger records."""
    if not isinstance(doc, dict) or not isinstance(doc.get("keys"), list):
        return None
    out = {}
    for k in doc["keys"]:
        if not isinstance(k, dict):
            continue
        name = k.get("key_name") or ""
        bt = k.get("litellm_budget_table") or {}
        if (k.get("budget_duration") or bt.get("budget_duration")) != "24h":
            continue                     # no daily window: its spend is not "today"
        spend = k.get("spend")
        if not name.startswith("sk-") or len(name) < 7 or not isinstance(spend, (int, float)):
            continue
        cap = k.get("max_budget") if k.get("max_budget") is not None else bt.get("max_budget")
        out[name[-4:]] = {"spend_usd": round(float(spend), 4),
                          "cap_usd": float(cap) if isinstance(cap, (int, float)) else None,
                          "reset_at": k.get("budget_reset_at") or bt.get("budget_reset_at")}
    return out


def _fetch(url, env):
    """Parsed JSON or None. The credential travels on curl's stdin (`-H @-`), never in argv."""
    token = (env.get("ANTHROPIC_AUTH_TOKEN") or env.get("ANTHROPIC_API_KEY")
             or _desktop_helper_token(env, _proxy_prices().host_of(url)))
    if not token:
        return None
    headers = f"Authorization: Bearer {token}\nx-api-key: {token}\n"
    try:
        r = subprocess.run(["curl", "-sS", "--max-time", str(TIMEOUT_S), "-H", "@-", url],
                           input=headers.encode(), capture_output=True, timeout=TIMEOUT_S + 2)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout)
    except ValueError:
        return None


def read_cache():
    try:
        with open(cache_path()) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path, doc):
    os.makedirs(config_dir(), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=config_dir(), prefix="." + os.path.basename(path) + ".", suffix=".tmp")
    with os.fdopen(fd, "w") as f:
        json.dump(doc, f, indent=2, sort_keys=True)
    os.replace(tmp, path)


def _write_cache(cache):
    _write_json(cache_path(), cache)


# The cache holds only the CURRENT window; the next day's first fetch overwrites it. Each key's
# newest figure is also filed under the UTC day its window covers, so a past day keeps the
# gateway's own per-key $ (2026-12-12: $50.76 of desktop spend had no key, the gateway knew it).
DAYS_CONTRACT = 1


def days_path():
    return os.path.join(config_dir(), "gateway-days.json")


def _window_day(reset_at):
    """The UTC day a 24 h window covers (the day its reset ends), or None."""
    ts = _ts(reset_at)
    return None if ts is None else datetime.fromtimestamp(ts - 1, timezone.utc).date().isoformat()


def read_days():
    """{day: {hint: {"spend_usd", "fetched_at"}}}; {} when absent, unreadable or another contract."""
    try:
        with open(days_path()) as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(doc, dict) or doc.get("contract") != DAYS_CONTRACT:
        return {}
    days = doc.get("days")
    return days if isinstance(days, dict) else {}


def record_days(keys, fetched_at):
    """File each key's figure under its window's day; a newer fetch replaces an older one."""
    days = read_days()
    changed = False
    for h, k in keys.items():
        day = _window_day(k.get("reset_at"))
        if day is None:
            continue
        slot = days.setdefault(day, {})
        cur = slot.get(h)
        if not isinstance(cur, dict) or float(cur.get("fetched_at", 0)) <= fetched_at:
            slot[h] = {"spend_usd": k["spend_usd"], "fetched_at": fetched_at}
            changed = True
    if changed:
        _write_json(days_path(), {"contract": DAYS_CONTRACT, "days": days})


def day_key_spend(day):
    """({hint: gateway $}, newest fetched_at) last filed for UTC `day`; ({}, None) when none.
    A FLOOR: spend after the day's last fetch is not in it."""
    slot = read_days().get(day)
    if not isinstance(slot, dict):
        return {}, None
    out = {h: float(v["spend_usd"]) for h, v in slot.items()
           if isinstance(v, dict) and isinstance(v.get("spend_usd"), (int, float))}
    at = max((float(v.get("fetched_at", 0)) for v in slot.values() if isinstance(v, dict)), default=None)
    return out, at


def _why(doc):
    """The reason a fetch gave no keys, in words the panel can show."""
    if doc is None:
        return "unreachable"
    # LiteLLM's auth layer answers {"detail": "<msg>"} (live 2026-12-10); its proxy errors
    # use {"error": {"message": …}}
    err = (doc.get("detail") or doc.get("error")) if isinstance(doc, dict) else None
    msg = (err.get("message") if isinstance(err, dict) else err) or ""
    if err:
        # the refusal's own text is never echoed: an auth error may quote the key (D11)
        low = msg.lower() if isinstance(msg, str) else ""
        return ROUTE_DENIED if any(w in low for w in ROUTE_WORDS) else REFUSED
    if isinstance(doc, dict):
        return f"unexpected /user/info answer (fields: {', '.join(sorted(doc)[:6])})"
    return "not a /user/info answer"


def last_error(env=None):
    """Why the newest probe gave no figures, or None after a good answer. Cache-only."""
    env = os.environ if env is None else env
    host, _ = probe_target(env)
    entry = read_cache().get(host) if host else None
    return entry.get("last_error") if isinstance(entry, dict) else None


KEYSWITCH_SPEND_CONTRACT = 1


def keyswitch_keys(host, env=None):
    """(keys, fetched_at) from joyia-keyswitch's last good /user/info read, or None. keyswitch
    (>= 0.5.0) reads the route every 120 s, walking its keys until one is allowed, and keeps the
    per-key figures in <its config dir>/gateway-spend.json under /user/info's own field names —
    so the one parser below reads it. Only for the same gateway host; never carries a token."""
    env = os.environ if env is None else env
    d = env.get("KEYSWITCH_CONFIG_DIR") or os.path.expanduser("~/.config/joyia-keyswitch")
    try:
        with open(os.path.join(d, "gateway-spend.json")) as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("contract") != KEYSWITCH_SPEND_CONTRACT \
            or doc.get("host") != host or not isinstance(doc.get("fetched_at"), (int, float)):
        return None
    keys = parse_user_info({"keys": doc.get("keys")})
    return (keys, float(doc["fetched_at"])) if keys else None


def refresh(env=None, force=False):
    """Fetch (unless fresh) and cache. Returns the entry for this gateway, or None when there
    is no gateway to ask. A failed fetch keeps the old keys (they expire by MAX_AGE_S)."""
    env = os.environ if env is None else env
    host, url = probe_target(env)
    if not host:
        return None
    cache = read_cache()
    prev = cache.get(host)
    old: dict = prev if isinstance(prev, dict) else {}
    now = time.time()
    if not force and old and now - float(old.get("checked_at", 0)) < ttl_s():
        return old
    doc = _fetch(url, env)
    keys = parse_user_info(doc) if doc is not None else None
    fetched = now
    ks = keyswitch_keys(host, env) if keys is None else None
    if ks and ks[1] > float(old.get("fetched_at", 0)):
        # our own ask failed (a route-restricted key, no token) but keyswitch read it fresher;
        # its figures keep THEIR read time, so a stale keyswitch file still ages out
        keys, fetched = ks
        entry = {"keys": keys, "fetched_at": fetched, "source": "keyswitch"}
    elif keys is None:
        entry: dict = dict(old)
        entry["last_error"] = _why(doc)
    else:
        entry = {"keys": keys, "fetched_at": now}
    entry["checked_at"] = now
    cache[host] = entry
    _write_cache(cache)
    if keys:
        try:
            record_days(keys, fetched)
        except (OSError, ValueError, KeyError, TypeError):
            pass                 # the history is best-effort; the live cache is already written
    return entry


def needs_refresh(env=None):
    env = os.environ if env is None else env
    host, _ = probe_target(env)
    if not host:
        return False
    old = read_cache().get(host) or {}
    return time.time() - float(old.get("checked_at", 0)) >= ttl_s()


def spawn_refresh(env=None):
    """Run --refresh detached, only when the cache is stale. Never waits on the network."""
    env = os.environ if env is None else env
    if os.environ.get("COST_TRACKER_NO_SPAWN") == "1" or not needs_refresh(env):
        return
    try:
        subprocess.Popen([sys.executable, os.path.realpath(__file__), "--refresh"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass


def _ts(iso):
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def key_spend(env=None, now=None, today_reset_after=None):
    """{hint: gateway $ spent in the window covering today} from the cache, or {} when there
    is no fresh answer. A key's figure counts only when its window resets AFTER
    `today_reset_after` (an ISO instant, e.g. today's 23:59:59 UTC) — else it is a past day."""
    env = os.environ if env is None else env
    now = time.time() if now is None else now
    host, _ = probe_target(env)
    entry = read_cache().get(host) if host else None
    if not isinstance(entry, dict) or now - float(entry.get("fetched_at", 0)) > MAX_AGE_S:
        return {}
    floor = _ts(today_reset_after) if today_reset_after else None
    out = {}
    for h, k in (entry.get("keys") or {}).items():
        reset = _ts(k.get("reset_at"))
        if floor is not None and (reset is None or reset <= floor):
            continue
        out[h] = k["spend_usd"]
    return out


def main(argv):
    if "--help" in argv or "-h" in argv:
        print((__doc__ or "").strip())
        return 0
    known = {"--refresh", "--force", "--show", "--json"}
    bad = [a for a in argv if a not in known]
    if bad:
        print(f"gateway_spend.py: unrecognised argument(s): {' '.join(bad)}", file=sys.stderr)
        print("Try 'gateway_spend.py --help'.", file=sys.stderr)
        return 2
    host, _ = probe_target(os.environ)
    entry: "dict | None" = (refresh(force="--force" in argv) if "--refresh" in argv
                           else read_cache().get(host) if host else None)
    if "--json" in argv:
        print(json.dumps(entry, indent=2, sort_keys=True))
    elif entry is None:
        print("no gateway to ask for per-key spend on this connection")
    else:
        keys = entry.get("keys") or {}
        print(f"gateway per-key spend ({len(keys)} key(s) with a daily window)"
              + (f"; last probe: {entry['last_error']}" if entry.get("last_error") else ""))
        for h, k in sorted(keys.items()):
            print(f"  {h}  ${k['spend_usd']:.2f}" + (f" / ${k['cap_usd']:.0f}" if k.get("cap_usd") else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
