"""Redis Lua script loader and execution manager."""

from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).parent
_SCRIPT_CACHE: dict[str, str] = {}
_SCRIPT_SHAS: dict[str, str] = {}


def get_script_source(script_name: str) -> str:
    """Read Lua script file from disk, caching the source."""
    if script_name not in _SCRIPT_CACHE:
        file_path = SCRIPTS_DIR / f"{script_name}.lua"
        if not file_path.exists():
            raise FileNotFoundError(f"Lua script '{script_name}.lua' not found in {SCRIPTS_DIR}")
        _SCRIPT_CACHE[script_name] = file_path.read_text(encoding="utf-8")
    return _SCRIPT_CACHE[script_name]


def load_scripts(client: Any) -> dict[str, str]:
    """Pre-load all Lua scripts into Redis and return mapping of name -> SHA."""
    for script_file in SCRIPTS_DIR.glob("*.lua"):
        name = script_file.stem
        source = get_script_source(name)
        try:
            sha = client.script_load(source)
            _SCRIPT_SHAS[name] = sha
        except Exception:
            # If SCRIPT LOAD is not available or fails, fallback to direct evaluation
            pass
    return _SCRIPT_SHAS


def run_script(
    client: Any,
    script_name: str,
    keys: list[str],
    args: list[Any],
) -> Any:
    """
    Execute a loaded Lua script by SHA.
    If Redis reports NOSCRIPT (e.g. after a restart), reload and retry.
    """
    source = get_script_source(script_name)
    sha = _SCRIPT_SHAS.get(script_name)

    if sha:
        try:
            return client.evalsha(sha, len(keys), *keys, *args)
        except Exception as e:
            if "NOSCRIPT" in str(e):
                sha = client.script_load(source)
                _SCRIPT_SHAS[script_name] = sha
                return client.evalsha(sha, len(keys), *keys, *args)
            raise

    # Fallback to direct eval if script was not preloaded
    try:
        new_sha = client.script_load(source)
        _SCRIPT_SHAS[script_name] = new_sha
        return client.evalsha(new_sha, len(keys), *keys, *args)
    except Exception:
        # If script_load fails (e.g. mock), try direct eval
        return client.eval(source, len(keys), *keys, *args)
