"""NAS-local image tagger adapter; no image bytes leave the shared namespace."""
import math
from . import danbooru_history as history
from .user_tag_config import normalize_tag


def candidates(pid):
    import requests
    meta = history.read(pid)
    if meta:
        try:
            entry = history.choose_image(meta, original_resolution=True)
        except RuntimeError:
            entry = history.choose_image(meta, original_resolution=False)
        path = history.archive_path(pid, entry["path"])
        if path.stat().st_size > history._MAX_BYTES:
            raise ValueError("Image exceeds 64 MiB")
        raw = path.read_bytes()
    else:
        meta = history._preview_meta(pid)
        post = meta["post"]
        raw = None
        for url in dict.fromkeys([history._original_url(post), post.get("large_file_url"), post.get("preview_file_url")]):
            if url:
                raw = history._download(url)
                if raw:
                    break
        if not raw:
            raise RuntimeError("WD14: no image available")
    try:
        with requests.Session() as session:
            # Do not use environment proxies or follow redirects for private images.
            session.trust_env = False
            response = session.post("http://127.0.0.1:8190/predict", data=raw,
                headers={"Content-Type": "application/octet-stream"},
                timeout=(3, 900), allow_redirects=False)
            result = response.json()
            if response.status_code != 200:
                raise RuntimeError("WD14: " + str(result.get("error", "inference failed")))
            rows = result["tags"]
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        raise RuntimeError("WD14 サイドカーに接続できません。起動状態を確認してください。") from exc
    tags = []
    for row in rows[:2000]:
        score = float(row["confidence"])
        tag = normalize_tag(row["tag"])
        if math.isfinite(score) and 0 <= score <= 1 and history._valid_manual_tag(tag):
            tags.append((tag, score))
    return {"tags": history._describe_tags(meta, tags, 0), "model": result.get("model"),
            "backend": result.get("backend")}
