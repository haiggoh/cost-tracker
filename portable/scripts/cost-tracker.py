#!/usr/bin/env python3
"""cost-tracker — what did today cost, and on which axis?

THE ONE RULE: every dollar figure this tool prints names its own membership.
An unlabelled dollar figure is the bug this tool exists to prevent. On
2026-08-10 a spend line labelled "prior sessions" silently included the
running session and so under-counted ~$14 of $18.16; the label had inferred
membership from session age instead of stating what it summed. So:

  THREE AXES, ALWAYS LABELLED
    session   one Claude Code session's LIFETIME cost (may span UTC days)
    today     gateway spend across ALL sessions with an entry on one UTC day
    local     localhost inference — free compute, reported as savings, never
              added to cloud spend

Reads (never writes) two stores produced by the statusline capture wrapper:

  ~/.claude/cost-ledger/<session_id>   one line, latest render wins
        "<utc_date> <cum> [<baseline>] [<local_phantom_cum> [<phantom_baseline> [<frozen_cloud>]]]"
  ~/.claude/cost-ledger-history.log    append-only, one line per render
        "<iso_ts> <session_id> <utc_date> <cum> <baseline> [<raw_cost>]"

The per-session file is OVERWRITTEN every render, so it can only answer
"today". Any longer period comes from the history log, grouped by
(session_id, utc_date) with the LAST row per group winning — never by adding
rows, and never by adding into an assumed-membership subtotal.

Structurally invalid records are QUARANTINED with a visible reason, never
counted as a session and never silently dropped. `doctor` prints them.

Environment overrides (all optional):
  COST_TRACKER_LEDGER_DIR   default ~/.claude/cost-ledger
  COST_TRACKER_HISTORY      default ~/.claude/cost-ledger-history.log
  COST_TRACKER_CAP_USD      daily cap; falls back to BUDGET_TALLY_CAP_USD, then a gateway's learned cap
  COST_TRACKER_FEE          gateway fee override (alias COST_TRACKER_MARKUP); 1 = none
  COST_TRACKER_APPLY_GAP    0 = warnings do not project the measured gap
  COST_TRACKER_PROVIDERS    provider fee registry (default <plugin>/config/providers.json)
  COST_TRACKER_PROXY_PRICES_URL  gateway price-table URL (default <base>/model/info); off = never probe
  COST_TRACKER_OFFICIAL_PRICES   official Anthropic price JSON (default config/anthropic-prices.json)
  COST_TRACKER_TODAY        override "today" as YYYY-MM-DD (tests)
  COST_TRACKER_SAVINGS_CMD  argv (shell-split) printing savings-ledger JSON
  COST_TRACKER_ESTIMATES    0 = ledger only; no no-ledger / classifier estimate
  COST_TRACKER_CLASSIFIER_USD_PER_CALL  estimated $ per auto-mode classifier call (0 = off)
  COST_TRACKER_NO_SPAWN     1 = the statusline never forks a background estimate refresh
  COST_TRACKER_NO_MENU      1/true/yes = never open the interactive menu (bare or `menu`)
"""
import argparse
import glob
import json
import time
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

CONTRACT = 1

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PID_RE = re.compile(r"^[0-9]+$")


def _parse_ts(ts):
    """ISO-8601 (Z) timestamp of a history row -> datetime, or None if unparseable.
    Python 3.9's fromisoformat cannot read a trailing Z (3.11-only), so it is
    normalised to +00:00 first — the same instant on both interpreters."""
    try:
        return datetime.fromisoformat(
            ts[:-1] + "+00:00" if isinstance(ts, str) and ts.endswith("Z") else ts)
    except (ValueError, TypeError):
        return None

LEDGER_DIR = os.environ.get(
    "COST_TRACKER_LEDGER_DIR", os.path.expanduser("~/.claude/cost-ledger")
)
HISTORY_PATH = os.environ.get(
    "COST_TRACKER_HISTORY", os.path.expanduser("~/.claude/cost-ledger-history.log")
)
TODAY = os.environ.get("COST_TRACKER_TODAY") or datetime.now(timezone.utc).date().isoformat()


# --- the cap: learned from the gateway's own refusal -------------------------
# The gateway will not TELL us the cap (/key/info is 403 for a virtual key scoped to
# llm_api_routes) but it SHOUTS it the moment the cap is hit:
#
#   API Error: Request rejected (429) · Budget has been exceeded!
#   Key=<key-label> (sk-...<last4>) Current cost: 40.11333501999997, Max budget: 40.0
#
# That message is persisted into the transcript as an assistant turn, so the cap is
# READABLE after all — just from the refusal rather than from an API. The most recent
# observation is the cap until a newer refusal says otherwise.
#
# Only the per-KEY scope is usable as a daily denominator. The same message shape also
# carries `Team=<uuid>` for the SHARED team cap (historically 1300 → 1400), and using
# that as a personal daily cap would divide by a number 35x too large. Scope is
# therefore recorded and filtered on, never assumed.
KILL_RE = re.compile(
    r"Budget has been exceeded!\s*"
    r"(?P<scope>Key|Team)=(?P<label>[^\s(]+)"
    r"(?:\s*\((?P<keyhint>[^)]*)\))?"
    r"\s*Current cost:\s*(?P<cost>[0-9]+(?:\.[0-9]+)?)\s*,\s*"
    r"Max budget:\s*(?P<cap>[0-9]+(?:\.[0-9]+)?)"
)

CONFIG_DIR = os.environ.get(
    "COST_TRACKER_CONFIG_DIR", os.path.expanduser("~/.claude/cost-tracker")
)
CONFIG_PATH = os.path.join(CONFIG_DIR, "cap.json")
# 0.24.0: hindsight per-key attribution, written only by `keys --reconstruct --write`.
# The raw history log is never edited; this overlay is applied on top of it at read time.
KEY_CORRECTIONS_ENV = "COST_TRACKER_KEY_CORRECTIONS"
KEY_CORRECTIONS_PATH = (os.environ.get(KEY_CORRECTIONS_ENV)
                        or os.path.join(CONFIG_DIR, "key-corrections.json"))


def key_corrections_override_problem():
    """An explicit override that points nowhere must fail loudly, never fall through."""
    v = os.environ.get(KEY_CORRECTIONS_ENV)
    if v is not None and not os.path.isfile(v):
        return f"{KEY_CORRECTIONS_ENV}={v} does not exist (unset it or point it at a file)"
    return None


def read_key_corrections():
    """({day: {"entries": [...], "violations": [...]}}, problem-or-None). Absent file ->
    ({}, None); malformed -> ({}, "malformed: ...") — entries are then ignored, never
    half-applied, and `doctor` reports it."""
    problem = key_corrections_override_problem()
    if problem:
        return {}, problem
    try:
        with open(KEY_CORRECTIONS_PATH) as f:
            doc = json.load(f)
    except FileNotFoundError:
        return {}, None
    except (OSError, ValueError) as e:
        return {}, f"malformed: {e.__class__.__name__}"
    days = doc.get("days") if isinstance(doc, dict) else None
    if not isinstance(days, dict) or not all(
            isinstance(v, dict) and isinstance(v.get("entries"), list) for v in days.values()):
        return {}, "malformed: expected {\"days\": {DAY: {\"entries\": [...]}}}"
    return days, None


_KR_MODULE = None


