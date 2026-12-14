import asyncio
import re
import socket
from collections import OrderedDict
from dataclasses import dataclass
from ipaddress import ip_address
from time import monotonic
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpx

from app.search_results import public_url

_AGENT = "WMAI-News/1.0"
_OFFICIAL = {"www.korea.kr", "www.molit.go.kr"}
_RESTRICTED_PUBLISHERS = ("yna.co.kr", "fnnews.com")
_ARTICLES = {
    "www.korea.kr": r"/(?:briefing/pressReleaseView|news/policyNewsView)\.do",
    "www.molit.go.kr": r"/USR/NEWS/m_71/dtl\.jsp",
    "news.sbs.co.kr": r"/news/endPage\.do",
    "news.kbs.co.kr": r"/news/pc/view/view\.do",
    "imnews.imbc.com": r"/(?:replay|news)/[\w/-]+\.html",
    "news.jtbc.co.kr": r"/article/[\w-]+",
    "www.kharn.kr": r"/news/article\.html",
    "www.etnews.com": r"/\d{10,18}",
    "www.newsis.com": r"/view/[\w-]+",
    "www.mbn.co.kr": r"/news/[a-z-]+/\d+",
    "www.hankyung.com": r"/article/\d{10,20}",
    "www.sedaily.com": r"/NewsView/[A-Za-z0-9]+",
    "www.mk.co.kr": r"/news/[a-z-]+/\d+",
    "www.edaily.co.kr": r"/News/Read(?:/[\w-]+)?",
    "www.donga.com": r"/news/[\w/-]+/article/all/\d+/\d+",
    "www.dnews.co.kr": r"/(?:uhtml/view|m_home/view(?:_dnews)?)\.jsp",
    "news.seoul.go.kr": r"/citybuild/archives/\d+",
    "www.etoday.co.kr": r"/news/view/\d+",
    "www.sentv.co.kr": r"/article/view/sentv\d+",
    "www.kyungjeilbo.com": r"/view/\d+",
}
_HOST_ALIASES = {"korea.kr": "www.korea.kr", "molit.go.kr": "www.molit.go.kr",
                 "kharn.kr": "www.kharn.kr", "etnews.com": "www.etnews.com",
                 "newsis.com": "www.newsis.com", "hankyung.com": "www.hankyung.com",
                 "donga.com": "www.donga.com", "sedaily.com": "www.sedaily.com", "mk.co.kr": "www.mk.co.kr",
                 "dnews.co.kr": "www.dnews.co.kr", "m.dnews.co.kr": "www.dnews.co.kr", "etoday.co.kr": "www.etoday.co.kr",
                 "sentv.co.kr": "www.sentv.co.kr", "kyungjeilbo.com": "www.kyungjeilbo.com"}
_FEEDS = {
    "www.molit.go.kr": r"/(?:dev/board/board_rss\.jsp|USR/p_etc_rsssvc/m_123/ers\.jsp)",
}
_QUERY_KEYS = frozenset({"newsId", "news_id", "id", "ncd", "no", "ncode", "idxno", "articleId", "artId", "cntnId", "cId",
                         "mediaCodeNo", "repCode", "repCodeType", "rss_id", "NCD"})
_REDIRECTS = {301, 302, 303, 307, 308}
_MAX_BYTES = 650_000
_MAX_SAVED = 48
_END_HEAD = re.compile(rb"</head\s*>|<body\b", re.I)
_PREVIEW_RESTRICTED = re.compile(r"\b(?:nosnippet|noai)\b", re.I)


def restricted_publisher(url: str) -> bool:
    host = (urlsplit(url).hostname or "").rstrip(".")
    return any(host == domain or host.endswith("." + domain) for domain in _RESTRICTED_PUBLISHERS)


def permitted_news_url(value: str, purpose: str) -> str | None:
    safe = public_url(value)
    if not safe or len(safe) > 1800 or restricted_publisher(safe):
        return None
    parts = urlsplit(safe)
    host = _HOST_ALIASES.get(parts.hostname, parts.hostname)
    if parts.port not in (None, 443) or not host:
        return None
    path = parts.path
    if purpose == "robots":
        if host not in _ARTICLES and host not in _FEEDS:
            return None
        return f"https://{host}/robots.txt" if path == "/robots.txt" else None
    if purpose == "official_list":
        allowed = host == "www.korea.kr" and path in {"/briefing/pressReleaseList.do", "/news/policyNewsList.do"}
    else:
        pattern = (_FEEDS if purpose == "feed" else _ARTICLES).get(host)
        allowed = bool(pattern and re.fullmatch(pattern, path))
    if not allowed:
        return None
    params = [(key, target) for key, target in parse_qsl(parts.query, max_num_fields=32)
              if key in _QUERY_KEYS and re.fullmatch(r"[A-Za-z0-9_-]{1,50}", target)]
    if purpose == "article" and path.endswith((".do", ".html", ".jsp")) and host in {
        "www.korea.kr", "www.molit.go.kr", "news.sbs.co.kr", "news.kbs.co.kr", "www.kharn.kr", "www.dnews.co.kr",
    } and not params:
        return None
    return urlunsplit(("https", host, path, urlencode(params), ""))


