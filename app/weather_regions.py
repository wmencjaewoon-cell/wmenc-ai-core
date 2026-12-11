import csv
import math
import re
from collections import defaultdict
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from app.tool_schema import WeatherLocationSource
from app.weather_dates import WEATHER_TERMS, without_weather_time

Grid = tuple[int, int]
_DATA = Path(__file__).with_name("weather_data")

# Each metropolitan name resolves to its official grid. 광주 uses the city grid, distinct
# from the newer provincial headquarters grid and from 광주시 in 경기도.
_PROVINCES = {
    "서울특별시": "서울", "부산광역시": "부산", "대구광역시": "대구", "인천광역시": "인천",
    "대전광역시": "대전", "울산광역시": "울산", "세종특별자치시": "세종", "경기도": "경기",
    "강원특별자치도": "강원", "충청북도": "충북", "충청남도": "충남", "전북특별자치도": "전북",
    "전남광주통합특별시": "전남", "경상북도": "경북", "경상남도": "경남", "제주특별자치도": "제주",
}
_OLD_PROVINCES = {
    "강원특별자치도": ("강원도",), "전북특별자치도": ("전라북도",),
    "전남광주통합특별시": ("전라남도", "광주광역시", "광주"), "제주특별자치도": ("제주도",),
}
_LAND_REGIONS = {
    "B0": (109, "서울·인천·경기"), "D1": (105, "강원 영서"), "D2": (105, "강원 영동"),
    "C1": (131, "충청북도"), "C2": (133, "대전·세종·충남"), "F1": (146, "전북특별자치도"),
    "F2": (156, "광주·전남"), "H1": (143, "대구·경북"), "H2": (159, "부산·울산·경남"),
    "G0": (184, "제주도"),
}
_PROVINCE_LAND = {
    "서울": "B0", "인천": "B0", "경기": "B0", "충북": "C1", "대전": "C2", "세종": "C2", "충남": "C2",
    "전북": "F1", "전남": "F2", "경남": "H2", "부산": "H2", "울산": "H2", "대구": "H1", "경북": "H1", "제주": "G0",
}
_METROS = frozenset({"서울", "부산", "대구", "인천", "광주", "대전", "울산", "세종"})
_CITY_DISTRICT = re.compile(r"^(.+?)시\s*(?=.+구$)")
_PARTICLE = re.compile(r"(?:에서의|에서|에서는|에|의|은|는)$")
_WORD = re.compile(r"[가-힣][가-힣0-9·.]{0,30}")
_EXPLICIT_ADMIN = re.compile(r"^[가-힣]{2,}(?:시|군|구|역|읍|면|동)$")
_AREA_SUFFIX = re.compile(r"(?:\s+(?:지역|시내|일대|쪽)(?:의|은|에서)?)$")
_MID_ONLY = {"강원영서": "D1", "강원도영서": "D1", "강원특별자치도영서": "D1",
             "강원영동": "D2", "강원도영동": "D2", "강원특별자치도영동": "D2"}


@dataclass(frozen=True, slots=True)
class GridArea:
    province: str
    district: str
    neighborhood: str
    grid: Grid

    @property
    def name(self) -> str:
        return " ".join(part for part in (self.province, self.district, self.neighborhood) if part)

    @property
    def city(self) -> str:
        if match := _CITY_DISTRICT.match(self.district):
            return match[1]
        return self.district.removesuffix("시").removesuffix("군")


@dataclass(frozen=True, slots=True)
class MidArea:
    station: int | None = None
    land_code: str | None = None
    land_name: str | None = None
    temperature_code: str | None = None
    temperature_name: str | None = None

    @property
    def available(self) -> bool:
        return bool(self.station or self.temperature_code or self.land_code)


@dataclass(frozen=True, slots=True)
class WeatherArea:
    name: str | None
    grid: Grid | None = None
    mid: MidArea = MidArea()
    location_source: WeatherLocationSource | None = None


