"""NAS-owned Danbooru usage archive. No dependency on Modal storage."""
import hashlib
import json
import os
import re
import threading
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import Image

_LOCK = threading.RLock()
_IMPORT_LOCK = threading.Lock()
_PREFIX = "danbooru_history"
_GROUPS = ("all", "quality_meta", "count", "character", "series", "artist", "general")
_MAX_BYTES = 64 * 1024 * 1024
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
    if not path.exists():
        _atomic(path, raw)
    return {"path": relative, "sha256": sha, "width": width, "height": height,
            "mime": mime, "bytes": len(raw)}


def _valid_file(pid, data):
    try:
        return bool(data and archive_path(pid, data["path"]).is_file())
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _download(url):
    """Use the plugin's bounded CDN cache and existing guarded session."""
    from . import danbooru_browser as db
    from .security_policy import require_https, raster_type
    if not url:
        return None
    try:
        require_https(url, ("donmai.us",))
        path = Path(db._cdn_cache_path(url))
        if path.is_file() and path.stat().st_size <= _MAX_BYTES:
            raw = path.read_bytes()
            raster_type(raw)
            with Image.open(BytesIO(raw)) as im:
                im.verify()
            return raw
    except (OSError, ValueError, SyntaxError):
        pass
    try:
        require_https(url, ("donmai.us",))
        with db._CDN_SESSION.get(url, timeout=(5, 20), stream=True,
                                 allow_redirects=False) as response:
            if response.status_code != 200:
                return None
            data = bytearray()
            for chunk in response.iter_content(256 * 1024):
                data.extend(chunk)
                if len(data) > _MAX_BYTES:
                    return None
            raw = bytes(data)
            raster_type(raw)
            with Image.open(BytesIO(raw)) as im:
                im.verify()
            return raw
    except Exception:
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
                for key in ("file_url", "large_file_url", "preview_file_url", "media_asset", "file_ext"):
                    if not current.get(key) and (old.get("post") or {}).get(key):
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
            "original": [current.get("file_url")],
            "reference": [current.get("large_file_url"), current.get("preview_file_url"),
                          current.get("file_url")],
        }
        variants = (current.get("media_asset") or {}).get("variants") or []
        if current.get("file_ext") in ("mp4", "webm", "gif") or "ugoira" in tags:
            urls["reference"] = [v.get("url") for v in sorted(
                (v for v in variants if isinstance(v, dict) and v.get("type") != "original"),
                key=lambda v: -(v.get("width") or 0))] + urls["reference"]
        fetched = {}
        for kind, candidates in urls.items():
            existing = meta["files"].get(kind)
            # The original URL is immutable by post hash; avoid a repeat download.
            first = next((u for u in candidates if u), None)
            if _valid_file(pid, existing) and (not first or existing.get("url") == first):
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
                    if _valid_file(pid, prior) and prior.get("sha256") == hashlib.sha256(raw).hexdigest():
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
        if not meta.get("use_count"):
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


def prepare_prompt(prompt):
    """Attach exact archive paths and saved tag groups to the outgoing API prompt."""
    pids = set()
    files = set()
    for ins, data, settings, items in selected(prompt):
        data.pop("_archive", None)
        archives = {}
        for pid, hint in items.items():
            meta = prepare(pid, hint)
            pids.add(pid)
            candidates = meta["files"]
            chosen = candidates.get("original") if settings.get("original_resolution") else candidates.get("reference")
            if not _valid_file(pid, chosen):
                chosen = candidates.get("reference") or candidates.get("original")
            if not _valid_file(pid, chosen):
                chosen = candidates.get("original")
            entry = {"groups": meta["classified"], "path": None}
            if data.get("image_connected", True):
                entry["path"] = chosen["path"]
                files.add(chosen["path"])
            archives[pid] = entry
        if archives:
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


def list_entries(query=""):
    if not root().is_dir():
        return []
    terms = query.casefold().split()
    out = []
    for directory in root().iterdir():
        if not directory.is_dir() or directory.is_symlink() or not directory.name.isdigit():
            continue
        meta = read(directory.name)
        if not meta or not meta.get("use_count"):
            continue
        post = meta.get("post") or {}
        haystack = (str(meta["id"]) + " " + post.get("tag_string", "")).casefold()
        if not all(t in haystack for t in terms):
            continue
        files = meta.get("files") or {}
        out.append({"id": meta["id"], "tags": post.get("tag_string", ""),
                    "file_url": post.get("file_url", ""),
                    "large_url": post.get("large_file_url", ""),
                    "preview_url": post.get("preview_file_url", ""),
                    "classified": meta.get("classified", {}),
                    "first_used": meta.get("first_used"), "last_used": meta.get("last_used"),
                    "use_count": meta["use_count"], "original_saved": _valid_file(meta["id"], files.get("original"))})
    return sorted(out, key=lambda m: m.get("last_used") or "", reverse=True)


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
