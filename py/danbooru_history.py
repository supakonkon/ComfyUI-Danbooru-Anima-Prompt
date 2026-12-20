"""NAS-owned Danbooru usage archive. No dependency on Modal storage."""
import hashlib
import json
import math
import os
import re
import threading
import unicodedata
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import Image

_LOCK = threading.RLock()
_IMPORT_LOCK = threading.Lock()
_PREFIX = "danbooru_history"
_GROUPS = ("all", "quality_meta", "count", "character", "series", "artist", "general")
# Named group keys exactly match the categorized ports; "all" is an aggregate,
# not an exclusive fusion category. The editor and fusion execution share this.
FUSION_CATEGORIES = {
    "1": ("quality_meta", "count", "pose", "expression", "background", "other", "unclassified"),
    "2": ("character", "series", "body_features", "clothing", "accessories", "unclassified"),
    "3": ("artist",),
}
_MAX_BYTES = 64 * 1024 * 1024
_UPLOAD_BASE = 900_000_000_000_000
_UPLOAD_SPACE = 100_000_000_000_000
_EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp",
        "image/gif": "gif", "image/avif": "avif"}


def root():
    import folder_paths
    return Path(folder_paths.get_input_directory()) / _PREFIX


def pid_of(value):
    text = str(value)
    if not re.fullmatch(r"[1-9][0-9]{0,14}", text):
        raise ValueError("Invalid Danbooru post ID")
    return text


def is_upload_id(pid):
    return int(pid_of(pid)) >= _UPLOAD_BASE


def now():
    return datetime.now(timezone.utc).isoformat()