def _key(text: str) -> str:
    return "".join(text.split())


@cache
def _grids() -> tuple[dict[str, set[GridArea]], dict[Grid, list[GridArea]]]:
    by_name: dict[str, set[GridArea]] = defaultdict(set)
    by_grid: dict[Grid, list[GridArea]] = defaultdict(list)
    with (_DATA / "kma_grids.csv").open(encoding="utf-8", newline="") as file:
        for row in csv.DictReader(file):
            area = GridArea(row["province"], row["district"], row["neighborhood"], (int(row["nx"]), int(row["ny"])))
            by_grid[area.grid].append(area)
            names = (area.province, _PROVINCES.get(area.province, area.province), *_OLD_PROVINCES.get(area.province, ()))
            city_names = (area.city, area.city + "시") if _CITY_DISTRICT.match(area.district) else (area.city,)
            aliases = (area.district, *city_names) if area.district else ()
            if area.neighborhood:
                aliases = (area.neighborhood, area.district + area.neighborhood, area.city + area.neighborhood)
            for alias in filter(None, aliases):
                by_name[_key(alias)].add(area)
                for province in names:
                    by_name[_key(province + alias)].add(area)
            if not area.district and not area.neighborhood:
                for name in names:
                    if name not in {"광주광역시", "광주"}:
                        by_name[_key(name)].add(area)
    gwangju = GridArea("전남광주통합특별시", "광주", "", (58, 74))
    for name in ("광주", "광주광역시"):
        by_name[name] = {gwangju}
    return by_name, by_grid


def _area_for_name(name: str) -> GridArea | None:
    key = _key(name)
    entries = _grids()[0].get(key)
    if not entries:
        return None
    # A municipality and its identically named 행정동 can both be present.
    base = [area for area in entries if _key(area.province) == key or area.district == key or area.city == key]
    candidates = base or entries
    if len({(area.province, area.grid) for area in candidates}) == 1:
        return min(candidates, key=lambda area: (bool(area.neighborhood), area.name))
    municipalities = {(area.province, area.city) for area in candidates}
    if len(municipalities) == 1 and all(_CITY_DISTRICT.match(area.district) and not area.neighborhood for area in candidates):
        # When the table lists only the wards of a city, use the central listed grid
        # and disclose the actual ward used for the short forecast.
        x = sum(area.grid[0] for area in candidates) / len(candidates)
        y = sum(area.grid[1] for area in candidates) / len(candidates)
        return min(candidates, key=lambda area: ((area.grid[0] - x)**2 + (area.grid[1] - y)**2, area.name))
    return None


@cache
def _temperature_codes() -> dict[str, list[str]]:
    codes: dict[str, list[str]] = defaultdict(list)
    with (_DATA / "kma_mid_temperatures.csv").open(encoding="utf-8", newline="") as file:
        for row in csv.DictReader(file):
            codes[row["name"]].append(row["code"])
    return codes


def _land_from_temperature(code: str) -> str:
    return {"B1": "B0", "B2": "B0", "G0": "G0"}.get(code[2:4], code[2:4])


def _mid_for_area(area: GridArea) -> MidArea:
    province = _PROVINCES.get(area.province, "")
    expected = _PROVINCE_LAND.get(province)
    # The official temperature locations cover metropolitan cities as well as some counties.
    if area.province == "전남광주통합특별시" and (area.district == "광주" or area.district.endswith("구")):
        names = ("광주",)
    else:
        names = (area.neighborhood.removesuffix("읍").removesuffix("면"), area.city, province if province in _METROS else "")
        if province == "제주" and area.district in {"", "제주시"}:
            names = (*names, "제주")
    if area.district == "울릉군":
        names, expected = ("독도",) if area.neighborhood == "독도" else ("울릉도",), "E0"
    if area.neighborhood == "백령면":
        names, expected = ("백령도",), "A0"
    allowed = {expected} if expected else {"D1", "D2"} if province == "강원" else set()
    for name in names:
        matches = [code for code in _temperature_codes().get(name, ()) if _land_from_temperature(code) in allowed]
        if len(matches) == 1:
            return _mid_area(_land_from_temperature(matches[0]), matches[0], name)
    if province == "강원":
        return MidArea(station=105, land_name="강원도")
    return _mid_area(expected)


