"""History candidate search across English tags and the shipped Japanese labels."""
import json
import re
import sys
import unicodedata
from functools import lru_cache
from pathlib import Path


def fold(value):
    value = unicodedata.normalize("NFKC", value).casefold()
    # Treat katakana and hiragana as equivalent for Japanese search.
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in value)


@lru_cache(maxsize=1)
def japanese_labels():
    labels = {}
    for path in sorted((Path(__file__).resolve().parents[1] / "js").glob("tag_labels_ja_*.js")):
        value = path.read_text(encoding="utf-8").split(" = ", 1)[1].rstrip().removesuffix(";")
        labels.update(json.loads(value))
    return labels


def _index(names, japanese):
    return [(tag, japanese.get(tag, ""), fold(tag).replace("_", " "),
             fold(japanese.get(tag, ""))) for tag in names]


def lexical_hits(query, names, japanese, limit=80):
    return _rank(query, _index(names, japanese), limit)


def _rank(query, index, limit):
    q = fold(query.strip()).replace("_", " ")
    terms = q.split()
    if not terms:
        return []
    results = []
    for tag, ja, en, jp in index:
        if not all(t in en or t in jp for t in terms):
            continue
        tokens = re.split(r"[\s()\-/]+", en)
        rank = (0 if q in (en, jp) else 1 if all(t in tokens for t in terms)
                else 2 if en.startswith(q) or jp.startswith(q) else 3 if q in en or q in jp else 4)
        results.append((rank, len(tag), tag, ja))
    results.sort()
    return [{"tag": t, "ja": ja} for _, _, t, ja in results[:limit]]


@lru_cache(maxsize=1)
def _search_index():
    from . import tag_db
    ja = japanese_labels()
    names = set(tag_db.load_db() or {}) | set(ja)
    return names, ja, _index(names, ja)


def search(query, include_semantic=False):
    names, ja, index = _search_index()
    found = _rank(query, index, limit=80)
    module = sys.modules.get(__package__ + ".tag_engine")
    tagger_type = getattr(module, "DanbooruTagger", None)
    instance = getattr(tagger_type, "_instance", None)
    ready = bool(instance and instance.is_loaded)
    semantic = False
    if include_semantic and query.strip():
        # Reuse an already-loaded semantic index; never trigger a large
        # embedding build from an interactive keystroke.
        try:
            tagger = instance
            if tagger and tagger.is_loaded:
                semantic = True
                seen = {r["tag"] for r in found}
                for row in tagger.semantic_search(query, top_k=20, score_threshold=0.25):
                    tag = row.get("name")
                    if tag in names and tag not in seen:
                        found.append({"tag": tag, "ja": ja.get(tag, ""), "semantic": True})
                        seen.add(tag)
        except Exception:
            semantic = False
    return {"tags": found, "semantic": semantic, "semantic_ready": ready}
