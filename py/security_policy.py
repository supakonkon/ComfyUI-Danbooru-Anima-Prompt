"""Outbound URL policy for the maintained fork.

Only HTTPS to named service domains; no credentials in URLs or custom ports.
Callers must disable redirects. This trusts DNS for the named service domains;
it is not a network sandbox.
"""
from urllib.parse import urlsplit

BOORU_DOMAINS = ("donmai.us", "gelbooru.com")
ADEX_DOMAINS = ("animadex.net", "mooshieblob.com")


def require_https(url, domains=BOORU_DOMAINS):
    if not isinstance(url, str) or any(ord(c) < 33 or c == "\\" for c in url):
        raise ValueError("Invalid outbound URL")
    p = urlsplit(url)
    host = (p.hostname or "").lower()
    if (p.scheme != "https" or p.username is not None or
            p.password is not None or p.port not in (None, 443) or
            not any(host == d or host.endswith("." + d) for d in domains)):
        raise ValueError("Outbound URL not allowed")
    return url


def raster_type(data):
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    if len(data) >= 16 and data[4:8] == b"ftyp" and data[8:12] in (b"avif", b"avis"):
        return "image/avif"
    raise ValueError("Non-raster response blocked")


def image_path(root, name):
    """Resolve a single raster-image filename within a fixed directory."""
    from pathlib import Path
    if not isinstance(name, str) or not name or "/" in name or "\\" in name or name in (".", ".."):
        raise ValueError("Invalid image filename")
    base = Path(root).resolve()
    path = base / name
    if path.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif"):
        raise ValueError("Invalid image extension")
    if path.is_symlink() or path.resolve().parent != base:
        raise ValueError("Image path outside its directory")
    return path


def raster_response(root, name):
    """Serve bounded raster data; do not serve arbitrary files or active HTML."""
    from aiohttp import web
    try:
        path = image_path(root, name)
        with path.open("rb") as stream:
            data = stream.read(16 * 1024 * 1024 + 1)
        if len(data) > 16 * 1024 * 1024:
            raise ValueError("Image too large")
        return web.Response(body=data, content_type=raster_type(data),
                            headers={"X-Content-Type-Options": "nosniff"})
    except (OSError, ValueError):
        return web.Response(status=404)