def _mid_area(land: str | None, code: str | None = None, name: str | None = None) -> MidArea:
    if land in _LAND_REGIONS:
        station, label = _LAND_REGIONS[land]
        return MidArea(station, f"11{land}0000", label, code, name)
    return MidArea(temperature_code=code, temperature_name=name)


def named_weather_region(question: str) -> str | None:
    text = without_weather_time(question)
    if not (match := WEATHER_TERMS.search(text)):
        return None
    before = _WORD.findall(_AREA_SUFFIX.sub("", text[:match.start()].strip()))[-5:]
    after = _WORD.findall(text[match.end():])[:5]
    phrases = [before[start:] for start in range(len(before))] + [after[:end] for end in range(len(after), 0, -1)]
    for words in phrases:
        name = " ".join(words)
        for value in (name, _PARTICLE.sub("", name)):
            if _key(value) in _grids()[0] or _key(value) in _MID_ONLY or value == "전국":
                return value
    if before:
        last = _PARTICLE.sub("", before[-1])
        if _EXPLICIT_ADMIN.fullmatch(last):
            return last
    return None


def weather_area(name: str) -> WeatherArea:
    if name == "전국":
        return WeatherArea(name, mid=MidArea(station=108))
    if region := _MID_ONLY.get(_key(name)):
        return WeatherArea(name, mid=_mid_area(region))
    area = _area_for_name(name)
    if area is None:
        return WeatherArea(name)
    label = area.name if _CITY_DISTRICT.match(area.district) and _key(name).endswith((area.city, area.city + "시")) else name
    return WeatherArea(label, area.grid, _mid_for_area(area))


def dfs_grid(lat: float, lng: float) -> Grid | None:
    if not 31.65 <= lat <= 43.4 or not 123.31 <= lng <= 132.78:
        return None
    # KMA's 5 km DFS grid uses Lambert conformal conic projection.
    first, second, origin_lat, origin_lng = map(math.radians, (30, 60, 38, 126))

    def angle(phi: float) -> float:
        return math.tan(math.pi / 4 + phi / 2)

    power = math.log(math.cos(first) / math.cos(second)) / math.log(angle(second) / angle(first))
    factor = angle(first) ** power * math.cos(first) / power
    earth_radius = 6371.00877 / 5
    origin_r = earth_radius * factor / angle(origin_lat) ** power
    radius = earth_radius * factor / angle(math.radians(lat)) ** power
    theta = (math.radians(lng) - origin_lng) * power
    grid = math.floor(radius * math.sin(theta) + 43.5), math.floor(origin_r - radius * math.cos(theta) + 136.5)
    return grid if 1 <= grid[0] <= 149 and 1 <= grid[1] <= 253 else None


def coordinate_area(lat: float, lng: float, name: str | None = None) -> WeatherArea:
    grid = dfs_grid(lat, lng)
    if grid is None:
        return WeatherArea(name)
    areas = _grids()[1].get(grid, ())
    matched = weather_area(name) if name else None
    if matched is not None and matched.grid == grid:
        return matched
    codes = {_mid_for_area(area) for area in areas}
    land_codes = {mid.land_code for mid in codes}
    if len(codes) == 1:
        mid = next(iter(codes))
    elif len(land_codes) == 1 and (land := next(iter(land_codes))):
        mid = _mid_area(land[2:4])
    else:
        mid = MidArea()
    return WeatherArea(name or "선택한 위치", grid, mid)
