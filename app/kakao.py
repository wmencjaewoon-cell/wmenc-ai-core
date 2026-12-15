import math
from urllib.parse import urlsplit, urlunsplit

import httpx

from app.config import Settings
from app.errors import ApiError
from app.provider_http import provider_json
from app.search_results import clean_text, public_url
from app.tool_schema import NearbyPlace

KAKAO_MAX_RADIUS_M = 20_000


def coordinate(value: object, limit: int) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and -limit <= number <= limit else None


def coordinates(row: dict) -> tuple[float, float] | None:
    lat, lng = coordinate(row.get("y"), 90), coordinate(row.get("x"), 180)
    return (lat, lng) if lat is not None and lng is not None else None


def distance_m(origin: tuple[float, float], destination: tuple[float, float]) -> int:
    lat1, lng1, lat2, lng2 = (math.radians(value) for value in (*origin, *destination))
    arc = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return round(12_742_000 * math.asin(math.sqrt(min(1, arc))))


def _map_url(value: object) -> str | None:
    url = public_url(value)
    if url is None:
        return None
    parts = urlsplit(url)
    if parts.hostname not in {"place.map.kakao.com", "map.kakao.com"}:
        return None
    return urlunsplit(("https", parts.hostname, parts.path, parts.query, parts.fragment))


class KakaoLocalClient:
    def __init__(self, settings: Settings) -> None:
        self._timeout = settings.provider_timeout
        key = settings.kakao_rest_api_key
        self._http = httpx.AsyncClient(
            base_url="https://dapi.kakao.com/v2/local/search/", trust_env=False, follow_redirects=False,
            timeout=self._timeout, headers={"Authorization": f"KakaoAK {key.get_secret_value()}"},
        ) if key is not None else None

    @property
    def enabled(self) -> bool:
        return self._http is not None

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()

    async def _documents(self, endpoint: str, params: dict[str, str | int]) -> list[dict]:
        if self._http is None:
            raise ApiError(503, "kakao_unconfigured", "카카오 지역검색이 설정되지 않았습니다.")
        data = await provider_json(self._http, endpoint, params, self._timeout, "kakao")
        documents = data.get("documents")
        if not isinstance(documents, list):
            raise ApiError(502, "kakao_invalid_response", "카카오 지역검색 결과 형식이 올바르지 않습니다.")
        return [item for item in documents if isinstance(item, dict)]

    async def geocode_region(self, region: str) -> tuple[float, float] | None:
        endpoint = "keyword.json" if region.endswith("역") else "address.json"
        rows = await self._documents(endpoint, {"query": region, "size": 3})
        points = list(dict.fromkeys(point for row in rows if (point := coordinates(row)) is not None))
        return points[0] if len(points) == 1 else None

    async def search(self, query: str, center: tuple[float, float], radius: int) -> list[tuple[str, NearbyPlace]]:
        lat, lng = center
        radius = min(radius, KAKAO_MAX_RADIUS_M)
        rows = await self._documents("keyword.json", {
            "query": query, "x": str(lng), "y": str(lat), "radius": radius,
            "sort": "distance", "size": 15,
        })
        places = []
        for row in rows:
            point = coordinates(row)
            name = clean_text(row.get("place_name"), 120)
            address = clean_text(row.get("road_address_name"), 240) or clean_text(row.get("address_name"), 240)
            if point is None or not name or not address or (distance := distance_m(center, point)) > radius:
                continue
            place = NearbyPlace(
                name=name, category=clean_text(row.get("category_name"), 160), distance_m=distance, address=address,
                phone=clean_text(row.get("phone"), 32) or None, latitude=point[0], longitude=point[1],
                place_url=_map_url(row.get("place_url")),
                category_group_code=clean_text(row.get("category_group_code"), 12) or None,
            )
            identity = clean_text(row.get("id"), 64) or f"{name}:{address}"
            places.append((identity, place))
        return places
