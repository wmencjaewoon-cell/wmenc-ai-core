import re
from unicodedata import normalize
from urllib.parse import unquote, urlsplit

from app.schemas import ImageResult
from app.search_results import authoritative_domain, clean_text, public_url, result_score, url_key

_RESOLUTION = re.compile(r"([0-9]{1,6})\s*[x×X*]\s*([0-9]{1,6})")
_MEDIA_PATH = re.compile(r"\.(?:jpe?g|png|webp|gif|avif|bmp|svg|tiff?|mp4)$", re.IGNORECASE)
_TOKENS = re.compile(r"[^\W_]+", re.UNICODE)
_GENERAL_TERMS = {
    "방법", "교체", "참고", "사진", "이미지", "실물", "모양", "종류", "부품", "공구", "원인", "설치", "수리",
    "보여줘", "알려줘", "how", "to", "a", "of", "the", "repair", "replacement", "image", "photo",
}
_ADJUSTABLE = ("몽키 스패너", "멍키 스패너", "몽키 렌치", "멍키 렌치", "조절식 스패너", "가변 스패너",
               "adjustable wrench", "adjustable spanner", "monkey wrench", "crescent wrench")
_HEX_KEY = ("육각 렌치", "육각 키", "헥스 렌치", "앨런 키", "allen key", "allen wrench", "hex key", "hex wrench")
_TOILET = ("변기", "양변기", "좌변기", "toilet", "water closet")
_TOILET_PLUMBING = (
    "누수", "물샘", "물이 새", "연결부", "급수", "물탱크", "수조", "패킹", "배수", "누출",
    "leak", "leaking", "water tank", "tank bolt", "fill valve", "shut off valve", "water supply",
    "gasket", "flange", "seal",
)
_SUBJECTS = (
    _ADJUSTABLE, _HEX_KEY, _TOILET,
    ("샤워기 호스", "샤워 호스", "샤워 줄", "샤워기 줄", "샤워기 헤드 줄", "shower hose"),
    ("경첩", "힌지", "hinge"),
    ("거실장", "tv장", "tv stand", "media console", "tv cabinet"),
    ("거실", "living room", "living space"),
    ("책상", "desk", "writing table"),
)
_POSITIONS = (
    (("앞쪽", "전면", "front"), ("뒤쪽", "후면", "rear", "back side")),
    (("왼쪽", "좌측", "left side"), ("오른쪽", "우측", "right side")),
    (("아래", "하부", "밑부분", "밑쪽", "bottom", "underneath"),
     ("위쪽", "상부", "윗부분", "top side")),
)


def _dimension(value: object) -> int | None:
    if type(value) is int:
        return value if 1 <= value <= 999999 else None
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,6}", value.strip()):
        return int(value) or None
    return None


def _first_url(
    item: dict, keys: tuple[str, ...], *, exclude: tuple[str | None, ...] = (), page: bool = False,
) -> str | None:
    asset_keys = {url_key(url) for url in exclude if url}
    for key in keys:
        url = public_url(item.get(key))
        if url and url_key(url) not in asset_keys and not (page and _MEDIA_PATH.search(urlsplit(url).path)):
            return url
    return None


def _lexical(text: str) -> str:
    return " ".join(_TOKENS.findall(normalize("NFKC", text).casefold()))


def _mentions(text: str, term: str) -> bool:
    term = _lexical(term)
    if not term.isascii():
        return term.replace(" ", "") in text.replace(" ", "")
    return bool(re.search(rf"(?<!\w){re.escape(term)}s?(?!\w)", text))


def _any_term(text: str, terms: tuple[str, ...]) -> bool:
    return any(_mentions(text, term) for term in terms)


def _metadata_score(
    query: str, subject: tuple[str, ...], words: tuple[str, ...], title: str, metadata: str,
) -> float | None:
    matched = sum(_mentions(metadata, word) for word in words)
    if subject and not _any_term(metadata, subject):
        return None
    if not subject and matched < (2 if len(words) >= 3 else 1):
        return None
    if subject == _TOILET and _any_term(query, _TOILET_PLUMBING) and not _any_term(metadata, _TOILET_PLUMBING):
        return None

    relevance = matched + sum(_mentions(title, word) for word in words)
    if subject:
        relevance += 3 if _any_term(title, subject) else 1
    for pair in _POSITIONS:
        for term, opposite in (pair, tuple(reversed(pair))):
            if _any_term(query, term):
                if _any_term(title, opposite) and not _any_term(metadata, term):
                    return None
                relevance += 2 if _any_term(metadata, term) else 0
    return relevance


def rank_images(raw: list[object], query: str, limit: int) -> list[ImageResult]:
    normalized_query = _lexical(query)
    subject = next((terms for terms in _SUBJECTS if _any_term(normalized_query, terms)), ())
    terms = tuple(dict.fromkeys(word for word in normalized_query.split() if len(word) >= 2))
    words = tuple(word for word in terms if word not in _GENERAL_TERMS) or terms
    candidates = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        image = _first_url(item, ("img_src", "image_url", "image_src", "rawImageUrl", "image"))
        if image is None:
            continue
        title = clean_text(item.get("title"), 220) or None
        description = clean_text(item.get("content"), 600) or clean_text(item.get("description"), 600) or None
        thumbnail = _first_url(item, ("thumbnail_src", "thumbnail_url", "thumbnail", "thumbnailUrl"))
        source = _first_url(
            item, ("source_url", "page_url", "context_url", "url", "source"), exclude=(image, thumbnail), page=True,
        )
        host = urlsplit(source).hostname if source else None
        page_path = unquote(urlsplit(source).path)[:250] if source else ""
        asset_subject = unquote(urlsplit(image).path)[:250] if not (title or description) else ""
        metadata = _lexical(" ".join((title or "", description or "", page_path, asset_subject)))
        relevance = _metadata_score(normalized_query, subject, words, _lexical(title or ""), metadata)
        if relevance is None:
            continue
        width = _dimension(item.get("width")) or _dimension(item.get("img_width"))
        height = _dimension(item.get("height")) or _dimension(item.get("img_height"))
        resolution = _RESOLUTION.search(clean_text(item.get("resolution"), 60))
        if resolution:
            width = width or _dimension(resolution[1])
            height = height or _dimension(resolution[2])
        engine = clean_text(item.get("engine"), 80)
        if not engine and isinstance(item.get("engines"), list):
            engine = next((engine for name in item["engines"] if (engine := clean_text(name, 80))), "")
        score = max(result_score(item.get("score")) or 0, 0)
        relevance += 0.5 * score / (1 + score) + 0.2 / (index + 1)
        if host:
            relevance += 0.25 if authoritative_domain(host) else 0.1
        candidates.append((relevance, ImageResult(
            id=1, title=title, image_url=image, thumbnail_url=thumbnail,
            source_url=source, source_domain=host,
            engine=engine or None, width=width, height=height, description=description,
        )))

    images = []
    seen = set()
    for _, image in sorted(candidates, key=lambda candidate: candidate[0], reverse=True):
        key = url_key(image.image_url)
        if key in seen:
            continue
        seen.add(key)
        images.append(image.model_copy(update={"id": len(images) + 1}))
        if len(images) == limit:
            break
    return images
