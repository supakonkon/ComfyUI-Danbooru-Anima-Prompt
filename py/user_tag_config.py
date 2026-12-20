"""Shared NAS-owned user tag dictionary and queue snapshot helpers."""
import hashlib
import json
import os
import re
import sys
import threading
import unicodedata
from pathlib import Path
from tempfile import NamedTemporaryFile

LOCK = threading.RLock()
MAP_FILE = Path(__file__).with_name("user_tag_mappings.json")
PATTERN_FILE = Path(__file__).with_name("user_tag_patterns.json")
CATEGORIES = ("body_features", "clothing", "pose", "expression", "background", "accessories", "other")


def normalize_tag(tag):
    tag = unicodedata.normalize("NFKC", tag).strip().lower()
    tag = re.sub(r"\\([()_])", r"\1", tag)
    return re.sub(r"\s+", "_", tag)


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("Invalid user tag dictionary")
    return data


def write(path, data):
    """Atomic replacement; callers doing read/modify/write hold LOCK throughout."""
    path = Path(path)
    with LOCK:
        with NamedTemporaryFile(dir=path.parent, prefix=".tag-config-", delete=False) as f:
            tmp = Path(f.name)
            try:
                f.write(json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))
                f.flush()
                os.fsync(f.fileno())
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
        try:
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        clear_browser_cache()


def clear_browser_cache():
    # No import cycle or GPU dependency on dictionary-only code paths.
    browser = sys.modules.get(__package__ + ".danbooru_browser")
    if browser is not None and hasattr(browser, "_result_cache_lock"):
        with browser._result_cache_lock:
            browser._result_cache.clear()


def snapshot():
    with LOCK:
        return {"mappings": read(MAP_FILE), "patterns": read(PATTERN_FILE)}


def decode_snapshot(value):
    if isinstance(value, str):
        value = json.loads(value) if value.strip() else {}
    if not isinstance(value, dict):
        raise ValueError("Invalid user mappings snapshot")
    # Explicit empty dictionaries mean NAS has no overrides; do not use worker files.
    if not value:
        return None
    if set(value) != {"mappings", "patterns"}:
        raise ValueError("Invalid user mappings snapshot")
    for mapping in value.values():
        if not isinstance(mapping, dict) or any(
                not isinstance(k, str) or not isinstance(v, str) for k, v in mapping.items()):
            raise ValueError("Invalid user mappings snapshot")
    return value


def revision(value=None):
    effective = snapshot() if value is None else decode_snapshot(value)
    if effective is None:
        effective = snapshot()
    # Preserve pattern precedence (first matching rule wins).
    return hashlib.sha256(json.dumps(effective, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def update_mappings(changes):
    with LOCK:
        old = read(MAP_FILE)
        for tag, category in changes.items():
            key = normalize_tag(tag)
            # Remove legacy spelling of the same key so null truly restores automatic classification.
            for prior in list(old):
                if normalize_tag(prior) == key:
                    del old[prior]
            if category is not None:
                old[key] = category
        write(MAP_FILE, old)
        return old
