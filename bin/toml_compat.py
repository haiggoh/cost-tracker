#!/usr/bin/env python3
"""toml_compat.loads(text) — one TOML parser for every Python this repo supports.

Layer order (user, 2026-12-07): stdlib `tomllib` (3.11+) → the vendored pinned tomli
(bin/_vendor/tomli/, see its PIN) → raise one `TomlUnavailable`. Callers (the two Codex
config readers) turn TomlUnavailable into "Codex config unreadable" (None), with the
reason recorded once per process, so the rest of cost-tracker keeps running even on
Python 3.9 with a broken or missing vendor dir.
"""

import importlib.util
import pathlib
import sys

__all__ = ["loads", "TomlUnavailable", "unavailable_reason"]


class TomlUnavailable(Exception):
    """Neither tomllib nor the vendored tomli could be imported."""


_REASON = None


def unavailable_reason():
    """The reason of the first TomlUnavailable raised in this process, else None."""
    return _REASON


def _vendored_loads(text):
    global _REASON
    vend = pathlib.Path(__file__).resolve().parent / "_vendor" / "tomli" / "tomli"
    init = vend / "__init__.py"
    if not init.is_file():
        raise TomlUnavailable(f"vendored tomli missing at {vend}")
    spec = importlib.util.spec_from_file_location(
        "_vendored_tomli", str(init), submodule_search_locations=[str(vend)])
    if spec is None or spec.loader is None:
        raise TomlUnavailable(f"cannot load vendored tomli from {vend}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_vendored_tomli"] = mod
    # never leave __pycache__ inside the vendored tree (it would leak into the
    # portable build via copytree and break the files-map pin)
    old_dwb = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(mod)
    except Exception as e:
        raise TomlUnavailable(f"vendored tomli broken: {e}") from e
    finally:
        sys.dont_write_bytecode = old_dwb
    return mod.loads(text)


def loads(text):
    """Parse TOML `text` -> dict. tomllib when importable, else vendored tomli."""
    global _REASON
    try:
        import tomllib  # Python >= 3.11
        return tomllib.loads(text)
    except ImportError:
        pass
    try:
        return _vendored_loads(text)
    except TomlUnavailable as e:
        if _REASON is None:
            _REASON = str(e)
            # surface once per process on stderr, where the statusline renderer's
            # skip-reason capture picks it up (instead of a silent None)
            print(f"cost-tracker: toml unavailable ({_REASON})", file=sys.stderr)
        raise


def load_file(path):
    """Parse the TOML file at `path` -> dict, or None when unreadable or no parser is
    available (TomlUnavailable reason recorded once per process)."""
    try:
        text = pathlib.Path(path).read_text(encoding="utf-8")
    except (OSError, ValueError):
        # OSError: missing/unreadable; ValueError/UnicodeDecodeError: non-UTF-8 bytes —
        # both degrade to "unreadable" exactly as the pre-toml_compat readers did
        return None
    try:
        return loads(text)
    except (TomlUnavailable, ValueError):
        return None


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(
        description="toml_compat — resolve TOML parsing: tomllib, else vendored tomli. "
                    "Reads TOML from stdin (or a file arg) and prints the parsed keys.")
    ap.add_argument("file", nargs="?", help="TOML file to parse (default: stdin)")
    args = ap.parse_args()
    src = open(args.file, encoding="utf-8").read() if args.file else sys.stdin.read()
    try:
        data = loads(src)
    except TomlUnavailable as e:
        print(f"toml unavailable: {e}", file=sys.stderr)
        sys.exit(2)
    print(sorted(data.keys()))