def _key_reconstruct():
    """bin/key_reconstruct.py, loaded by path like _key_identity()."""
    global _KR_MODULE
    if _KR_MODULE is None:
        import importlib.util
        from importlib.machinery import SourceFileLoader
        here = os.path.dirname(os.path.realpath(__file__))
        loader = SourceFileLoader("key_reconstruct", os.path.join(here, "key_reconstruct.py"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        if spec is None or spec.loader is None:
            raise ImportError("cannot load key_reconstruct.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[loader.name] = mod
        loader.exec_module(mod)
        _KR_MODULE = mod
    return _KR_MODULE
TRANSCRIPTS_DIR = os.environ.get(
    "COST_TRACKER_PROJECTS_DIR", os.path.expanduser("~/.claude/projects")
)


def read_config():
    try:
        with open(CONFIG_PATH) as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    # 0.12.0: the single legacy `markup` splits into `fee` (set by hand = a stated charge) and
    # `gap` (learned by calibrate = an observation). Migrated on read, dropped on the next write.
    return _connection().migrate_config(data)


def write_config(data):
    """Best-effort: a cap we cannot cache is a cap we look up again, not an error."""
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, CONFIG_PATH)      # atomic: a reader never sees half a file
        return True
    except OSError:
        return False


def _transcript_sid(path):
    """The session a transcript bills: its own stem, or for a subagent transcript the
    parent session directory above `subagents/`."""
    parts = os.path.normpath(path).split(os.sep)
    if "subagents" in parts:
        return parts[parts.index("subagents") - 1]
    return os.path.basename(path).removesuffix(".jsonl")


def find_refusals(max_files=500, since_days=365):
    """EVERY genuine refusal in the transcripts, oldest first.

    `learn_cap` wants only the newest observation per scope; CALIBRATION wants all of
    them, because each refusal is a free measurement of the true cumulative on its own
    day. One scan serves both so the two can never disagree about what counts as a
    refusal — in particular about the poisoned-source filter below.

    Bounded on purpose: newest-mtime-first, a file limit and an age limit, because this
    reads whole transcripts and must stay a rare operation. NEVER called from the
    statusline path.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(days=since_days)).isoformat()
    paths = []
    # subagent transcripts (<proj>/<sid>/subagents/[workflows/<wf>/]agent-*.jsonl) carry
    # real refusals of their PARENT session — 4 were invisible before 0.27.3
    for pat in ("*/*.jsonl", "*.jsonl", "*/*/subagents/*.jsonl",
                "*/*/subagents/workflows/*/*.jsonl"):
        paths.extend(glob.glob(os.path.join(TRANSCRIPTS_DIR, pat)))
    try:
        paths.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    except OSError:
        pass
    paths = paths[:max_files]
    observations = []
    scanned = 0
    for path in paths:
        try:
            f = open(path, "r", errors="ignore")
        except OSError:
            continue
        scanned += 1
        with f:
            for line in f:
                # cheap substring reject first: parsing every transcript line as JSON
                # to find a rare error turn is orders of magnitude slower.
                if "Budget has been exceeded" not in line:
                    continue
                m = KILL_RE.search(line)
                if not m:
                    continue
                try:
                    d = json.loads(line)
                except (json.JSONDecodeError, AttributeError):
                    continue
                # ONLY a real refusal counts. `isApiErrorMessage` is set by Claude Code
                # on the turn it writes for a rejected request; PROSE that merely quotes
                # the message — a note, a plan, an assistant explaining a past kill — has
                # no such marker. This matters: the first probe of this learner picked up
                # the error text out of the very session that was investigating it, and
                # would have "learned" the cap from a sentence rather than from the
                # gateway. Any conversation ABOUT a budget kill is a poisoned source.
                if d.get("isApiErrorMessage") is not True:
                    continue
                ts = d.get("timestamp") or ""
                scope = m.group("scope").lower()
                # The parenthesized token may be a FULL key on some gateways — collapse
                # to the last-4 hint ALWAYS, and redact the raw text the same way, so no
                # full secret can land in cap.json or in any printed output.
                ki = _key_identity()
                hint = ki.hint_of(m.group("keyhint") or "")
                disp = ki.hint_display(hint) if hint else ""
                raw = m.group(0)
                if m.group("keyhint"):
                    raw = raw.replace(m.group("keyhint"), disp or "<redacted>", 1)
                obs = {
                    "cap_usd": float(m.group("cap")),
                    "cost_at_kill_usd": float(m.group("cost")),
                    "scope": scope,
                    "label": m.group("label"),
                    "key_hint": disp,
                    "observed_at": ts,
                    "source_file": os.path.basename(path),
                    "sid": _transcript_sid(path),
                    "raw": raw[:300],
                }
                # The age limit the docstring promises: an observation older than the
                # cutoff is not evidence about the cap we are under today.
                if ts and ts < cutoff:
                    continue
                observations.append(obs)
    observations.sort(key=lambda o: o["observed_at"] or "")
    return {"observations": observations, "files_scanned": scanned,
            "files_available": len(paths)}


def learn_cap(max_files=500, since_days=365):
    """The newest refusal per scope AND per key hint, as a cacheable config record.

    Contract 2: `keys` maps each key's last-4 hint to its newest refusal; the legacy
    `key` slot stays as "newest key refusal overall" so old readers and every
    pre-existing test keep working. Returns a dict (never written here — the caller
    decides). A file's mtime only approximates its records' timestamps, so winners
    are chosen by the RECORD's own timestamp across everything scanned.
    """
    found = find_refusals(max_files=max_files, since_days=since_days)
    best = {}          # scope -> observation
    keys = {}          # hint -> observation (scope == "key" only)
    ki = _key_identity()
    for obs in found["observations"]:
        prev = best.get(obs["scope"])
        if prev is None or (obs["observed_at"] or "") >= (prev["observed_at"] or ""):
            best[obs["scope"]] = obs
        if obs["scope"] == "key":
            hint = ki.hint_from_display(obs.get("key_hint") or "")
            if hint:
                prevk = keys.get(hint)
                if prevk is None or (obs["observed_at"] or "") >= (prevk["observed_at"] or ""):
                    keys[hint] = obs
    return {
        "contract": 2,
        "learned_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "files_scanned": found["files_scanned"],
        "files_available": found["files_available"],
        "found": bool(best.get("key")),
        "key": best.get("key"),
        "keys": keys,
        "team": best.get("team"),
    }


LEARNED_FIELDS = ("contract", "learned_at", "files_scanned", "files_available",
                  "found", "key", "keys", "team")


def merge_learned(old, learned):
    """A fresh learn_cap() result replaces ONLY the refusal-derived fields; everything
    else in cap.json (hand-set fee, measured gap, connection.host_map) is kept. Before
    0.24.0 `cap --learn` wrote the learn result wholesale and dropped those fields."""
    old = old or {}
    out = {k: v for k, v in old.items()
           if k not in LEARNED_FIELDS and k != "lifted_from_contract"}
    out.update({k: learned[k] for k in LEARNED_FIELDS if k in learned})

    def _ts(o):
        return (o or {}).get("observed_at") or ""
    # Per key, the NEWEST record wins — and a record the scan no longer sees (its
    # transcript was pruned) is kept, never forgotten: an empty re-scan is not
    # evidence that a key has no cap.
    keys = {h: o for h, o in (old.get("keys") or {}).items() if isinstance(o, dict)}
    for h, o in (learned.get("keys") or {}).items():
        if isinstance(o, dict) and (h not in keys or _ts(o) >= _ts(keys[h])):
            keys[h] = o
    out["keys"] = keys
    for slot in ("key", "team"):
        prev, new = old.get(slot), learned.get(slot)
        if isinstance(prev, dict) and (not isinstance(new, dict) or _ts(prev) > _ts(new)):
            out[slot] = prev
    out["found"] = bool(out.get("key"))
    return out


def caps_for_hints(cfg=None, hints_with_spend=None, routes=None):
    """{hint: {"cap_usd", "approx"}}. A hint with spend but no refusal of its own
    inherits the newest sibling key's cap marked approx (≈) — sibling keys on the
    same gateway refused at one Max budget (spec decision 5)."""
    cfg = read_config() if cfg is None else cfg
    keys = (cfg or {}).get("keys") or {}
    out = {}
    for hint, obs in keys.items():
        if isinstance(obs, dict) and obs.get("cap_usd"):
            try:
                out[hint] = {"cap_usd": float(obs["cap_usd"]), "approx": False}
            except (TypeError, ValueError):
                continue
    # 0.24.0: inherit ONLY within a login route (user, 2026-11-26). A key with no
    # refusal of its own takes the newest refusal among keys sharing one of its
    # routes (gateway hosts); a key on another route, or with no known route,
    # inherits nothing — a missing denominator is honest, a borrowed one is not.
    routes = routes or {}
    for h in (hints_with_spend or ()):
        if not h or h in out:                    # None/empty hints are legacy rows
            continue
        mine = set(routes.get(h) or ())
        best = None
        for sib, obs in keys.items():
            if not isinstance(obs, dict) or not obs.get("cap_usd"):
                continue
            shared = mine & set(routes.get(sib) or ())
            if shared and (best is None
                           or (obs.get("observed_at") or "") > (best[1].get("observed_at") or "")):
                best = (sorted(shared)[0], obs)
        if best is not None:
            try:
                out[h] = {"cap_usd": float(best[1]["cap_usd"]), "approx": True,
                          "route": best[0]}
            except (TypeError, ValueError):
                continue
    return out


def _norm_ts(ts):
    """Canonical comparable form for ISO timestamps that may MIX formats: ledger delta
    ts are second-precision with a trailing 'Z', refusal observed_at comes from
    transcript JSON and may carry milliseconds ('...T10:00:00.500Z') or '+00:00'.
    Raw string compare misorders those ('.' < 'Z'), so both sides are normalised to a
    UTC datetime ISO string. Unparseable/non-str values pass through unchanged."""
    if not isinstance(ts, str) or not ts:
        return ts
    dt = _parse_ts(ts)
    if dt is not None:
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    return ts


def _delta_usd(d):
    """The delta's usd as a positive number, or None. bool is excluded (True would
    otherwise count as $1) and None/missing/non-numeric skip rather than crash."""
    usd = d.get("usd")
    if isinstance(usd, bool) or not isinstance(usd, (int, float)) or usd <= 0:
        return None
    return usd


def is_premature(refusal, deltas):
    """True iff some delta with hint == refusal key hint, same UTC day, ts > refusal ts, usd > 0.

    `deltas` = the existing `deltas_out` stream of `collect`/`read_history`.
    A refusal is premature when, later the same UTC day, a cumulative on the same
    key hint rose (any session). The last refusal of a day not followed by such
    spend is the real wall.
    """
    if not isinstance(refusal, dict):
        return False
    # the refusal may carry the display form (sk-...aaaa) or the bare hint (aaaa)
    raw_hint = refusal.get("key_hint") or refusal.get("hint") or ""
    ref_hint = _key_identity().hint_of(raw_hint) or raw_hint
    if not ref_hint:
        return False
    ref_ts = refusal.get("observed_at") or refusal.get("ts")
    if not ref_ts:
        return False
    ref_n = _norm_ts(ref_ts)
    if not isinstance(ref_n, str):
        return False                     # unparseable refusal time: not comparable -> not premature
    ref_day = ref_n[:10]

    for d in deltas:
        if not isinstance(d, dict):
            continue
        if d.get("hint") != ref_hint:
            continue
        d_n = _norm_ts(d.get("ts"))
        if not isinstance(d_n, str) or d_n[:10] != ref_day:
            continue
        if d_n <= ref_n:
            continue
        if _delta_usd(d) is None:
            continue
        return True
    return False


def _compute_premature_and_serving(cfg, day, deltas):
    """Compute premature flag and serving session count for each refusal on `day`."""
    ki = _key_identity()
    result = {}
    for o in ((cfg or {}).get("keys") or {}).values():
        if not isinstance(o, dict) or str(o.get("observed_at") or "")[:10] != day:
            continue
        hint = ki.hint_of(o.get("key_hint") or "")
        if not hint:
            continue
        raw_cost = o.get("cost_at_kill_usd")
        if raw_cost is None:
            continue
        try:
            cost = float(raw_cost)
        except (TypeError, ValueError):
            continue

        # Check if premature
        premature = is_premature(o, deltas)

        # Count distinct sessions with deltas on this hint after the refusal
        serving_sids = set()
        ref_n = _norm_ts(o.get("observed_at") or o.get("ts"))
        for d in deltas:
            if not isinstance(d, dict):
                continue
            if d.get("hint") != hint:
                continue
            d_n = _norm_ts(d.get("ts"))
            if not isinstance(d_n, str) or d_n[:10] != day:
                continue
            if not isinstance(ref_n, str) or d_n <= ref_n:
                continue
            if _delta_usd(d) is None:
                continue
            sid = d.get("sid")
            if sid:
                serving_sids.add(sid)

        result[hint] = {
            "cost_usd": cost,
            "at": str(o["observed_at"])[11:16] + "Z",
            "premature": premature,
            "serving": len(serving_sids),
        }
    return result


def refusals_on(cfg, day, deltas=None):
    """{hint: {"cost_usd", "at", "premature": bool, "serving": int}} for keys whose
    newest recorded refusal is FROM `day`: the gateway's own `Current cost` —
    authoritative where this machine's ledger is only a floor (other clients on the
    same key are invisible here). 0.26.0 replaces the pooled-budget heuristic, which
    read exactly that gap as a shared cap (2026-11-25).

    If `deltas` is provided (the deltas_out stream from read_history), the
    `premature` and `serving` fields are computed."""
    if deltas is not None:
        return _compute_premature_and_serving(cfg, day, deltas)

    ki = _key_identity()
    out = {}
    for o in ((cfg or {}).get("keys") or {}).values():
        if not isinstance(o, dict) or str(o.get("observed_at") or "")[:10] != day:
            continue
        hint = ki.hint_of(o.get("key_hint") or "")
        raw_cost = o.get("cost_at_kill_usd")
        if raw_cost is None:
            continue
        try:
            cost = float(raw_cost)
        except (TypeError, ValueError):
            continue
        if hint:
            out[hint] = {"cost_usd": cost, "at": str(o["observed_at"])[11:16] + "Z"}
    return out


def learned_cap(auto_learn=False):
    """The learned per-key cap and its provenance, or (None, provenance-or-None).

    auto_learn=True performs the ONE first-run scan when no config exists yet. The
    result is written even when nothing was found, so a machine that has never hit the
    cap does not re-scan every transcript on every invocation. `cap --learn` re-scans on
    demand; that is what "the daily budget cap changed" should run.
    """
    cfg = read_config()
    if auto_learn and (cfg is None or cfg.get("lifted_from_contract")):
        # first run, or a contract-1 file whose single refusal was only lifted in
        # memory: scan once and persist real per-key records (never on the fast path)
        cfg = merge_learned(cfg, learn_cap())
        write_config(cfg)
    if not cfg:
        return None, None
    key = cfg.get("key")
    if not key or not key.get("cap_usd"):
        return None, cfg
    return float(key["cap_usd"]), cfg


# --- the gateway markup -------------------------------------------------------
# Claude Code's own `total_cost_usd` prices tokens at Anthropic LIST rates, and it is
# RIGHT: reconstructing a session from its own usage records reproduces that figure (one
# session measured 0.9996 of it, median 1.0207 across 14). We report that number
# faithfully. A RESELLING GATEWAY (LiteLLM and friends) may nonetheless bill a different
# amount for the same tokens, and then the ledger is accurate about cost while being
# useless as a predictor of the refusal — the only number that actually stops the work.
#
# So the markup is deliberately NOT a correction to our figure. It is a second,
# separately-labelled axis, learned from external evidence, and its DEFAULT IS EXACTLY
# 1.0 — meaning ordinary first-party Claude Code (no gateway, no cap, no refusals ever)
# resolves identity, renders byte-identical output, and cannot acquire a markup, because
# the only thing it can be learned from is a gateway refusal message that will never
# exist. Compatibility here is structural, not a flag someone has to remember to unset.

MARKUP_MIN_DAYS = 5          # below this, one odd day sets the factor
MARKUP_MAX_CV = 0.25         # above this the ratio is noise, not a rate
MARKUP_IDENTITY = 1.0

# --- the phantom BASIS --------------------------------------------------------
# The phantom is Claude Code's own `cost.total_cost_usd` for a free-lane session, so our code
# never chooses Opus: the basis is whatever model id the free-agents proxy spoofs
# (`claude-opus-5-5`) prices at on Anthropic's table, and the ledger stores a DOLLAR figure, not
# tokens. Re-basing it therefore cannot be a re-pricing of stored data — it is a factor applied
# at display time, and the stored figure is never overwritten.
#
# Why the Sonnet factor is exactly 0.5 and not an estimate: on the official table Opus 5.5 is
# $4/$20 and Sonnet 5.5 is $2/$10, and BOTH define their cache multipliers relative to their own
# input rate (cache_read 0.05x, cache_write_5m 1.25x, cache_write_1h 2.0x). So every token type
# on Sonnet 5.5 is exactly half of Opus 5.5 — independent of the token mix, which is what makes
# the conversion exact rather than mix-dependent.
PHANTOM_BASIS_OPUS = 1.0
PHANTOM_BASIS_SONNET = 0.5


# 0.38.0: what is DISPLAYED is the stored figure x phantom_basis_factor() = basis x cache.
# The stored figure (ledger field 4) is the client's own: the free lane reports no cache reads, so
# every turn's whole context is priced as fresh Opus 5.5 input. Sonnet 5.5 is exactly half of Opus 5.5
# in budget-tally's table.
# 0.39.0: the cache share is MEASURED, not simulated. 0.38.0's 0.095 simulated ideal caching (the
# context only grows, every turn hits the cache) and under-counted totals by ~29%. Real paid sessions
# pay 5-minute cache misses, compaction resets and 1-hour writes at 2x: measured 2026-12-18 over 141
# paid claude-opus-5-5 sessions that really cached, actual / uncached cost was 0.134 cost-weighted
# (median 0.125, p10 0.094, p90 0.195). Cost-weighted, because a total sums sessions. This is the
# built-in default; `calibrate --learn-phantom-cache` measures this machine's own and stores it.
PHANTOM_CACHE_FACTOR = 0.134
PHANTOM_CACHE_MIN_SESSIONS = 20
PHANTOM_CACHE_REFERENCE_MODEL = "claude-opus-5-5"    # the phantom's own basis prices the share
_PHANTOM_CACHE_OFF = ("off", "none", "uncached", "no")
_PHANTOM_WARNED = set()


def _phantom_setting(env_name, key):
    """(raw, source) of the setting, lower-cased: the environment wins over config
    `phantom.<key>`; None = unset. The source is returned so a warning names the one that
    is actually set, not both spellings."""
    env = os.environ.get(env_name)
    if env and env.strip():
        return env.strip().lower(), env_name
    try:
        cfg = read_config() or {}
    except Exception:
        cfg = {}
    ph = cfg.get("phantom")
    if not isinstance(ph, dict):
        ph = {}
    val = ph.get(key)
    if val is None:
        return None, None
    return str(val).strip().lower(), f"phantom.{key}"


def _parse_basis(raw):
    """(factor, name) for a basis value; None when it is not one (unset reads as the default)."""
    basis = raw or "sonnet"
    if basis in ("sonnet", "sonnet-5.5", "sonnet-5"):
        return PHANTOM_BASIS_SONNET, "Sonnet 5.5"
    if basis in ("opus", "opus-5.5", "opus-5", "stored", "as-recorded"):
        return PHANTOM_BASIS_OPUS, "Opus 5.5"
    try:
        v = float(basis)
    except ValueError:
        return None
    # finite too: "inf" parses as a float above 0 and would make every saved figure infinite
    return (v, f"custom ×{v:g}") if 0 < v < float("inf") else None


def _measured_cache_share():
    """The share `calibrate --learn-phantom-cache` stored, or None. Tool-written state, not a user
    override: an unusable value reads as absent (the built-in default applies) and never blocks."""
    try:
        ph = (read_config() or {}).get("phantom")
    except Exception:
        return None
    slot = ph.get("cache_measured") if isinstance(ph, dict) else None
    v = slot.get("share") if isinstance(slot, dict) else None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v) if 0 < v <= 1 else None


def _default_cache_share():
    """What "caching assumed" means here: the measured share when one is stored, else the built-in."""
    measured = _measured_cache_share()
    return PHANTOM_CACHE_FACTOR if measured is None else measured


def _parse_cache(raw):
    """The caching share for a cache value; None when it is not one (unset reads as the default)."""
    if raw in (None, "", "assumed", "on", "default"):
        return _default_cache_share()
    if raw in _PHANTOM_CACHE_OFF:
        return 1.0
    try:
        v = float(raw)
    except ValueError:
        return None
    return v if 0 < v <= 1 else None


_PHANTOM_SETTINGS = (
    ("COST_TRACKER_PHANTOM_BASIS", "basis", _parse_basis, "sonnet, opus or a number above 0"),
    ("COST_TRACKER_PHANTOM_CACHE", "cache", _parse_cache, "assumed, off or a number in (0, 1]"),
)


def phantom_override_problem():
    """Why a SET phantom setting is invalid, naming the env var or config key that holds it; None
    when every setting is valid or unset. main() refuses every command but the status line render
    on it (0.38.2: a typo'd basis used to double every saved figure without a word)."""
    for env_name, key, parse, allowed in _PHANTOM_SETTINGS:
        raw, source = _phantom_setting(env_name, key)
        if raw not in (None, "") and parse(raw) is None:
            return f"invalid phantom {key} {raw!r} from {source} (use {allowed})"
    return None


def _phantom_value(env_name, key, parse):
    """The setting's parsed value. Only the status line render reaches an invalid one (main()
    refuses the rest): it names the setting on stderr once and draws at the default."""
    raw, source = _phantom_setting(env_name, key)
    v = parse(raw)
    if v is not None:
        return v
    if (raw, source) not in _PHANTOM_WARNED:
        _PHANTOM_WARNED.add((raw, source))
        print(f"cost-tracker: ignoring invalid phantom {key} setting {raw!r} from {source}; "
              f"using the default", file=sys.stderr)
    return parse(None)


def _phantom_basis_part():
    """(factor, name) of the basis alone: sonnet (the default), opus, or a bare number above 0."""
    return _phantom_value("COST_TRACKER_PHANTOM_BASIS", "basis", _parse_basis)


def phantom_cache_factor():
    """What a run that cached would have paid, as a share of the uncached price: the measured
    default, 1.0 for off/none/uncached, or a number in (0, 1]."""
    return _phantom_value("COST_TRACKER_PHANTOM_CACHE", "cache", _parse_cache)


def phantom_basis_factor():
    """Factor for rendering the savings axis: basis x cache. `opus` + cache `off` is the stored
    figure's own basis and changes nothing; the default is Sonnet 5.5 with caching assumed."""
    # unreachable: _parse_basis(None)/_parse_cache(None) each return the default, never None
    basis_part = _phantom_basis_part() or (1.0, "Sonnet 5.5")
    return basis_part[0] * (phantom_cache_factor() or 0.0)


def phantom_basis_name():
    _, base = _phantom_basis_part() or (1.0, "Sonnet 5.5")   # unreachable: basis parse(None) is the default
    cache = phantom_cache_factor()
    if base == "Opus 5.5" and cache == 1.0:
        return "Opus 5.5 (as recorded)"
    if cache == _default_cache_share():
        return f"{base}, caching assumed"
    return f"{base}, " + ("uncached" if cache == 1.0 else f"caching ×{cache:g}")


def measure_phantom_cache(days=30, min_sessions=PHANTOM_CACHE_MIN_SESSIONS):
    """What caching really cost this machine's paid Claude sessions, as a share of their uncached
    price: {share (cost-weighted), median, sessions, excluded, window_days}, plus `reason` when
    fewer than `min_sessions` sessions count.

    A session counts when it has >= 20 distinct messages and read >= 50% of its input from cache;
    one that read less did not really cache (a free lane reporting a Claude model id) and is
    `excluded`. Every session is priced with the reference model's multipliers, so the share
    reflects the token shape alone."""
    rate = _budget_tally().rate_for(PHANTOM_CACHE_REFERENCE_MODEL) or {}
    inp = rate.get("input") or 0
    if not inp:
        return {"sessions": 0, "excluded": 0, "window_days": days,
                "reason": f"no price for {PHANTOM_CACHE_REFERENCE_MODEL}"}
    cw5, cw1, cr_m = (rate["cache_write_5m"] / inp, rate["cache_write_1h"] / inp,
                      rate["cache_read"] / inp)
    out_m = rate["output"] / inp
    since = time.time() - days * 86400
    shares, act_sum, unc_sum, excluded = [], 0.0, 0.0, 0
    for path in glob.glob(os.path.join(TRANSCRIPTS_DIR, "*", "*.jsonl")):
        try:
            if os.path.getmtime(path) < since:
                continue
            usages = {}
            with open(path, errors="replace") as f:
                for line in f:
                    if '"usage"' not in line:
                        continue
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    m = r.get("message") if isinstance(r, dict) else None
                    if (r.get("type") != "assistant" or not isinstance(m, dict)
                            or not str(m.get("model") or "").startswith("claude-")):
                        continue
                    usages[m.get("id") or len(usages)] = m.get("usage") or {}
        except OSError:
            continue
        if len(usages) < 20:
            continue
        act = unc = read = fresh = 0.0
        for u in usages.values():
            i = u.get("input_tokens") or 0
            r_ = u.get("cache_read_input_tokens") or 0
            c1 = (u.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0
            c5 = max((u.get("cache_creation_input_tokens") or 0) - c1, 0)
            o = u.get("output_tokens") or 0
            act += i + c5 * cw5 + c1 * cw1 + r_ * cr_m + o * out_m
            unc += i + c5 + c1 + r_ + o * out_m
            read += r_
            fresh += i + c5 + c1 + r_
        if not unc:
            continue
        if not fresh or read / fresh < 0.5:
            excluded += 1
            continue
        shares.append(act / unc)
        act_sum += act
        unc_sum += unc
    out = {"sessions": len(shares), "excluded": excluded, "window_days": days}
    if shares:
        out["share"] = round(act_sum / unc_sum, 4)
        out["median"] = round(_median(shares), 4)
    if len(shares) < min_sessions:
        out["reason"] = (f"{len(shares)} paid session(s) that really cached in the last {days} "
                         f"day(s); at least {min_sessions} are needed")
    return out


def _cache_source():
    """Where the caching share in use comes from: env, config, measured or built-in."""
    raw, source = _phantom_setting("COST_TRACKER_PHANTOM_CACHE", "cache")
    if raw not in (None, "", "assumed", "on", "default"):
        return source
    return "measured" if _measured_cache_share() is not None else "built-in"


def cmd_phantom_cache(args):
    m = measure_phantom_cache(days=args.phantom_days)
    if args.learn_phantom_cache:
        if m.get("reason") or "share" not in m:
            print("cost-tracker: no caching share recorded — " + m.get("reason", "nothing measured"))
            return 0
        cfg = read_config() or {"contract": CONTRACT}
        ph = cfg.get("phantom") if isinstance(cfg.get("phantom"), dict) else {}
        ph["cache_measured"] = {
            "share": m["share"], "median": m["median"], "sessions": m["sessions"],
            "window_days": m["window_days"],
            "measured_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        cfg["phantom"] = ph
        if not write_config(cfg):
            print(f"cost-tracker: could not write {CONFIG_PATH}", file=sys.stderr)
            return 1
        print(f"cost-tracker: recorded a caching share of {m['share']:.4f} from {m['sessions']} paid "
              f"session(s) over {m['window_days']} day(s) (median {m['median']:.4f}). It is now the "
              f"default; COST_TRACKER_PHANTOM_CACHE or phantom.cache still override it.")
        return 0
    doc = {"measured": m, "in_use": phantom_cache_factor(), "in_use_source": _cache_source(),
           "built_in": PHANTOM_CACHE_FACTOR}
    if args.json:
        print(json.dumps(doc, indent=2))
        return 0
    if "share" in m:
        print(f"measured caching share: {m['share']:.4f} cost-weighted (median {m['median']:.4f}) over "
              f"{m['sessions']} paid session(s) in {m['window_days']} day(s); {m['excluded']} that "
              f"barely cached left out")
    if m.get("reason"):
        print("not enough to learn from: " + m["reason"])
    print(f"in use: {doc['in_use']:.4f} ({doc['in_use_source']}); built-in {PHANTOM_CACHE_FACTOR}")
    if "share" in m and not m.get("reason"):
        print("record it as the default with: cost-tracker calibrate --learn-phantom-cache")
    return 0


def _median(xs):
    s = sorted(xs)
    if not s:
        return None
    mid = len(s) // 2
    return s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2.0


def measure_markup(cal):
    """What this gateway bills per dollar of list price, from `calibrate` rows.

    MEDIAN of the per-day gateway/ours ratios, not a ratio of the sums: a single
    partially-covered day would otherwise drag the rate, and the whole point is a figure
    steady enough to trust.

    The CV gate is what makes this honest. A markup is a claim that ONE multiplicative
    constant explains the gap; if the per-day ratios scatter, that claim is false and the
    right answer is to learn nothing rather than to publish an average of unlike things.
    Measured on the machine this was built on: 19 days, ratios 1.205-1.289, CV 0.0525 —
    well inside the gate, and 4x tighter as a multiplicative model (CV 0.0178) than as an
    additive one (0.0752), which is the evidence that it IS a rate and not a fixed fee.
    """
    # The GAP is measured on top of list x FEE (0.12.0): the fee is published and deterministic,
    # so it is divided out first and only what nobody has explained is left in the ratio.
    fee = float(cal.get("fee") or MARKUP_IDENTITY)
    ratios = [r["gateway_usd"] / (r["ours_usd"] * fee)
              for r in cal.get("days", [])
              if r.get("verdict") != "no-data" and r.get("ours_usd")
              and r.get("gateway_usd")]
    n = len(ratios)
    if not n:
        return {"factor": None, "n_days": 0, "cv": None,
                "reason": "no calibrated day has both a gateway figure and one of ours"}
    med = _median(ratios)
    mean = sum(ratios) / n
    var = sum((x - mean) ** 2 for x in ratios) / n
    cv = (var ** 0.5 / mean) if mean else None
    out = {"factor": round(med, 4), "n_days": n,
           "cv": (round(cv, 4) if cv is not None else None),
           "ratio_min": round(min(ratios), 4), "ratio_max": round(max(ratios), 4),
           "reason": None}
    if n < MARKUP_MIN_DAYS:
        out["reason"] = (f"only {n} calibrated day(s); needs {MARKUP_MIN_DAYS} before one "
                         "day stops being able to set the rate")
    elif cv is not None and cv > MARKUP_MAX_CV:
        out["reason"] = (f"the per-day ratios scatter too much (CV {cv:.3f} > "
                         f"{MARKUP_MAX_CV}) to be a single rate")
    elif med is not None and med < 1.0:
        # Ours ABOVE the gateway is not a markup. A refusal is a lower bound on the day,
        # so this is the expected shape of a well-behaved account, not a discount.
        out["reason"] = ("we already report at or above the gateway — nothing to mark up")
    return out


def learned_markup():
    """(factor, provenance) from the config file, or (None, None). Never scans."""
    cfg = read_config()
    if not cfg:
        return None, None
    m = cfg.get("markup")
    if not isinstance(m, dict) or not m.get("factor"):
        return None, cfg
    try:
        f = float(m["factor"])
    except (TypeError, ValueError):
        return None, cfg
    return (f, cfg) if f > 0 else (None, cfg)


def markup_factor():
    """The FEE the session's gateway charges per dollar of list price. 1.0 unless the session is
    routed through a gateway AND a fee is known for it (0.12.0).

    Resolution (bin/cost_connection.py): COST_TRACKER_FEE / COST_TRACKER_MARKUP override ->
    a fee set by hand (`cost-tracker fee --set`) -> the published fee of a registered provider
    (config/providers.json) -> 1.0. A subscription, Console-key or cloud-provider session is at
    list price whatever this machine's config says: the fee belongs to the reseller.
    The measured GAP is a separate axis (gap_factor) and never feeds this.
    """
    try:
        return float(connection()["fee"]) or MARKUP_IDENTITY
    except Exception:
        return MARKUP_IDENTITY


def gap_factor():
    """The measured, UNEXPLAINED ratio on top of list x fee (from `calibrate --learn-gap`), or
    None. Reported separately; warnings project with it unless COST_TRACKER_APPLY_GAP=0."""
    try:
        g = connection().get("gap")
    except Exception:
        return None
    return float(g) if g and g > 0 else None


def cap_usd(auto_learn=False):
    """The daily cap, or None. None is a real answer, not zero.

    Resolution order, most explicit first:
      1. COST_TRACKER_CAP_USD / BUDGET_TALLY_CAP_USD — a deliberate override always wins.
      2. the cap LEARNED from the gateway's own refusal message (see learn_cap).
      3. None — spend prints with no denominator rather than an invented one.
    Never probes the network, and never scans transcripts unless auto_learn is set, so
    the statusline path stays cheap.
    """
    for var in ("COST_TRACKER_CAP_USD", "BUDGET_TALLY_CAP_USD"):
        raw = os.environ.get(var)
        if raw:
            try:
                v = float(raw)
            except ValueError:
                continue
            if v > 0:
                return v
    try:
        conn = connection()
    except Exception:
        conn = {"kind": "gateway"}
    # A refusal-learned DAILY key cap is a property of a reselling gateway. A subscription
    # (percent windows), a Console key (monthly tier cap) or a cloud provider never has one,
    # and inheriting this machine's learned $40 would invent a ceiling that does not exist.
    if conn.get("kind") != "gateway":
        return conn.get("cap_usd") if conn.get("cap_kind") == "spend-limit" else None
    cap, _cfg = learned_cap(auto_learn=auto_learn)
    return cap


# --- parsing -----------------------------------------------------------------

_KI_MODULE = None


def _key_identity():
    """bin/key_identity.py, loaded by path (same loader shape as _connection()).
    Owns the last-4-hint format (HINT_RE) so the ledger parser and the probe
    module cannot drift apart."""
    global _KI_MODULE
    if _KI_MODULE is None:
        import importlib.util
        from importlib.machinery import SourceFileLoader
        here = os.path.dirname(os.path.realpath(__file__))
        loader = SourceFileLoader("key_identity", os.path.join(here, "key_identity.py"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        if spec is None or spec.loader is None:
            raise ImportError("cannot load key_identity.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[loader.name] = mod
        loader.exec_module(mod)
        _KI_MODULE = mod
    return _KI_MODULE


class Record:
    """One parsed ledger record. `valid` False means QUARANTINED with a reason."""

    __slots__ = ("session_id", "valid", "reason", "day", "cum", "baseline",
                 "phantom", "phantom_base", "axis", "raw", "reset_anchored",
                 "key_hint", "key_split", "pid", "reset_recovered",
                 "key_split_inferred", "day_override")

    def __init__(self, session_id, raw, valid, reason="", day=None, cum=0.0,
                 baseline=0.0, phantom=None, axis="", reset_anchored=False,
                 phantom_base=None, key_hint=None, key_split=None, pid=None,
                 reset_recovered=False, key_split_inferred=None, day_override=None):
        self.session_id = session_id
        self.raw = raw
        self.valid = valid
        self.reason = reason
        self.day = day
        self.cum = cum
        self.baseline = baseline
        self.phantom = phantom
        self.axis = axis
        # The last-4 hint of the key that paid at record time (trailing `k=`
        # token), or None on legacy rows — legacy spend is `unattributed`.
        self.key_hint = key_hint
        # True when the session's own cumulative RESET below its carried-in baseline —
        # a resumed session, whose spend is anchored at the reset instead.
        self.reset_anchored = reset_anchored
        # 0.14.0: the phantom carried INTO self.day (ledger field 5). None on legacy
        # 4-field lines, which keep the full-anchor behaviour and self-heal at midnight.
        self.phantom_base = phantom_base
        # 0.23.0 counter streams: p=<pid> tag on history rows; reset_recovered marks a
        # reset whose pre-drop spend the history streams accounted for; day_override is
        # the stream-summed day figure for history groups (None on ledger records).
        # Assigned BEFORE key_split: the default reads day_usd, which reads day_override.
        self.pid = pid
        self.reset_recovered = reset_recovered
        self.key_split_inferred = key_split_inferred if key_split_inferred is not None else {}
        self.day_override = day_override
        # {hint: day_usd} — how THIS record's day spend splits across keys. A
        # single-row record is one key; a history group that rotated keys mid-day
        # gets the per-row delta attribution (read_history computes it). Empty =>
        # unattributed. Invariant: sum(key_split.values()) == day_usd.
        # Assigned LAST: the default reads day_usd, which needs the fields above.
        self.key_split = key_split if key_split is not None else (
            {key_hint: self.day_usd} if key_hint else {})

    @property
    def day_usd(self):
        """Spend attributable to self.day — the delta over the baseline carried
        into that day. NOT the lifetime cumulative: charging a multi-day
        session's whole lifetime to the day it last rendered once showed a
        4-day $75 session as 189% of a $40 cap.

        RESET-ANCHORED case: when a session is RESUMED, Claude Code's
        total_cost_usd restarts at 0, so the incoming cumulative can be BELOW the
        baseline carried into the day. The baseline then describes a counter that
        no longer exists, and the spend accrued since the reset is the cumulative
        itself. Subtracting the stale baseline yields a negative number; clamping
        that to 0 (what budget-tally did) reports the day as free. Measured on
        session e4d10d09, 2026-08-26: cumulative reached $16.07 against a stale
        baseline of $17.35, so the day was reported as $0.00. Anchoring at the
        reset recovers it. The known cost is that any spend EARLIER the same day,
        before the reset, is not recoverable from the ledger — so this figure is a
        floor, and it is labelled as one wherever it is printed.

        0.23.0: for history groups day_usd is instead the sum of the group's
        counter-stream deltas (read_history sets day_override), so a mid-day reset
        whose pre-drop rows are in the history log is recovered, not floored. The
        floor semantics above remain for ledger-only records (no history rows)."""
        if not self.valid or self.axis in ("local", "zero"):
            return 0.0
        if self.day_override is not None:
            # 0.23.0: history groups book the sum of their counter-stream deltas.
            return self.day_override
        if self.reset_anchored:
            return self.cum
        return self.cum - self.baseline

    @property
    def lifetime_usd(self):
        """The session axis: cumulative cost since the session began."""
        if not self.valid or self.axis == "local":
            return 0.0
        return self.cum

    @property
    def day_phantom(self):
        """Phantom attributable to self.day — the delta over the phantom baseline
        carried into that day (ledger field 5, 0.14.0), NOT the lifetime anchor.
        Charging a multi-day free session's whole anchor to the day it last rendered
        is the same defect day_usd documents for the booked axis (measured 2026-10-13:
        c441f503 carried ~$73.77 of pre-midnight phantom into "today saved").
        Legacy 4-field lines have no field 5; they keep the full-anchor behaviour and
        self-heal at the next UTC midnight. Clamped at 0: a resume can restart the
        phantom counter below the carried-in baseline (the same shape day_usd anchors
        at a reset), and the clamp undercounts only that case."""
        if self.phantom is None:
            return None
        if self.phantom_base is None:
            return self.phantom
        return max(0.0, self.phantom - self.phantom_base)


def _valid_date(s):
    if not DATE_RE.match(s):
        return False
    try:
        date.fromisoformat(s)
    except ValueError:
        return False       # shape-valid but not a real date, e.g. 2026-13-45
    return True


def quarantine_day(raw):
    """The UTC day a quarantined record still names, or None when none is recoverable.

    A history row whose timestamp came out EMPTY (58 rows, 2026-11-19..22) shifts every
    field one column left — the day is still there, one token early. Taking the first
    token that is a real bare date recovers it; an ISO timestamp never matches DATE_RE."""
    for tok in (raw or "").split():
        if _valid_date(tok):
            return tok
    return None


def scope_quarantine(quarantined, days):
    """Only the quarantined records that can belong to `days`. A record whose day is
    recoverable and OUTSIDE the period cannot affect it, so it must not mark the period
    incomplete; a record with no recoverable day is kept (it might belong here)."""
    days = set(days)
    out = []
    for q in quarantined:
        d = quarantine_day(q.get("raw"))
        if d is None or d in days:
            out.append(q)
    return out


def parse_ledger_fields(session_id, fields, raw):
    """Apply the validation rules in a fixed order, so a record with two
    problems always reports the same one.

    A trailing `k=<hint>` token (the paying key's last 4 chars, appended by
    cost-ledger-capture.sh) is peeled off FIRST, so even an all-digit hint can
    never be mistaken for a numeric field. Legacy lines without the token parse
    byte-for-byte as before; old prefix readers (budget-tally reads fields
    0..2) never see the token at all."""
    fields = list(fields)
    key_hint = None
    if fields and fields[-1].startswith("k="):
        key_hint = fields.pop()[2:]
        if not _key_identity().HINT_RE.match(key_hint or ""):
            return Record(session_id, raw, False, "bad-key-hint")
    if len(fields) < 2:
        return Record(session_id, raw, False, "too-few-fields")
    if len(fields) > 6:
        return Record(session_id, raw, False, "too-many-fields")
    if not _valid_date(fields[0]):
        # A history line starts with an ISO timestamp and lands here — which is
        # why history is kept OUTSIDE the ledger dir. Structural, not luck.
        return Record(session_id, raw, False, "bad-date")
    nums = []
    for f in fields[1:]:
        try:
            nums.append(float(f))
        except ValueError:
            return Record(session_id, raw, False, "non-numeric")
    cum = nums[0]
    baseline = nums[1] if len(nums) >= 2 else 0.0
    phantom = nums[2] if len(nums) >= 3 else None
    # 0.14.0 field 5: the phantom carried into the day. Absent on legacy lines.
    phantom_base = nums[3] if len(nums) >= 4 else None
    if cum < 0 or baseline < 0:
        return Record(session_id, raw, False, "negative-cost")
    # A cumulative BELOW its own carried-in baseline is not corruption, and this is
    # the whole reason the earlier "baseline-exceeds-cumulative" quarantine existed:
    # cum is a lifetime cumulative, so it can only fall if the COUNTER RESTARTED.
    # Two distinct restarts, told apart by whether any spend is reported at all:
    #
    #   cum == 0, baseline > 0  -> a zero-cost render. AMBIGUOUS before 2026-08-29:
    #       either a local render (the endpoint gate zeroes the cost) or a resumed
    #       session whose counter has restarted but not yet billed a turn. Field 4
    #       disambiguates it, and field 4 did not exist before that date — so a
    #       3-field zero is honestly `zero`, not asserted to be local. Either way it
    #       contributes $0.
    #   0 < cum < baseline      -> a RESUMED session, counter restarted and already
    #       billing. Measured on sessions 960b07ca (2026-08-24) and e4d10d09
    #       (2026-08-26). The baseline now describes a counter that no longer exists,
    #       so the day is anchored at the reset — see Record.day_usd.
    ambiguous_zero = (cum == 0.0 and baseline > 0.0 and phantom is None)
    counter_reset = (0.0 < cum < baseline)
    if phantom is not None and cum == 0.0:
        axis = "local"                 # field 4 present: unambiguously a local render
    elif ambiguous_zero:
        axis = "zero"
    else:
        axis = "cloud"
    return Record(session_id, raw, True, "", fields[0], cum, baseline, phantom, axis,
                  reset_anchored=counter_reset, phantom_base=phantom_base,
                  key_hint=key_hint)


def parse_ledger_line(session_id, text):
    fields = text.split()
    return parse_ledger_fields(session_id, fields, text.strip())


def _utc_day_start(day):
    """Epoch seconds of `day` 00:00 UTC — the mtime floor for a today-scoped read."""
    d = date.fromisoformat(day)
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp()


def read_ledger(mtime_floor=None):
    """Every record currently in the ledger dir, valid or quarantined.

    mtime_floor: epoch seconds — files last modified BEFORE it are never opened. The
    per-session file is OVERWRITTEN every render with the CURRENT day's row, so a file
    not written since the floor cannot hold a row at or after it; a caller scoped to
    "today" passes _utc_day_start(TODAY) instead of opening every file ever written
    (2026-12-16 outage: ~1,450 files x 50-70 ms per refresh = 110.9 s of a 121.9 s run
    against the engine's 30 s timeout)."""
    out = []
    try:
        names = sorted(os.listdir(LEDGER_DIR))
    except OSError:
        return out
    for name in names:
        if name.endswith(".tmp") or name.startswith("."):
            continue
        path = os.path.join(LEDGER_DIR, name)
        if mtime_floor is not None:
            try:
                if os.path.getmtime(path) < mtime_floor:
                    continue
            except OSError:
                pass                    # unstatable: let the open below decide
        try:
            if not os.path.isfile(path):
                continue
            with open(path, "r", errors="ignore") as f:
                text = f.read()
        except OSError:
            continue
        if not text.strip():
            out.append(Record(name, "", False, "empty"))
            continue
        out.append(parse_ledger_line(name, text))
    return out


def _archive_lines(archive_since):
    """Rows of the capture trim's gzipped monthly archives (0.28.0), oldest file first, for
    months >= archive_since's month (a row of month M sits in archive M or later, never
    earlier). None = no archives — the statusline path."""
    if not archive_since:
        return
    import gzip                              # lazy: the statusline path never needs it
    stem = HISTORY_PATH[:-4] if HISTORY_PATH.endswith(".log") else HISTORY_PATH
    for p in sorted(glob.glob(glob.escape(stem) + "-[0-9][0-9][0-9][0-9]-[0-9][0-9].log.gz")):
        if p[-14:-7] < archive_since[:7]:
            continue
        try:
            with gzip.open(p, "rt", errors="replace") as g:   # bad bytes -> quarantined
                yield from g
        except (OSError, EOFError) as e:
            # a torn archive must not hide the rest — but say so: its rows were
            # trimmed out of the live log and are gone from the reconstruction
            print(f"warning: history archive unreadable, skipped: {p} ({e})", file=sys.stderr)
            continue


def _chain_lines(*sources):
    for s in sources:
        yield from s


def read_history(apply_corrections=True, deltas_out=None, archive_since=None, unanchored_out=None):
    """Group history rows by (session_id, utc_date), LAST row per group wins.

    Rows are cumulative snapshots, so summing rows would multiply-count a
    session by however many times its statusline rendered. Grouping is the
    whole point: D15's rule is group by (session_id, UTC day) and sum groups.

    0.23.0 counter streams: within a session the rows form one or more monotone
    counter streams (a resume/relaunch starts a new one). The day's spend is the
    sum of every stream's growth on that day, so a mid-day counter reset no longer
    discards the pre-reset spend. Rows tagged p=<pid> continue their process's
    stream exactly; legacy untagged rows use the inference rules in the loop.
    """
    groups = {}
    quarantined = []
    # A reset is only fully visible in the ROW SEQUENCE. Anchoring on the final row
    # alone misses the case where the counter restarted mid-day and then climbed back
    # ABOVE the stale baseline before the last render — session 960b07ca on 2026-08-24
    # went 0 -> 1.11 -> 3.68 -> 15.998 against a baseline of 3.614, so its final row
    # looks ordinary and the day was under-counted by exactly that stale $3.61. Per
    # (session, day) we therefore remember the highest cumulative seen and whether it
    # ever went DOWN. Rows with cum == 0 are skipped: a local render legitimately
    # reports 0 and would otherwise look like a reset on every single row.
    peak = {}
    reset_seen = set()
    # Per-key attribution (per-key budgets): rows are cumulative snapshots in file
    # order, so the delta between consecutive rows of a (session, day) group was
    # billed under the key of the LATER row. Accumulate those deltas per hint so a
    # mid-day key rotation splits the day across keys instead of collapsing onto
    # the last row's key. "" means unattributed.
    split_acc = {}
    # 0.23.0 counter streams (per sid, carried across days in this one pass):
    streams = {}       # sid -> [ {last, ts, pid, dead, day} ]
    pid_stream = {}    # (sid, pid) -> stream
    pid_rows = set()   # (sid, pid) with any row so far, zero rows included (0.26.0)
    sid_rows = set()   # sids with any row so far, zero rows included
    seen_cum = {}      # (sid, day) -> cum values seen THAT day (exact-restore rule)
    sid_nonzero = set()
    day_sum = {}       # (sid, day) -> sum of stream deltas booked on that day
    pending = {}       # (id(stream), day) -> untagged deltas awaiting a same-stream tag
    st_tag = {}        # (id(stream), day) -> hint of the stream's first tagged row that day
    inferred_acc = {}  # (sid, day) -> {hint: usd} backfilled as inferred
    # CLOUD -> LOCAL (0.10.1). Before the capture fix, a session that moved from the gateway to a
    # local lane wrote cost 0 on every local render, so "last row wins" booked its real cloud
    # spend as $0 (9bc4ee06 on 2026-10-04: $4.64). The last CLOUD row of the day still holds that
    # figure, so a local zero after it is read as the cloud cumulative frozen there — exactly
    # what the fixed capture now writes itself.
    last_cloud = {}
    # 0.24.0: per-day hindsight attribution (keys --reconstruct --write). Off for the
    # reconstruction's own read, which must see the RAW tags.
    kc_days = {}
    if apply_corrections:
        kc_days = {d: [e for e in (v.get("entries") or []) if isinstance(e, dict)]
                   for d, v in read_key_corrections()[0].items()}
    try:
        f = open(HISTORY_PATH, "r", errors="replace")
    except OSError:
        return groups, quarantined
    with f:
        for lineno, line in enumerate(_chain_lines(_archive_lines(archive_since), f), 1):
            line = line.strip()
            if not line:
                continue
            if "�" in line:
                # 0.28.1: errors="ignore" deleted a corrupt byte INSIDE a field ("1\xff2"
                # read as 12, a plausible wrong figure); a damaged row is never booked
                quarantined.append((lineno, "bad-bytes", line))
                continue
            parts = line.split()
            if len(parts) < 5:
                quarantined.append((lineno, "too-few-fields", line))
                continue
            if len(parts) > 8:
                # 8 fields is the maximum: TS SID DATE CUM BASE RAW [k=HINT] [p=PID]
                quarantined.append((lineno, "too-many-fields", line))
                continue
            _ts, sid, day = parts[0], parts[1], parts[2]
            # parts[5] is RAW (pre-gate cost, used below); parts[6:], when present,
            # are trailing tokens, order-free: k=<hint> (paying key) and p=<pid>
            # (owning claude process, 0.23.0).
            hint_tok = None
            pid = None
            bad = None
            for tok in parts[6:]:
                if tok.startswith("k="):
                    if hint_tok is not None:
                        bad = "bad-token"   # duplicate k= — quarantine, never last-wins
                    else:
                        hint_tok = tok
                elif tok.startswith("p="):
                    if pid is not None:
                        bad = "bad-token"   # duplicate p=
                    else:
                        pid = tok[2:]
                        if not PID_RE.match(pid or ""):
                            bad = "bad-pid"
                else:
                    bad = "bad-token"
                if bad:
                    break
            if bad:
                quarantined.append((lineno, bad, line))
                continue
            rec = parse_ledger_fields(
                sid, [day] + parts[3:5] + ([hint_tok] if hint_tok else []), line)
            if not rec.valid:
                quarantined.append((lineno, rec.reason, line))
                continue
            rec.pid = pid
            # 0.26.0: is this the owning process's FIRST row (zero rows included)?
            pid_first = pid is not None and (sid, pid) not in pid_rows
            if pid is not None:
                pid_rows.add((sid, pid))
            # A session's FIRST row above 0 with no carry-in: either its first render came after a
            # billed turn, or a counter restored from processes history never saw — the caller asks
            # the transcript which (_merged_records).
            if (unanchored_out is not None and sid not in sid_rows and rec.cum > 0.0
                    and not (rec.baseline or 0.0) > 0.0):
                unanchored_out.add((sid, day))
            sid_rows.add(sid)
            # field 6 (raw pre-gate cost) marks a local render: cost was zeroed
            # but the phantom kept accruing, so the axis is legible after the fact.
            if len(parts) >= 6:
                try:
                    raw_cost = float(parts[5])
                except ValueError:
                    raw_cost = 0.0
                if rec.cum == 0.0 and raw_cost > 0:
                    rec.axis = "local"
            key = (sid, day)
            if rec.cum > 0.0:
                last_cloud[key] = rec
            elif rec.axis == "local" and key in last_cloud:
                frozen = last_cloud[key]
                rec.cum, rec.baseline, rec.axis = frozen.cum, frozen.baseline, "cloud"
            if rec.cum > 0.0:
                if rec.cum < peak.get(key, 0.0):
                    reset_seen.add(key)
                peak[key] = max(peak.get(key, 0.0), rec.cum)
            if rec.reset_anchored:
                reset_seen.add(key)
            # --- counter streams (0.23.0): book this row's delta to its stream ---
            if rec.cum > 0.0:
                seen = seen_cum.setdefault((sid, key[1]), set())
                slist = streams.setdefault(sid, [])
                # A previous DAY's stream may only be continued when this row shows the
                # carry-in (baseline > 0 and <= cum). A fresh counter on a new day whose
                # first render coincidentally matches an old cum must not be read as a
                # continued/restored stream (whole-branch review finding, 0.23.0).
                carry_in = bool(rec.baseline and rec.baseline > 0
                                and rec.baseline <= rec.cum)
                if (sid not in sid_nonzero and carry_in and rec.cum >= rec.baseline):
                    # carry-in from before the history log: seed a DEAD stream at the
                    # baseline so the carried-in amount is never booked to this day
                    slist.append({"last": rec.baseline, "ts": None, "pid": None,
                                  "dead": True, "day": key[1]})
                sid_nonzero.add(sid)
                row_dt = _parse_ts(_ts)
                st = None
                exact = [s for s in slist if abs(s["last"] - rec.cum) < 1e-9
                         and (s.get("day") == key[1] or carry_in)]
                if exact:
                    # restore-to-point: the counter jumped back to a stream's exact
                    # last value — delta 0, never spend. This must win over the
                    # 15-min alive window, which would otherwise continue a
                    # recently-updated LOWER stream and book a phantom delta equal
                    # to the gap between the streams (measured live on 2026-11-25).
                    st = max(exact, key=lambda s: s["last"])
                elif pid is not None:
                    cand = pid_stream.get((sid, pid))
                    if cand is not None and rec.cum >= cand["last"]:
                        st = cand                      # this process's own stream
                    else:
                        recent = None
                        for s in slist:
                            if s["ts"] is not None and (recent is None
                                                        or s["ts"] > recent["ts"]):
                                recent = s
                        if recent is None:
                            # only the carry-in seed (ts None): a first SURVIVING row mid-
                            # lifetime (history trimmed) continues it, never restarts at 0
                            recent = next((s for s in slist if s.get("dead")), None)
                        if (recent is not None and rec.cum >= recent["last"]
                                and (recent.get("day") == key[1] or carry_in)):
                            # restored lifetime counter: continue the most recently
                            # updated stream and remap this pid onto it
                            st = recent
                        elif any(abs(rec.cum - c) < 1e-9 for c in seen):
                            # restore-to-point: a new stream starting AT cum (delta 0)
                            st = {"last": rec.cum, "ts": row_dt, "pid": pid,
                                  "dead": False, "day": key[1]}
                            slist.append(st)
                        else:
                            # fresh counter: a new stream starting at 0 — unless the
                            # process's FIRST row sits below the carried-in baseline. A
                            # fresh process renders 0 before its first billed turn (21/21
                            # measured restarts, 2026-11-29), so a first row in (0, base)
                            # is a RESTORED counter — a resume to a mid-stream value of an
                            # earlier day — and the stream starts AT cum. f3f3e6f2 booked
                            # a restored $38.06 (base $50.90) to its new key.
                            restored = pid_first and 0.0 < rec.cum < (rec.baseline or 0.0)
                            st = {"last": rec.cum if restored else 0.0, "ts": row_dt,
                                  "pid": pid, "dead": False, "day": key[1]}
                            slist.append(st)
                else:
                    cands = [s for s in slist
                             if s["last"] <= rec.cum
                             and (s.get("day") == key[1] or carry_in)]
                    alive = [s for s in cands
                             if s["ts"] is not None and row_dt is not None
                             and abs((row_dt - s["ts"]).total_seconds()) <= 900]
                    if alive:
                        st = max(alive, key=lambda s: s["last"])
                    elif cands:
                        st = max(cands, key=lambda s: s["last"])
                    elif any(abs(rec.cum - c) < 1e-9 for c in seen):
                        st = {"last": rec.cum, "ts": row_dt, "pid": None,
                              "dead": False, "day": key[1]}
                        slist.append(st)
                    else:
                        st = {"last": 0.0, "ts": row_dt, "pid": None,
                              "dead": False, "day": key[1]}
                        slist.append(st)
                seen.add(rec.cum)
                delta = rec.cum - st["last"]
                if delta < 0.0:
                    delta = 0.0          # never negative by construction; guard anyway
                if delta > 0.0 and deltas_out is not None:
                    deltas_out.append({"ts": _ts, "sid": sid, "pid": pid,
                                       "stream": slist.index(st), "usd": delta,
                                       "hint": rec.key_hint or "",
                                       "prev_ts": st["ts"].isoformat() if st["ts"] else ""})
                if delta > 0.0 and key[1] in kc_days:
                    # 0.24.0: a day covered by key-corrections.json is attributed by the
                    # overlay alone — no untagged-prefix backfill, which is exactly what
                    # booked a resumed session's pre-switch spend to its new key.
                    day_sum[key] = day_sum.get(key, 0.0) + delta
                    acc = split_acc.setdefault(key, {})
                    h = rec.key_hint or ""
                    for e in kc_days[key[1]]:
                        if (e.get("sid") == sid and str(e.get("from_ts")) <= _ts
                                <= str(e.get("to_ts")) and e.get("pid") in (None, pid)):
                            h = str(e.get("key") or "")
                            if h and e.get("basis") != "tag":
                                iacc = inferred_acc.setdefault(key, {})
                                iacc[h] = iacc.get(h, 0.0) + delta
                            break
                    acc[h] = acc.get(h, 0.0) + delta
                elif delta > 0.0:
                    day_sum[key] = day_sum.get(key, 0.0) + delta
                    acc = split_acc.setdefault(key, {})
                    h = rec.key_hint or ""
                    sday = (id(st), key[1])
                    if h:
                        if sday not in st_tag:
                            # first tagged row of this stream on this day: backfill the
                            # untagged prefix of the SAME stream and day to this hint
                            st_tag[sday] = h
                            p = pending.pop(sday, 0.0)
                            if p > 0.0:
                                acc[""] = acc.get("", 0.0) - p
                                if abs(acc.get("", 0.0)) < 1e-12:
                                    acc.pop("", None)
                                acc[h] = acc.get(h, 0.0) + p
                                iacc = inferred_acc.setdefault(key, {})
                                iacc[h] = iacc.get(h, 0.0) + p
                        acc[h] = acc.get(h, 0.0) + delta
                    else:
                        acc[""] = acc.get("", 0.0) + delta
                        if sday not in st_tag:
                            pending[sday] = pending.get(sday, 0.0) + delta
                st["last"] = rec.cum
                st["ts"] = row_dt
                st["day"] = key[1]
                if pid is not None:
                    pid_stream[(sid, pid)] = st
            groups[key] = rec              # later line wins
    for key in reset_seen:
        if key in groups:
            groups[key].reset_anchored = True
    for key, rec in groups.items():
        if key in day_sum:
            # stream-summed day figure; the split's sum equals it by construction
            rec.day_override = day_sum[key]
            rec.key_split = dict(split_acc.get(key) or {})
        else:
            rec.key_split = ({rec.key_hint: rec.day_usd} if rec.key_hint else {})
        rec.key_split_inferred = dict(inferred_acc.get(key) or {})
        rec.reset_recovered = key in reset_seen and key in day_sum
    return groups, quarantined


# --- savings (the local axis) -------------------------------------------------

def read_savings_fast():
    """Today's savings read straight from the DERIVED rollup — no subprocess.

    The statusline path cannot afford to spawn the savings ledger on every render, and
    the rollup exists precisely so a status line can read it without parsing a growing
    log. Staleness is checked rather than assumed: the rollup records the event count it
    was built from, so a log that has grown since means the rollup is behind and the
    honest answer is None (unmeasured), not a stale number presented as current.

    A SET COST_TRACKER_SAVINGS_CMD wins even here: the fast path must not silently drop
    an explicit override (it would read the rollup instead of the pinned source).
    """
    if os.environ.get("COST_TRACKER_SAVINGS_CMD"):
        return read_savings("today")
    d = os.environ.get("LOCAL_AGENTS_LEDGER_DIR") or os.path.expanduser("~/.claude/local-agents")
    rollup, events = os.path.join(d, "rollup.json"), os.path.join(d, "savings.jsonl")
    try:
        with open(rollup) as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or "rows" not in data:
        return None
    try:
        with open(events, errors="ignore") as f:
            n = sum(1 for line in f if line.strip())
    except OSError:
        n = None
    if n is not None and data.get("source_events") != n:
        return None                      # rollup is behind the log: unmeasured, not stale
    total, count = 0.0, 0
    for row in data.get("rows") or []:
        if row.get("day") != TODAY:
            continue
        if row.get("saved_usd") is None:
            continue
        total += float(row["saved_usd"])
        count += int(row.get("events") or 0)
    return {"saved_usd": round(total, 4), "events": count}


def read_savings(period_flag):
    """Savings from the local-agents savings ledger, or None if unavailable.

    None is not zero. Zero saved is a claim that local work happened and was
    worth nothing; None says nothing measured it. Reporting an absent ledger
    as $0.00 understates savings forever and looks correct while doing it.
    """
    cmd = os.environ.get("COST_TRACKER_SAVINGS_CMD")
    if cmd:
        argv = shlex.split(cmd)
    else:
        found = _find_savings_ledger()
        if not found:
            return None
        argv = [sys.executable, found]
    argv = argv + ["report", period_flag, "--json"]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or "saved_usd" not in data:
        return None
    return data


def _find_savings_ledger():
    import glob as _glob
    roots = []
    # Explicit override from the environment (developer/sysadmin pin).
    _env = os.environ.get("COST_LOCAL_AGENTS_BIN")
    if _env:
        roots.append(os.path.join(_env, "savings-ledger.py"))
    # Developer checkout conventions. On a fresh install the repo may live
    # anywhere, so the cache is the reliable fallback.
    roots.append(os.path.expanduser("~/ClaudeWorkspace/local-agents/bin/savings-ledger.py"))
    roots.append(os.path.expanduser("~/ClaudeWorkspace/free-agents/bin/savings-ledger.py"))
    # Highest-versioned installed plugin cache entry.
    roots += sorted(_glob.glob(os.path.expanduser(
        "~/.claude/plugins/cache/*/local-agents/*/bin/savings-ledger.py")), reverse=True)
    for p in roots:
        if os.path.isfile(p):
            return p
    return None


# --- periods ------------------------------------------------------------------

PERIODS = {
    "today": ("today", "--today"),
    "week": ("last 7 days", "--week"),
    "month": ("last 30 days", "--month"),
}


MAX_WINDOW_DAYS = 400      # one row per UTC day; a ceiling stops a typo printing thousands


def period_days(period, since=None, ndays=None):
    """The inclusive list of UTC dates a period covers, newest last."""
    today = date.fromisoformat(TODAY)
    if ndays:
        # A rolling window ending today, same as --week/--month but user-sized. A window of 1
        # is exactly "today", and one larger than the history is clamped by the loop below
        # (it simply yields the days that exist rather than inventing empties).
        start = today - timedelta(days=max(1, ndays) - 1)
    elif since:
        start = date.fromisoformat(since)
    elif period == "week":
        start = today - timedelta(days=6)
    elif period == "month":
        start = today - timedelta(days=29)
    else:
        start = today
    if start > today:
        start = today
    days, d = [], start
    while d <= today:
        days.append(d.isoformat())
        d += timedelta(days=1)
    return days


def _recent_sessions_by_hint(deltas, days):
    """{hint: n distinct sids} with a delta on that hint inside the last 10 real minutes
    of the period's latest record (early-kill warning input, Task 9). The window is
    computed on parsed datetimes, not minutes-into-each-row's-own-UTC-day, so a pair
    straddling UTC midnight (23:58 vs 00:03) still counts as 5 minutes apart."""
    per = defaultdict(set)
    latest = None
    parsed = []
    for d in deltas:
        ts = d.get("ts") or ""
        if not (ts and ts[:10] in days):
            continue
        dt = _parse_ts(ts)
        if dt is None:
            continue
        parsed.append((dt, d))
        if latest is None or dt > latest:
            latest = dt
    for dt, d in parsed:
        h = d.get("hint")
        sid = d.get("sid")
        if not (h and sid):
            continue
        if latest is not None and abs((latest - dt).total_seconds()) > 600:
            continue
        per[h].add(sid)
    return {h: len(s) for h, s in per.items()}


def _early_kill_margin(cfg):
    """Margin for the early-kill warning: largest observed (cap - key day total at a
    premature refusal) once >= 3 are recorded in keys.json `premature_margins`; before that
    COST_TRACKER_EARLY_KILL_MARGIN_USD (default 3.0). Invalid value aborts loudly."""
    margins = (cfg or {}).get("premature_margins")
    if isinstance(margins, list) and len(margins) >= 3:
        vals = [m for m in margins if isinstance(m, (int, float)) and not isinstance(m, bool)]
        if vals:
            return max(vals)
    raw = os.environ.get("COST_TRACKER_EARLY_KILL_MARGIN_USD")
    if raw is None or raw == "":
        return 3.0
    try:
        v = float(raw)
    except ValueError:
        raise ValueError(
            f"COST_TRACKER_EARLY_KILL_MARGIN_USD={raw!r} is not a number") from None
    if v < 0:
        raise ValueError(f"COST_TRACKER_EARLY_KILL_MARGIN_USD={raw!r} is negative")
    return v


def _record_premature_margins(cfg, key_refusals, key_caps, by_key, markup=1.0):
    """Record (cap - key day total) at each premature refusal into keys.json
    `premature_margins` (Task 9). The margin is measured on the GATEWAY axis (cap -
    by_key x markup) because that is the axis the early-kill warning compares on;
    recording the list-price gap instead made the warning fire on any fee-charging
    gateway. The read-modify-write runs under an exclusive lock so two concurrent
    statusline renders (or a `cap --learn`) cannot lose each other's writes.
    Fail open: a recording failure never breaks a render."""
    try:
        if not isinstance(cfg, dict):
            return
        margins = cfg.setdefault("premature_margins", [])
        if not isinstance(margins, list):
            return
        changed = False
        for h, ref in (key_refusals or {}).items():
            if not ref.get("premature"):
                continue
            ci = (key_caps or {}).get(h)
            if not ci or ci.get("approx"):
                continue
            m = round(float(ci["cap_usd"]) - float(by_key.get(h, 0.0)) * float(markup), 4)
            if m >= 0 and m not in margins:
                margins.append(m)
                changed = True
        if changed:
            _locked_write_config(cfg)
    except Exception:
        pass


def _locked_write_config(cfg):
    """write_config under an exclusive lockfile: re-read inside the lock and merge, so a
    concurrent writer (another render, key_identity --register, cap --learn) is never
    clobbered. Returns True on write."""
    import fcntl
    lock_path = CONFIG_PATH + ".lock"
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(lock_path, "w") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                fresh = read_config()
                if isinstance(fresh, dict):
                    # merge: keep everything the other writer holds, apply our margins
                    merged = dict(fresh)
                    if isinstance(cfg.get("premature_margins"), list):
                        have = [m for m in (fresh.get("premature_margins") or [])
                                if isinstance(m, (int, float))]
                        for m in cfg["premature_margins"]:
                            if isinstance(m, (int, float)) and m not in have:
                                have.append(m)
                        merged["premature_margins"] = sorted(have)
                    return write_config(merged)
                return write_config(cfg)
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
    except Exception:
        return write_config(cfg)


def _merge_codex_into_keys(data, combined):
    """Codex spend joins the per-key view: COUNTED (by_key_estimated, labelled Codex) on a
    registered key, INFERRED (shown, never cap-compared) on a hint paired by base URL alone.

    History: 0.27.0 demoted Codex to inferred after the 2026-12-07 report ($46.18/$40 CAP
    REACHED, gateway refused at $40.9990), read as 39.10 floor + 7.08 Codex. The 0.29.0
    replay showed Codex $0 that day: the $7.08 was Claude spend misattributed across a key
    switch, fixed by the key-corrections overlay.
    """
    ck = (combined or {}).get("codex_key_hint")
    usd = (combined or {}).get("codex_usd") or 0.0
    # 0.29.0 (plan Task 5, "Reconcile first"): the 12-07 overshoot was never Codex — a temp-db
    # replay gives Codex $0 that day; the $7.08 was Claude spend the untagged-prefix backfill
    # moved between keys. So Codex is COUNTED on its key — but only on a key the registry
    # knows; a hint paired by base URL alone stays inferred.
    try:
        registered = ck in (_key_identity().load_registry(CONFIG_DIR).get("keys") or {})
    except Exception:
        registered = False
    if ck and registered:
        for field in ("by_key_estimated", "by_key_codex"):
            data.setdefault(field, {})
            data[field][ck] = round(data[field].get(ck, 0.0) + usd, 4)
        data.setdefault("by_key", {})
        data["by_key"].setdefault(ck, 0.0)
    elif ck:
        data.setdefault("by_key_inferred", {})
        data["by_key_inferred"][ck] = round(
            data["by_key_inferred"].get(ck, 0.0) + (combined.get("codex_usd") or 0.0), 4)
        # a hint with ONLY inferred spend still gets a $0.00 gateway row so the spend
        # stays visible ("of which inferred $X") without ever entering the cap comparison
        data.setdefault("by_key", {})
        data["by_key"].setdefault(ck, 0.0)


def _merged_records(fast=False):
    """(session_id, day) -> Record for everything on record, plus the quarantine list.

    fast=True is today-scoped BY CONSTRUCTION (0.39.1): only TODAY's records come back,
    because the floored ledger read cannot vouch for any other day. fast=False (the
    default) skips nothing.

    Shared by collect() and daily_totals() ON PURPOSE: the calibration harness compares
    our daily figure against the gateway's, and that comparison is worthless if the
    reported total and the calibrated total are assembled by two different code paths.
    """
    # fast is today-scoped (collect("today", fast=True)): a ledger file last written
    # before UTC midnight cannot hold a today row, so it is never opened — read_ledger
    # used to open every file ever written per refresh (2026-12-16: 110.9 s of 121.9 s).
    ledger = read_ledger(mtime_floor=_utc_day_start(TODAY) if fast else None)
    # History is read on the FAST path too (0.24.0). The per-session ledger file holds
    # only the LAST render, so without history a session resumed under a new key booked
    # its whole day to that last key (2026-11-26: Code4 $51.46 on the fast path vs
    # $24.02 from history), which also fed the pooled-budget check a near-empty old key.
    # Cost measured that day: 20,357 rows / 1.9 MB, sub-second CPU. `fast` still skips
    # the slow side-spend work in collect().
    deltas = []
    unanchored = set()
    hist_groups, hist_bad = read_history(deltas_out=deltas, unanchored_out=unanchored)

    quarantined = [
        {"source": "ledger", "session_id": r.session_id, "reason": r.reason, "raw": r.raw}
        for r in ledger if not r.valid
    ]
    quarantined += [
        {"source": f"history:{lineno}", "session_id": "", "reason": reason, "raw": raw}
        for lineno, reason, raw in hist_bad
    ]

    # (session_id, day) -> record. History first, then let the live ledger win
    # for the day it describes: it is the newest render of that session.
    merged = dict(hist_groups)
    for r in ledger:
        if not r.valid:
            continue
        key = (r.session_id, r.day)
        # The ledger line is the NEWEST render, so it wins on the numbers — but it is a
        # single line and cannot show a reset that happened earlier in the day and then
        # climbed back above the stale baseline. That is a fact about the day, observable
        # only in the row sequence, so carry the flag forward instead of letting the
        # overwrite erase it. Without this, session 960b07ca's 2026-08-24 reset was
        # detected in history and then immediately forgotten.
        prior = merged.get(key)
        if prior is not None and prior.reset_anchored:
            r.reset_anchored = True
        if prior is not None and getattr(prior, "reset_recovered", False):
            # 0.23.0: only a RECOVERED reset needs history's stream-summed figure — the
            # single ledger line cannot show the pre-reset spend. Without a reset the
            # ledger line is simply the newest render and wins on the numbers as before.
            r.day_override = prior.day_override
            r.reset_recovered = True
        # A pre-0.10.1 local ledger line ("<day> 0 <base> <phantom>") written after a cloud
        # stretch would erase the cloud figure history just recovered — keep history's.
        if (prior is not None and r.axis == "local" and r.cum == 0.0
                and prior.axis == "cloud" and prior.cum > 0.0):
            continue
        # 0.26.0: a NON-local zero line (a resumed process rendering before its counter is
        # restored or billed) carries no phantom and nothing history lacks — history holds
        # that same zero row plus every earlier one — so it must not erase the day's spend.
        if prior is not None and r.axis != "local" and r.cum == 0.0:
            continue
        if prior is not None and getattr(prior, "key_split", None) and (
                r.key_hint or any(k for k in prior.key_split)):
            # The ledger file holds only the LAST render of the day; the history
            # group saw every render, so its per-key split (including a mid-day
            # key rotation) is the complete one — keep it over the single-row one.
            # 0.24.1: also when the ledger line carries NO hint (written before
            # per-key tagging) — that case used to drop the split, overlay
            # corrections included, and read the day as all-unattributed.
            split = dict(prior.key_split)
            if not r.key_hint:
                fig = r.day_override if getattr(r, "day_override", None) is not None \
                    else r.day_usd
                rest = fig - sum(split.values())
                if rest > 1e-9:       # newer than history, no key evidence: unattributed
                    split[""] = split.get("", 0.0) + rest
            r.key_split = split
        if prior is not None and getattr(prior, "key_split_inferred", None):
            # same for the inferred subset — otherwise by_key_inferred reads empty
            # whenever a live ledger file wins the merge (0.23.1)
            r.key_split_inferred = prior.key_split_inferred
        merged[key] = r
    # A first row restoring a counter of earlier, unrendered processes is not its day's spend
    # (4e07a35f 2026-12-13: a desktop session resumed once in a terminal rendered $58.97 with
    # yesterday's $43.62 inside; booked whole, yesterday counted twice and the day's later desktop
    # records were dropped as "covered"). The transcript decides: billed before that day -> the
    # day leaves the ledger, so the transcript estimate prices all of it. Shown, never hidden.
    for key in sorted(unanchored):
        if key in merged and _billed_before(*key):
            rec = merged.pop(key)
            quarantined.append({"source": "history", "session_id": key[0],
                                "reason": "restored-counter-carry-in",
                                "raw": f"{key[1]} cum {rec.cum:.4f} baseline 0"})
    if fast:
        # The floor left every pre-today ledger file unread, so under fast this function
        # can only vouch for TODAY — return exactly that (0.39.1). The guard moved inside
        # from collect()'s call site: any caller wanting other days must arrive as
        # fast=False, where nothing is skipped.
        merged = {k: v for k, v in merged.items() if k[1] == TODAY}
    return merged, quarantined, deltas


def _billed_before(sid, day):
    """True when `sid`'s transcript holds a gateway-billed reply dated before UTC `day`.
    Records are in time order, so the first billed one decides; reading stops there."""
    # shortcut: Code-tab/CLI tree only (Cowork's VM copies are not searched); extend if a Cowork
    # session ever renders a statusline
    for path in glob.glob(os.path.join(TRANSCRIPTS_DIR, "*", glob.escape(sid) + ".jsonl")):
        try:
            f = open(path, "r", errors="ignore")
        except OSError:
            continue
        with f:
            for line in f:
                if '"assistant"' not in line or '"usage"' not in line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                msg = d.get("message") or {}
                ts = d.get("timestamp") or ""
                if (d.get("type") != "assistant" or not msg.get("usage") or not ts
                        or msg.get("model") == "<synthetic>"
                        or _budget_tally().is_local_message_id(msg.get("id"))):
                    continue
                return ts[:10] < day
    return False


# --- spend the ledger cannot see ------------------------------------------------------------
# The ledger is written by the statusline, so it is blind to two kinds of REAL gateway spend:
#   * sessions that never render a statusline — SDK / headless runs (`claude -p`, plugin test
#     harnesses, dogfood sessions under /private/var/folders). 14 of them cost ~$9.60 list on
#     2026-09-26 with no ledger entry at all;
#   * the auto-mode safety classifier: a side request to claude-sonnet-5 on the same key for
#     every non-read-only tool call, which is in neither the transcript nor total_cost_usd.
# budget-tally.py owns the arithmetic (estimate_day); it is loaded, not re-implemented, so the
# hook and this report cannot drift apart. Both figures are ESTIMATES and are labelled so.
# COST_TRACKER_ESTIMATES=0 turns them off and restores ledger-only totals.

_BT_MODULE = None
_CC_MODULE = None


def _connection():
    """The shared resolver (bin/cost_connection.py), loaded by path so this CLI keeps no
    .py extension. Same loader shape as _budget_tally()."""
    global _CC_MODULE
    if _CC_MODULE is None:
        import importlib.util
        from importlib.machinery import SourceFileLoader
        here = os.path.dirname(os.path.realpath(__file__))
        loader = SourceFileLoader("cost_connection", os.path.join(here, "cost_connection.py"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        if spec is None:                  # unreachable for a real loader; keeps module_from_spec typed
            raise ImportError(f"no import spec for {loader.name}")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[loader.name] = mod
        loader.exec_module(mod)
        _CC_MODULE = mod
    _CC_MODULE.config_path = lambda: CONFIG_PATH   # bind to THIS process's config dir
    return _CC_MODULE


STATUSLINE_PAYLOAD = None   # set by `statusline --payload -`: Claude Code's stdin JSON


def _rate_limits_path():
    return os.path.join(CONFIG_DIR, "rate-limits.json")


def save_rate_limits(payload):
    """Keep the payload's `rate_limits` (subscription 5h/7d, apps-gateway spend_limit; resets_at in
    epoch seconds) for the panel, which never receives the payload. Best-effort; no windows -> keep."""
    rl = (payload or {}).get("rate_limits") if isinstance(payload, dict) else None
    if not isinstance(rl, dict) or not rl:
        return
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        tmp = _rate_limits_path() + ".tmp.%d" % os.getpid()  # per-process: concurrent renders never share it
        with open(tmp, "w") as f:
            json.dump({"at": time.time(), "rate_limits": rl}, f)
        os.replace(tmp, _rate_limits_path())
    except OSError:
        pass


def read_rate_limits(now=None):
    """The saved windows that have not reset yet ({} when none) — budget-tally owns the reader."""
    try:
        return _budget_tally().saved_windows(now)
    except Exception:
        return {}


def connection(payload=None):
    """{kind, provider, fee, cap_kind, gap, ...} for this process's environment (and, on the
    statusline path, the payload Claude Code sent it — the only place `rate_limits` lives)."""
    return _connection().resolve_connection(os.environ, payload or STATUSLINE_PAYLOAD)
ESTIMATE_CACHE_TTL_S = 120


def _budget_tally():
    global _BT_MODULE
    if _BT_MODULE is None:
        import importlib.util
        from importlib.machinery import SourceFileLoader
        here = os.path.dirname(os.path.realpath(__file__))
        # exec_module, not load_module: Python 3.15 removed load_module(), and the estimate's
        # catch-all turned that into a silent $0 side spend (0.11.0 on the live CLI).
        loader = SourceFileLoader("budget_tally", os.path.join(here, "budget-tally.py"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        if spec is None:                  # unreachable for a real loader; keeps module_from_spec typed
            raise ImportError(f"no import spec for {loader.name}")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[loader.name] = mod   # what load_module did; dataclasses etc. look it up
        loader.exec_module(mod)
        _BT_MODULE = mod
    # budget-tally resolves its paths from BUDGET_TALLY_* at import; THIS process may have been
    # pointed elsewhere by COST_TRACKER_*. Bind it to our paths so the estimate reads the same
    # ledger, history and transcripts as everything else here — otherwise a test (or a user
    # override) silently estimates against the real ~/.claude.
    _BT_MODULE.PROJECTS_DIR = TRANSCRIPTS_DIR
    _BT_MODULE.LEDGER_DIR = LEDGER_DIR
    _BT_MODULE.HISTORY_PATH = HISTORY_PATH
    _BT_MODULE.TODAY = TODAY
    return _BT_MODULE


# 0.29 caches the per-key split (uncovered_by_key) the <=0.28 cache lacks; both versions run
# side by side during a rollout (installed status line + a newer panel), so each keeps its own
# file and a read checks the schema (dogfood 2026-12-10: Code3's estimate fell into no-key).
# 0.31 changes WHO a desktop estimate belongs to (per switch period, not the current key), so its
# cache is a new generation too: its own file, never reading the v2 one (live A/B 2026-12-12).
# 0.33.2 stops booking records of an unlogged earlier process to the key active at record time: v4.
ESTIMATE_CACHE_SCHEMA = 4


def _estimate_cache_path():
    return os.path.join(CONFIG_DIR, "estimate-cache-v4.json")


def _spawn_estimate_refresh():
    """Rebuild the estimate cache in a detached child. Best-effort; COST_TRACKER_NO_SPAWN=1
    disables it (tests, and anyone who wants the statusline to never fork)."""
    if os.environ.get("COST_TRACKER_NO_SPAWN") == "1":
        return
    lock = _estimate_cache_path() + ".lock"
    try:
        # One refresh at a time: a lock younger than the TTL means one is already running.
        if (os.path.exists(lock) and datetime.now(timezone.utc).timestamp()
                - os.path.getmtime(lock) < ESTIMATE_CACHE_TTL_S):
            return
        os.makedirs(CONFIG_DIR, exist_ok=True)
        open(lock, "w").close()
        subprocess.Popen([sys.executable, os.path.realpath(__file__), "statusline",
                          "--refresh-estimate"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass


def estimate_unseen(days, covered_sids, fast=False):
    """Sum of budget-tally's per-day estimates over `days`. Never raises.

    The FAST (statusline) path never scans transcripts — it runs on every render and the scan
    costs ~1 s. It serves the last cached result for the same days (whatever its age), and when
    that is older than ESTIMATE_CACHE_TTL_S it spawns a detached `cost-tracker statusline
    --refresh-estimate` to rebuild it, so the NEXT render is current. With no cache yet it
    reports zero, labelled `pending`, rather than blocking the statusline."""
    zero = {"uncovered_usd": 0.0, "uncovered_sessions": [], "classifier_usd": 0.0,
            "classifier_calls": 0, "outside_usd": 0.0, "by_source": {}, "total_usd": 0.0,
            "source": "off"}
    if os.environ.get("COST_TRACKER_ESTIMATES", "1") == "0":
        return zero
    # The covered set comes from THIS ledger: a cache built from another one (a test's temp
    # ledger sharing the real config dir) would re-count every covered session — never serve it.
    key = ",".join(sorted(days)) + f"|{LEDGER_DIR}|{HISTORY_PATH}"
    if fast:
        cached, age = None, None
        try:
            with open(_estimate_cache_path()) as f:
                c = json.load(f)
            if c.get("key") == key and c.get("schema") == ESTIMATE_CACHE_SCHEMA:
                cached = c["value"]
                age = datetime.now(timezone.utc).timestamp() - float(c.get("at", 0))
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            pass
        if cached is None or age is None or not (0 <= age < ESTIMATE_CACHE_TTL_S):
            _spawn_estimate_refresh()
        return cached if cached is not None else dict(zero, source="pending")
    try:
        bt = _budget_tally()
        out = dict(zero, source="estimated (budget-tally.estimate_day)")
        sessions = set()
        for d in sorted(days):
            e = bt.estimate_day(d, covered_sids)
            out["uncovered_usd"] += e["uncovered_usd"]
            out["classifier_usd"] += e["classifier_usd"]
            out["classifier_calls"] += e["classifier_calls"]
            sessions.update(e["uncovered_sessions"])
            # Outside-process spend, per named source (see budget-tally SIDE_SPENDERS). Only the
            # part with no transcript (outside_usd) is new money; the rest labels uncovered_usd.
            out["outside_usd"] += e.get("outside_usd", 0.0)
            # the desktop surfaces' slice, per paying key (budget-tally._estimate_split)
            ubk = out["uncovered_by_key"] = dict(out.get("uncovered_by_key") or {})
            for h, v in (e.get("uncovered_by_key") or {}).items():
                ubk[h] = round(ubk.get(h, 0.0) + v, 4)
            by = out["by_source"] = dict(out["by_source"])
            for sid, v in (e.get("by_source") or {}).items():
                acc = by.setdefault(sid, {"label": v["label"], "usd": 0.0, "basis": v["basis"],
                                          "in_uncovered": v["in_uncovered"]})
                acc["usd"] = round(acc["usd"] + v["usd"], 4)
                for k in ("calls",):
                    if k in v:
                        acc[k] = acc.get(k, 0) + v[k]
                if "sessions" in v:
                    acc["sessions"] = sorted(set(acc.get("sessions", [])) | set(v["sessions"]))
        out["uncovered_sessions"] = sorted(sessions)
        out["uncovered_usd"] = round(out["uncovered_usd"], 4)
        out["classifier_usd"] = round(out["classifier_usd"], 4)
        out["outside_usd"] = round(out["outside_usd"], 4)
        out["total_usd"] = round(out["uncovered_usd"] + out["classifier_usd"]
                                 + out["outside_usd"], 4)
    except Exception as e:  # an estimate must never break the report or the statusline
        return dict(zero, source=f"unavailable ({type(e).__name__})")
    if sorted(days) != [TODAY]:
        # One shared entry, and fast readers only ever ask for today: a past/multi-day report
        # must not evict it (the estimate rows would read "pending" until the next refresh).
        return out
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        tmp = _estimate_cache_path() + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"key": key, "schema": ESTIMATE_CACHE_SCHEMA,
                       "at": datetime.now(timezone.utc).timestamp(),
                       "value": out}, f)
        os.replace(tmp, _estimate_cache_path())
    except OSError:
        pass
    return out


def collect(period="today", since=None, fast=False, days=None, ndays=None,
            want_series=False):
    """Build the report data. Membership is explicit in every field name.

    `days` overrides the period with an explicit set of UTC dates — how the calibration
    harness asks for one past day at a time. `ndays` is the rolling window ending today.
    """
    if days is not None:
        days = set(days)
        label = (sorted(days)[0] if len(days) == 1
                 else f"{min(days)} … {max(days)}")
    else:
        days = set(period_days(period, since, ndays))
        if ndays:
            label = f"last {len(days)} day(s)"
        else:
            label = (PERIODS.get(period, (period, ""))[0] if not since
                     else f"since {since}")
    # fast=True reaches _merged_records ONLY when the resolved day set is exactly
    # {TODAY}: the fast read skips every ledger file not written since UTC midnight,
    # so a multi-day collect inheriting it would silently drop old-day rows.
    merged, quarantined, deltas = _merged_records(fast=fast and days == {TODAY})

    per_session_day = {k: v for k, v in merged.items() if k[1] in days}

    sessions = defaultdict(lambda: {"period_usd": 0.0, "lifetime_usd": 0.0,
                                    "days": [], "axis": "cloud",
                                    "reset_anchored": False,
                                    "reset_recovered": False})
    for (sid, day), rec in sorted(per_session_day.items()):
        s = sessions[sid]
        s["period_usd"] += rec.day_usd
        # lifetime is a cumulative, so the LARGEST seen is the session's total —
        # never a sum of per-day cumulatives.
        s["lifetime_usd"] = max(s["lifetime_usd"], rec.lifetime_usd)
        s["days"].append(day)
        if rec.reset_anchored:
            s["reset_anchored"] = True
        if rec.reset_recovered:
            s["reset_recovered"] = True
        if rec.axis in ("local", "zero") and s["period_usd"] == 0.0:
            s["axis"] = rec.axis
        if rec.key_hint:
            s["key_hint"] = rec.key_hint

    # Per-key split of the period's cloud spend (spec): each record's key_split
    # attributes its day_usd to the key(s) that actually paid — a session that
    # rotated keys mid-day is split, never collapsed onto the newest key.
    # Records with an empty split (legacy rows, unprobeable apps) are the explicit
    # unattributed remainder — never folded into any key's figure.
    by_key = defaultdict(float)
    by_key_inferred = defaultdict(float)
    unattributed = 0.0
    for (_sid, _day), rec in per_session_day.items():
        if rec.key_split:
            for h, v in rec.key_split.items():
                if h:
                    by_key[h] += v
                else:
                    unattributed += v
            for h, v in (getattr(rec, "key_split_inferred", None) or {}).items():
                if h:
                    by_key_inferred[h] += v
        else:
            unattributed += rec.day_usd

    cloud_total = sum(s["period_usd"] for s in sessions.values())
    est = estimate_unseen(days, {sid for (sid, _d) in per_session_day}, fast=fast)
    # 0.29.0: desktop Code-tab/Cowork transcripts have no ledger line, so their estimate is
    # the only figure for the key they bill. It is COUNTED on that key (key_row_total) and the
    # key gets a visible row even at a $0 ledger floor.
    # Each desktop record is already booked to the key active at its time (budget-tally's
    # per-period split), so a mid-day switch no longer moves the day to the newest key.
    by_key_estimated = {h: v for h, v in (est.get("uncovered_by_key") or {}).items() if h}
    for h in by_key_estimated:
        by_key.setdefault(h, 0.0)
    # The gateway's OWN figure for today's window (already gateway $), read from its cache —
    # never the network here. Only for today: the gateway reports the current window alone.
    by_key_gateway = {}
    gateway_error = None
    gateway_as_of = None
    try:
        gs = _gateway_spend()
        if TODAY in days:
            by_key_gateway = {h: v for h, v in gs.key_spend(
                today_reset_after=TODAY + "T23:59:59+00:00").items() if v >= 0}
            # no figures: say why (a key limited to llm_api_routes may not read /user/info),
            # so a missing gateway column is never silent
            gateway_error = None if by_key_gateway else gs.last_error()
            if not by_key_gateway:
                # stale or failed live answer (a desktop session cannot ask at all: no token in
                # its env): today's last kept figures instead — a floor, shown with its time
                kept, at = gs.day_key_spend(TODAY)
                kept = {h: v for h, v in kept.items() if v >= 0}
                if kept:
                    by_key_gateway, gateway_error, gateway_as_of = kept, None, {TODAY: at}
        # past days: the figures the gateway last reported for each (a floor: spend after a
        # day's last fetch is not in it). A day with none blanks the column — a partial sum
        # would read as the whole period.
        past = sorted(d for d in days if d != TODAY)
        if past and (by_key_gateway or TODAY not in days):
            got = {d: gs.day_key_spend(d) for d in past}
            missing = [d for d, (fig, _at) in got.items() if not fig]
            if missing:
                by_key_gateway = {}
                gateway_error = "no gateway figures kept for " + ", ".join(missing)
            else:
                for fig, _at in got.values():
                    for h, v in fig.items():
                        by_key_gateway[h] = by_key_gateway.get(h, 0.0) + v
                by_key_gateway = {h: v for h, v in by_key_gateway.items() if v >= 0}
                gateway_as_of = dict(gateway_as_of or {}, **{d: at for d, (_fig, at) in got.items()})
    except Exception:
        by_key_gateway = {}
    # a $0 answer is still an answer (it decides completeness and the cap verdict) but a key
    # that spent nothing anywhere gets no row of its own (2026-12-13: 6fWQ at $0 blanked the view)
    for h, v in by_key_gateway.items():
        if v > 0:
            by_key.setdefault(h, 0.0)
    local_sessions = [sid for sid, s in sessions.items() if s["axis"] == "local"]
    zero_sessions = [sid for sid, s in sessions.items() if s["axis"] == "zero"]
    reset_sessions = [sid for sid, s in sessions.items() if s["reset_anchored"]]

    # Sum phantoms for local sessions — what local/free API sessions would have cost at
    # gateway rates. Used by the statusline renderer for "today: $X saved with free
    # agents", which combines the phantoms + dispatch savings. 0.14.0: the per-DAY
    # accrual (field 4 minus the field-5 baseline carried in), not the lifetime anchor —
    # a multi-day free session must not re-donate its earlier days to today.
    local_phantom_total = 0.0
    # The SAME single pass also records the per-session split. It was always available here —
    # each session's own ledger line carries its phantom in field 4, which is how the statusline
    # prints `free api session saved $45.61` — it was simply summed away instead of exposed.
    savings_by_session = {}
    basis_factor = phantom_basis_factor()
    for rec in per_session_day.values():
        dp = rec.day_phantom
        if rec.axis == "local" and dp is not None:
            local_phantom_total += dp
            if dp > 0:
                # Scaled to the configured basis so every row in the block agrees with its total
                savings_by_session[rec.session_id] = round(dp * basis_factor, 4)
    savings_by_session = dict(sorted(savings_by_session.items(),
                                     key=lambda kv: (-kv[1], kv[0])))
    if fast:
        savings = read_savings_fast()
    else:
        # A rolling window bounds the savings read too, or the block would show a 30-day
        # phantom beside a 1-day dispatch figure and total two different windows as one number.
        if ndays:
            flag = "--since=" + min(days)
        elif since:
            flag = "--since=" + since
        else:
            flag = PERIODS.get(period, ("", "--today"))[1]
        savings = read_savings(flag)

    cap = cap_usd(auto_learn=not fast)
    cap_source = "unset"
    if cap is not None:
        if os.environ.get("COST_TRACKER_CAP_USD") or os.environ.get("BUDGET_TALLY_CAP_USD"):
            cap_source = "env override"
        else:
            cap_source = "learned from a budget-kill message"
    try:
        conn = connection()
    except Exception:
        conn = {"kind": "unknown", "fee": MARKUP_IDENTITY, "fee_source": "none (list price)",
                "gap": None, "cap_kind": "none"}
    markup = float(conn.get("fee") or MARKUP_IDENTITY)
    markup_source = conn.get("fee_source") or "none (list price)"
    gap = conn.get("gap") if os.environ.get("COST_TRACKER_APPLY_GAP", "1") != "0" else None
    # Per-key view (spec decisions 2-7): caps per hint, labels, pooled-budget flag,
    # and auto-registration of newly seen keys (written only when something changed).
    cfg_keys = read_config() or {}
    single_day = len(days) == 1
    ki = _key_identity()
    # login routes per key, recorded by the capture probe (key_identity --register)
    key_routes = {h: set(e.get("routes") or ())
                  for h, e in (ki.load_registry(CONFIG_DIR).get("keys") or {}).items()
                  if isinstance(e, dict)}
    key_caps = caps_for_hints(cfg_keys, hints_with_spend=set(by_key), routes=key_routes)
    try:
        joyia = ki.joyia_labels()
    except Exception:
        joyia = {}          # the statusline hot path must never break on a locked db
    key_labels = ki.resolve_labels(sorted(by_key), cap_cfg=cfg_keys, config_dir=CONFIG_DIR,
                                   joyia=joyia)
    # a refusal's Current cost is a DAILY figure: only a single-day period can show it
    key_refusals = refusals_on(cfg_keys, sorted(days)[0], deltas) if single_day else {}
    key_recent_sessions = _recent_sessions_by_hint(deltas, days)
    premature_margin_usd = _early_kill_margin(cfg_keys)
    _record_premature_margins(cfg_keys, key_refusals, key_caps, by_key, markup=markup)
    reg = ki.load_registry(CONFIG_DIR)
    reg_changed = False
    for h in by_key:
        if h not in (reg.get("keys") or {}):
            ki.register(reg, h, "claude-code")
            reg_changed = True
    if reg_changed:
        try:
            ki.save_registry(CONFIG_DIR, reg)
        except Exception:
            pass            # registration is best-effort; never break a render
    return {
        "contract": CONTRACT,
        "period": label,
        "period_days_utc": sorted(days),
        "today_utc": TODAY,
        "membership": ("all sessions with a ledger or history entry on "
                       + ("this UTC day" if len(days) == 1 else "these UTC days")),
        "cloud_usd": round(cloud_total, 4),
        "cap_usd": cap,
        "cap_source": cap_source,
        "pct_of_cap": (round(cloud_total / cap, 4) if cap else None),
        # The gateway axis. ADDITIVE keys: `cloud_usd` and `pct_of_cap` keep their exact
        # prior meaning (what Claude Code says the tokens cost, at list price), so every
        # existing consumer is unaffected. At the identity factor these say 1.0 / the same
        # figure / the same percentage, which is why a first-party user sees no change.
        "markup": markup,
        "markup_source": markup_source,
        # Spend the ledger CANNOT see, estimated and kept on its own keys so `cloud_usd`
        # keeps its exact meaning (Claude Code's own list-price figure). See estimate_unseen.
        "estimated_uncovered_usd": est["uncovered_usd"],
        # the part of that estimate no key claims (uncovered minus its per-key split): it is IN
        # the total, never on top of it (dogfood 2026-12-10). A <=0.28 cache has no split.
        "estimated_no_key_usd": round(max(0.0, est["uncovered_usd"] - sum(
            v for h, v in (est.get("uncovered_by_key") or {}).items() if h)), 4),
        "estimated_uncovered_sessions": est["uncovered_sessions"],
        "estimated_classifier_usd": est["classifier_usd"],
        "estimated_classifier_calls": est["classifier_calls"],
        # Spend by processes outside any session, named by source (additive keys).
        "estimated_outside_usd": est.get("outside_usd", 0.0),
        "estimated_by_source": est.get("by_source", {}),
        "estimate_source": est["source"],
        "billed_usd": round((cloud_total + est["total_usd"]) * markup, 4),
        "billed_pct_of_cap": (round((cloud_total + est["total_usd"]) * markup / cap, 4)
                              if cap else None),
        # The cap expressed in OUR units: the figure our own total may reach before the
        # gateway refuses. With no markup this is just the cap.
        "effective_cap_usd": (round(cap / markup, 4) if cap else None),
        # FEE and GAP are separate axes (0.12.0). `markup` above is the FEE (published,
        # deterministic). The GAP is measured and unexplained; `projected_usd` adds it so a
        # warning can fire in time, and is always labelled as including an unknown.
        "connection": conn.get("kind"),
        "provider": conn.get("provider"),
        "cap_kind": conn.get("cap_kind"),
        "fee": markup,
        "fee_source": markup_source,
        "gap": conn.get("gap"),
        "gap_applied": bool(gap),
        "projected_usd": (round((cloud_total + est["total_usd"]) * markup * gap, 4) if gap else None),
        "projected_pct_of_cap": (round((cloud_total + est["total_usd"]) * markup * gap / cap, 4)
                                 if gap and cap else None),
        "sessions": {sid: {"period_usd": round(s["period_usd"], 4),
                           "lifetime_usd": round(s["lifetime_usd"], 4),
                           "days": s["days"], "axis": s["axis"],
                           "reset_anchored": s["reset_anchored"],
                           "reset_recovered": s["reset_recovered"],
                           "key_hint": s.get("key_hint")}
                     for sid, s in sorted(sessions.items())},
        "by_key": {h: round(v, 4) for h, v in sorted(by_key.items())},
        "by_key_inferred": {h: round(v, 4) for h, v in sorted(by_key_inferred.items())},
        # the ledger's own inferred subset of by_key; by_key_inferred later also takes Codex's
        "by_key_inferred_ledger": {h: round(v, 4) for h, v in sorted(by_key_inferred.items())},
        "by_key_estimated": {h: round(v, 4) for h, v in sorted(by_key_estimated.items())},
        "by_key_gateway": {h: round(v, 4) for h, v in sorted(by_key_gateway.items())},
        "gateway_as_of": gateway_as_of,
        "gateway_error": gateway_error,
        "unattributed_usd": round(unattributed, 4),
        "key_caps": key_caps,
        "key_labels": key_labels,
        "key_refusals": key_refusals,
        "key_recent_sessions": key_recent_sessions,
        "premature_margin_usd": premature_margin_usd,
        "per_key_single_day": single_day,
        "local_sessions": sorted(local_sessions),
        "zero_sessions": sorted(zero_sessions),
        "reset_anchored_sessions": sorted(reset_sessions),
        "reset_recovered_sessions": sorted(
            sid for sid, s in sessions.items() if s["reset_recovered"]),
        "local_saved_usd": (savings.get("saved_usd") if savings else None),
        # Per-session DISPATCH savings (free-agents `report --json` by_session, 0.43.2). None when
        # the ledger predates it or cannot be read — never an empty dict, because "no dispatches"
        # and "not measured" are different claims.
        "dispatch_by_session": ({sid: round(v * phantom_basis_factor(), 4)
                                 for sid, v in
                                 {r["session"]: float(r["saved_usd"])
                                  for r in (savings.get("by_session") or [])
                                  if isinstance(r, dict) and r.get("session") is not None
                                  and r.get("saved_usd") is not None}.items()}
                                if savings and savings.get("by_session") else None),
        "local_events": (savings.get("events") if savings else None),
        "local_phantom_usd": round(local_phantom_total, 4) if local_phantom_total > 0 else None,
        # The savings axis re-priced on the configured basis, carried BESIDE the stored figure and
        # never in place of it: the ledger line keeps its own meaning and the re-basing stays
        # visible and reversible.
        "local_saved_basis_usd": (round(savings.get("saved_usd") * phantom_basis_factor(), 4)
                                  if savings and savings.get("saved_usd") is not None else None),
        "local_phantom_basis_usd": (round(local_phantom_total * phantom_basis_factor(), 4)
                                    if local_phantom_total > 0 else None),
        # Per-session savings: {session_id: day phantom}. A free-lane session's phantom lives in
        # ITS OWN ledger line (field 4), so this needs no statusline render of its own — the same
        # source the statusline reads, exposed as data instead of summed away.
        "savings_by_session": savings_by_session,
        # Per-day series, ONLY when asked for. collect() is the statusline hot path and
        # daily_totals() takes a second pass over the merged records, so this must never be
        # computed for a render that will not show it.
        "daily_series": (daily_totals(sorted(days)) if want_series and len(days) > 1 else None),
        "phantom_basis": phantom_basis_name(),
        "phantom_factor": basis_factor,
        # Period-scoped (0.21.5): a malformed row from another day cannot change this
        # period's figure, so it no longer marks it INCOMPLETE. `doctor` lists them all.
        "quarantined": scope_quarantine(quarantined, days),
        "quarantined_all": quarantined,
    }


# --- calibration against the gateway's own figure -----------------------------
# The daily total has been wrong in BOTH directions and was internally consistent every
# time, so internal consistency is not evidence. A refusal states `Current cost` — the
# cumulative FOR THE KEY in the current budget window, which is exactly the `today` axis.
# That makes every refusal a free, external measurement of a day we can check ourselves
# against, and there are 119 of them across 37 UTC days on the machine this was built on.
#
# Direction matters: under concurrency a refusal's `Current cost` can OVERSTATE spend
# (it behaves like a prediction, not a snapshot). Only a refusal with NO later same-key
# spend the same day is a lower bound. Premature refusals are excluded from calibration.
# So ours-below-gateway is a defect; ours-above is not.

STALE_REPEAT_WINDOW_MIN = 30     # reset propagation lag, measured at ~5-10 min
CENT = 0.005                     # "the same figure" for two floats printed to the cent


def _minutes_into_utc_day(ts):
    """Minutes past 00:00 UTC, or None if the timestamp is unusable."""
    try:
        return int(ts[11:13]) * 60 + int(ts[14:16])
    except (ValueError, IndexError, TypeError):
        return None


def gateway_totals(observations, stale_window_min=STALE_REPEAT_WINDOW_MIN, deltas=None):
    """Per UTC day: the highest cumulative the GATEWAY itself stated, and how it got it.

    With `deltas` (the deltas_out stream), premature refusals — followed by later same-key
    spend the same UTC day — are excluded: they are not a per-day reference (Task 9, plan
    2026-12-07). A day whose refusals are all premature gets no entry (no $40 reference).

    Two things that would otherwise manufacture false findings:

    REPEATS. Once blocked, every further request re-reports the same cached cumulative —
    14 of them on 2026-08-24. They are one measurement, not fourteen.

    THE POST-MIDNIGHT REPEAT. The budget window resets at 00:00 UTC but propagation lags
    minutes, so a refusal just after midnight restates YESTERDAY's cumulative. Counted as
    the new day's ground truth it invents a ~$40 reference for a day that has barely
    spent anything — a phantom undercount on every such day, which is precisely the
    finding this harness exists to report honestly. Confirmed instances: 2026-07-31T00:05
    and 2026-08-21T00:00, both repeating the prior day to the cent. The rule keys on the
    VALUE repeating as well as the clock, because a genuine post-reset kill the same night
    states a DIFFERENT figure and is real data (2026-08-21T00:06 does exactly that).

    Only the per-KEY scope is a personal daily reference; `Team=` carries the shared cap
    (1400), and using it would call every day a $1400 undercount.
    """
    by_day = defaultdict(list)
    for obs in observations:
        if obs.get("scope") != "key":
            continue
        if deltas is not None and is_premature(obs, deltas):
            continue
        ts = obs.get("observed_at") or ""
        if not _valid_date(ts[:10]):
            continue
        by_day[ts[:10]].append(obs)

    out = {}
    for day in sorted(by_day):
        prev_cal_day = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
        ref = out.get(prev_cal_day, {}).get("gateway_usd")
        fresh, stale = [], []
        for obs in by_day[day]:
            mins = _minutes_into_utc_day(obs.get("observed_at") or "")
            if (ref is not None and mins is not None and mins <= stale_window_min
                    and abs(obs["cost_at_kill_usd"] - ref) <= CENT):
                stale.append(obs)
            else:
                fresh.append(obs)
        if stale and prev_cal_day in out:
            out[prev_cal_day]["stale_repeats"] += len(stale)
        if fresh:
            best = max(fresh, key=lambda o: o["cost_at_kill_usd"])
            out[day] = {
                "gateway_usd": best["cost_at_kill_usd"],
                "cap_usd": best["cap_usd"],
                "n_refusals": len(fresh),
                "first_observed_at": min(o["observed_at"] or "" for o in fresh),
                "last_observed_at": max(o["observed_at"] or "" for o in fresh),
                "stale_repeats": 0,
            }
    return out


HISTORY_TRIM_KEEP = int(os.environ.get("COST_TRACKER_HISTORY_TRIM_KEEP", "20000"))  # = capture wrapper


def history_coverage():
    """(first_day, last_day) the history log actually covers, or (None, None).

    This is what makes a day CALIBRATABLE. Refusals reach back further than the log does
    — on the machine this was built on, back to 2026-07-26 against a log starting
    2026-08-18 — and for those earlier days our total is not a small figure, it is NO
    figure. Reporting them as maximal undercounts would inflate the headline from $290 to
    $701 and aim the investigation at an attribution bug that cannot exist where there is
    nothing to attribute.

    Keyed on the log's window rather than on "we found no records", because inside the
    window an empty day is the real structural blindness and must still be reported.
    Note that pre-coverage ledger FILES do survive on disk as 2-field `<day> 0` records,
    so a day can look populated while carrying no spend — coverage, not record count, is
    the honest discriminator.
    """
    first = last = None
    n_lines = 0
    try:
        f = open(HISTORY_PATH, "r", errors="ignore")
    except OSError:
        return None, None
    with f:
        for line in f:
            n_lines += 1
            parts = line.split()
            if len(parts) < 5 or not _valid_date(parts[2]):
                continue
            day = parts[2]
            if first is None or day < first:
                first = day
            if last is None or day > last:
                last = day
    # A TRIMMED log's oldest day is a fragment. cost-ledger-capture.sh keeps only the newest
    # HISTORY_TRIM_KEEP lines once the log passes 25000, and it never shrinks below that, so a log
    # at or above that size HAS been trimmed and its first day was cut at an arbitrary row:
    # 2026-10-01 began at 14:25Z and read $9.13 against the gateway's $40.06 (a "x4.18 gap" that
    # blocked learning the real one). An untrimmed log's first day stays covered, as before.
    if first and first != last and n_lines >= HISTORY_TRIM_KEEP:
        first = (date.fromisoformat(first) + timedelta(days=1)).isoformat()
    return first, last


def daily_totals(days):
    """OUR figure for each of `days`: the cloud spend attributable to that UTC day.

    Deliberately built from _merged_records, the same assembly collect() reports from —
    a calibration harness that computes the total a second way would only ever prove the
    two implementations agree.
    """
    merged, _quarantined, _ = _merged_records()
    out = {d: {"ours_usd": 0.0, "sessions_counted": 0, "reset_anchored_sessions": 0,
               "reset_recovered_sessions": 0,
               "estimated_usd": 0.0, "uncovered_usd": 0.0, "classifier_usd": 0.0,
               "phantom_usd": 0.0}
           for d in days}
    covered = defaultdict(set)
    for (sid, day), rec in merged.items():
        row = out.get(day)
        if row is None:
            continue
        covered[day].add(sid)
        row["ours_usd"] += rec.day_usd
        dp = rec.day_phantom
        if rec.axis == "local" and dp is not None:
            row["phantom_usd"] += dp
        if rec.valid and rec.axis == "cloud":
            row["sessions_counted"] += 1
        if rec.reset_anchored:
            row["reset_anchored_sessions"] += 1
        if rec.reset_recovered:
            row["reset_recovered_sessions"] += 1
    for day, row in out.items():
        row["ours_usd"] = round(row["ours_usd"], 4)
        row["phantom_usd"] = round(row["phantom_usd"], 4)
        # Same estimate collect() adds to billed_usd, so the markup learned from these rows
        # is the markup ON TOP of the estimate — not one that already absorbed it.
        e = estimate_unseen([day], covered[day])
        row["estimated_usd"] = e["total_usd"]
        row["uncovered_usd"] = e["uncovered_usd"]
        row["classifier_usd"] = e["classifier_usd"]
    return out



# 0.36.0: the per-day series behind the panel's 7 / 30 day view. Building it walks a month of
# transcripts (~10 s for 7 days, ~30 s for 30), so the panel never computes it: `range --fast`
# answers from a per-window cache and starts one detached rebuild when a slot is stale.
RANGE_WINDOWS = (7, 30)
RANGE_TTL_S = {7: 900, 30: 3600}
# How long a rebuild's lock blocks another: as long as a rebuild could take, NOT the slot's TTL —
# a killed 30-day rebuild would otherwise leave the panel pending for an hour (M2 premortem).
# Live builds take ~17 s (7 days) and ~30 s (30 days); the panel's error line appears at the same 600 s.
RANGE_LOCK_S = 600
RANGE_CONTRACT = 1


def range_days(n):
    """The last `n` UTC days, oldest first. A day the gateway kept a per-key record for reads that
    record's sum (a floor: spend after its last fetch is missing); any other day reads ledger +
    estimate times the fee. cap_usd = the known keys' caps summed, null with fewer than two."""
    days = period_days(None, ndays=n)
    totals = daily_totals(days)
    data = collect("today", fast=True)
    markup = float(data.get("markup") or MARKUP_IDENTITY)
    caps = data.get("key_caps") or {}
    gs = _gateway_spend()
    basis = phantom_basis_factor()
    rows = []
    for d in days:
        kept, _at = gs.day_key_spend(d)
        t = totals.get(d) or {}
        # what free sessions saved that day at the phantom basis: beside the spend, never part of it
        phantom = round(t.get("phantom_usd", 0.0) * basis, 4)
        if kept:
            rows.append({"day": d, "usd": round(sum(kept.values()), 4), "source": "gateway",
                         "phantom_usd": phantom})
        else:
            usd = (t.get("ours_usd", 0.0) + t.get("estimated_usd", 0.0)) * markup
            rows.append({"day": d, "usd": round(usd, 4), "source": "estimate",
                         "phantom_usd": phantom})
    total = sum(r["usd"] for r in rows)
    return {"contract": RANGE_CONTRACT, "n": n, "generated_at": int(time.time()), "days": rows,
            "cap_usd": (round(sum(c["cap_usd"] for c in caps.values()), 4)
                        if len(caps) > 1 else None),
            "total_usd": round(total, 4),
            "avg_usd": round(total / len(rows), 4) if rows else 0.0,
            "peak_day": max(rows, key=lambda r: r["usd"])["day"] if rows else None}


def _range_cache_path():
    return os.path.join(CONFIG_DIR, "range-cache-v1.json")


def _range_lock_path(n):
    return os.path.join(CONFIG_DIR, "range-cache-v1.%d.lock" % n)


def _read_range_cache():
    try:
        with open(_range_cache_path()) as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_range_slot(n, value):
    # Re-read just before writing, so a rebuild of the other window that finished meanwhile is kept.
    # shortcut: two rebuilds landing in the same instant can still drop one slot; it is rebuilt on
    # the next stale read. Upgrade to a file lock if a third writer appears.
    doc = _read_range_cache()
    doc[str(n)] = {"at": time.time(), "value": value}
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        tmp = _range_cache_path() + ".%d.tmp" % os.getpid()
        with open(tmp, "w") as f:
            json.dump(doc, f)
        os.replace(tmp, _range_cache_path())
    except OSError:
        pass


def _spawn_range_refresh(n):
    """One detached `range --days N --refresh` per window; a lock younger than RANGE_LOCK_S means
    one is already running. COST_TRACKER_NO_SPAWN=1 disables it."""
    if os.environ.get("COST_TRACKER_NO_SPAWN") == "1":
        return
    lock = _range_lock_path(n)
    try:
        if os.path.exists(lock) and time.time() - os.path.getmtime(lock) < RANGE_LOCK_S:
            return
        os.makedirs(CONFIG_DIR, exist_ok=True)
        open(lock, "w").close()
        subprocess.Popen([sys.executable, os.path.realpath(__file__), "range", "--days", str(n),
                          "--refresh"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass


def cmd_range(args):
    n = args.days
    if args.fast:
        slot = _read_range_cache().get(str(n))
        at = slot.get("at") if isinstance(slot, dict) else None
        value = slot.get("value") if isinstance(slot, dict) else None
        if not isinstance(at, (int, float)) or not (0 <= time.time() - at < RANGE_TTL_S[n]):
            _spawn_range_refresh(n)
        if not isinstance(value, dict):
            try:
                since = os.path.getmtime(_range_lock_path(n))
            except OSError:
                since = time.time()
            value = {"contract": RANGE_CONTRACT, "n": n, "pending": True, "since": int(since)}
    else:
        try:
            value = range_days(n)
            _write_range_slot(n, value)
        finally:
            if args.refresh:
                try:
                    os.remove(_range_lock_path(n))
                except OSError:
                    pass
        if args.refresh:
            return 0
    if args.json:
        print(json.dumps(value))
    elif value.get("pending"):
        print("cost-tracker: the %d-day view is being built; ask again shortly" % n)
    else:
        for r in value["days"]:
            print("%s  $%9.2f  %s" % (r["day"], r["usd"], r["source"]))
        print("total $%.2f   avg $%.2f/day   peak %s" % (value["total_usd"], value["avg_usd"],
                                                        value["peak_day"]))
    return 0


# Stale-estimate detector. Anthropic is moving auto-mode classifier checks server-side at NO
# charge (code.claude.com/docs/en/auto-mode-classifier-billing); a session only gets that once
# its gateway passes `safeguards` / `safeguard_results` through. When that happens here, the
# per-call classifier estimate starts charging for calls that are now free — and nothing in a
# transcript says so. The gateway's own refusal figure does: ledger + estimates then runs ABOVE
# it on day after day. Two such days beyond the fit's normal error are the signal.
CLASSIFIER_STALE_MARGIN_USD = 3.0
CLASSIFIER_STALE_MIN_DAYS = 2
CLASSIFIER_STALE_WINDOW = 5


def classifier_estimate_check(rows):
    """Over the most recent calibrated days that carry a classifier estimate, count the ones
    where our total exceeds the gateway by more than the margin AND the estimate alone is at
    least that excess (so the estimate is what put us over — a ledger overcount is not this)."""
    recent = [r for r in rows if r.get("verdict") != "no-data" and r.get("classifier_usd")]
    recent = recent[-CLASSIFIER_STALE_WINDOW:]
    over = [r["day"] for r in recent
            if r["delta_usd"] > CLASSIFIER_STALE_MARGIN_USD
            and r["classifier_usd"] >= r["delta_usd"]
            and r.get("ledger_usd", 0.0) + r.get("uncovered_usd", 0.0) <= r["gateway_usd"]]
    return {"days_checked": len(recent), "overestimate_days": over,
            "margin_usd": CLASSIFIER_STALE_MARGIN_USD,
            "stale": len(over) >= CLASSIFIER_STALE_MIN_DAYS}


def calibrate(max_files=500, since_days=365, tolerance=0.01):
    """Compare our daily total against the gateway's stated cumulative, day by day.

    Premature refusals (those followed by same-key spend later the same day) are
    excluded from the gateway totals. A day with only premature refusals has no
    gateway_totals entry (no $40 reference).
    """
    found = find_refusals(max_files=max_files, since_days=since_days)

    # Premature refusals are excluded inside gateway_totals itself (deltas threaded in),
    # so every caller of the per-day reference sees them filtered.
    deltas = []
    read_history(deltas_out=deltas)

    gw = gateway_totals(found["observations"], deltas=deltas)
    ours = daily_totals(sorted(gw))
    cov_first, cov_last = history_coverage()
    rows = []
    # Compare against list x FEE (0.12.0): the published fee is not an error, so it is applied
    # before the verdict. What remains below the gateway is the gap, the only unexplained part.
    fee = markup_factor()
    for day in sorted(gw):
        g, o = gw[day], ours[day]
        # Compare the gateway against everything we attribute to the day: the ledger plus the
        # estimated spend it cannot see (SDK sessions, classifier). `ledger_usd` keeps the
        # ledger-only figure visible.
        total = round(o["ours_usd"] + o["estimated_usd"], 4)
        delta = round(total * fee - g["gateway_usd"], 4)
        covered = cov_first is not None and day >= cov_first
        if not covered:
            verdict = "no-data"
        elif delta < -tolerance:
            # A refusal is a lower bound, so only ours-BELOW-gateway is a defect.
            verdict = "undercount"
        else:
            verdict = "ok"
        rows.append({
            "day": day,
            "ours_usd": total,
            "ledger_usd": o["ours_usd"],
            "estimated_usd": o["estimated_usd"],
            "uncovered_usd": o["uncovered_usd"],
            "classifier_usd": o["classifier_usd"],
            "gateway_usd": round(g["gateway_usd"], 4),
            "delta_usd": delta,
            "covered": covered,
            "verdict": verdict,
            # Our share of a figure the day PROVABLY reached. Once the gateway refuses,
            # the key is blocked for the rest of the budget window — and the window is the
            # UTC day — so the stated cumulative is approximately the day's FINAL total,
            # not merely a floor. The shortfall is therefore the whole error, and a ratio
            # that holds steady across days with very different session mixes is what
            # distinguishes a systematic missing component from a few absent sessions.
            "ours_pct_of_gateway": (round(100.0 * total * fee / g["gateway_usd"], 2)
                                    if g["gateway_usd"] else None),
            "n_refusals": g["n_refusals"],
            "stale_repeats": g["stale_repeats"],
            "cap_usd": g["cap_usd"],
            "sessions_counted": o["sessions_counted"],
            "reset_anchored_sessions": o["reset_anchored_sessions"],
            "reset_recovered_sessions": o["reset_recovered_sessions"],
            "last_refusal_at": g["last_observed_at"],
        })
    under = [r for r in rows if r["verdict"] == "undercount"]
    no_data = [r for r in rows if r["verdict"] == "no-data"]
    worst = min(under, key=lambda r: r["delta_usd"]) if under else None
    # MEDIAN, not mean: one no-data-adjacent outlier should not move the headline. Only
    # calibrated days count — a day with no basis would drag the ratio toward 0% and make
    # a systematic one-fifth shortfall look like a catastrophic one.
    ratios = sorted(r["ours_pct_of_gateway"] for r in rows
                    if r["verdict"] != "no-data" and r["ours_pct_of_gateway"] is not None)
    if ratios:
        mid = len(ratios) // 2
        median_pct = (ratios[mid] if len(ratios) % 2
                      else round((ratios[mid - 1] + ratios[mid]) / 2, 2))
    else:
        median_pct = None
    out = {
        "contract": CONTRACT,
        "reference": "the gateway's own `Current cost` at a budget refusal (a LOWER bound)",
        "tolerance_usd": tolerance,
        "ledger_covers_from": cov_first,
        "ledger_covers_to": cov_last,
        "days_with_a_reference": len(rows),
        "days_calibrated": len(rows) - len(no_data),
        "no_data_days": len(no_data),
        "median_pct_of_gateway": median_pct,
        "undercount_days": len(under),
        "worst_day": worst["day"] if worst else None,
        "worst_delta_usd": worst["delta_usd"] if worst else None,
        "unaccounted_usd": round(-sum(r["delta_usd"] for r in under), 4),
        "files_scanned": found["files_scanned"],
        "days": rows,
    }
    fee = markup_factor()
    out["fee"] = fee
    out["fee_source"] = connection().get("fee_source")
    for r in rows:
        r["ours_with_fee_usd"] = round(r["ours_usd"] * fee, 4)
        r["gap_ratio"] = (round(r["gateway_usd"] / (r["ours_usd"] * fee), 4)
                          if r["ours_usd"] and r["verdict"] != "no-data" else None)
    out["measured_markup"] = measure_markup(out)   # the GAP (name kept for JSON consumers)
    out["measured_gap"] = out["measured_markup"]
    out["classifier_estimate_check"] = classifier_estimate_check(rows)
    return out


# --- rendering ----------------------------------------------------------------

BAR_WIDTH = 32          # a bar that fits an 80-column terminal beside its label
BAR_FULL = "█"          # █
BAR_FILL = "█" * BAR_WIDTH


def _bar(frac):
    """A proportional bar plus its percentage. The percentage is printed separately in the row,
    so the bar never has to carry a number inside itself — and `frac` is clamped, because a bar
    longer than the track is a lie about proportion."""
    frac = 0.0 if frac is None or frac < 0 else (1.0 if frac > 1 else frac)
    n = int(round(frac * BAR_WIDTH))
    return BAR_FILL[:n] + "·" * (BAR_WIDTH - n)


def _bar_row(label, value, total, colour, width=22):
    """One labelled bar. The label and the number are ALWAYS printed: identity is never
    colour-alone (a colourblind or monochrome terminal loses hue, never the row)."""
    frac = (value / total) if total else 0.0
    return (colour + _bar(frac) + "\033[0m"
            + f"  {label:<{width}} {value:>8.2f}  {frac * 100:>5.1f}%")


def render_breakdown(data):
    """The visual section: what the period's spend is made of, and what the free lanes saved.

    Two blocks, one axis each — never a dual axis. SPEND categories sum to the same total the
    table above prints (the reconciliation is the invariant this view exists to prove, and it is
    tested). SAVINGS is a DIFFERENT axis and is never added to spend: saved is avoided cost, and
    summing the two produces a number that means nothing.
    """
    spend = [
        ("cloud sessions", data.get("cloud_usd") or 0.0, "\033[36m"),        # cyan
        ("no-ledger (SDK/headless)", data.get("estimated_uncovered_usd") or 0.0, "\033[33m"),  # yellow
        ("classifier (auto-mode)", data.get("estimated_classifier_usd") or 0.0, "\033[35m"),   # magenta
        ("outside-process spend", data.get("estimated_outside_usd") or 0.0, "\033[2m"),        # dim
    ]
    # Summed from the SAME three components the rows above show, so the total the bars reconcile
    # to is provably those rows — `collect()` exposes no pre-summed estimate total, and inventing
    # one here would let the two drift apart silently.
    est_total = sum(v for _, v, _ in spend[1:])
    spend_total = (data.get("cloud_usd") or 0.0) + est_total

    lines = [f"breakdown — {data.get('period', 'period')} "
             f"(cloud spend, and savings on the free lanes)",
             ""]
    lines.append("  cloud spend")
    for label, value, colour in spend:
        if value:
            lines.append("  " + _bar_row(label, value, spend_total, colour))
    lines.append("  " + "-" * (BAR_WIDTH + 2 + 22 + 8 + 12))
    lines.append("  " + " " * BAR_WIDTH + "  "
                 + f"{'TOTAL (cloud + est.)':<22} {spend_total:>8.2f}  {100.0:>5.1f}%")
    lines.append("  (the table above prints cloud sessions alone; the estimated rows follow it)")

    # TWO kinds of saving, deliberately separate (user request 2026-10-23): a whole SESSION run
    # on a free lane, and a DISPATCH issued from a paid session. They come from different
    # ledgers and mean different things, so they get their own rows rather than one blended
    # figure — and their sum is what the statusline reports.
    phantom = data.get("local_phantom_basis_usd")
    if phantom is None:
        phantom = data.get("local_phantom_usd") or 0.0
    dispatched = data.get("local_saved_basis_usd") or 0.0
    saved_total = phantom + dispatched
    if saved_total:
        lines.append("")
        lines.append(f"  saved on free lanes — {data.get('phantom_basis', 'as recorded')}")
        # One row per free-lane session, biggest first: which session saved how much. The split
        # comes from each session's own ledger line, so it does not depend on that session having
        # rendered a statusline — the statusline reads the same field this reads.
        by_session = data.get("savings_by_session") or {}
        for sid, value in by_session.items():
            lines.append("  " + _bar_row(sid[:12], value, saved_total, "\033[32m"))
        if not by_session:
            lines.append("  " + _bar_row("free-lane sessions (phantom)", phantom, saved_total,
                                         "\033[32m"))
        # Per-session DISPATCH savings, when the ledger provides the split (free-agents 0.43.2).
        # Absent on an older ledger, in which case the aggregate above is the honest whole story —
        # and an empty split must not be drawn as "no dispatches", so None falls back and {} does not.
        dispatch_by_session = data.get("dispatch_by_session")
        if dispatch_by_session:
            for sid, value in sorted(dispatch_by_session.items(), key=lambda kv: (-kv[1], kv[0])):
                lines.append("  " + _bar_row(f"dispatch {sid[:12]}", value, saved_total,
                                             "\033[36m"))
        else:
            lines.append("  " + _bar_row("dispatches from paid sessions", dispatched, saved_total,
                                         "\033[36m"))
        lines.append("  " + " " * BAR_WIDTH + "  "
                     + f"{'TOTAL saved':<22} {saved_total:>8.2f}  {100.0:>5.1f}%")
        # Whether to quote the stored figure is decided FROM THE DATA, not from the live
        # environment: a renderer whose output changes with env the caller didn't pass is not
        # testable, and this one could not be until the decision moved here.
        stored_phantom = data.get("local_phantom_usd")
        if stored_phantom is not None and abs(phantom - stored_phantom) > 1e-9:
            # local_phantom_usd is ALREADY the stored (Opus-basis) figure — no conversion.
            # Dividing it by the factor double-converted it and printed 2x the recorded number.
            stored = stored_phantom + (data.get("local_saved_usd") or 0.0)
            applied = phantom / stored_phantom if stored_phantom else 1.0
            suffix = "" if abs(applied - PHANTOM_BASIS_SONNET) < 1e-9 \
                else f" — this view applies ×{applied:g}"
            lines.append(f"  (recorded on the Opus 5.5 basis: ${stored:.2f}{suffix})")
    lines.append("")
    lines.append("  `cost-tracker report --json` prints every figure in this section as data.")
    # The per-day trend, only when the window actually spans days. On a single-day report it
    # would restate the total and earn its lines by saying nothing new.
    if data.get("daily_series") and len(data["daily_series"]) > 1:
        lines.append("")
        lines.append(render_trend(data))
    return "\n".join(lines)


TREND_WIDTH = 26          # narrower than the category bars: a date label takes its own space


def render_trend(data):
    """One row per day over the window: cloud spend, its percentage of the cap, and what the
    free lanes saved that day.

    The bars are scaled to the CAP, not to the busiest day — the question a rolling window
    answers is "how close did each day run to the ceiling", and scaling to the max day would
    make a uniformly bad month look comfortable. Days with no data are shown as an explicit
    zero rather than skipped, because a gap in the series is information.
    """
    series = data.get("daily_series") or {}
    cap = data.get("cap_usd")
    markup = data.get("markup") or MARKUP_IDENTITY
    lines = [f"trend — {data.get('period', 'period')} "
             f"({len(series)} UTC day(s), oldest first)", ""]
    if not series:
        lines.append("  (no daily series for this window)")
        return "\n".join(lines)
    # The scale: the cap when there is one, else the largest billed day. Stated in the header so
    # the bar lengths are readable rather than assumed.
    billed_max = max((r["ours_usd"] + r.get("estimated_usd", 0.0)) * markup for r in series.values())
    scale = cap if cap else (billed_max or 1.0)
    lines.append(f"  bar length is scaled to ${scale:.2f}"
                 + ("" if cap else " (the highest day — no cap is known)"))
    for day in sorted(series):
        row = series[day]
        billed = (row["ours_usd"] + row.get("estimated_usd", 0.0)) * markup
        frac = billed / scale if scale else 0.0
        # "of cap" only when there IS a cap: with none, the phrase is a dangling qualifier
        # ("40.23 — of cap") that reads as a missing figure rather than an absent denominator.
        of_cap = f"  {billed / cap * 100:5.1f}% of cap" if cap else ""
        saved = row.get("phantom_usd") or 0.0
        lines.append("  " + _bar(frac) + f"  {day}  {billed:>7.2f}{of_cap}"
                     + (f"  saved {('$%.2f' % saved):>10}" if saved else ""))
    lines.append("")
    total = sum((r["ours_usd"] + r.get("estimated_usd", 0.0)) * markup for r in series.values())
    days_counted = sum(1 for r in series.values() if r["ours_usd"] or r.get("estimated_usd"))
    lines.append(f"  {days_counted} of {len(series)} day(s) carry spend; billed total "
                 f"${total:.2f}")
    return "\n".join(lines)


def render_table(data, short_ids=True):
    """The per-session breakdown table (D16). The table IS the audit of the
    label: a reader can add the Period column themselves and see exactly which
    sessions the total is made of, instead of trusting a prose scope."""
    lines = []
    period = data["period"]
    lines.append(f"cost-tracker — period: {period} (UTC {data['period_days_utc'][0]}"
                 + (f" … {data['period_days_utc'][-1]}" if len(data['period_days_utc']) > 1 else "")
                 + ")")
    lines.append(f"membership: {data['membership']}")
    lines.append("")
    idw = 12 if short_ids else 36
    head = f"{'session':<{idw}}  {'axis':<6}  {period + ' $':>14}  {'session lifetime $':>18}"
    lines.append(head)
    lines.append("-" * len(head))
    if not data["sessions"]:
        lines.append("(no sessions in this period)")
    for sid, s in data["sessions"].items():
        sid_disp = sid[:idw] if short_ids else sid
        mark = "*" if (s.get("reset_anchored") and not s.get("reset_recovered")) else " "
        lines.append(f"{sid_disp:<{idw}}  {s['axis']:<6}  {s['period_usd']:>13.2f}{mark}  "
                     f"{s['lifetime_usd']:>18.2f}")
    lines.append("-" * len(head))
    # The total fills ONLY the period column. A "total lifetime" would be the sum
    # of overlapping cumulatives across different sessions — a number with no
    # meaning, and exactly the kind of figure this tool refuses to print.
    lines.append(f"{'TOTAL cloud':<{idw}}  {'':<6}  {data['cloud_usd']:>14.2f}  "
                 f"{'—':>18}")
    # Estimated gateway spend the ledger cannot see. Printed as its own rows, never folded into
    # TOTAL cloud, because TOTAL cloud is Claude Code's own figure and these are ours.
    if data.get("estimated_uncovered_usd"):
        lines.append(f"{'+ no-ledger':<{idw}}  {'est':<6}  "
                     f"{data['estimated_uncovered_usd']:>14.2f}  "
                     f"{'(' + str(len(data['estimated_uncovered_sessions'])) + ' SDK/headless)':>18}")
    if data.get("estimated_classifier_usd"):
        lines.append(f"{'+ classifier':<{idw}}  {'est':<6}  "
                     f"{data['estimated_classifier_usd']:>14.2f}  "
                     f"{'(' + str(data['estimated_classifier_calls']) + ' auto-mode calls)':>18}")
    key_rows = render_key_rows(data)
    if key_rows:
        lines.append("")
        lines.extend(key_rows)
    cap = data["cap_usd"]
    markup = data.get("markup") or MARKUP_IDENTITY
    if markup != MARKUP_IDENTITY:
        # A MEASURED markup means the two axes differ, so the percentage that matters is
        # the gateway's: the cap is enforced on what the gateway bills, not on list price.
        # Reporting "75% used" off list price while the refusal is 6% away is the reassuring
        # wrong number. So the billed row leads and carries the percentage, and the cap is
        # printed as the gateway's own figure — the same one its refusal message quotes.
        # The list-price TOTAL above is NOT removed: it is the canonical recorded value and
        # the only one Claude Code itself asserts, so it stays visible and labelled.
        lines.append(f"{'billed (gw)':<{idw}}  {'':<6}  {data['billed_usd']:>14.2f}  "
                     + (f"{'(' + format(data['billed_pct_of_cap'] * 100, '.0f') + '% of cap)':>18}"
                        if cap else f"{'(×' + format(markup, '.3f') + ')':>18}"))
        if cap:
            lines.append(f"{'cap (gw)':<{idw}}  {'':<6}  {cap:>14.2f}  "
                         f"{'(×' + format(markup, '.3f') + ' applied)':>18}")
            lines.append(f"{'eff. cap':<{idw}}  {'':<6}  "
                         f"{data['effective_cap_usd']:>14.2f}  "
                         f"{'(= cap in list-price $)':>18}")
    elif cap:
        # No markup: one axis, so no qualifier is needed or honest.
        lines.append(f"{'cap':<{idw}}  {'':<6}  {cap:>14.2f}  "
                     f"{'(' + format(data['pct_of_cap'] * 100, '.0f') + '% used)':>18}")
    if markup != MARKUP_IDENTITY:
        lines.append("")
        lines.append(f"  TOTAL cloud is list price — what Claude Code says the tokens cost, "
                     f"and it is right.")
        lines.append(f"  It is the canonical recorded figure; the ×{markup:.3f} markup "
                     f"({data['markup_source']}) is stored")
        lines.append(f"  separately and applied on top, never baked into what is recorded.")
        if cap:
            lines.append(f"  Read the pair you are actually measured on: billed "
                         f"${data['billed_usd']:.2f} against the cap's ${cap:.0f} — the "
                         f"figure the")
            lines.append(f"  gateway's own refusal message quotes. `eff. cap` is that same "
                         f"cap expressed back in")
            lines.append(f"  list-price dollars (${data['effective_cap_usd']:.0f}), which is "
                         f"where TOTAL cloud runs out.")
        else:
            lines.append(f"  With no cap known, the billed figure is what the gateway "
                         f"charges; there is no denominator to print.")
    if data["local_saved_usd"] is not None:
        lines.append(f"{'local saved':<{idw}}  {'local':<6}  "
                     f"{data['local_saved_usd']:>14.2f}  "
                     f"{'(' + str(data['local_events']) + ' dispatches)':>18}")
    else:
        lines.append("local saved   local   not measured (savings ledger unavailable)")
    if data.get("local_phantom_usd") is not None:
        lines.append(f"{'local phantom':<{idw}}  {'local':<6}  "
                     f"{data['local_phantom_usd']:>14.2f}  "
                     f"{'(today accrual)':>18}")
    if data["local_sessions"]:
        lines.append(f"note: {len(data['local_sessions'])} local session(s) contribute $0 "
                     "to cloud spend by design")
    if data.get("zero_sessions"):
        lines.append(f"note: {len(data['zero_sessions'])} session(s) reported $0 with a "
                     "carried-in baseline — either a local render or a just-resumed "
                     "counter; records before 2026-08-29 cannot tell those apart, and "
                     "both are $0")
    resets = data.get("reset_anchored_sessions") or []
    unrecovered = [sid for sid in resets
                   if not (data["sessions"].get(sid) or {}).get("reset_recovered")]
    recovered = [sid for sid in resets if sid not in set(unrecovered)]
    if unrecovered:
        lines.append(f"* {len(unrecovered)} session(s) RESET their cost "
                     "counter mid-period (a resume), so the baseline carried in describes a "
                     "counter that no longer exists. Those figures are anchored at the reset "
                     "and are FLOORS: any spend earlier the same day, before the reset, is "
                     "not recoverable from the ledger. Subtracting the stale baseline instead "
                     "would report the day as free — `cost-tracker doctor` explains.")
    if recovered:
        lines.append(f"  {len(recovered)} reset(s) recovered from history rows — "
                     "pre-reset spend is included, no floor")
    if data["quarantined"]:
        sids = {q["session_id"] or _sid_from_raw(q["raw"]) for q in data["quarantined"]}
        lines.append(f"⚠ {len(data['quarantined'])} record(s) across {len(sids)} session(s) "
                     "QUARANTINED as structurally invalid — run `cost-tracker doctor`")
    return "\n".join(lines)


def key_row_total(data, hint):
    """A key's day figure at list price: its ledger slice + its transcript estimate (desktop
    surfaces). EVERY per-key renderer and cap verdict reads this, so they cannot disagree."""
    return ((data.get("by_key") or {}).get(hint, 0.0)
            + (data.get("by_key_estimated") or {}).get(hint, 0.0))


def key_verdict_total(data, hint):
    """The figure a key's CAP verdict is judged on: key_row_total minus the inferred
    (untagged-prefix) part of its ledger slice — shown, never judged (user 2026-12-11). Codex's
    inferred spend is not in key_row_total, so only the ledger's own subset is subtracted.

    The desktop/Codex transcript ESTIMATE is a guess too (desktop ran 1.66x the gateway on
    2026-12-12), so where the gateway answers for the key it is left out: the gateway's own
    figure already holds that spend and is what the callers compare this floor against."""
    total = key_row_total(data, hint) - (data.get("by_key_inferred_ledger") or {}).get(hint, 0.0)
    if hint in (data.get("by_key_gateway") or {}):
        total -= (data.get("by_key_estimated") or {}).get(hint, 0.0)
    return total


def gateway_complete(data):
    """True when the gateway reported a figure for every key that spent anything here: its
    per-key $ then already holds all of it, the no-key estimate included. The panel and the
    CLI both read this, so they cannot disagree on when the gateway figure is shown."""
    gw = data.get("by_key_gateway") or {}
    markup = float(data.get("markup") or MARKUP_IDENTITY)
    hints = (set(data.get("by_key") or {}) | set(data.get("by_key_estimated") or {})
             | set(data.get("by_key_inferred") or {}))
    return bool(gw) and all(h in gw or (key_row_total(data, h)
                                        + (data.get("by_key_inferred") or {}).get(h, 0.0)) * markup <= 0.005
                            for h in hints)


def render_key_rows(data, indent="  "):
    """Per-key rows shared by `report` and `keys` (0.26.0). Each figure is this machine's
    ledger on the GATEWAY axis (list x markup — the axis the cap and the refusal are on),
    and it is a FLOOR: spend by other clients on the same key (Codex, another machine)
    never reaches this ledger (M4m 2026-11-25: $2.72 here, refused at $40.02). Where the
    key was refused today, the gateway's own Current cost stands beside it and is the cap
    verdict."""
    by_key = dict(data.get("by_key") or {})
    inferred_only = (data.get("by_key_inferred") or {})
    # a hint with ONLY inferred spend (Codex-only day, no gateway row for that key)
    # still gets a $0.00 gateway row — visible, never cap-compared
    gateway = data.get("by_key_gateway") or {}
    for h in (list(inferred_only) + list(data.get("by_key_estimated") or {})
              + [g for g, v in gateway.items() if v > 0]):
        by_key.setdefault(h, 0.0)
    if not by_key:
        return []
    by_key = {h: key_row_total(data, h) for h in by_key}
    caps = data.get("key_caps") or {}
    klabels = data.get("key_labels") or {}
    refused = data.get("key_refusals") or {}
    markup = float(data.get("markup") or MARKUP_IDENTITY)
    # caps are daily — never compare a multi-day period sum to one day's cap
    single_day = bool(data.get("per_key_single_day", len(data["period_days_utc"]) == 1))
    rows = [indent + "per key, gateway $ from this machine's ledger — a floor: "
            "other clients on the same key are not seen here"]
    if not gateway and data.get("gateway_error"):
        rows.append(f"{indent}gateway figure unavailable: {data['gateway_error']} — floor only")
    for h, v in sorted(by_key.items(), key=lambda kv: (-kv[1], kv[0])):
        shown = v * markup
        ci = (caps.get(h) or {}) if single_day else {}
        cap_s = (f"/≈${ci['cap_usd']:.0f}" if ci.get("approx") else f"/${ci['cap_usd']:.0f}"
                 if ci else "")
        ref = refused.get(h)
        # Premature refusals are not CAP REACHED; they show as early refusal with serving count
        ref_premature = bool(ref and ref.get("premature"))
        gw = gateway.get(h)
        # the gateway's own figure decides the verdict; the floor (without inferred spend) still
        # can, when the gateway's answer lags this machine's newest ledger line
        floor = key_verdict_total(data, h) * markup
        judged = max(floor, gw) if gw is not None else floor
        reached = (not ref_premature and (ref is not None or (ci and not ci.get("approx")
                                      and judged >= float(ci["cap_usd"]))))
        row = f"{indent}  {klabels.get(h) or h:<18} ${shown:>7.2f}{cap_s}"
        if gw is not None:
            row += f"  gateway ${gw:.2f}"
        if reached:
            row += " CAP REACHED"
        if ref is not None:
            if ref_premature:
                serving = ref.get("serving", 0)
                row += f"   early refusal — key still in use by {serving} session(s)"
            else:
                row += f"   gateway: refused at ${ref['cost_usd']:.2f} ({ref['at']})"
        rows.append(row)
        codex = (data.get("by_key_codex") or {}).get(h, 0.0) * markup
        est = (data.get("by_key_estimated") or {}).get(h, 0.0) * markup - codex
        if est > 0.005:
            rows.append(f"{indent}    of which estimated ${est:.2f} (desktop transcripts, "
                        "no ledger line)")
        if codex > 0:
            rows.append(f"{indent}    of which Codex ${codex:.2f}")
        inf = (data.get("by_key_inferred") or {}).get(h, 0.0) * markup
        if inf > 0:
            rows.append(f"{indent}    of which inferred ${inf:.2f}")
    if data.get("unattributed_usd"):
        rows.append(f"{indent}  {'unattributed':<18} ${data['unattributed_usd'] * markup:>7.2f}")
    no_key = float(data.get("estimated_no_key_usd") or 0.0) * markup
    if no_key > 0.005 and not gateway_complete(data):
        rows.append(f"{indent}  of which no key known ${no_key:.2f} (estimated)")
    as_of = data.get("gateway_as_of") or {}
    if as_of and gateway:
        rows.append(f"{indent}  gateway figures kept from its last answer (a floor), as of: "
                    + ", ".join(f"{d} {datetime.fromtimestamp(t, timezone.utc):%H:%MZ}"
                                for d, t in sorted(as_of.items()) if t))
    return rows


STATUSLINE_KEYS_ENV = "COST_TRACKER_STATUSLINE_KEYS"


def _current_key_hint():
    """Last-4 hint of the key THIS process pays with (the statusline is a child of the
    claude process, so its env is the session's), or None when unknowable."""
    try:
        out = _key_identity().probe_claude_cli(dict(os.environ))
    except Exception:
        return None
    return (out or {}).get("hint") or None


def short_key_labels(labels):
    """{hint: label} with a prefix SHARED by every real label replaced by "key", so
    near-identical names stay tellable apart in little space (user, 2026-11-27):
    Org-Code4 / Org-Code-M4m / Org-Code -> key4 / key-M4m / key. Bare hints
    (sk-...xxxx) are left alone; one label, nothing shared, or a collision -> unchanged."""
    prefix_shown = _key_identity().DISPLAY_PREFIX
    real = {h: lab for h, lab in labels.items() if lab and not lab.startswith(prefix_shown)}
    if len(set(real.values())) < 2:
        return dict(labels)
    vals = list(real.values())
    pre = vals[0]
    for v in vals[1:]:       # plain string prefix (os.path.commonprefix is deprecated, py3.15)
        while not v.startswith(pre):
            pre = pre[:-1]
    if len(pre) < 3:
        return dict(labels)
    out = dict(labels)
    for h, lab in real.items():
        out[h] = "key" + lab[len(pre):]
    if len({out[h] for h in real}) != len(set(real.values())):
        return dict(labels)
    return out


def render_statusline(data):
    """The frozen one-line statusline segment.

      with a cap:    today: $37.35/$40
      without a cap: today: $12.40
      with savings:  today: cloud $37.35/$40 · local saved $4.80

    The axis word is part of the string, not decoration: this segment coexists
    with the renderer's own session-lifetime "$<cost>", and two unlabelled
    dollar figures on one line is the mislabel trap all over again.

    BOTH figures are shown on the SAME axis, and when a markup is known that axis is
    the GATEWAY's — because the cap the user is measured against is the gateway's $40,
    and that is the number its refusal message quotes. The earlier form moved the
    denominator instead ("$30.12/$32 eff (×1.24 gw)"), which was arithmetically
    equivalent but read as a different, unexplained cap: the user sees $40 in the
    refusal and $32 here. Showing a deflated cap to keep the numerator at list price
    optimised for the wrong reader. The full four-figure breakdown (list price, billed,
    cap, effective cap) stays in `cost-tracker report`, which has room to label axes;
    this segment has one line and must therefore pick ONE axis.

    0.13.0 dropped the "gw" suffix and the "(~$X +gap)" aside (user decision 2026-10-13):
    the numerator is the projection when a gap is calibrated, else list x fee, and the
    "/$cap" denominator already says which axis it is on. The breakdown moved to the
    budget-tally warning.
    """
    cap = data["cap_usd"]
    label = "today" if len(data["period_days_utc"]) == 1 else data["period"]
    # "cloud" is a CONTRAST word: it exists to separate cloud spend from the local-inference
    # savings figure. With no local figure beside it there is nothing to contrast with, so it
    # is noise on a line that has no room for any — and a cloud session shows no savings.
    # The moment a savings figure IS present the word is load-bearing again and comes back,
    # which is the axis rule holding rather than an exception to it.
    # A ZERO savings figure is not a finding — it is the absence of one, and on this line it
    # costs the same columns as a real number while saying nothing. So the statusline treats
    # "nothing was offloaded" and "no ledger at all" identically: both omit it. `report` still
    # prints the zero row, because a table has room to say "0 dispatches" and that is
    # meaningful there. Suppressing it in one surface is not hiding state: the surface that
    # exists to enumerate is unchanged.
    saved = data["local_saved_usd"]
    if not saved:
        saved = None
    what = "cloud " if saved is not None else ""
    # Per-key segment (spec decision 6): every key used today against its OWN cap,
    # biggest spend first. No hints at all -> the legacy single-figure path below
    # (non-gateway users are unchanged).
    by_key = {h: key_row_total(data, h)
              for h in set(data.get("by_key") or {}) | set(data.get("by_key_estimated") or {})}
    if by_key:
        markup = float(data.get("markup") or MARKUP_IDENTITY)
        caps = data.get("key_caps") or {}
        klabels = data.get("key_labels") or {}
        # caps are DAILY; a multi-day period must not compare its sum to one day's cap
        single_day = bool(data.get("per_key_single_day", len(data["period_days_utc"]) == 1))
        parts = []
        # 0.25.0 (user, 2026-11-27): by default only the key THIS session pays with;
        # COST_TRACKER_STATUSLINE_KEYS=all lists every key used today (`cost-tracker keys`
        # shows them on demand). Unknown current key -> every key, so the segment never
        # blanks — but "key unknown" and NO cap verdict (user, 2026-11-29): a denominator
        # or CAP REACHED is only ever said of the key known to be in use.
        mode = (os.environ.get(STATUSLINE_KEYS_ENV) or "current").strip().lower()
        if mode not in ("current", "all"):
            return (f"{label}: ⚠ {STATUSLINE_KEYS_ENV}={os.environ.get(STATUSLINE_KEYS_ENV)} "
                    "is not current|all")
        cur = _current_key_hint() if mode == "current" else None
        unknown = mode == "current" and not cur
        if cur:
            shown_keys = {cur: by_key.get(cur, 0.0)}     # the current key even at $0.00
        else:
            # a key with $0.00 today is noise on the status line (user, 2026-11-27) —
            # unless every key is at zero, when the segment would otherwise render empty
            # (a hint with only inferred spend appears via its $0.00 row in $0-suppressed
            # mode, and always in the report/keys rows)
            shown_keys = {h: v for h, v in by_key.items() if round(v * markup, 2) > 0} or by_key
        ki = _key_identity()
        names = short_key_labels({h: klabels.get(h) or ki.hint_display(h)
                                  for h in set(by_key) | set(shown_keys)})
        for h, v in sorted(shown_keys.items(), key=lambda kv: (-kv[1], kv[0])):
            shown = v * markup
            name = names.get(h) or ki.hint_display(h)
            ci = caps.get(h) if single_day else None
            if unknown or not single_day:
                parts.append(f"{name} ${shown:.2f}")
            elif ci:
                cap = float(ci["cap_usd"])
                denom = f"/≈${cap:.0f}" if ci.get("approx") else f"/${cap:.0f}"
                piece = f"{name} ${shown:.2f}{denom}"
                inf = (data.get("by_key_inferred") or {}).get(h, 0.0) * markup
                if inf > 0:
                    piece += f" (≈${inf:.2f} inferred)"
                ref = (data.get("key_refusals") or {}).get(h)
                if ref and ref.get("premature"):
                    piece += (f" early refusal — key still in use by "
                              f"{int(ref.get('serving') or 0)} session(s)")
                # same verdict as render_key_rows/panel: the gateway's own figure when it is higher
                elif max(key_verdict_total(data, h) * markup,
                         (data.get("by_key_gateway") or {}).get(h, 0.0)) >= cap:
                    piece += " CAP REACHED"
                parts.append(piece)
            else:
                parts.append(f"{name} ${shown:.2f}")
        # Early-kill warning (Task 9, plan 2026-12-07): >= 2 sessions on the same hint in
        # the last 10 min AND the key's day total within the margin of the cap. The cap
        # comparison uses the gateway-axis floor or the gateway's own figure — inferred spend and,
        # where the gateway answers, the transcript estimate never reach it.
        warn = ""
        rec = data.get("key_recent_sessions") or {}
        margin = data.get("premature_margin_usd")
        if single_day and margin is not None:
            for h in shown_keys:
                ci2 = caps.get(h)
                if (ci2 and not ci2.get("approx") and (rec.get(h) or 0) >= 2
                        and max(key_verdict_total(data, h) * markup,
                                (data.get("by_key_gateway") or {}).get(h, 0.0))
                        >= float(ci2["cap_usd"]) - margin):
                    warn = (" Several sessions are using this key close to its limit, so one "
                            "may be stopped early. Moving one of them to another key would "
                            "avoid that.")
                    break
        seg = f"{label}: " + ("key unknown · " if unknown else "") + " · ".join(parts) + warn
        # the unattributed remainder is part of the day's real spend — the budget
        # line must not silently drop it (it is never added to any key's figure)
        if data.get("unattributed_usd"):
            seg += f" · unattributed ${data['unattributed_usd'] * markup:.2f}"   # list -> gateway $, as keys
        if saved is not None:
            seg += f" · local saved ${saved:.2f}"
        return seg
    if data.get("connection") == "subscription":
        # A subscription is metered in percent windows, never dollars; the dollar figure is an
        # API-equivalent estimate that "isn't relevant for billing" (code.claude.com/docs/en/
        # costs). The renderer prints the 5h/7d windows itself, so this segment only labels
        # the dollar figure honestly.
        seg = f"{label}: {what}≈${data['cloud_usd']:.2f} api-equiv"
    elif cap:
        # ONE figure against the gateway's cap: the best estimate of what the gateway's own
        # `Current cost` reads. With a calibrated gap that is the projection (list x fee x gap),
        # which matched the refusal to the cent on 2026-10-12 ($40.07 shown, $40.08 quoted)
        # while list x fee read $38.26. Showing both on one line made the user do the
        # comparison; the fee/gap breakdown lives in the budget-tally warning and `report`.
        shown = data.get("projected_usd")
        if shown is None:
            shown = data["billed_usd"]
        seg = f"{label}: {what}${shown:.2f}/${cap:.0f}"
    else:
        seg = f"{label}: {what}${data['billed_usd']:.2f}"
    if saved is not None:
        seg += f" · local saved ${saved:.2f}"
    return seg


def render_cap(cfg, resolved, measured_today=None):
    """Show the cap AND where it came from. A cap with no provenance is a number
    someone will later have to re-derive; this prints the refusal it was read from."""
    lines = []
    env_override = None
    for var in ("COST_TRACKER_CAP_USD", "BUDGET_TALLY_CAP_USD"):
        if os.environ.get(var):
            env_override = var
            break
    if resolved is None:
        lines.append("cap: UNSET — spend is printed with no denominator, never an invented one.")
    else:
        lines.append(f"cap: ${resolved:.2f} / day")
    if env_override:
        lines.append(f"  source: ${os.environ[env_override]} from ${env_override} "
                     "(an explicit override always wins)")
    key = (cfg or {}).get("key")
    if key:
        lines.append("  learned from the gateway's own refusal:")
        lines.append(f"    Max budget:  ${key['cap_usd']:.2f}")
        lines.append(f"    at a cost of ${key['cost_at_kill_usd']:.2f} when it refused")
        lines.append(f"    scope        {key['scope']}={key['label']} {key['key_hint']}")
        lines.append(f"    observed     {key['observed_at'] or 'unknown'}")
        lines.append(f"    transcript   {key['source_file']}")
    elif cfg:
        lines.append(f"  no budget-kill message found in {cfg.get('files_scanned', 0)} "
                     "transcript(s) — nothing to learn from yet, which is a good sign.")
        lines.append(f"  last looked:   {cfg.get('learned_at', 'never')}")
    else:
        lines.append("  never looked. Run `cost-tracker cap --learn`.")
    keys = (cfg or {}).get("keys") or {}
    if keys:
        lines.append("  per key (last-4 hint only):")
        for hint, obs in sorted(keys.items()):
            if isinstance(obs, dict) and obs.get("cap_usd"):
                lines.append(f"    {obs.get('label') or '?'} "
                             f"({obs.get('key_hint') or 'sk-...' + hint}): "
                             f"${float(obs['cap_usd']):.2f} "
                             f"(observed {obs.get('observed_at') or 'unknown'}, "
                             f"{obs.get('source_file') or '?'})")
    team = (cfg or {}).get("team")
    if team:
        lines.append(f"  (also seen: the SHARED team cap ${team['cap_usd']:.2f} for "
                     f"{team['label']} — informational only, never used as a daily "
                     "denominator)")
    if resolved and measured_today is not None and measured_today > resolved:
        lines.append("")
        lines.append(f"  ⚠ today's measured spend (${measured_today:.2f}) EXCEEDS this cap "
                     "without a refusal.")
        lines.append("    Either the cap was raised, or the measurement is wrong. Re-read it "
                     "with `cost-tracker cap --learn`;")
        lines.append("    the newest refusal wins, so a raised cap is picked up the first time "
                     "the new one is hit.")
    return "\n".join(lines)


def render_calibrate(data):
    """One row per day we have external evidence for. Days without a refusal are ABSENT
    rather than 'ok': no reference means no opinion, and printing a pass there would
    dress the absence of evidence up as agreement."""
    cov = (f"{data['ledger_covers_from']} … {data['ledger_covers_to']}"
           if data["ledger_covers_from"] else "nothing (no history log)")
    lines = ["cost-tracker — calibration against the gateway's own figure",
             f"  reference: {data['reference']}",
             f"  scanned {data['files_scanned']} transcript(s); "
             f"{data['days_with_a_reference']} UTC day(s) with a refusal to check against",
             f"  our ledger covers: {cov}"
             + (f" — {data['no_data_days']} earlier day(s) have a reference but NO basis "
                f"on our side" if data["no_data_days"] else ""),
             ""]
    if not data["days"]:
        lines.append("  no refusal on record — nothing to calibrate against.")
        lines.append("  INCONCLUSIVE, not a pass: this machine has no external reference")
        lines.append("  for any day, so the daily total is unverified either way.")
        return "\n".join(lines)

    if data.get("fee") and data["fee"] != MARKUP_IDENTITY:
        lines.append(f"  ours = list price × fee ×{data['fee']:.4f} ({data.get('fee_source')})")
    lines.append(f"  {'day':<12}{'ours':>10}{'gateway':>11}{'delta':>10}  "
                 f"{'sess':>4} {'kills':>5}  verdict")
    lines.append("  " + "-" * 62)
    for r in data["days"]:
        flag = {"undercount": "UNDERCOUNT", "no-data": "no data (pre-ledger)"}.get(
            r["verdict"], "ok")
        note = ""
        floors = r["reset_anchored_sessions"] - r.get("reset_recovered_sessions", 0)
        if floors:
            note = f"  (floor: {floors} resumed)"
        # A no-data day has no delta worth printing: the zero is an absent source, not a
        # measurement, and a printed -40.09 reads as a finding.
        ours = ("     —" if r["verdict"] == "no-data"
                else f"{r['ours_usd'] * (data.get('fee') or 1.0):>10.2f}")
        delta = "        —" if r["verdict"] == "no-data" else f"{r['delta_usd']:>+10.2f}"
        lines.append(f"  {r['day']:<12}{ours:>10}{r['gateway_usd']:>11.2f}"
                     f"{delta:>10}  {r['sessions_counted']:>4} "
                     f"{r['n_refusals']:>5}  {flag}{note}")
    lines.append("  " + "-" * 62)
    if data["undercount_days"]:
        lines.append(f"  {data['undercount_days']} of {data['days_calibrated']} calibrated "
                     f"UNDERCOUNT — ${data['unaccounted_usd']:.2f} the gateway charged beyond "
                     f"list × fee.")
        lines.append(f"  worst: {data['worst_day']} at ${data['worst_delta_usd']:.2f}.")
        if data["median_pct_of_gateway"] is not None:
            lines.append(f"  we report a median {data['median_pct_of_gateway']:.1f}% of "
                         f"what the gateway charged.")
            lines.append("  A refusal BLOCKS the key for the rest of the window, so that "
                         "figure is very nearly")
            lines.append("  the day's FINAL total — the gap is the error itself, not a "
                         "bound on it. A ratio")
            lines.append("  this steady across different session mixes means a systematic "
                         "missing component,")
            lines.append("  not a few sessions that got away.")
        lines.append("  Do NOT close the gap by scaling or clamping OUR figure: every "
                     "previous version of")
        lines.append("  this bug agreed with itself, and only this external reference "
                     "catches it.")
    else:
        lines.append(f"  every calibrated day agrees with the gateway "
                     f"(tolerance ${data['tolerance_usd']:.2f}).")

    chk = data.get("classifier_estimate_check") or {}
    if chk.get("stale"):
        lines.append("")
        lines.append(f"  ⚠ CLASSIFIER ESTIMATE LOOKS STALE: on {len(chk['overestimate_days'])} of the "
                     f"last {chk['days_checked']} calibrated day(s)")
        lines.append(f"    ({', '.join(chk['overestimate_days'])}) our total ran more than "
                     f"${chk['margin_usd']:.0f} ABOVE the gateway, by")
        lines.append("    no more than the classifier estimate. Classifier calls may now be free")
        lines.append("    (server-side review). Check `/status` → \"Auto mode server\" in a gateway")
        lines.append("    session; if it reads Enabled, set COST_TRACKER_CLASSIFIER_USD_PER_CALL=0.")
    # The resolution of the long-running "20% undercount": it was never OUR arithmetic.
    m = data.get("measured_markup") or {}
    if m.get("n_days"):
        lines.append("")
        if out_fee := data.get("fee"):
            if out_fee != MARKUP_IDENTITY:
                lines.append(f"  fee applied first: ×{out_fee:.4f} ({data.get('fee_source')})")
        lines.append(f"  measured gap beyond the fee: the gateway billed a median "
                     f"×{m['factor']:.4f} of list × fee")
        lines.append(f"    price over {m['n_days']} calibrated day(s) "
                     f"(range ×{m['ratio_min']:.3f}-×{m['ratio_max']:.3f}"
                     + (f", CV {m['cv']:.3f}" if m.get("cv") is not None else "") + ").")
        if m.get("reason"):
            lines.append(f"    NOT learned: {m['reason']}.")
        else:
            lines.append("    Steady enough to record: `cost-tracker calibrate --learn-gap`. "
                         "It is stored apart")
            lines.append("    from the fee, its CAUSE IS UNKNOWN, and it is never folded into "
                         "the fee: warnings")
            lines.append("    project with it, billed figures stay list × fee.")
    return "\n".join(lines)


KIND_LABEL = {
    "subscription": "Claude subscription (Pro / Max / Team / Enterprise)",
    "api-key": "Anthropic API key or bearer token (Claude Console)",
    "cloud-provider": "cloud provider (Bedrock / Agent Platform / Foundry)",
    "apps-gateway": "Claude apps gateway",
    "gateway": "LLM gateway / proxy (ANTHROPIC_BASE_URL)",
    "local": "local or free lane (localhost)",
    "first-party": "Anthropic first-party (subscription or key, not yet distinguishable)",
}
LIMIT_LABEL = {
    "daily-key": "daily per-key cap, learned from the gateway's refusal message",
    "percent-window": "rolling 5-hour and weekly windows, in percent (no dollar cap)",
    "spend-limit": "the gateway's spend limit",
    "monthly": "monthly tier spend cap (Start $500 / Build $1,000 / Scale $200,000)",
    "none": "none knowable here",
}


def render_fee(conn):
    """The FEE (published, deterministic) and the GAP (measured, unexplained), as two blocks.
    The empty state carries the finding: on a non-gateway connection there is no fee to find."""
    lines = []
    if conn["fee"] == MARKUP_IDENTITY:
        lines.append("gateway fee: NONE (×1.0) — spend is reported at Anthropic list price.")
    else:
        lines.append(f"gateway fee: ×{conn['fee']:.4f} (+{(conn['fee'] - 1) * 100:.2f}%)")
    lines.append(f"  source:     {conn['fee_source']}")
    lines.append(f"  connection: {KIND_LABEL.get(conn['kind'], conn['kind'])}"
                 + (f" — {conn['provider']}" if conn.get("provider") else ""))
    if conn["kind"] != "gateway":
        lines.append("  A fee is a reseller's charge, so it applies only to sessions routed through a")
        lines.append("  gateway. This connection is billed (or metered) at list price; that is the")
        lines.append("  correct and expected state, not a missing measurement.")
    lines.append("")
    if conn.get("price_table"):
        lines.append("  The gateway publishes its own per-model price table; this factor is its "
                     "median ratio")
        lines.append("  to official Anthropic prices. `cost-tracker prices` lists every row.")
        lines.append("")
    if conn.get("gap_superseded"):
        lines.append(f"measured gap: ×{conn['gap_superseded']:.4f} SUPERSEDED — the gateway's "
                     "price table explains it,")
        lines.append("  so it is no longer projected. `cost-tracker markup --clear` forgets it.")
    elif conn.get("gap"):
        lines.append(f"measured gap: ×{conn['gap']:.4f} on top of list × fee — CAUSE UNKNOWN")
        lines.append(f"  from {conn.get('gap_n_days') or '?'} calibrated refusal day(s)"
                     + (f", CV {conn['gap_cv']:.3f}" if conn.get("gap_cv") is not None else "")
                     + ". Stored apart from the fee and never folded into it:")
        lines.append("  a fitted constant once hid real unseen spend for weeks.")
        lines.append("  Warnings PROJECT with it so the cap warning fires in time "
                     "(COST_TRACKER_APPLY_GAP=0 to stop);")
        lines.append("  billed figures stay list × fee.")
    else:
        lines.append("measured gap: none recorded. `cost-tracker calibrate --learn-gap` measures "
                     "one from a")
        lines.append("  gateway's refusal messages once a few are on record; it refuses to "
                     "learn a ratio")
        lines.append("  the evidence does not support.")
    lines.append("")
    lines.append("what this is for")
    lines.append("  Claude Code's `total_cost_usd` prices tokens at Anthropic LIST rates "
                 "(code.claude.com/")
    lines.append("  docs/en/statusline). A reselling gateway can bill more for the same tokens: "
                 "its fee is")
    lines.append("  published (config/providers.json cites each one). Anything the gateway "
                 "charges beyond")
    lines.append("  list × fee is the gap, reported as an unknown until someone explains it.")
    return "\n".join(lines)


# Pre-0.12 name, kept so external callers keep working.
def render_markup(cfg, resolved):
    return render_fee(connection())


_PP_MODULE = None
_GS_MODULE = None


def _gateway_spend():
    """bin/gateway_spend.py, loaded by path (same shape as _proxy_prices())."""
    global _GS_MODULE
    if _GS_MODULE is None:
        _GS_MODULE = sys.modules.get("gateway_spend")
    if _GS_MODULE is None:
        import importlib.util
        from importlib.machinery import SourceFileLoader
        here = os.path.dirname(os.path.realpath(__file__))
        loader = SourceFileLoader("gateway_spend", os.path.join(here, "gateway_spend.py"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        if spec is None:                  # unreachable for a real loader; keeps module_from_spec typed
            raise ImportError(f"no import spec for {loader.name}")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[loader.name] = mod
        loader.exec_module(mod)
        _GS_MODULE = mod
    return _GS_MODULE


def _proxy_prices():
    """bin/proxy_prices.py, loaded by path (same shape as _connection())."""
    global _PP_MODULE
    if _PP_MODULE is None:
        _PP_MODULE = sys.modules.get("proxy_prices")
    if _PP_MODULE is None:
        import importlib.util
        from importlib.machinery import SourceFileLoader
        here = os.path.dirname(os.path.realpath(__file__))
        loader = SourceFileLoader("proxy_prices", os.path.join(here, "proxy_prices.py"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        if spec is None:                  # unreachable for a real loader; keeps module_from_spec typed
            raise ImportError(f"no import spec for {loader.name}")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[loader.name] = mod
        loader.exec_module(mod)
        _PP_MODULE = mod
    return _PP_MODULE


def _official_meta():
    try:
        with open(_proxy_prices().OFFICIAL_PATH) as f:
            return json.load(f) or {}
    except (OSError, ValueError):
        return {}


def render_prices(conn, entry, pp):
    meta = _official_meta()
    lines = [f"official prices: {len(meta.get('models') or {})} Claude model(s) from "
             f"{meta.get('source') or '?'} (verified {meta.get('verified_at') or '?'})"]
    if conn.get("kind") != "gateway":
        lines.append(f"connection: {KIND_LABEL.get(conn['kind'], conn['kind'])} — official "
                     "prices apply as-is; no gateway table to look for.")
        return "\n".join(lines)
    lines.append(pp.summary(entry))
    if entry and entry.get("proxy"):
        lines.append("  per model: the gateway's own row where it lists the model; any other "
                     "model is priced")
        lines.append("  as official × the derived markup, so a new model is never priced at "
                     "list or at $0.")
        official = pp.load_official()
        rows = []
        for name in sorted(set(official) | set(entry.get("models") or {})):
            rates, basis = pp.price_for(name, entry, official)
            if rates:
                rows.append(f"    {name:<22} in {rates['input']:<7.4g} out {rates['output']:<7.4g}"
                            f" cache r {rates.get('cache_read', 0):<7.4g} w5m "
                            f"{rates.get('cache_write_5m', 0):<7.4g} [{basis}]")
        lines.append("  $/MTok as billed:")
        lines.extend(rows)
    if conn.get("gap_superseded"):
        lines.append(f"  measured gap ×{conn['gap_superseded']:.4f} is SUPERSEDED by the price "
                     "table and no longer applied")
        lines.append("    (`cost-tracker markup --clear` forgets it).")
    return "\n".join(lines)


def render_connection(conn):
    lines = [f"connection: {KIND_LABEL.get(conn['kind'], conn['kind'])}"]
    if conn.get("host"):
        lines.append(f"  endpoint host: {conn['host']}")
    if conn["kind"] == "gateway":
        lines.append(f"  provider:      {conn['provider'] or 'unknown (no fee applied)'}"
                     + (f"  [{conn['provider_source']}]" if conn.get("provider_source") else ""))
        if not conn["provider"]:
            lines.append("    map a private host to a known provider with "
                         "`cost-tracker connection --map-host HOST PROVIDER`")
    lines.append(f"  fee:           ×{conn['fee']:.4f}  ({conn['fee_source']})")
    lines.append(f"  limit:         {LIMIT_LABEL.get(conn['cap_kind'], conn['cap_kind'])}")
    cap = conn.get("cap_usd_resolved", conn.get("cap_usd"))
    if cap:
        lines.append(f"  cap:           ${cap:.2f}" + (f" per {conn['cap_period']}" if conn.get("cap_period") else ""))
    elif conn["cap_kind"] == "monthly":
        lines.append("  cap:           not set — `cost-tracker cap --set USD --monthly`, or learned "
                     "from an")
        lines.append("                 `enforced_spend_limit_reached` refusal")
    if conn.get("windows"):
        lines.append("  windows:       " + ", ".join(f"{k} {v:.0f}%" for k, v in conn["windows"].items()
                                                  if v is not None))
    if conn.get("gap"):
        lines.append(f"  measured gap:  ×{conn['gap']:.4f} beyond the fee, cause unknown "
                     f"({conn.get('gap_n_days')} day(s))")
    if conn.get("price_table"):
        pt = conn["price_table"]
        lines.append(f"  price table:   the gateway's own, {pt['models']} Claude model(s); "
                     f"custom rows: {', '.join(pt['custom']) or 'none'}  (`cost-tracker prices`)")
    if conn.get("gap_superseded"):
        lines.append(f"  measured gap:  ×{conn['gap_superseded']:.4f} SUPERSEDED by the price "
                     "table, not applied")
    return "\n".join(lines)


def render_doctor(data):
    lines = [f"cost-tracker doctor — ledger dir: {LEDGER_DIR}",
             f"                     history:    {HISTORY_PATH}",
             f"today (UTC): {data['today_utc']}   cap: "
             + (f"${data['cap_usd']:.2f}" if data["cap_usd"] else "unset (no denominator printed)")
             + f"   [{data.get('cap_source') or 'unset'}]"]
    kc_days, kc_problem = read_key_corrections()
    lines.append(f"key-corrections: {KEY_CORRECTIONS_PATH} — "
                 + (kc_problem + " (entries ignored)" if kc_problem else
                    f"{len(kc_days)} day(s) re-attributed (≈ inferred)" if kc_days else
                    "none"))
    lines.append("")
    if data.get("reset_anchored_sessions"):
        lines.append("COUNTER RESETS (a resumed session) — %d in this period:"
                     % len(data["reset_anchored_sessions"]))
        for sid in data["reset_anchored_sessions"]:
            s = data["sessions"][sid]
            tag = "  RESET (recovered from history)" if s.get("reset_recovered") else ""
            lines.append(f"  {sid}  ${s['period_usd']:.2f}  days {','.join(s['days'])}{tag}")
        lines.append("")
        lines.append("  Claude Code's total_cost_usd restarts at 0 when a session is RESUMED, so")
        lines.append("  the cumulative can fall BELOW the baseline carried into the day. The")
        lines.append("  baseline then describes a counter that no longer exists. Subtracting it")
        lines.append("  gives a negative number, and clamping that to 0 reports the day as free:")
        lines.append("  measured on session e4d10d09, 2026-08-26 — $16.07 of real spend reported")
        lines.append("  as $0.00. These figures are anchored at the reset instead, which makes")
        lines.append("  them FLOORS when no history rows hold the pre-reset spend — that spend is")
        lines.append("  gone from the ledger. Resets marked RESET (recovered from history) got it")
        lines.append("  back from the history log's counter streams (0.23.0). A reset that later")
        lines.append("  climbs back above the stale baseline is invisible in the final record and")
        lines.append("  is detected from the row sequence.")
        lines.append("")
    if data.get("zero_sessions"):
        lines.append("AMBIGUOUS ZEROS — %d session(s) reported $0 against a carried-in baseline."
                     % len(data["zero_sessions"]))
        lines.append("  Either a local render (the endpoint gate zeroes the cost) or a resumed")
        lines.append("  counter that has not billed yet. Field 4 tells them apart and did not")
        lines.append("  exist before 2026-08-29, so older records are reported as `zero` rather")
        lines.append("  than asserted to be local. Both contribute $0 either way.")
        lines.append("")
    q = data.get("quarantined_all", data["quarantined"])   # doctor shows every day's
    if not q:
        lines.append("No quarantined records. Every record parsed as a valid session-day.")
        return "\n".join(lines)
    # GROUPED by (reason, session): one bad session renders its statusline hundreds
    # of times, so an ungrouped list is 131 near-identical lines that hide the fact
    # that only two sessions are affected. The count is the volume; the group is the
    # finding.
    groups = defaultdict(lambda: {"n": 0, "example": "", "sources": set()})
    for item in q:
        key = (item["reason"], item["session_id"] or _sid_from_raw(item["raw"]))
        g = groups[key]
        g["n"] += 1
        g["sources"].add(item["source"].split(":")[0])
        if not g["example"]:
            g["example"] = item["raw"]
    lines.append(f"{len(q)} QUARANTINED record(s) in {len(groups)} group(s) — each counted "
                 "as $0 and excluded from every figure, never silently dropped:")
    for (reason, sid), g in sorted(groups.items(), key=lambda kv: -kv[1]["n"]):
        lines.append(f"  [{reason}] session {sid or '(unknown)'} — {g['n']} record(s) "
                     f"in {'+'.join(sorted(g['sources']))}")
        lines.append(f"      e.g. {g['example'][:140]!r}")
    return "\n".join(lines)


def _sid_from_raw(raw):
    """A history line carries its session id in field 2; the ledger record does not
    carry one at all (the FILENAME is the id, which the caller already passed)."""
    parts = raw.split()
    return parts[1] if len(parts) > 1 and "T" in parts[0] else ""


_MENU_MODULE = None


def _menu_module():
    """bin/cost_tracker_menu.py, loaded by path — same loader shape as _connection() and
    _budget_tally(), so this CLI keeps no package and the selector stays a plain sibling
    file. Lazy: only a bare invocation or `menu` ever loads it (the statusline's hot path
    short-circuits before this is reached)."""
    global _MENU_MODULE
    if _MENU_MODULE is None:
        import importlib.util
        from importlib.machinery import SourceFileLoader
        here = os.path.dirname(os.path.realpath(__file__))
        loader = SourceFileLoader("cost_tracker_menu",
                                  os.path.join(here, "cost_tracker_menu.py"))
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name,
                                                                              loader))
        sys.modules[loader.name] = mod
        loader.exec_module(mod)
        _MENU_MODULE = mod
    return _MENU_MODULE


def _open_menu():
    """Gate and open the selector, with main() itself as the dispatch: the menu composes an
    argv and hands it to the ordinary entry point, so a dispatched action runs exactly what
    the typed command would run — same argparse, same guards, same output. An argparse
    rejection surfaces as SystemExit, which run() confines to the action, not the session.

    Reached only through the gate in main(); the refusal here is for the explicit `menu`
    subcommand typed where no interactive terminal is attached."""
    m = _menu_module()
    if not m.available():
        print("cost-tracker: the menu needs an interactive terminal (stdin and stdout both a "
              "TTY); the plain subcommands are the non-interactive answer, and "
              "COST_TRACKER_NO_MENU=1 forces them on a terminal too.", file=sys.stderr)
        return 2
    return m.run(dispatch=main)


def _shared_costs():
    import importlib.util
    path = os.path.join(os.path.dirname(os.path.realpath(__file__)), "shared_costs.py")
    spec = importlib.util.spec_from_file_location("shared_costs", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def reconstruct_days(since, until):
    """{day: {"before": {hint: usd}, "result": key_reconstruct.Result}} for every UTC day
    in [since, until] that has history deltas. BEFORE = the raw history attribution
    (overlay off); the engine sees the raw tags plus every refusal on record."""
    kr = _key_reconstruct()
    ki = _key_identity()
    raw = []
    groups, _bad = read_history(apply_corrections=False, deltas_out=raw, archive_since=since)
    n_bytes = sum(1 for q in _bad if q[1] == "bad-bytes")
    if n_bytes:
        print(f"warning: {n_bytes} history row(s) had undecodable bytes and were skipped",
              file=sys.stderr)
    before = defaultdict(lambda: defaultdict(float))
    for (_sid, day), rec in groups.items():
        if since <= day <= until:
            for h, v in (rec.key_split or {}).items():
                before[day][h or "unattributed"] += v
    try:
        days_back = (datetime.now(timezone.utc).date() - date.fromisoformat(since)).days + 2
    except ValueError:
        days_back = 365
    found = find_refusals(max_files=5000, since_days=max(days_back, 1))
    refusals = []
    for o in found["observations"]:
        if o.get("scope") != "key":
            continue
        hint = ki.hint_from_display(o.get("key_hint") or "")
        ts = str(o.get("observed_at") or "")
        if not hint or len(ts) < 19:
            continue
        refusals.append(kr.Refusal(ts=ts[:19] + "Z", sid=str(o.get("sid") or o.get(
                                   "source_file") or "").removesuffix(".jsonl"), hint=hint,
                                   cost=float(o["cost_at_kill_usd"]), cap=float(o["cap_usd"])))
    routes = {h: set(e.get("routes") or ())
              for h, e in (ki.load_registry(CONFIG_DIR).get("keys") or {}).items()
              if isinstance(e, dict)}
    hints = {d["hint"] for d in raw if d["hint"]} | {r.hint for r in refusals}
    caps = {h: c["cap_usd"] for h, c in
            caps_for_hints(read_config() or {}, hints_with_spend=hints, routes=routes).items()}
    out = {}
    for day in sorted({d["ts"][:10] for d in raw}):
        if not since <= day <= until:
            continue
        deltas = [kr.Delta(**d) for d in raw if d["ts"][:10] == day]
        out[day] = {"before": dict(before.get(day) or {}),
                    "result": kr.reconstruct(day, deltas, refusals, caps)}
    return out


SESSION_INFO_KEYS = ("model", "effort", "ctx_tokens", "ctx_pct", "rate_5h_pct",
                     "rate_7d_pct", "ended_at", "session_usd", "dir", "branch",
                     "worktree", "lines_added", "lines_removed", "source",
                     "session_kind", "session_saved_usd")

# 0.37.0: which lane a session runs on, decided from its base URL by the status line's own rule
# (bin/statusline-render.sh: _url_in_free_api_band + its local ports). Loopback only.
_LOOPBACK_HOSTS = ("localhost", "127.0.0.1")
_LOCAL_PORTS = range(8000, 8011)          # local-model servers, 8000-8010
_PROXY_BAND_DEFAULT = (4141, 4190)        # free-agents' remote proxy band
_FREE_KINDS = ("local", "free_api")


def _band_bound(env, name, default):
    """A proxy-band bound from the session env; a set but non-numeric value falls back."""
    v = env.get(name, "")
    return int(v) if v.isascii() and v.isdigit() else default


def session_kind(base_url, env=os.environ):
    """local | free_api | cloud | unknown for a session's ANTHROPIC_BASE_URL. A URL the mod
    could not read is "unknown", which draws the paid view (what 0.36.0 does)."""
    url = base_url or ""
    scheme, sep, rest = url.partition("://")
    if not sep or scheme not in ("http", "https"):
        return "unknown"
    host, _, port = rest.split("/", 1)[0].split("?", 1)[0].partition(":")
    if host in _LOOPBACK_HOSTS and port.isascii() and port.isdigit():
        if _connection()._local_proxy_upstream(url, env):
            return "cloud"   # a live local proxy to a paid gateway (llm-proxies/<port>.json): the paid view
        lo = _band_bound(env, "LA_REMOTE_PROXY_PORT_MIN", _PROXY_BAND_DEFAULT[0])
        hi = _band_bound(env, "LA_REMOTE_PROXY_PORT_MAX", _PROXY_BAND_DEFAULT[1])
        if scheme == "http" and int(port) in _LOCAL_PORTS:
            return "local"
        if lo <= int(port) <= hi:
            return "free_api"
    if "anthropic.com" in url or "llmgw" in url:
        return "cloud"
    return "unknown"


def _session_records(path):
    """A transcript's records in file order. A line that is not a JSON object is
    skipped rather than fatal: the panel renders with what the transcript supplies."""
    out = []
    try:
        with open(path) as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if isinstance(rec, dict):
                    out.append(rec)
    except OSError:
        pass
    return out


def _session_transcript(session, cwd):
    """(path, records) for the transcript to report on: `--session <id>` looked up in
    EITHER root budget-tally names, else the newest transcript whose records carry
    `cwd`. (None, None) when nothing matches — the caller reports a gap, never a guess.
    The cwd scan opens every transcript, which is why the panel passes --session."""
    paths = _budget_tally().transcript_paths()
    if session:
        hits = sorted((p for p in paths if os.path.basename(p) == session + ".jsonl"),
                      key=os.path.getmtime, reverse=True)
    else:
        hits = sorted((p for p in paths
                       if any(r.get("cwd") == cwd for r in _session_records(p))),
                      key=os.path.getmtime, reverse=True)
    if not hits:
        return None, None
    return hits[0], _session_records(hits[0])


def _git(directory, *args):
    try:
        p = subprocess.run(["git", "-C", directory] + list(args),
                           capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout.strip() or None if p.returncode == 0 else None


def _git_fields(directory):
    """(branch, worktree) from the transcript's own directory. Any git failure is
    null — a gap on the panel beats naming the wrong repo."""
    branch = _git(directory, "rev-parse", "--abbrev-ref", "HEAD")
    git_dir = _git(directory, "rev-parse", "--git-dir")
    common = _git(directory, "rev-parse", "--git-common-dir")
    worktree = None
    if git_dir and common:
        # A main checkout prints ".git" for BOTH and a linked worktree prints two
        # absolute paths; comparing the raw strings would call every main repo a
        # worktree, so resolve each against the directory first.
        def resolved(p):
            return os.path.abspath(p if os.path.isabs(p)
                                   else os.path.join(directory, p))
        if resolved(git_dir) != resolved(common):
            top = _git(directory, "rev-parse", "--show-toplevel")
            worktree = os.path.basename(top) if top else None
    return branch, worktree


def _local_hms(iso_z):
    """A UTC ISO 'Z' stamp as LOCAL HH:MM:SS — the form the status line shows."""
    if not isinstance(iso_z, str):
        return None
    try:
        dt = datetime.fromisoformat(iso_z.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone().strftime("%H:%M:%S")


def cmd_session_info(args):
    """The session's own transcript as the Cost panel's parity payload: Desktop has
    no status line to cross-check against, so the panel reads the transcript itself.
    Every field the transcript cannot supply is null, never 0 — on a panel a 0 reads
    as a measurement rather than a gap."""
    cwd = args.cwd or os.getcwd()
    path, recs = _session_transcript(getattr(args, "session", None), cwd)
    if path is None:
        what = ("session " + args.session) if args.session else ("cwd " + cwd)
        print("cost-tracker: session-info found no transcript for " + what, file=sys.stderr)
        return 1
    info = dict.fromkeys(SESSION_INFO_KEYS)
    info.update({"source": "transcript"})

    def newest(kind):
        return next((r for r in reversed(recs) if r.get("type") == kind), None)

    asst = newest("assistant")
    if asst is not None:
        msg = asst.get("message") or {}
        model, usage = msg.get("model"), (msg.get("usage") or {})
        if isinstance(model, str):
            info["model"] = model
        parts = [usage.get(k) for k in ("input_tokens", "cache_read_input_tokens",
                                        "cache_creation_input_tokens")]
        nums = [p for p in parts if isinstance(p, (int, float)) and not isinstance(p, bool)]
        if nums:
            info["ctx_tokens"] = sum(nums)
            if "[1m]" in (info["model"] or ""):
                info["ctx_pct"] = round(100 * info["ctx_tokens"] / 1_000_000, 1)
        info["ended_at"] = _local_hms(asst.get("timestamp"))
    req = (newest("api-request") or {}).get("params") or {}
    effort = (req.get("output_config") or {}).get("effort")
    if isinstance(effort, str):
        info["effort"] = effort
    # No transcript field carries a rate-window figure: they live in the status
    # line's own payload, which Desktop never sends.
    cost = newest("cost-state") or {}
    for key, field in (("session_usd", "totalCostUSD"),
                       ("lines_added", "totalLinesAdded"),
                       ("lines_removed", "totalLinesRemoved")):
        val = cost.get(field)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            info[key] = val
    # a free session's cost-state IS its phantom (what the free work would have cost at Opus
    # prices; measured equal to the ledger's field 4), so that is what it saved. A paid
    # session saved nothing: null, never 0.
    info["session_kind"] = session_kind(getattr(args, "base_url", None))
    if info["session_kind"] in _FREE_KINDS and info["session_usd"] is not None:
        # shown at the phantom basis (Sonnet 5.5, caching assumed by default), scaled once; the
        # transcript's own session_usd is the stored figure and stays as it is
        info["session_saved_usd"] = round(info["session_usd"] * phantom_basis_factor(), 4)
    info["dir"] = next((r["cwd"] for r in reversed(recs) if r.get("cwd")), None)
    if info["dir"]:
        info["branch"], info["worktree"] = _git_fields(info["dir"])
    if getattr(args, "json", False):
        print(json.dumps(info))
    else:
        for key, val in info.items():
            if val is not None:
                print(key + ": " + str(val))
    return 0


def cmd_reconstruct(since, until, write=False, as_json=False):
    ki = _key_identity()
    days = reconstruct_days(since, until)
    labels = ki.resolve_labels(sorted({h for v in days.values()
                                       for h in list(v["before"]) + list(v["result"].by_key)
                                       if h != "unattributed"}),
                               cap_cfg=read_config() or {}, config_dir=CONFIG_DIR, joyia={})
    if as_json:
        print(json.dumps({d: {"before": v["before"], "after": v["result"].by_key,
                              "unattributed_after": v["result"].unattributed,
                              "entries": v["result"].entries,
                              "violations": v["result"].violations}
                          for d, v in days.items()}, indent=2, sort_keys=True))
    else:
        print("keys --reconstruct (" + ("writing key-corrections.json" if write else
              "DRY RUN — nothing written; add --write to store") + ")")
        print("figures are list price from the history log; reconstructed = ≈ inferred")
        first = min(days) if days else None
        if first is None or since < first:
            print(f"note: history starts {first or '(no rows in range)'}; "
                  "earlier days cannot be reconstructed")
        for day, v in days.items():
            res = v["result"]
            print(f"\n{day}")
            after = dict(res.by_key)
            if res.unattributed:
                after["unattributed"] = res.unattributed
            for h in sorted(set(v["before"]) | set(after),
                            key=lambda h: (h == "unattributed", -after.get(h, 0.0), h)):
                name = "unattributed" if h == "unattributed" else labels.get(h, h)
                print(f"  {name:<18} ${v['before'].get(h, 0.0):>7.2f} → ${after.get(h, 0.0):>7.2f}")
            for line in res.violations:
                print("  ⚠ " + line)
            if not res.violations:
                print("  violations: none")
    if write:
        existing, problem = read_key_corrections()
        if problem and os.path.exists(KEY_CORRECTIONS_PATH):
            print(f"cost-tracker: refusing to overwrite {KEY_CORRECTIONS_PATH} ({problem})",
                  file=sys.stderr)
            return 2
        if os.path.exists(KEY_CORRECTIONS_PATH):
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            shutil.copy2(KEY_CORRECTIONS_PATH, KEY_CORRECTIONS_PATH + ".bak-" + stamp)
        merged = dict(existing)
        for day, v in days.items():
            merged[day] = {"entries": v["result"].entries, "violations": v["result"].violations,
                           "unattributed_usd": v["result"].unattributed}
        doc = {"contract": 1,
               "written_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
               "days": merged}
        os.makedirs(os.path.dirname(KEY_CORRECTIONS_PATH) or ".", exist_ok=True)
        tmp = KEY_CORRECTIONS_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(doc, f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp, KEY_CORRECTIONS_PATH)
        if not as_json:
            print(f"\nwrote {len(days)} day(s) to {KEY_CORRECTIONS_PATH}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="cost-tracker",
        description="Report Claude Code spend on three labelled axes: session, today, local.",
        epilog="Environment variables (all optional): COST_TRACKER_CAP_USD, COST_TRACKER_FEE "
               "(alias COST_TRACKER_MARKUP), COST_TRACKER_APPLY_GAP, COST_TRACKER_PROVIDERS, "
               "COST_TRACKER_CONFIG_DIR, COST_TRACKER_LEDGER_DIR, COST_TRACKER_HISTORY, "
               "COST_TRACKER_PROJECTS_DIR, COST_TRACKER_STATUSLINE, COST_TRACKER_STATUSLINE_KEYS, "
               "COST_TRACKER_NO_MENU, "
               "COST_TRACKER_CODEX_HOME, COST_TRACKER_CODEX_TOKEN, COST_TRACKER_JOYIA_HOME, "
               "COST_TRACKER_DESKTOP_CONFIG_LIBRARY, COST_TRACKER_KEY_CORRECTIONS. "
               "See README 'Environment'.")
    sub = ap.add_subparsers(dest="cmd")

    def add_period(p):
        g = p.add_mutually_exclusive_group()
        g.add_argument("--today", action="store_const", const="today", dest="period")
        g.add_argument("--week", action="store_const", const="week", dest="period")
        g.add_argument("--month", action="store_const", const="month", dest="period")
        p.add_argument("--since", metavar="YYYY-MM-DD")
        p.add_argument("--json", action="store_true")
        p.set_defaults(period="today")

    rep = sub.add_parser("report", help="per-session breakdown table for a period")
    add_period(rep)
    rep.add_argument("--combined", action="store_true", help="include Codex spend: combined Claude Code + Codex estimate, computed live")
    rep.add_argument("--refresh-prices", action="store_true", help="with --combined, refresh Codex endpoint prices without inference")
    rep.add_argument("--full-ids", action="store_true", help="print full session UUIDs")
    rep.add_argument("--days", type=int, metavar="N", dest="ndays",
                     help="rolling window of the last N UTC days ending today (e.g. 30). "
                          "Mutually exclusive with --today/--week/--month/--since")
    rep.add_argument("--breakdown", action="store_true",
                     help="add the visual section: spend by category and savings on the free "
                          "lanes, as labelled percentage bars")
    rep.add_argument("--phantom-basis", metavar="BASIS", dest="phantom_basis",
                     help="basis for the savings axis: sonnet (the default: what the same work "
                          "would have cost on Sonnet 5.5), opus (as recorded) or a number above 0. "
                          "Also settable as COST_TRACKER_PHANTOM_BASIS")

    st = sub.add_parser("statusline", help="one-line statusline segment (today)")
    st.add_argument("--combined", action="store_true", help="show the combined Claude Code + Codex estimate, computed live")
    st.add_argument("--refresh-prices", action="store_true", help="with --combined, refresh Codex endpoint prices without inference")
    # recognised but rejected: the shared-scope snapshot was retired in 0.29.0
    st.add_argument("--refresh-shared", action="store_true", dest="refresh_shared",
                    help=argparse.SUPPRESS)
    st.add_argument("--json", action="store_true")
    st.add_argument("--fast", action="store_true",
                    help="skip the history log and read savings from the derived rollup; "
                         "for the per-render statusline path")
    st.add_argument("--payload", metavar="-", dest="payload",
                    help="read Claude Code's statusline JSON from stdin ('-') so the connection "
                         "kind (subscription / apps gateway) can be told from its rate_limits")
    st.add_argument("--refresh-estimate", action="store_true", dest="refresh_estimate",
                    help="rebuild the cached no-ledger/classifier estimate and exit "
                         "(the statusline spawns this in the background)")

    si = sub.add_parser("session-info",
                        help="the session's own transcript as JSON for the Cost panel "
                             "(model, context, effort, session $, lines, git)")
    si.add_argument("--session", metavar="ID",
                    help="transcript session id; default: the newest transcript whose "
                         "records' cwd is --cwd")
    si.add_argument("--cwd", metavar="DIR", default=None,
                    help="directory to match when --session is not given "
                         "(default: this directory)")
    si.add_argument("--base-url", metavar="URL", default=None,
                    help="the session's ANTHROPIC_BASE_URL: names its lane (local, free_api, "
                         "cloud) so a free session reports what it saved; default: unknown")
    si.add_argument("--json", action="store_true")

    doc = sub.add_parser("doctor", help="show quarantined records and resolved config")
    doc.add_argument("--json", action="store_true")

    cal = sub.add_parser("calibrate",
                         help="check our daily totals against the gateway's own figure")
    cal.add_argument("--json", action="store_true")
    cal.add_argument("--since-days", type=int, default=365, dest="since_days",
                     help="how far back to look for refusals (default 365)")
    cal.add_argument("--tolerance", type=float, default=0.01, metavar="USD",
                     help="ignore gaps smaller than this (default 0.01)")
    cal.add_argument("--learn-gap", "--learn-markup", action="store_true", dest="learn_gap",
                     help="record the measured GAP (gateway / (list x fee)) so it is reported and "
                          "projected; refused unless the per-day ratios are steady. Never "
                          "changes the fee. (--learn-markup is the pre-0.12 name)")
    cal.add_argument("--phantom-cache", action="store_true", dest="phantom_cache",
                     help="measure what caching really cost this machine's paid Claude sessions "
                          "as a share of their uncached price, and show the share in use")
    cal.add_argument("--phantom-days", type=int, default=30, dest="phantom_days", metavar="N",
                     help="with --phantom-cache / --learn-phantom-cache: how many days of "
                          "transcripts to measure (default 30)")
    cal.add_argument("--learn-phantom-cache", action="store_true", dest="learn_phantom_cache",
                     help="measure as --phantom-cache does and store the share as the default "
                          "for the free-lane savings figures; refused below "
                          f"{PHANTOM_CACHE_MIN_SESSIONS} sessions")

    fe = sub.add_parser("fee", help="show the gateway FEE (published, deterministic) and its source")
    fe.add_argument("--set", metavar="FACTOR", dest="set_fee",
                    help="record the fee by hand, e.g. 1.05 for +5%% (1 = none)")
    fe.add_argument("--clear", action="store_true",
                    help="forget a hand-set fee; the registry fee for your provider applies again")
    fe.add_argument("--json", action="store_true")

    cn = sub.add_parser("connection",
                        help="how this session connects, and which limit, fee and gap apply")
    cn.add_argument("--map-host", nargs=2, metavar=("HOST", "PROVIDER"), dest="map_host",
                    help="map a gateway host to a provider in config/providers.json, LOCALLY "
                         "(for private hostnames that must never be shipped)")
    cn.add_argument("--unmap-host", metavar="HOST", dest="unmap_host")
    cn.add_argument("--json", action="store_true")

    pr = sub.add_parser("prices",
                        help="which price table applies: official Anthropic, or the gateway's own")
    pr.add_argument("--refresh", action="store_true",
                    help="ask the gateway for its price table now (otherwise re-learned daily "
                         "in the background)")
    pr.add_argument("--json", action="store_true")

    mk = sub.add_parser("markup", help="(pre-0.12) show the fee and the measured gap together")
    mk.add_argument("--set", metavar="FACTOR", dest="set_markup",
                    help="same as `fee --set`")
    mk.add_argument("--clear", action="store_true",
                    help="forget the hand-set fee AND the measured gap")
    mk.add_argument("--json", action="store_true")

    cp = sub.add_parser("cap", help="show the daily cap(s) and where they came from")
    cp.add_argument("--learn", action="store_true",
                    help="re-read the caps from the newest budget-kill messages now "
                         "(run this when the daily budget cap has changed)")
    cp.add_argument("--set", metavar="USD", dest="set_cap",
                    help="record a cap by hand instead of learning one")
    cp.add_argument("--record", metavar="TEXT", dest="record",
                    help="record a budget-kill refusal you saw (pasted text), parsed by "
                         "the same regex; the newest refusal per key wins")
    cp.add_argument("--json", action="store_true")

    ks = sub.add_parser("keys",
                        help="per-key registry, today's spend per key, caps, labels, "
                             "and the pooled-budget flag (hints only)")
    ks.add_argument("--json", action="store_true")
    ks.add_argument("--reconstruct", action="store_true",
                    help="re-attribute past days per key from the gateway's own refusals "
                         "(DRY RUN: prints before -> after; nothing is written)")
    ks.add_argument("--since", metavar="YYYY-MM-DD",
                    help="with --reconstruct: first UTC day (required)")
    ks.add_argument("--until", metavar="YYYY-MM-DD",
                    help="with --reconstruct: last UTC day (default: today)")
    ks.add_argument("--write", action="store_true",
                    help="with --reconstruct: store the result in key-corrections.json "
                         "(an existing file is backed up first; other days are kept)")

    rg = sub.add_parser("range", help="spend per UTC day over the last 7 or 30 days "
                                      "(gateway record where kept, else ledger + estimate)")
    rg.add_argument("--days", type=int, choices=RANGE_WINDOWS, required=True)
    rg.add_argument("--json", action="store_true")
    rg.add_argument("--fast", action="store_true",
                    help="answer from the cache only; a stale or missing slot starts one "
                         "background rebuild (prints a pending shape until it lands)")
    rg.add_argument("--refresh", action="store_true",
                    help="rebuild this window's cache slot and print nothing")

    sub.add_parser("menu",
                   help="interactive selector for the routine subcommands (an interactive "
                        "terminal only; COST_TRACKER_NO_MENU=1 forces the plain CLI)")

    args = ap.parse_args(argv)
    if getattr(args, "refresh_prices", False) and not getattr(args, "combined", False):
        ap.error("--refresh-prices requires --combined")
    # The menu owns two ways in, and BOTH are gated by the same test (menu.available — a TTY
    # on both streams, COST_TRACKER_NO_MENU off): the explicit `menu` subcommand, and a BARE
    # invocation on an interactive terminal. Everything else is untouched — bare non-TTY
    # falls through to the report exactly as it did before the menu existed, which is the
    # pinned contract (tests/test_cost_tracker_menu.py, Task 3).
    if args.cmd == "menu" or (args.cmd is None and _menu_module().available()):
        return _open_menu()
    cmd = args.cmd or "report"
    if cmd == "report" and args.cmd is None:
        args = ap.parse_args(["report"] + (argv or []))
    # The flag is a VIEW on the same setting the env var and config already read, not a rival
    # source of truth: setting it here lets phantom_basis_factor() stay the only place the
    # precedence is decided. A flag value wins for this run and is not persisted. It is applied
    # BEFORE the override check below, so that one check sees what the run will use (0.38.2:
    # applied after it, a typo'd flag slipped past the check).
    basis_flag = getattr(args, "phantom_basis", None)
    if basis_flag:
        if _parse_basis(basis_flag.strip().lower()) is None:
            ap.error(f"--phantom-basis {basis_flag!r}: use sonnet, opus or a number above 0")
        os.environ["COST_TRACKER_PHANTOM_BASIS"] = basis_flag
    # an explicit override that points nowhere aborts every command except the statusline
    # render, which must never break (it then simply renders without the overlay)
    if cmd != "statusline":
        problem = key_corrections_override_problem() or phantom_override_problem()
        if problem:
            print("cost-tracker: " + problem, file=sys.stderr)
            return 2
    # session-info reads one transcript and nothing else: dispatch before the ledger,
    # history and estimate pipeline below, which a panel call does not need and must
    # not be slowed by.
    if cmd == "session-info":
        return cmd_session_info(args)
    if cmd == "range":
        return cmd_range(args)

    since = getattr(args, "since", None)
    if since:
        try:
            date.fromisoformat(since)
        except ValueError:
            ap.error("--since needs a YYYY-MM-DD date")
    # The help says --days is mutually exclusive with the period flags, so it must be ENFORCED.
    # `period` defaults to "today" via set_defaults, so an explicit --today is indistinguishable
    # from the default; --days wins that case rather than erroring on an invisible conflict.
    ndays = getattr(args, "ndays", None)
    if ndays is not None and (since or getattr(args, "period", "today") != "today"):
        ap.error("--days N is mutually exclusive with --since and --today/--week/--month")
    if ndays is not None and ndays < 1:
        ap.error("--days needs a positive number of days")
    # A rolling window is bounded by the CALENDAR (period_days has no idea what data exists), so
    # without a ceiling a typo like `--days 40000` prints forty thousand zero rows. The window is
    # one row per day by design, so the bound is a usability limit, not a data one.
    if ndays is not None and ndays > MAX_WINDOW_DAYS:
        ap.error(f"--days is capped at {MAX_WINDOW_DAYS} (one row per UTC day); "
                 f"use --since YYYY-MM-DD for a longer span")

    if getattr(args, "refresh_shared", False):
        ap.error("--refresh-shared was removed in 0.29.0 — shared scope was retired; "
                 "per-key budgets replace it")

    if cmd == "calibrate" and (args.phantom_cache or args.learn_phantom_cache):
        return cmd_phantom_cache(args)
    if cmd == "calibrate":
        data = calibrate(since_days=args.since_days, tolerance=args.tolerance)
        if getattr(args, "learn_gap", False):
            m = data.get("measured_markup") or {}
            if m.get("factor") and not m.get("reason"):
                cfg = read_config() or {"contract": CONTRACT}
                cfg["gap"] = {
                    "factor": m["factor"],
                    "n_days": m["n_days"], "cv": m.get("cv"),
                    "ratio_min": m.get("ratio_min"), "ratio_max": m.get("ratio_max"),
                    "measured_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "basis": ("median per-day gateway / (list x fee) over calibrated days, from "
                              "the gateway's own `Current cost` at refusals; cause unknown"),
                }
                if write_config(cfg):
                    print(f"cost-tracker: recorded a measured gap of ×{m['factor']:.4f} from "
                          f"{m['n_days']} day(s). The fee is unchanged.")
                else:
                    print(f"cost-tracker: could not write {CONFIG_PATH}", file=sys.stderr)
            else:
                # Refusing to learn is a RESULT, not a failure.
                print("cost-tracker: no gap recorded — "
                      + (m.get("reason") or "no evidence to measure one from")
                      + ".", file=sys.stderr)
        if args.json:
            print(json.dumps(data, indent=2, sort_keys=True))
        else:
            print(render_calibrate(data))
        # Nonzero on a measured undercount so this can GATE a release rather than being
        # a report nobody reads. No refusal on record is INCONCLUSIVE, and exits 0.
        return 1 if data["undercount_days"] else 0

    if cmd in ("fee", "markup"):
        set_v = getattr(args, "set_fee", None) or getattr(args, "set_markup", None)
        if set_v:
            try:
                v = float(set_v)
            except ValueError:
                ap.error("--set needs a number")
            if v <= 0:
                ap.error("--set needs a positive number")
            cfg = read_config() or {"contract": CONTRACT}
            if v == MARKUP_IDENTITY:
                cfg.pop("fee", None)
            else:
                cfg["fee"] = {"factor": v, "set_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                              "source": f"set by hand with `cost-tracker {cmd} --set`"}
            if not write_config(cfg):
                print(f"cost-tracker: could not write {CONFIG_PATH}", file=sys.stderr)
        elif args.clear:
            cfg = read_config() or {}
            changed = cfg.pop("fee", None) is not None
            if cmd == "markup":
                changed = (cfg.pop("gap", None) is not None) or changed
            if changed and not write_config(cfg):
                print(f"cost-tracker: could not write {CONFIG_PATH}", file=sys.stderr)
        conn = connection()
        if args.json:
            print(json.dumps({"contract": CONTRACT, "fee": conn["fee"],
                              "fee_source": conn["fee_source"], "gap": conn["gap"],
                              "markup": conn["fee"], "is_identity": conn["fee"] == MARKUP_IDENTITY,
                              "connection": conn, "config_path": CONFIG_PATH},
                             indent=2, sort_keys=True))
            return 0
        print(render_fee(conn))
        return 0

    if cmd == "prices":
        pp = _proxy_prices()
        entry = pp.refresh(os.environ, force=True) if args.refresh else pp.cached(os.environ)
        conn = connection()
        if args.json:
            print(json.dumps({"contract": CONTRACT, "connection": conn.get("kind"),
                              "official_source": _official_meta().get("source"),
                              "official_verified_at": _official_meta().get("verified_at"),
                              "proxy": entry}, indent=2, sort_keys=True))
            return 0
        print(render_prices(conn, entry, pp))
        return 0

    if cmd == "connection":
        if args.map_host or args.unmap_host:
            cfg = read_config() or {"contract": CONTRACT}
            hm = cfg.setdefault("connection", {}).setdefault("host_map", {})
            if args.map_host:
                host, provider = args.map_host[0].lower(), args.map_host[1]
                if provider not in _connection().read_registry():
                    ap.error(f"unknown provider {provider!r}; known: "
                             + ", ".join(sorted(_connection().read_registry())))
                hm[host] = provider
            else:
                hm.pop(args.unmap_host.lower(), None)
            if not write_config(cfg):
                print(f"cost-tracker: could not write {CONFIG_PATH}", file=sys.stderr)
        conn = connection()
        conn["cap_usd_resolved"] = cap_usd()
        if args.json:
            print(json.dumps({"contract": CONTRACT, **conn}, indent=2, sort_keys=True))
            return 0
        print(render_connection(conn))
        return 0

    if cmd == "cap":
        if getattr(args, "record", None):
            # A refusal the user REPORTS later (window closed while transient) is
            # evidence too — parsed by the same KILL_RE, no isApiErrorMessage needed
            # because this is not a transcript line. Key= scope only; Team= is the
            # shared cap and never a per-key denominator. Hints only, never the key.
            m = KILL_RE.search(args.record)
            if not m or m.group("scope").lower() != "key" or not m.group("keyhint"):
                print("cost-tracker: --record needs a Key= refusal text "
                      "('Budget has been exceeded! Key=<name> (sk-...xxxx) "
                      "Current cost: X, Max budget: Y')", file=sys.stderr)
                return 2
            ki = _key_identity()
            # collapse a possibly-FULL pasted key to the last-4 hint, and redact raw
            hint = ki.hint_of(m.group("keyhint"))
            disp = ki.hint_display(hint)
            now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            raw = m.group(0).replace(m.group("keyhint"), disp, 1)
            obs = {"cap_usd": float(m.group("cap")), "cost_at_kill_usd": float(m.group("cost")),
                   "scope": "key", "label": m.group("label"), "key_hint": disp,
                   "observed_at": now, "source_file": "(reported)", "raw": raw[:300]}
            cfg = read_config() or {}
            cfg["contract"] = 2
            keys = cfg.setdefault("keys", {})
            prev = keys.get(hint)
            if prev is None or (obs["observed_at"] or "") >= (prev.get("observed_at") or ""):
                keys[hint] = obs
                cfg["key"] = obs
                cfg["found"] = True
                cfg["learned_at"] = now
                if not write_config(cfg):
                    print(f"cost-tracker: could not write {CONFIG_PATH}", file=sys.stderr)
                    return 1
                print(f"cost-tracker: recorded cap ${obs['cap_usd']:.2f} for key "
                      f"{obs['key_hint']} (reported)")
            else:
                print(f"cost-tracker: kept the newer refusal already on record for "
                      f"{obs['key_hint']}")
            return 0
        if args.set_cap:
            try:
                manual = float(args.set_cap)
            except ValueError:
                ap.error("--set needs a number")
            if manual <= 0:
                ap.error("--set needs a positive number")
            cfg = read_config() or {"contract": 1}
            cfg["key"] = {
                "cap_usd": manual, "cost_at_kill_usd": 0.0, "scope": "key",
                "label": "(set by hand)", "key_hint": "",
                "observed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "source_file": "(manual)",
                "raw": "set by hand with `cost-tracker cap --set`",
            }
            cfg["found"] = True
            cfg["learned_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            if not write_config(cfg):
                print(f"cost-tracker: could not write {CONFIG_PATH}", file=sys.stderr)
                return 0
        elif args.learn:
            cfg = merge_learned(read_config(), learn_cap())
            write_config(cfg)
        else:
            cfg = read_config()
        resolved = cap_usd()
        if args.json:
            print(json.dumps({"contract": CONTRACT, "cap_usd": resolved,
                              "config_path": CONFIG_PATH, "config": cfg},
                             indent=2, sort_keys=True))
            return 0
        measured = collect("today", fast=True)["cloud_usd"]
        print(render_cap(cfg, resolved, measured_today=measured))
        return 0

    if cmd == "keys" and getattr(args, "reconstruct", False):
        if not args.since:
            ap.error("keys --reconstruct needs --since YYYY-MM-DD")
        until = args.until or TODAY
        try:
            date.fromisoformat(until)
        except ValueError:
            ap.error("--until needs a YYYY-MM-DD date")
        return cmd_reconstruct(args.since, until, write=args.write, as_json=args.json)
    if cmd == "keys" and (args.write or args.until):
        ap.error("--since/--until/--write only apply with --reconstruct")

    if cmd == "keys":
        data = collect("today", fast=True)
        ki = _key_identity()
        out = {"registry": ki.load_registry(CONFIG_DIR),
               "by_key": data.get("by_key") or {},
               "by_key_inferred": data.get("by_key_inferred") or {},
               "by_key_estimated": data.get("by_key_estimated") or {},
               "estimated_no_key_usd": data.get("estimated_no_key_usd") or 0.0,
               "unattributed_usd": data.get("unattributed_usd"),
               "caps": data.get("key_caps") or {},
               "labels": data.get("key_labels") or {},
               "markup": data.get("markup"),
               "refusals_today": data.get("key_refusals") or {}}
        if args.json:
            print(json.dumps(out, indent=2, sort_keys=True))
            return 0
        for row in render_key_rows(data, indent=""):
            print(row)
        return 0

    if getattr(args, "payload", None) == "-":
        global STATUSLINE_PAYLOAD
        try:
            p = json.loads(sys.stdin.read() or "{}")
            STATUSLINE_PAYLOAD = p if isinstance(p, dict) else None
            save_rate_limits(STATUSLINE_PAYLOAD)
        except (ValueError, OSError):
            STATUSLINE_PAYLOAD = None

    if getattr(args, "refresh_estimate", False):
        try:
            merged, _q, _deltas = _merged_records(fast=True)
            estimate_unseen([TODAY], {sid for (sid, d) in merged if d == TODAY})
        finally:
            try:
                os.remove(_estimate_cache_path() + ".lock")
            except OSError:
                pass
        return 0

    period = getattr(args, "period", "today")
    # The per-day series is a second pass over the merged records, so it is requested only when
    # the breakdown will actually draw it — never for a plain report, and never for the statusline.
    data = collect(period, since, fast=getattr(args, "fast", False) and not getattr(args, "combined", False),
                   ndays=getattr(args, "ndays", None),
                   want_series=getattr(args, "breakdown", False))
    # Detached and only when stale — so the panel's `statusline --fast --json`, which returns
    # before the price refresh below, keeps the gateway figure current too.
    try:
        _gateway_spend().spawn_refresh(os.environ)
    except Exception:
        pass

    combined = None
    if getattr(args, "combined", False):
        try:
            shared = _shared_costs()
            if getattr(args, "refresh_prices", False):
                shared.refresh_prices(_proxy_prices())
            claude_inputs = (os.path.isfile(HISTORY_PATH) or os.path.isdir(TRANSCRIPTS_DIR)
                             or (os.path.isdir(LEDGER_DIR) and any(
                                 os.path.isfile(os.path.join(LEDGER_DIR, name))
                                 for name in os.listdir(LEDGER_DIR)
                                 if not name.startswith(".") and not name.endswith(".tmp"))))
            combined = shared.combine(data, shared.collect(data["period_days_utc"]))
            combined["claude_inputs_available"] = claude_inputs
            if not claude_inputs:
                combined["complete"] = False
                combined["diagnostics"].append("Claude ledger/history/transcript inputs unavailable")
            data["shared"] = combined
            # Codex spend joins the per-key view under the key Codex actually sent
            # (probed from its own config, paired by base URL — never by key shape).
            _merge_codex_into_keys(data, combined)
        except Exception as e:
            print("cost-tracker: combined report unavailable: " + str(e), file=sys.stderr)
            return 2
    if combined and not getattr(args, "json", False):
        if cmd == "statusline":
            print("today combined estimate: $" + format(combined["combined_usd"], ".2f")
                  + (" (INCOMPLETE)" if not combined["complete"] else "") + "; key scope unverified")
            return 0 if combined["complete"] else 2
        print(shared.render_table(combined))
        print()
    if getattr(args, "json", False):
        if cmd == "statusline":
            # the panel leads with the key the status line shows, under the status line's own label
            data["current_key"] = _current_key_hint()
            ki = _key_identity()
            labels = data.get("key_labels") or {}
            hints = set(data.get("by_key") or {}) | set(data.get("by_key_estimated") or {}) \
                | set(data.get("by_key_gateway") or {})
            data["key_short_labels"] = short_key_labels({h: labels.get(h) or ki.hint_display(h)
                                                         for h in hints})
            # the panel judges CAP REACHED on the same figure as the CLI (inferred excluded)
            data["by_key_verdict"] = {h: round(key_verdict_total(data, h), 4) for h in hints}
            data["gateway_complete"] = gateway_complete(data)
            # (C) rolling windows for subscription / apps-gateway users, and the status line's own
            # segment for setups with no per-key data — the panel shows those instead of keys
            data["rate_limits"] = read_rate_limits()
            try:
                data["statusline_segment"] = render_statusline(data)
            except (KeyError, TypeError, ValueError):
                data["statusline_segment"] = None
        print(json.dumps(data, indent=2, sort_keys=True))
        return 2 if combined and not combined["complete"] else 0
    if cmd == "statusline":
        # Re-learn a gateway's own price table when the cached copy has aged out (detached,
        # one file read when fresh) — so a user without the budget-tally hooks still gets it.
        try:
            _proxy_prices().spawn_refresh(os.environ)
        except Exception:
            pass
        print(render_statusline(data))
    elif cmd == "doctor":
        print(render_doctor(data))
    else:
        print(render_table(data, short_ids=not getattr(args, "full_ids", False)))
        if getattr(args, "breakdown", False):
            print()
            print(render_breakdown(data))
    return 2 if combined and not combined["complete"] else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        sys.exit(0)
    except Exception as e:               # a reporting bug must never break a caller
        print(f"cost-tracker: skipped ({e})", file=sys.stderr)
        sys.exit(0)
