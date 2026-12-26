# Copyright (c) 2025 Mohd Zain. SurfMind Backend.
# Licensed under the PolyForm Noncommercial License 1.0.0 (see LICENSE).
# Commercial use requires a separate license: https://surfmind.docschat.in/contact

"""URL normalization for saved links.

Two URLs that point at the same page should collapse to one saved link:
tracking parameters, fragments, a trailing slash, and host/scheme casing
all vary without changing the page. Used for saved links only — `pages`
still de-duplicates on a hash of the raw URL (`ingestion._hash_url`), which
is a separate, already-shipped constraint this must not change.
"""

import hashlib
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

MAX_URL_LENGTH = 2048
_TRACKING_PARAMS = {
    "fbclid",
    "gclid",
    "dclid",
    "msclkid",
    "mc_cid",
    "mc_eid",
    "igshid",
    "yclid",
    "_ga",
    "ref_src",
}
_TRACKING_PREFIXES = ("utm_",)


def _is_tracking(key: str) -> bool:
    """Whether a query parameter only carries tracking, not page identity."""
    lowered = key.lower()
    return lowered in _TRACKING_PARAMS or lowered.startswith(_TRACKING_PREFIXES)


def normalize_url(url: str) -> str:
    """Return a canonical form of `url`, or raise `ValueError` if unusable.

    Only http/https URLs with a host are accepted. Drops the fragment and
    tracking parameters, sorts the remaining parameters, lowercases scheme
    and host, and strips a trailing slash from non-root paths.
    """
    url = (url or "").strip()
    if not url or len(url) > MAX_URL_LENGTH:
        raise ValueError("invalid url")
    parts = urlsplit(url)
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise ValueError("invalid url")

    query = sorted(
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not _is_tracking(k)
    )
    path = parts.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/") or "/"

    host = parts.hostname.lower()
    if parts.port and parts.port not in (80, 443):
        host = f"{host}:{parts.port}"
    return urlunsplit((parts.scheme.lower(), host, path, urlencode(query), ""))


def domain_of(url: str) -> str:
    """Hostname of `url` without a leading `www.`, or "" if unparseable."""
    try:
        host = urlsplit(url.strip()).hostname or ""
    except ValueError:
        return ""
    host = host.lower()
    return host[4:] if host.startswith("www.") else host


def url_match_hash(url: str) -> str:
    """Match key for scoped search: first 16 bytes of SHA-256 of the
    normalized URL, as 32 lowercase hex characters. Raises `ValueError` for
    a URL `normalize_url` rejects."""
    return hashlib.sha256(normalize_url(url).encode("utf-8")).hexdigest()[:32]
