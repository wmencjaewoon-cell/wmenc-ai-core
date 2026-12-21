import asyncio
import re
from collections import OrderedDict
from hashlib import sha256
from io import BytesIO
from time import monotonic
from urllib.parse import parse_qsl, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpx
from PIL import Image

from app.product_merchants import manufacturer_for_host, merchant_for_host
from app.product_pages import _PAGE_HOSTS
from app.product_results import product_image
from app.public_http import public_ipv4
from app.search_results import url_key

_AGENT = "WMAI-Products/1.0"
_IMAGE_DOMAINS = (
    "coupangcdn.com", "gmarket.com", "gmarket.co.kr", "auction.co.kr", "esmplus.com", "11st.co.kr", "011st.com",
    "pstatic.net", "phinf.naver.net", "ssgcdn.com", "cafe24img.com", "cafe24.com", "ohou.se", "speedgabia.com",
    "esellersimg.co.kr", "cdn.daisomall.co.kr",
)
_RASTER_TYPES = {
    "image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP", "image/avif": "AVIF", "image/gif": "GIF",
}
_NO_IMAGE = re.compile(r"\b(?:noai|noimageindex|nosnippet)\b", re.I)
_MAX_BYTES = 2_000_000


def _thumbnail_source(url: str) -> str:
    parts = urlsplit(url)
    if parts.netloc == "search.pstatic.net" and parts.path in {"/sunny", "/sunny/"}:
        return dict(parse_qsl(parts.query)).get("src", url)
    return url


def image_key(url: str) -> tuple:
    host, port, path, params = url_key(_thumbnail_source(url))
    if host.endswith(".coupangcdn.com") and "/image/" in path:
        # Different resolutions of the same catalogue asset have one image path.
        return "coupangcdn.com", path[path.index("/image/"):]
    return host, port, path, params


def approved_image_asset(value: object, source_url: str) -> str | None:
    image = product_image(value)
    if not image:
        return None
    direct = product_image(_thumbnail_source(image))
    if not direct or len(direct) > 1800:
        return None
    parts = urlsplit(direct)
    host = parts.hostname or ""
    source = urlsplit(source_url).hostname or ""
    same_store = host.removeprefix("www.") == source.removeprefix("www.") and (
        source in _PAGE_HOSTS or merchant_for_host(source) or manufacturer_for_host(source)
    )
    if not same_store and not any(host == domain or host.endswith("." + domain) for domain in _IMAGE_DOMAINS):
        return None
    return urlunsplit(("https", host, parts.path, parts.query, ""))


def _image_digest(content: bytes, image_type: str) -> str | None:
    try:
        with Image.open(BytesIO(content), formats=(image_type,)) as image:
            width, height = image.size
            if min(width, height) < 64 or width * height > 16_000_000 or max(width, height) > 6 * min(width, height):
                return None
            image.verify()
        with Image.open(BytesIO(content), formats=(image_type,)) as image:
            image.load()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return None
    return sha256(content).hexdigest()


class PublicProductImageAssets:
    def __init__(self) -> None:
        self._robots: OrderedDict[str, tuple[float, RobotFileParser | None, str | None]] = OrderedDict()
        self._robots_lock = asyncio.Lock()
        self._slots = asyncio.Semaphore(2)

    async def verify(self, value: str, source_url: str) -> tuple[str, str | None, str | None]:
        url = approved_image_asset(value, source_url)
        if not url:
            return "unsafe_asset", None, None
        host = urlsplit(url).hostname
        assert host
        try:
            async with asyncio.timeout(2.4), self._slots:
                if reason := await self._robots_reason(host, url):
                    return reason, None, None
                code, content, image_type = await self._get(url, robots=False)
                if code != "ok" or not image_type:
                    return code, None, None
                digest = _image_digest(content, image_type)
                return ("loadable", url, digest) if digest else ("invalid_image", None, None)
        except (TimeoutError, httpx.TimeoutException):
            return "asset_timeout", None, None
        except (httpx.HTTPError, OSError, ValueError):
            return "asset_connection_error", None, None

    async def _robots_reason(self, host: str, url: str) -> str | None:
        async with self._robots_lock:
            saved = self._robots.get(host)
            if not saved or saved[0] <= monotonic():
                status, body, _ = await self._get(f"https://{host}/robots.txt", robots=True)
                rules = None
                reason = None
                if status == "ok" and not body.lstrip().startswith(b"<"):
                    rules = RobotFileParser()
                    rules.parse(body.decode("utf-8-sig", errors="replace").splitlines())
                elif status != "missing":
                    reason = "robots_access_denied" if status == "asset_access_denied" else "robots_unavailable"
                saved = self._robots[host] = (monotonic() + (300 if reason else 3600), rules, reason)
                if len(self._robots) > 128:
                    self._robots.popitem(last=False)
            self._robots.move_to_end(host)
        if saved[1] and not saved[1].can_fetch(_AGENT, url):
            return "robots_disallowed"
        return saved[2]

    async def _get(self, url: str, *, robots: bool) -> tuple[str, bytes, str | None]:
        target = httpx.URL(url)
        host = target.host
        address = await public_ipv4(host)
        if not address:
            return "unsafe_asset", b"", None
        limit = 65_536 if robots else _MAX_BYTES
        headers = {"Host": host, "User-Agent": _AGENT, "Accept-Encoding": "identity",
                   "Accept": "text/plain" if robots else ", ".join(_RASTER_TYPES)}
        async with httpx.AsyncClient(timeout=2.2, trust_env=False, follow_redirects=False) as client:
            async with client.stream("GET", target.copy_with(host=address), headers=headers,
                                     extensions={"sni_hostname": host}) as response:
                status = response.status_code
                if status in {401, 403, 429}:
                    return "asset_access_denied", b"", None
                if status in {404, 410}:
                    return "missing", b"", None
                if status != 200 or _NO_IMAGE.search(response.headers.get("x-robots-tag", "")):
                    return "asset_unavailable", b"", None
                mime = response.headers.get("content-type", "").partition(";")[0].strip().casefold()
                image_type = _RASTER_TYPES.get(mime)
                if (not robots and not image_type) or response.headers.get("content-encoding", "identity").casefold() not in {"", "identity"}:
                    return "asset_content_type", b"", None
                size = response.headers.get("content-length", "")
                if size.isdecimal() and int(size) > limit:
                    return "asset_size_limit", b"", None
                data = bytearray()
                async for chunk in response.aiter_raw(chunk_size=8192):
                    if len(data) + len(chunk) > limit:
                        return "asset_size_limit", b"", None
                    data.extend(chunk)
                return "ok", bytes(data), image_type