def _atomic(path, content):
    path = Path(path)
    with NamedTemporaryFile(dir=path.parent, prefix=".history-", delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _directory(pid):
    base = root().resolve()
    path = base / pid_of(pid)
    if path.is_symlink() or path.resolve().parent != base:
        raise ValueError("Invalid archive directory")
    return path


def _relative(pid, name):
    return f"{_PREFIX}/{pid_of(pid)}/{name}"


def archive_path(pid, relative):
    if not isinstance(relative, str):
        raise ValueError("Invalid archive file")
    prefix = _relative(pid, "")
    if not relative.startswith(prefix):
        raise ValueError("Invalid archive file")
    name = relative[len(prefix):]
    if not re.fullmatch(r"(?:original|reference|thumb)-[0-9a-f]{64}\.(?:jpg|png|webp|gif|avif)", name):
        raise ValueError("Invalid archive filename")
    directory = _directory(pid)
    path = directory / name
    if path.is_symlink() or path.resolve().parent != directory:
        raise ValueError("Invalid archive path")
    return path


def read(pid):
    try:
        path = _directory(pid) / "metadata.json"
        if path.is_symlink():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if str(data.get("id")) == pid_of(pid) else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _save(meta):
    _atomic(_directory(meta["id"]) / "metadata.json",
            json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"))


def _blob(pid, kind, raw):
    from .security_policy import raster_type
    if not raw or len(raw) > _MAX_BYTES:
        raise ValueError("Invalid archive image size")
    mime = raster_type(raw)
    with Image.open(BytesIO(raw)) as im:
        im.verify()
    with Image.open(BytesIO(raw)) as im:
        width, height = im.size
    sha = hashlib.sha256(raw).hexdigest()
    relative = _relative(pid, f"{kind}-{sha}.{_EXT[mime]}")
    path = archive_path(pid, relative)
    if not path.exists() or path.stat().st_size != len(raw) or hashlib.sha256(path.read_bytes()).hexdigest() != sha:
        _atomic(path, raw)
    return {"path": relative, "sha256": sha, "width": width, "height": height,
            "mime": mime, "bytes": len(raw)}


def _valid_file(pid, data):
    try:
        if not data:
            return False
        path = archive_path(pid, data["path"])
        return path.is_file() and (not isinstance(data.get("bytes"), int) or path.stat().st_size == data["bytes"])
    except (OSError, ValueError, KeyError, TypeError):
        return False



def _original_url(post):
    if post.get("file_url"):
        return post["file_url"]
    variants = (post.get("media_asset") or {}).get("variants") or []
    return next((v.get("url") for v in variants if isinstance(v, dict)
                 and v.get("type") == "original" and v.get("url")), None)


def _video_post(post):
    return post.get("file_ext") in ("mp4", "webm") or "ugoira" in post.get("tag_string", "").split()


def _matches_original_dimensions(post, entry):
    for key, dim in (("image_width", "width"), ("image_height", "height")):
        expected = post.get(key) or (post.get("media_asset") or {}).get(dim)
        if isinstance(expected, int) and expected > 0 and entry.get(dim) != expected:
            return False
    return True


def _original_saved(meta):
    entry = (meta.get("files") or {}).get("original")
    post = meta.get("post") or {}
    return (_valid_file(meta["id"], entry)
            and _matches_original_dimensions(post, entry)
            and (not _original_url(post) or entry.get("url") == _original_url(post)))


def _save_original(pid, post, url, raw):
    # CDN cache or an upstream response must not silently substitute a sample
    # for the authoritative original. Danbooru publishes the original MD5.
    digest = post.get("md5")
    if isinstance(digest, str) and re.fullmatch(r"[a-fA-F0-9]{32}", digest):
        if hashlib.md5(raw, usedforsecurity=False).hexdigest() != digest.lower():
            raise ValueError("Original image checksum mismatch")
    with Image.open(BytesIO(raw)) as im:
        width, height = im.size
    if not _matches_original_dimensions(post, {"width": width, "height": height}):
        raise ValueError("Original image dimensions mismatch")
    entry = _blob(pid, "original", raw)
    entry["url"] = url
    return entry


def upload_image(raw, filename="image"):
    """Register immutable original bytes in the same archive; no usage event."""
    from .security_policy import raster_type
    if not raw or len(raw) > _MAX_BYTES:
        raise ValueError("Invalid archive image size")
    mime = raster_type(raw)
    with Image.open(BytesIO(raw)) as im:
        im.verify()
    with Image.open(BytesIO(raw)) as im:
        width, height = im.size
        im.thumbnail((384, 384))
        thumb = BytesIO()
        im.convert("RGB").save(thumb, "JPEG", quality=85)
    digest = hashlib.sha256(raw).hexdigest()
    name = str(filename).replace("\\", "/").rsplit("/", 1)[-1][:255]
    with _LOCK:
        if not root().is_dir():
            raise RuntimeError("NAS danbooru_history mount not found")
        # Safe JSON integer, disjoint from public Danbooru post IDs. Resolve
        # even a truncated-hash collision without overwriting another image.
        for offset in range(1000):
            pid = str(_UPLOAD_BASE + (int(digest, 16) + offset) % _UPLOAD_SPACE)
            directory = _directory(pid)
            old = read(pid)
            if old:
                if old.get("source") != "upload" or old.get("upload_sha256") != digest:
                    continue
                # Re-upload exact bytes also repairs a missing original/thumb.
                original = _blob(pid, "original", raw)
                old["files"] = {"original": original, "reference": dict(original),
                                "thumb": _blob(pid, "thumb", thumb.getvalue())}
                if old.get("deleted_at") and not old.get("use_count"):
                    old["upload_restored_at"] = now()
                _save(old)
                return _list_entry(old)
            if directory.exists():
                continue
            directory.mkdir()
            original = _blob(pid, "original", raw)
            meta = {"id": int(pid), "source": "upload", "upload_sha256": digest,
                    "name": name, "uploaded_at": now(), "post_url": "",
                    "post": {"id": int(pid), "tag_string": "", "image_width": width,
                             "image_height": height, "file_ext": _EXT[mime]},
                    "classified": {key: [] for key in _GROUPS},
                    "files": {"original": original, "reference": dict(original),
                              "thumb": _blob(pid, "thumb", thumb.getvalue())},
                    "first_used": None, "last_used": None, "use_count": 0, "events": [],
                    "manual_tags": [], "excluded_tags": [], "manual_revision": 0}
            _save(meta)
            return _list_entry(meta)
        raise RuntimeError("Unable to allocate upload archive ID")


def repair_original(pid):
    """Restore authoritative bytes only; report why recovery failed."""
    from . import danbooru_browser as db, user_tag_config as cfg
    pid = pid_of(pid)
    with _LOCK:
        meta = read(pid)
        if not meta:
            raise FileNotFoundError("History post not found")
        if _original_saved(meta):
            return _list_entry(meta)
        if meta.get("source") == "upload":
            raise RuntimeError("Uploaded original missing; re-upload the original file")
        post = dict(meta.get("post") or {})
        if _video_post(post):
            raise ValueError("Video originals are not raster images")
        errors = []
        for fresh in (False, True):
            if fresh:
                try:
                    detail = db.get_post_detail(int(pid), fresh=True)
                    if not detail or str(detail.get("id")) != pid:
                        errors.append("最新投稿情報を取得できません")
                        break
                    for key in ("file_url", "file_ext", "md5", "image_width", "image_height", "media_asset"):
                        if detail.get(key) is not None:
                            post[key] = detail[key]
                    if _video_post(post):
                        errors.append("動画の原本は対象外")
                        break
                except Exception as exc:
                    errors.append("投稿情報: " + type(exc).__name__)
                    break
            url = _original_url(post)
            if not url:
                errors.append("原本URLなし")
                continue
            # Recover an already-archived reference without network only if
            # the authoritative hash proves that it is the exact original.
            reference = meta.get("files", {}).get("reference")
            raw = None
            if post.get("md5") and _valid_file(pid, reference):
                try:
                    path = archive_path(pid, reference["path"])
                    if path.stat().st_size <= _MAX_BYTES:
                        candidate = path.read_bytes()
                        if hashlib.md5(candidate, usedforsecurity=False).hexdigest() == str(post["md5"]).lower():
                            raw = candidate
                except (OSError, ValueError, KeyError):
                    pass
            if raw is None:
                # A repair must bypass a stale/wrong cached sample. Retrying
                # the same URL after fresh authoritative metadata is valid.
                raw = _download(url, bypass_cache=True, diagnostics=errors)
            if not raw:
                continue
            try:
                entry = _save_original(pid, post, url, raw)
            except (OSError, ValueError, SyntaxError) as exc:
                errors.append(str(exc))
                continue
            meta["post"] = post
            meta.setdefault("files", {})["original"] = entry
            _save(meta)
            cfg.clear_browser_cache()
            return _list_entry(meta)
        reason = " / ".join(dict.fromkeys(errors)) or "原本を取得できません"
        raise RuntimeError(f"Danbooru #{pid}: {reason}; existing archive unchanged")


def _download(url, *, bypass_cache=False, diagnostics=None):
    """Use the same buffered response contract as the gallery image proxy.

    donmai_client may return a browser-bridge response with only status_code
    and content, not a requests streaming/context-manager response.
    """
    from . import danbooru_browser as db
    from .security_policy import require_https, raster_type
    if not url:
        return None

    def check(raw):
        if not raw or len(raw) > _MAX_BYTES:
            raise ValueError("原本画像サイズが上限外")
        raster_type(raw)
        with Image.open(BytesIO(raw)) as im:
            im.verify()
        return raw

    try:
        require_https(url, ("donmai.us",))
        path = Path(db._cdn_cache_path(url))
        if not bypass_cache and path.is_file() and path.stat().st_size <= _MAX_BYTES:
            return check(path.read_bytes())
    except (OSError, ValueError, SyntaxError):
        pass
    try:
        require_https(url, ("donmai.us",))
        response = db._CDN_SESSION.get(url, timeout=25, allow_redirects=False)
        status = getattr(response, "status_code", 0)
        if status != 200:
            if diagnostics is not None:
                diagnostics.append(f"CDN HTTP {status}")
            return None
        return check(getattr(response, "content", b""))
    except Exception as exc:
        if diagnostics is not None:
            diagnostics.append(f"CDN画像取得: {type(exc).__name__}")
        return None


def prepare(pid, hint=None):
    """Preserve the best available original and reference before a GPU job.
    Existing files and metadata survive failed refreshes.
    """
    from . import danbooru_browser as db
    pid = pid_of(pid)
    with _LOCK:
        if not root().is_dir():
            raise RuntimeError("NAS danbooru_history mount not found")
        if is_upload_id(pid):
            meta = read(pid)
            if not meta or meta.get("source") != "upload":
                raise FileNotFoundError("Uploaded image not found")
            return meta
        directory = _directory(pid)
        directory.mkdir(exist_ok=True)
        old = read(pid) or {}
        meta = dict(old)
        meta.update(id=int(pid), post_url=f"https://danbooru.donmai.us/posts/{pid}")
        meta.setdefault("first_used", None)
        meta.setdefault("last_used", None)
        meta.setdefault("use_count", 0)
        meta.setdefault("events", [])
        meta.setdefault("files", {})
        meta["files"] = dict(meta["files"])
        # Never replace archived tags with a browser selection hint. Only
        # verified API metadata may create or refresh an archived tag set.
        try:
            post = db._get_post_cached(int(pid))
            if post is not None:
                groups, _ = db._classify_post_tags(post)
                current = dict(post, id=int(pid), tag_string=" ".join(groups["all"]))
                for key in ("file_url", "large_file_url", "preview_file_url", "media_asset", "file_ext", "md5", "image_width", "image_height"):
                    if not current.get(key) and (old.get("post") or {}).get(key):
                        current[key] = old["post"][key]
                for key in ("rating", "score"):
                    if current.get(key) is None or current.get(key) == "":
                        if key in (old.get("post") or {}):
                            current[key] = old["post"][key]
                meta["classified"] = {k: groups.get(k, []) for k in _GROUPS}
            else:
                raise RuntimeError("Complete API metadata unavailable")
        except Exception as exc:
            if not old.get("classified") or not old.get("post"):
                raise RuntimeError(f"Danbooru #{pid}: no complete recoverable tags") from exc
            current = dict(old["post"])
            meta["classified"] = old["classified"]
            if set(current.get("tag_string", "").split()) != set(meta["classified"].get("all", [])):
                raise RuntimeError(f"Danbooru #{pid}: archived tag metadata is inconsistent") from exc
            print(f"[DanbooruAnima] archived tag fallback: {len(meta['classified']['all'])} tags", flush=True)
        tags = current.get("tag_string", "")
        meta["post"] = current
        urls = {
            "original": [_original_url(current)],
            "reference": [current.get("large_file_url"), current.get("preview_file_url"),
                          current.get("file_url")],
        }
        variants = (current.get("media_asset") or {}).get("variants") or []
        if _video_post(current) or current.get("file_ext") == "gif":
            urls["reference"] = [v.get("url") for v in sorted(
                (v for v in variants if isinstance(v, dict) and v.get("type") != "original"),
                key=lambda v: -(v.get("width") or 0))] + urls["reference"]
        # For video/ugoira, retain the largest decodable still reference.
        # The archive's original slot is for raster originals only.
        if _video_post(current):
            urls["original"] = []
        fetched = {}
        for kind, candidates in urls.items():
            existing = meta["files"].get(kind)
            # The original URL is immutable by post hash; avoid a repeat download.
            first = next((u for u in candidates if u), None)
            if (_valid_file(pid, existing) and (not first or existing.get("url") == first)
                    and (kind != "original" or _original_saved(meta))):
                continue
            for url in dict.fromkeys(u for u in candidates if u):
                raw = fetched.get(url)
                if raw is None:
                    raw = _download(url)
                    if raw:
                        fetched[url] = raw
                if not raw:
                    continue
                try:
                    prior = meta["files"].get("original") if kind == "reference" else None
                    if kind == "original":
                        entry = _save_original(pid, current, url, raw)
                    elif _valid_file(pid, prior) and prior.get("sha256") == hashlib.sha256(raw).hexdigest():
                        entry = dict(prior)
                    else:
                        entry = _blob(pid, kind, raw)
                    entry["url"] = url
                    meta["files"][kind] = entry
                    break
                except (OSError, ValueError, SyntaxError):
                    continue
        reference = meta["files"].get("reference")
        original = meta["files"].get("original")
        best = reference if _valid_file(pid, reference) else original
        if not _valid_file(pid, best):
            raise RuntimeError(f"Danbooru #{pid}: no recoverable image")
        if not _valid_file(pid, meta["files"].get("thumb")) or old.get("files", {}).get("reference") != reference:
            with Image.open(archive_path(pid, best["path"])) as im:
                im.thumbnail((384, 384))
                out = BytesIO()
                im.convert("RGB").save(out, "JPEG", quality=85)
            meta["files"]["thumb"] = _blob(pid, "thumb", out.getvalue())
        _save(meta)
        return meta


def remove_history(pid):
    """Remove the visible usage record, not assets referenced by saved prompts.
    Keep the event ledger so an old PNG import cannot undo the removal.
    A later accepted job starts a new visible usage count.
    """
    pid = pid_of(pid)
    with _LOCK:
        meta = read(pid)
        if not meta:
            return False
        if not _visible_entry(meta):
            return True
        meta["deleted_at"] = now()
        meta["use_count"] = 0
        meta["first_used"] = None
        meta["last_used"] = None
        _save(meta)
        return True


def _before_removal(meta, timestamp):
    cutoff = (meta or {}).get("deleted_at")
    return bool(cutoff and datetime.fromisoformat(timestamp) <= datetime.fromisoformat(cutoff))


def record(pids, event, timestamp=None):
    """Idempotent per submitted job and post; count only accepted submissions."""
    timestamp = timestamp or now()
    with _LOCK:
        for pid in set(pids):
            meta = read(pid)
            if not meta or event in meta.get("events", []) or _before_removal(meta, timestamp):
                continue
            meta.setdefault("events", []).append(event)
            meta["use_count"] = int(meta.get("use_count") or 0) + 1
            meta["first_used"] = min(meta.get("first_used") or timestamp, timestamp)
            meta["last_used"] = max(meta.get("last_used") or timestamp, timestamp)
            _save(meta)


def selected(prompt):
    for node in prompt.values():
        if not isinstance(node, dict) or node.get("class_type") != "DanbooruBrowser":
            continue
        ins = node.get("inputs") or {}
        try:
            data = json.loads(ins.get("selection_data") or "{}")
            fusion = json.loads(ins.get("_tag_fusion") or "{}")
            settings = json.loads(ins.get("node_settings") or "{}")
        except (ValueError, TypeError):
            continue
        if not all(isinstance(x, dict) for x in (data, fusion, settings)):
            continue
        items = {}
        if any(fusion.get(k) for k in ("1", "2", "3")):
            for k in ("1", "2", "3"):
                for pid in fusion.get(k) or []:
                    items[pid_of(pid)] = None
        else:
            for item in data.get("selections") or [data]:
                if isinstance(item, dict) and item.get("post_id"):
                    items[pid_of(item["post_id"])] = item
        yield ins, data, settings, items


_MAX_MANUAL_TAGS = 200
_MAX_EXCLUDED_TAGS = 4000
_MAX_PASTE = 100_000
_SCORE = r"(?:\d+(?:\.\d+)?|\.\d+)%?"


def _manual_group_data(tags):
    from . import tag_db
    from .tag_utils import classify_tags
    return classify_tags(tags, tag_db.batch_lookup(tags))


def merged_groups(meta, base=None):
    """Copy authoritative groups; classify only additions via the local DB."""
    from .user_tag_config import normalize_tag
    original = base if base is not None else meta.get("classified", {})
    excluded = {normalize_tag(t) for t in meta.get("excluded_tags", [])}
    result = {k: [t for t in original.get(k, []) if normalize_tag(t) not in excluded] for k in _GROUPS}
    # If a manual tag subsequently becomes an original tag, an explicit
    # exclusion still wins. Never reintroduce it through the manual array.
    seen = {normalize_tag(t) for t in original.get("all", [])} | excluded
    additions = []
    for raw in meta.get("manual_tags", []):
        tag = normalize_tag(raw)
        if tag and tag not in seen:
            seen.add(tag)
            additions.append(tag)
    if additions:
        extra = _manual_group_data(additions)
        for k in _GROUPS:
            result[k].extend(extra[k])
    return result


def _is_score(value):
    return bool(re.fullmatch(_SCORE, value) and
                (value.endswith("%") or float(value) <= 1))


def _tokens(text):
    """Recognize tab-separated confidence columns before splitting delimiters."""
    from . import tag_db
    from .user_tag_config import normalize_tag
    text = unicodedata.normalize("NFKC", text).strip()
    if not re.search(r"[,、;\t\r\n]", text):
        words = text.split()
        # A decorated/scored/sidebar row is one record, not a tag list.
        if len(words) >= 2 and not (text.startswith("?") or re.search(r":\s*" + _SCORE + r"$|\s+\(" + _SCORE + r"\)$", text)):
            normalized = [normalize_tag(w) for w in words]
            hits = tag_db.batch_lookup(normalized)
            if any("_" in w for w in words) or len(hits) / len(words) >= 0.5:
                return [(w, None) for w in words]
        return [(text, None)]
    out = []
    for line in re.split(r"[,、;\r\n]+", text):
        cols = [c.strip() for c in line.split("\t") if c.strip()]
        i = 0
        while i < len(cols):
            if i + 1 < len(cols):
                a, b = cols[i:i+2]
                if _is_score(a) and not _is_score(b):
                    out.append((b, a))
                    i += 2
                    continue
                if _is_score(b) and not _is_score(a):
                    out.append((a, b))
                    i += 2
                    continue
            out.append((cols[i], None))
            i += 1
    return out


def _parse_token(raw, score=None):
    from .user_tag_config import normalize_tag
    raw = raw.strip()
    if raw.startswith("?"):
        raw = re.sub(r"\s+\d+(?:[.,]\d+)?[kKmMbB]?\s*$", "", raw[1:].strip())
    match = re.search(r"\s+\((" + _SCORE + r")\)$", raw)
    if not match and not raw.startswith("("):
        match = re.search(r":\s*(" + _SCORE + r")$", raw)
    if match:
        value = match[1]
        if value.endswith("%") or float(value) <= 1:
            score = value if score is None else score
        raw = raw[:match.start()].strip()
    while len(raw) >= 2 and (raw[0], raw[-1]) in (("(", ")"), ("[", "]"), ("{", "}")):
        raw = raw[1:-1].strip()
        raw = re.sub(r":\s*-?\d+(?:\.\d+)?$", "", raw).strip()
    tag = normalize_tag(raw)
    confidence = None if score is None else float(score.rstrip("%")) / (100 if score.endswith("%") else 1)
    if confidence is not None and not math.isfinite(confidence):
        confidence = -1.0
    return tag, confidence


def _valid_manual_tag(tag):
    return bool(tag and len(tag) <= 256 and not re.search(r"[,;、\s\x00-\x1f\x7f]", tag)
                and not tag.startswith("rating:"))


def _describe_tags(meta, candidates, min_confidence=0.35):
    from . import danbooru_browser as db, tag_db, user_tag_config as cfg
    from .tag_classifier import classify_general
    from .tag_utils import classify_tag
    if not candidates:
        return []
    tags = list(dict.fromkeys(t for t, _ in candidates if _valid_manual_tag(t)))
    categories = tag_db.batch_lookup(tags)
    existing = {cfg.normalize_tag(t) for t in (meta.get("post") or {}).get("tag_string", "").split()}
    manual = {cfg.normalize_tag(t) for t in meta.get("manual_tags", [])}
    excluded = {cfg.normalize_tag(t) for t in meta.get("excluded_tags", [])}
    original_groups = {cfg.normalize_tag(t): k for k in _GROUPS if k != "all"
                       for t in meta.get("classified", {}).get(k, [])}
    blacklist = db._get_blacklist_set()
    user_blacklist = db._get_user_blacklist_set()
    mandatory_blacklist = db._get_mandatory_blacklist_set()
    # The exact same filter is used on all output paths.
    allowed = set(db.DanbooruBrowser._filter_groups({"all": tags}, blacklist)["all"])
    snapshot = cfg.snapshot()
    overrides = {cfg.normalize_tag(t): c for t, c in snapshot["mappings"].items()}
    auto, _ = classify_general(tags, {"mappings": {}, "patterns": snapshot["patterns"]})
    auto_by_tag = {t: k for k, values in auto.items() for t in values}
    rows = []
    seen = set()
    for tag, confidence in candidates:
        if not tag or tag in seen:
            continue
        seen.add(tag)
        group = original_groups.get(tag) or classify_tag(tag, categories.get(tag))
        if tag.startswith("rating:"):
            status = "rating"
        elif not _valid_manual_tag(tag):
            status = "invalid"
        elif tag not in allowed:
            status = "blacklisted"
        elif tag in excluded:
            status = "excluded_from_post"
        elif tag in existing:
            status = "exists_in_post"
        elif tag in manual:
            status = "exists_in_manual"
        elif confidence is not None and (not 0 <= confidence <= 1 or confidence < min_confidence):
            status = "low_confidence"
        else:
            status = "ok"
        rows.append({"tag": tag, "is_danbooru": tag in categories, "top_group": group,
                     "auto_sub_category": auto_by_tag.get(tag) if group == "general" else None,
                     "current_override": overrides.get(tag) if group == "general" else None,
                     "confidence": confidence, "status": status,
                     "is_blacklisted": tag in tags and tag not in allowed,
                     "is_user_blacklisted": tag in user_blacklist,
                     "is_mandatory_blacklisted": db.is_mandatory_blacklisted(tag, mandatory_blacklist),
                     "is_original": tag in existing, "is_manual": tag in manual,
                     "is_excluded": tag in excluded})
    return rows


def _preview_meta(pid, fresh=False):
    """Read authoritative post data without creating or modifying history."""
    from . import danbooru_browser as db
    pid = pid_of(pid)
    if is_upload_id(pid):
        raise ValueError("Danbooru source unavailable for uploaded images")
    post = db.get_post_detail(int(pid), fresh=True) if fresh else db._get_post_cached(int(pid))
    if not post or str(post.get("id")) != pid:
        raise RuntimeError("Complete Danbooru post metadata unavailable")
    groups, _ = db._classify_post_tags(post)
    return {"id": int(pid), "post": dict(post, tag_string=" ".join(groups["all"])),
            "classified": {k: list(groups.get(k, [])) for k in _GROUPS}, "use_count": 0}


def editor_state(pid, text="", min_confidence=0.35, include_existing=False,
                 single=False, source="paste", allow_unarchived=False):
    from .user_tag_config import normalize_tag
    if source not in ("paste", "danbooru"):
        raise ValueError("Invalid tag source")
    if not isinstance(text, str) or len(text) > _MAX_PASTE:
        raise ValueError("Invalid paste text")
    threshold = float(min_confidence)
    if not 0 <= threshold <= 1:
        raise ValueError("Invalid confidence threshold")
    # Fetch Danbooru outside the archive lock; preview only, never persist.
    meta = read(pid)
    if meta is None and not allow_unarchived:
        raise FileNotFoundError("History post not found")
    fetched = _preview_meta(pid, fresh=(source == "danbooru")) if meta is None or source == "danbooru" else None
    with _LOCK:
        archived = read(pid)
        meta = archived if archived is not None else fetched
        if meta is None:
            raise FileNotFoundError("History post not found")
        if source == "danbooru":
            candidates = [(normalize_tag(t), None) for t in fetched["classified"]["all"]]
        else:
            candidates = [_parse_token(t, score) for t, score in ([(text, None)] if single else _tokens(text))]
        if include_existing:
            originals = (meta.get("post") or {}).get("tag_string", "").split()
            candidates = [(normalize_tag(t), None) for t in
                          originals + meta.get("manual_tags", []) + meta.get("excluded_tags", [])] + candidates
        item = _list_entry(meta)
        item["archived"] = archived is not None
        return {"item": item, "tags": _describe_tags(meta, candidates, threshold),
                "fusion_categories": FUSION_CATEGORIES}


def parse_tags(pid, text="", min_confidence=0.35, include_existing=False, single=False):
    return editor_state(pid, text, min_confidence, include_existing, single)["tags"]


def update_tags(pid, manual_tags=None, overrides=None, mode="upsert", expected_revision=None,
                excluded_tags=None, create_archive=False, blacklist_add=None, blacklist_remove=None):
    from . import user_tag_config as cfg
    blacklist_add = [] if blacklist_add is None else blacklist_add
    blacklist_remove = [] if blacklist_remove is None else blacklist_remove
    for values in (blacklist_add, blacklist_remove):
        if not isinstance(values, list) or len(values) > 200 or not all(
                isinstance(t, str) and _valid_manual_tag(cfg.normalize_tag(t)) for t in values):
            raise ValueError("Invalid blacklist tag list")
    if {cfg.normalize_tag(t) for t in blacklist_add} & {cfg.normalize_tag(t) for t in blacklist_remove}:
        raise ValueError("Conflicting blacklist changes")
    if mode not in ("upsert", "replace", "remove"):
        raise ValueError("Invalid manual tag update mode")
    if manual_tags is None:
        manual_tags = []
    if not isinstance(manual_tags, list) or len(manual_tags) > _MAX_MANUAL_TAGS or not all(isinstance(t, str) for t in manual_tags):
        raise ValueError("Invalid manual tag list (maximum 200)")
    if overrides is None:
        overrides = {}
    if not isinstance(overrides, dict) or len(overrides) > 2000:
        raise ValueError("Invalid override map")
    if excluded_tags is not None and (not isinstance(excluded_tags, list) or
            len(excluded_tags) > _MAX_EXCLUDED_TAGS or not all(isinstance(t, str) for t in excluded_tags)):
        raise ValueError("Invalid excluded tag list")
    # A user may edit an unused post, but preview is read-only. Only an
    # explicit save creates the NAS archive; do not fabricate a usage event.
    created = False
    if create_archive:
        with _LOCK:
            if read(pid) is None:
                if expected_revision not in (None, 0):
                    raise RuntimeError("History tags changed; reload before saving")
                prepare(pid)
                created = True
    with _LOCK, cfg.LOCK:
        meta = read(pid)
        if not meta:
            raise FileNotFoundError("History post not found")
        revision = int(meta.get("manual_revision", 0))
        if expected_revision is not None and expected_revision != revision:
            raise RuntimeError("History tags changed; reload before saving")
        old = list(meta.get("manual_tags", []))
        old_excluded = list(meta.get("excluded_tags", []))
        original = {cfg.normalize_tag(t) for t in (meta.get("post") or {}).get("tag_string", "").split()}
        exclusions = old_excluded if excluded_tags is None else list(dict.fromkeys(cfg.normalize_tag(t) for t in excluded_tags))
        if any(not t or t not in original and t not in old_excluded for t in exclusions):
            raise ValueError("Excluded tag must belong to the archived original; reload if Danbooru tags changed")
        names = list(dict.fromkeys(cfg.normalize_tag(t) for t in manual_tags))
        rows = _describe_tags(meta, [(t, None) for t in names])
        if mode == "remove":
            result = [t for t in old if t not in names]
        else:
            if any(r["status"] not in ("ok", "blacklisted", "exists_in_post", "exists_in_manual", "excluded_from_post") and r["tag"] not in old for r in rows):
                raise ValueError("Invalid manual tag")
            additions = [r["tag"] for r in rows if (r["status"] in ("ok", "exists_in_manual", "blacklisted") and r["tag"] not in original) or r["tag"] in old
                         or (r["status"] == "excluded_from_post" and r["tag"] not in original and r["tag"] not in exclusions)]
            result = list(dict.fromkeys((old if mode == "upsert" else []) + additions))
        if len(result) > _MAX_MANUAL_TAGS:
            raise ValueError("Maximum 200 manual tags")
        # An original exclusion overrides both sources even when a once-manual
        # tag later appeared in an authoritative Danbooru refresh.
        result = [t for t in result if t not in exclusions]
        allowed_tags = (set(result) | original) - set(exclusions)
        changes = {}
        override_rows = {r["tag"]: r for r in _describe_tags(meta,
            [(cfg.normalize_tag(t), None) for t in overrides])} if overrides else {}
        for tag, category in overrides.items():
            key = cfg.normalize_tag(tag)
            if key not in allowed_tags:
                raise ValueError("Override requires an original or registered tag")
            category = "body_features" if category == "body_feature" else category
            if category is not None and category not in cfg.CATEGORIES:
                raise ValueError("Invalid subcategory")
            desc = override_rows.get(key, {})
            if desc.get("top_group") != "general" or desc.get("status") in ("invalid", "rating"):
                raise ValueError("Only eligible general tags may be overridden")
            # Choosing the auto category removes a redundant user override.
            changes[key] = None if category == desc.get("auto_sub_category") else category
        # A newly registered uncategorized general tag belongs to other, not
        # unclassified. Do not recreate a mapping explicitly reset later.
        for row in rows:
            key = row["tag"]
            if (key in result and key not in old and key not in changes
                    and row["top_group"] == "general" and row["auto_sub_category"] is None
                    and row["current_override"] is None):
                changes[key] = "other"
        blocked = {cfg.normalize_tag(t) for t in blacklist_add}
        if not blocked <= allowed_tags:
            raise ValueError("Blacklist registration requires a registered tag")
        unblocked = {cfg.normalize_tag(t) for t in blacklist_remove}
        if blocked or unblocked:
            from . import danbooru_browser as db
            db.update_output_blacklist(blocked, unblocked)
        if changes:
            cfg.update_mappings(changes)
        if result != old or exclusions != old_excluded or changes or created or blocked or unblocked:
            meta["manual_tags"] = result
            meta["excluded_tags"] = exclusions
            meta["manual_revision"] = revision + 1
            meta["manual_updated_at"] = now()
            _save(meta)
            cfg.clear_browser_cache()
        return _list_entry(meta)


def selection_revision(selection_data, fusion="{}"):
    """Detect edits even when a saved workflow or another tab has stale widgets."""
    try:
        prompt = {"browser": {"class_type": "DanbooruBrowser", "inputs": {
            "selection_data": selection_data, "_tag_fusion": fusion}}}
        revisions = []
        for _, _, _, items in selected(prompt):
            for pid in items:
                meta = read(pid) or {}
                original = (meta.get("files") or {}).get("original") or {}
                revisions.append((pid, meta.get("manual_revision", 0), original.get("sha256", "")))
        return sorted(revisions)
    except (TypeError, ValueError):
        return []


def choose_image(meta, original_resolution=True, require_image=True):
    """Keep the resolution switch; never silently downsample an original request."""
    if not require_image:
        return None
    files = meta.get("files") or {}
    post = meta.get("post") or {}
    has_original = _original_saved(meta)
    if original_resolution and not _video_post(post):
        if not has_original:
            raise RuntimeError(f"Danbooru #{meta['id']}: original image unavailable. Repair the history original or explicitly select sample resolution.")
        return files["original"]
    if _valid_file(meta["id"], files.get("reference")):
        return files["reference"]
    if has_original:
        return files["original"]
    raise RuntimeError(f"Danbooru #{meta['id']}: no recoverable image")


def prepare_prompt(prompt):
    """Attach exact archive paths and saved tag groups to the outgoing API prompt."""
    from . import user_tag_config as cfg, danbooru_browser as db
    user_mappings = cfg.snapshot()
    for node in prompt.values():
        if isinstance(node, dict) and node.get("class_type") in ("DanbooruTagClassifier", "AnimaPromptConverter"):
            node.setdefault("inputs", {})["_user_mappings"] = json.dumps(user_mappings, ensure_ascii=False)
    pids = set()
    files = set()
    for ins, data, settings, items in selected(prompt):
        data.pop("_archive", None)
        archives = {}
        for pid, hint in items.items():
            meta = prepare(pid, hint)
            pids.add(pid)
            candidates = meta["files"]
            chosen = choose_image(meta, settings.get("original_resolution", True),
                                  require_image=data.get("image_connected", True))
            entry = {"groups": db.DanbooruBrowser._filter_groups(merged_groups(meta), db._get_blacklist_set()), "path": None}
            if data.get("image_connected", True):
                entry["path"] = chosen["path"]
                files.add(chosen["path"])
            archives[pid] = entry
        if archives:
            archives["_user_mappings"] = user_mappings
            data["_archive"] = archives
        ins["selection_data"] = json.dumps(data, ensure_ascii=False)
    return sorted(pids), sorted(files)


def archived_result(pid, entry, skip_image=False):
    """Resolve only validated archive paths, never arbitrary files or URLs."""
    if not isinstance(entry, dict):
        return None
    groups = entry.get("groups")
    if not isinstance(groups, dict) or not all(isinstance(groups.get(k), list) for k in _GROUPS):
        raise ValueError("Invalid archived tags")
    if not all(isinstance(t, str) for k in _GROUPS for t in groups[k]):
        raise ValueError("Invalid archived tag")
    if skip_image:
        return None, groups
    path = archive_path(pid, entry.get("path"))
    if not path.is_file():
        raise FileNotFoundError(f"Archived Danbooru #{pid} missing: {path.name}")
    from . import danbooru_browser as db
    return db._tensor_from_image_bytes(path.read_bytes()), groups


def _visible_entry(meta):
    # Zero-use archives saved explicitly in the editor are visible; abandoned
    # preparations and soft-deleted history remain hidden.
    return bool(meta.get("use_count") or ((meta.get("manual_revision") or meta.get("source") == "upload")
                and (not meta.get("deleted_at") or (meta.get("upload_restored_at") or "") > meta["deleted_at"])))


def _list_entry(meta):
    post = meta.get("post") or {}
    files = meta.get("files") or {}
    original_saved = _original_saved(meta)
    return {"id": meta["id"], "source": meta.get("source", "danbooru"),
            "name": meta.get("name", ""), "uploaded_at": meta.get("uploaded_at"),
            "rating": post.get("rating", ""), "score": post.get("score"),
            "post_url": meta.get("post_url", ""), "tags": post.get("tag_string", ""),
            "file_url": post.get("file_url", ""), "large_url": post.get("large_file_url", ""),
            "preview_url": post.get("preview_file_url", ""),
            "classified": merged_groups(meta), "manual_tags": list(meta.get("manual_tags", [])),
            "manual_revision": meta.get("manual_revision", 0),
            "excluded_tags": list(meta.get("excluded_tags", [])),
            "manual_updated_at": meta.get("manual_updated_at"),
            "visible": _visible_entry(meta), "archived": True,
            "first_used": meta.get("first_used"), "last_used": meta.get("last_used"),
            "use_count": meta.get("use_count", 0),
            "original_saved": original_saved,
            "original_status": "saved" if original_saved else "video" if _video_post(post) else "missing",
            "original_width": files.get("original", {}).get("width") if original_saved else None,
            "original_height": files.get("original", {}).get("height") if original_saved else None}


def list_entries(query=""):
    if not root().is_dir():
        return []
    terms = query.casefold().split()
    out = []
    for directory in root().iterdir():
        if not directory.is_dir() or directory.is_symlink() or not directory.name.isdigit():
            continue
        meta = read(directory.name)
        if not meta or not _visible_entry(meta):
            continue
        item = _list_entry(meta)
        haystack = (str(meta["id"]) + " " + item["name"] + " " + " ".join(item["classified"]["all"])).casefold()
        if all(t in haystack for t in terms):
            out.append(item)
    return sorted(out, key=lambda m: m.get("last_used") or m.get("uploaded_at") or "", reverse=True)


def import_outputs():
    """Backfill only verifiable Danbooru API prompts embedded in generated PNGs.
    One historical event per output file; never fabricate pre-archive activity.
    """
    import folder_paths
    output = Path(folder_paths.get_output_directory())
    stats = {"png": 0, "matched": 0, "imported": 0, "failed": 0}
    for path in output.rglob("*.png"):
        if path.is_symlink() or not path.is_file():
            continue
        stats["png"] += 1
        try:
            with Image.open(path) as im:
                raw = im.info.get("prompt")
                if not raw:
                    continue
                prompt = json.loads(raw)
            if not isinstance(prompt, dict):
                continue
            items = {}
            for _ins, _data, _settings, part in selected(prompt):
                items.update(part)
            if not items:
                continue
            stats["matched"] += 1
            event = "png:" + hashlib.sha256(str(path.relative_to(output)).encode()).hexdigest()
            timestamp = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
            for pid, hint in items.items():
                old = read(pid)
                if old and (event in old.get("events", []) or _before_removal(old, timestamp)):
                    continue
                # Do not count output PNGs produced by the new archive-aware submission again.
                if any(isinstance(n, dict) and n.get("class_type") == "DanbooruBrowser" and
                       '"_archive"' in str((n.get("inputs") or {}).get("selection_data", ""))
                       for n in prompt.values()):
                    continue
                try:
                    prepare(pid, hint)
                    record([pid], event, timestamp)
                    stats["imported"] += 1
                except Exception as exc:
                    stats["failed"] += 1
                    print(f"[Danbooru history] Import #{pid}: {exc}")
        except (OSError, ValueError, TypeError):
            continue
    return stats


def register_routes(routes):
    from aiohttp import web
    import asyncio
    from .security_policy import raster_type

    @routes.get("/danbooru_anima/history")
    async def history_list(request):
        query = request.query.get("q", "")
        return web.json_response({"items": await asyncio.to_thread(list_entries, query)})

    @routes.post("/danbooru_anima/history_upload")
    async def history_upload(request):
        try:
            reader = await request.multipart()
            part = await reader.next()
            if part is None or part.name != "image" or not part.filename:
                raise ValueError("Image file required")
            buf = bytearray()
            while chunk := await part.read_chunk():
                buf.extend(chunk)
                if len(buf) > _MAX_BYTES:
                    return web.json_response({"success": False, "error": "Image exceeds 64 MiB"}, status=413)
            item = await asyncio.to_thread(upload_image, bytes(buf), part.filename)
            return web.json_response({"success": True, "item": item})
        except (ValueError, TypeError, SyntaxError, OSError, Image.DecompressionBombError) as exc:
            return web.json_response({"success": False, "error": str(exc)}, status=400)
        except RuntimeError as exc:
            return web.json_response({"success": False, "error": str(exc)}, status=409)

    @routes.post("/danbooru_anima/history_search_tags")
    async def history_search_tags(request):
        from .history_tag_search import search
        try:
            body = await request.json()
            query = body.get("query", "")
            if not isinstance(query, str) or len(query) > 200:
                raise ValueError("Invalid search query")
            pid = body.get("pid")
            semantic = body.get("semantic") is True
            def lookup():
                result = search(query, include_semantic=semantic)
                if pid is not None:
                    from .user_tag_config import normalize_tag
                    meta = read(pid) or _preview_meta(pid)
                    rows = _describe_tags(meta, [(normalize_tag(item["tag"]), None) for item in result["tags"]], 0)
                    result["rows"] = rows
                return result
            return web.json_response(await asyncio.to_thread(lookup))
        except (ValueError, TypeError, AttributeError):
            return web.json_response({"error": "Invalid search query"}, status=400)
        except (RuntimeError, OSError):
            return web.json_response({"error": "Tag search unavailable"}, status=503)

    @routes.get("/danbooru_anima/history/{pid}")
    async def history_detail(request):
        try:
            pid = pid_of(request.match_info["pid"])
            meta = await asyncio.to_thread(read, pid)
            if meta is None:
                return web.json_response({"success": False, "error": "History post not found"}, status=404)
            item = await asyncio.to_thread(_list_entry, meta)
            return web.json_response({"success": True, "item": item})
        except (ValueError, TypeError):
            return web.json_response({"success": False, "error": "Invalid post ID"}, status=400)

    @routes.get("/danbooru_anima/history/{pid}/{kind}")
    async def history_image(request):
        try:
            pid = pid_of(request.match_info["pid"])
            kind = request.match_info["kind"]
            if kind not in ("original", "reference", "thumb"):
                raise ValueError("Invalid archive image")
            meta = read(pid) or {}
            entry = (meta.get("files") or {}).get(kind)
            if not entry:
                return web.Response(status=404)
            path = archive_path(pid, entry["path"])
            if path.stat().st_size > _MAX_BYTES:
                return web.Response(status=413)
            raw = await asyncio.to_thread(path.read_bytes)
            return web.Response(body=raw, content_type=raster_type(raw),
                                headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache"})
        except (OSError, ValueError, KeyError, TypeError):
            return web.Response(status=404)

    async def edit_request(request, operation):
        if request.content_type != "application/json":
            return web.json_response({"success": False, "error": "JSON required"}, status=415)
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("Invalid JSON body")
            pid = pid_of(request.match_info["pid"])
            result = await asyncio.to_thread(operation, pid, body)
            return web.json_response({"success": True, **result})
        except FileNotFoundError:
            return web.json_response({"success": False, "error": "History post not found"}, status=404)
        except (ValueError, TypeError) as exc:
            return web.json_response({"success": False, "error": str(exc)}, status=400)
        except RuntimeError as exc:
            return web.json_response({"success": False, "error": str(exc)}, status=409)
        except OSError:
            return web.json_response({"success": False, "error": "Unable to update tags"}, status=500)

    @routes.post("/danbooru_anima/history/{pid}/parse_tags")
    async def history_parse_tags(request):
        return await edit_request(request, lambda pid, b: editor_state(
            pid, b.get("text", ""), b.get("min_confidence", 0.35), b.get("include_existing", False),
            b.get("single", False), b.get("source", "paste"), b.get("allow_unarchived") is True))

    @routes.post("/danbooru_anima/history/{pid}/wd14")
    async def history_wd14(request):
        from .history_wd14 import candidates
        return await edit_request(request, lambda pid, b: candidates(pid))

    @routes.post("/danbooru_anima/history/{pid}/tags")
    async def history_tags(request):
        return await edit_request(request, lambda pid, b: {"item": update_tags(
            pid, b.get("manual_tags"), b.get("overrides"), b.get("mode", "upsert"), b.get("expected_revision"),
            b.get("excluded_tags"), b.get("create_archive") is True, b.get("blacklist_add"), b.get("blacklist_remove"))})

    @routes.post("/danbooru_anima/history/{pid}/repair_original")
    async def history_repair_original(request):
        return await edit_request(request, lambda pid, b: {"item": repair_original(pid)})

    @routes.post("/danbooru_anima/history/{pid}/remove")
    async def history_remove(request):
        if request.content_type != "application/json":
            return web.json_response({"success": False, "error": "JSON required"}, status=415)
        try:
            body = await request.json()
            if not isinstance(body, dict) or body.get("confirm") is not True:
                return web.json_response({"success": False, "error": "Confirmation required"}, status=400)
            pid = pid_of(request.match_info["pid"])
            removed = await asyncio.to_thread(remove_history, pid)
            return web.json_response({"success": removed}, status=200 if removed else 404)
        except (ValueError, TypeError):
            return web.json_response({"success": False, "error": "Invalid post ID or JSON"}, status=400)
        except OSError:
            return web.json_response({"success": False, "error": "Unable to update archive metadata"}, status=500)

    @routes.post("/danbooru_anima/history_import_outputs")
    async def history_import(request):
        if not _IMPORT_LOCK.acquire(blocking=False):
            return web.json_response({"error": "Import already running"}, status=409)
        def run():
            try:
                return import_outputs()
            finally:
                _IMPORT_LOCK.release()
        return web.json_response(await asyncio.to_thread(run))

