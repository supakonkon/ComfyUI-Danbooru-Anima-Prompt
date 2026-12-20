"""Fast history autocomplete: exact, aliases, substrings, typos, then optional E5."""
import json
import re
import sys
import threading
import unicodedata
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

# Canonical Danbooru tags in the existing expression/pose classification.
# These are candidate-search associations, NOT automatic tagging/alias rewrites.
# They also keep common tags searchable before the optional CSV has been loaded.
_SEARCH_ALIASES = {
    "embarrassed": ("embarrassment", "embarrassing", "ashamed", "shy", "flustered",
                    "恥じらい", "恥ずかしい", "照れ顔", "照れ", "羞恥"),
    "blush": ("blushing", "flushed cheeks", "頬染め", "赤面"),
    "from_above": ("high angle", "viewed from above", "overhead view", "俯瞰", "上から", "見下ろす"),
    "from_below": ("low angle", "viewed from below", "worm's eye view", "あおり", "煽り", "下から", "見上げる"),
    "looking_at_viewer": ("eye contact", "looking at camera", "カメラ目線", "こちらを見る"),
    "full_body": ("whole body", "full length", "全身"),
    "expressionless": ("blank expression", "poker face", "無表情"),
    "surprised": ("surprise", "startled", "驚き", "びっくり"),
    "annoyed": ("irritated", "annoyance", "不機嫌", "苛立ち"),
    "disgust": ("disgusted", "嫌悪", "嫌そう"),
}

def fold(value):
    value = unicodedata.normalize("NFKC", value).casefold()
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in value)


def _text(value):
    return " ".join(fold(value).replace("_", " ").split())


@lru_cache(maxsize=1)
def japanese_labels():
    labels = {}
    for path in sorted((Path(__file__).resolve().parents[1] / "js").glob("tag_labels_ja_*.js")):
        value = path.read_text(encoding="utf-8").split(" = ", 1)[1].rstrip().removesuffix(";")
        labels.update(json.loads(value))
    return labels


def _grams(word):
    return {word[i:i+2] for i in range(len(word)-1)}


def _edit_distance(a, b):
    """Restricted Damerau-Levenshtein, including adjacent transpositions."""
    prev2 = None
    prev = list(range(len(b)+1))
    for i, x in enumerate(a, 1):
        row = [i]
        for j, y in enumerate(b, 1):
            value = min(row[-1]+1, prev[j]+1, prev[j-1]+(x != y))
            if i > 1 and j > 1 and x == b[j-2] and a[i-2] == y:
                value = min(value, prev2[j-2]+1)
            row.append(value)
        prev2, prev = prev, row
    return prev[-1]


class _Index:
    def __init__(self, names, japanese):
        self.rows = []
        self.grams = defaultdict(list)
        words = set()
        for tag in sorted(names):
            ja = japanese.get(tag, "")
            en, jp = _text(tag), _text(ja)
            aliases = tuple(_text(a) for a in _SEARCH_ALIASES.get(tag, ()))
            tokens = frozenset(re.findall(r"[a-z0-9]+", " ".join((en, *aliases))))
            self.rows.append((tag, ja, en, jp, aliases, tokens))
            words.update(w for w in tokens if 4 <= len(w) <= 40)
        for word in words:
            for gram in _grams(word):
                self.grams[gram].append(word)

    def nearby(self, query):
        if not re.fullmatch(r"[a-z][a-z0-9]{3,39}", query):
            return {}
        distance = 1 if len(query) <= 6 else 2
        overlaps = Counter(w for g in _grams(query) for w in self.grams.get(g, ()))
        # Bound edit-distance work by shared bigrams, length and overlap.
        candidates = ((w, n) for w, n in overlaps.items()
                      if w != query and abs(len(w)-len(query)) <= distance
                      and n >= max(1, min(len(w), len(query))-1-3*distance))
        found = {}
        for word, _ in sorted(candidates, key=lambda item: (-item[1], item[0]))[:600]:
            edit = _edit_distance(query, word)
            if edit <= distance:
                found[word] = edit
        return found


def _index(names, japanese):
    return _Index(names, japanese)


def lexical_hits(query, names, japanese, limit=80):
    return _rank(query, _index(names, japanese), limit)


def _rank(query, index, limit):
    q = _text(query)
    terms = q.split()
    if not terms:
        return []
    direct = []
    remaining = []
    for row in index.rows:
        tag, ja, en, jp, aliases, tokens = row
        if all(t in en or t in jp or any(t in a for a in aliases) for t in terms):
            if q in (en, jp):
                rank = 0
            elif q in aliases:
                rank = 1
            elif all(t in tokens for t in terms) and all(t in en for t in terms):
                rank = 2
            elif en.startswith(q) or jp.startswith(q):
                rank = 3
            elif q in en or q in jp:
                rank = 4
            else:
                rank = 5
            direct.append((rank, len(tag), tag, ja))
        else:
            remaining.append(row)
    direct.sort()
    found = [{"tag": t, "ja": ja} for _, _, t, ja in direct[:limit]]
    # Never displace exact/normal suggestions with typo matches. The bounded
    # fuzzy branch also works without a model or a network connection.
    if len(found) < min(limit, 30) and len(terms) <= 4:
        near = [index.nearby(t) for t in terms]
        if any(near):
            fuzzy = []
            for tag, ja, en, jp, aliases, tokens in remaining:
                penalty = 0
                for term, alternatives in zip(terms, near):
                    if term in en or term in jp or any(term in a for a in aliases):
                        continue
                    best = min((alternatives[w] for w in tokens if w in alternatives), default=None)
                    if best is None:
                        break
                    penalty += best
                else:
                    if penalty:
                        fuzzy.append((penalty, len(tag), tag, ja))
            fuzzy.sort()
            found.extend({"tag": t, "ja": ja, "fuzzy": True}
                         for _, _, t, ja in fuzzy[:min(20, limit-len(found))])
    return found


_cache_lock = threading.Lock()
_cached_db = object()
_cached_index = None


def _search_index():
    from . import tag_db
    global _cached_db, _cached_index
    db = tag_db.load_db()
    # tag_db replaces the dict on a successful download. Do not permanently
    # cache the initial translation-only index before the CSV becomes available.
    with _cache_lock:
        if _cached_index is None or db is not _cached_db:
            ja = dict(japanese_labels())
            for tag, aliases in _SEARCH_ALIASES.items():
                ja.setdefault(tag, next((a for a in aliases if re.search(r"[ぁ-んァ-ン一-龯]", a)), ""))
            names = set(db or {}) | set(ja) | set(_SEARCH_ALIASES)
            _cached_index = (names, ja, _index(names, ja))
            _cached_db = db
        return _cached_index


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
