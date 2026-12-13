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