async def _public_address(host: str) -> str | None:
    # Resolve only approved news hosts. The HTTPS connection uses the validated IPv4
    # address and the original hostname for both SNI and certificate verification.
    records = await asyncio.get_running_loop().getaddrinfo(host, 443, family=socket.AF_INET, type=socket.SOCK_STREAM)
    addresses = [ip_address(record[4][0]) for record in records]
    if not addresses or any(not address.is_global or address.is_multicast or address.is_reserved for address in addresses):
        return None
    return str(addresses[0])


@dataclass(frozen=True, slots=True)
class NewsPage:
    url: str
    status: int
    content: bytes = b""
    preview_restricted: bool = False


class PublicNewsClient:
    def __init__(self, timeout: float) -> None:
        self._timeout = min(timeout, 4.0)
        self._slots = asyncio.Semaphore(4)
        self._cache: OrderedDict[str, tuple[float, NewsPage]] = OrderedDict()
        self._robots: dict[str, tuple[float, RobotFileParser | None, bool]] = {}
        self._robots_locks: dict[str, asyncio.Lock] = {}

    async def fetch(self, url: str, purpose: str) -> NewsPage | None:
        try:
            approved = permitted_news_url(url, purpose)
        except ValueError:
            return None
        if not approved:
            return None
        try:
            async with asyncio.timeout(self._timeout):
                for _ in range(3):
                    if not await self._permitted_by_robots(approved):
                        return None
                    cached = self._cache.get(approved)
                    if cached and cached[0] > monotonic():
                        self._cache.move_to_end(approved)
                        return cached[1]
                    async with self._slots:
                        page = await self._get(approved, _MAX_BYTES)
                    if page is None or page.status not in _REDIRECTS:
                        if page and page.status == 200:
                            self._cache[approved] = (monotonic() + 300, page)
                            if len(self._cache) > _MAX_SAVED:
                                self._cache.popitem(last=False)
                        return page
                    redirected = permitted_news_url(urljoin(approved, page.url), purpose)
                    if not redirected or redirected == approved or urlsplit(page.url).scheme == "http":
                        return None
                    approved = redirected
        except (TimeoutError, httpx.HTTPError, OSError, ValueError):
            return None
        return None

    async def _permitted_by_robots(self, url: str) -> bool:
        host = urlsplit(url).hostname
        assert host is not None
        async with self._robots_locks.setdefault(host, asyncio.Lock()):
            entry = self._robots.get(host)
            if not entry or entry[0] <= monotonic():
                async with self._slots:
                    page = await self._get(f"https://{host}/robots.txt", 65_536)
                rules = None
                allowed = bool(page and page.status in {404, 410})
                if page and page.status == 200:
                    rules = RobotFileParser()
                    rules.parse(page.content.decode("utf-8", errors="replace").splitlines())
                entry = (monotonic() + (3600 if rules or allowed else 60), rules, allowed)
                self._robots[host] = entry
        return entry[1].can_fetch(_AGENT, url) if entry[1] else entry[2]

    async def _get(self, url: str, limit: int) -> NewsPage | None:
        target = httpx.URL(url)
        host = target.host
        address = await _public_address(host)
        if not address:
            return None
        headers = {"Host": host, "User-Agent": _AGENT, "Accept-Encoding": "identity",
                   "Accept": "application/rss+xml, application/xml, text/html, text/plain;q=0.9"}
        # A fresh client avoids reusing a connection opened for another hostname
        # when different approved hosts share the same public IP.
        async with httpx.AsyncClient(timeout=self._timeout, trust_env=False, follow_redirects=False) as client:
            async with client.stream("GET", target.copy_with(host=address), headers=headers,
                                     extensions={"sni_hostname": host}) as response:
                status = response.status_code
                if status in _REDIRECTS:
                    location = response.headers.get("location", "")
                    return NewsPage(location, status) if location and len(location) <= 1800 else None
                if status != 200:
                    return NewsPage(url, status)
                if target.path != "/robots.txt" and _PREVIEW_RESTRICTED.search(response.headers.get("x-robots-tag", "")):
                    return NewsPage(url, status, preview_restricted=True)
                encoding = response.headers.get("content-encoding", "identity").lower()
                length = response.headers.get("content-length")
                if encoding not in {"", "identity"} or (length and length.isdecimal() and int(length) > limit):
                    return None
                content = bytearray()
                metadata_only = host not in _OFFICIAL and target.path != "/robots.txt"
                async for chunk in response.aiter_raw(chunk_size=8192):
                    if len(content) + len(chunk) > limit:
                        return None
                    offset = max(0, len(content) - 16)
                    content.extend(chunk)
                    if metadata_only and (end := _END_HEAD.search(content, offset)):
                        return NewsPage(url, status, bytes(content[:end.start()]))
                return NewsPage(url, status, bytes(content))


def official_body_allowed(url: str) -> bool:
    return urlsplit(url).hostname in _OFFICIAL
