import math
import re
import unicodedata
from html import unescape
from ipaddress import ip_address
from urllib.parse import parse_qsl, urlsplit

_HTML_TAG = re.compile(r"<[^>]*>")
_TRACKING_PARAMS = {"fbclid", "gclid", "msclkid", "mc_cid", "mc_eid"}
_DOMAIN_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_NONPUBLIC_SUFFIXES = (
    ".local", ".localhost", ".localdomain", ".internal", ".lan", ".corp", ".home.arpa",
    ".test", ".invalid", ".onion", ".nip.io", ".sslip.io", ".localtest.me",
)
_AUTHORITATIVE_DOMAINS = (
    "go.kr", "gov", "ac.kr", "edu", "iso.org", "ks.or.kr", "python.org", "apple.com",
    "microsoft.com", "samsung.com", "lg.com", "bosch.com", "kccworld.co.kr", "kccglass.co.kr",
    "makita.com", "dewalt.com", "daikin.com", "siemens.com", "se.com",
)


def authoritative_domain(host: str) -> bool:
    return any(host == domain or host.endswith("." + domain) for domain in _AUTHORITATIVE_DOMAINS)


def clean_text(value: object, length: int) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(_HTML_TAG.sub(" ", unescape(value)).split())[:length]


def public_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or "\\" in value or any(
        char.isspace() or unicodedata.category(char).startswith("C") for char in value
    ):
        return None
    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").rstrip(".")
        if parts.scheme not in {"http", "https"} or not host or "%" in host or parts.username is not None:
            return None
        if parts.port == 0:
            return None
    except ValueError:
        return None
    try:
        address = ip_address(host)
    except ValueError:
        try:
            hostname = host.encode("idna").decode("ascii").lower()
        except UnicodeError:
            return None
        labels = hostname.split(".")
        if len(labels) < 2 or not all(_DOMAIN_LABEL.fullmatch(label) for label in labels):
            return None
        if hostname.endswith(_NONPUBLIC_SUFFIXES) or hostname in {"localtest.me", "lvh.me", "nip.io", "sslip.io"}:
            return None
        if re.fullmatch(r"\d+|0x[0-9a-f]+", labels[-1]):
            return None
    else:
        if not address.is_global or address.is_multicast or address.is_reserved:
            return None
    return value


def url_key(url: str) -> tuple[str, int | None, str, tuple[tuple[str, str], ...]]:
    parts = urlsplit(url)
    host = (parts.hostname or "").rstrip(".").encode("idna").decode("ascii").removeprefix("www.")
    query = tuple(sorted(
        (key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in _TRACKING_PARAMS
    ))
    port = None if parts.port == {"http": 80, "https": 443}[parts.scheme] else parts.port
    return host, port, parts.path.rstrip("/"), query


def result_score(value: object) -> float | None:
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return None
    try:
        score = float(value)
    except (ValueError, OverflowError):
        return None
    return score if math.isfinite(score) else None
