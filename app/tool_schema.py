from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field


class Observation(BaseModel):
    observed_at: datetime
    temperature_c: float | None = None
    humidity_percent: int | None = None
    precipitation: str | None = None


class Forecast(BaseModel):
    valid_at: datetime
    temperature_c: float | None = None
    precipitation_probability_percent: int | None = None
    sky: str | None = None
    precipitation: str | None = None


class WeatherResult(BaseModel):
    status: Literal["success", "partial", "unconfigured", "location_required", "unavailable"]
    area: str | None = None
    source_url: str = "https://www.data.go.kr/data/15084084/openapi.do"
    observation: Observation | None = None
    forecast_issued_at: datetime | None = None
    temperature_range_issued_at: datetime | None = None
    forecast_date: date | None = None
    minimum_c: float | None = None
    maximum_c: float | None = None
    forecasts: list[Forecast] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class NearbyPlace(BaseModel):
    name: str
    category: str
    distance_m: int
    address: str
    phone: str | None = None
    latitude: float
    longitude: float
    place_url: str | None = None


class NearbyResult(BaseModel):
    status: Literal["success", "partial", "no_results", "unconfigured", "location_required", "unsupported_query", "unavailable"]
    location_source: Literal["home", "selected_region", "work_site", "current"] | None = None
    area: str | None = None
    radius_m: int | None = None
    queries: list[str] = Field(default_factory=list)
    places: list[NearbyPlace] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class NewsArticle(BaseModel):
    source_id: int | None = None
    title: str
    summary: str
    publisher: str
    url: str
    published_at: str | None = None
    publication_date: date | None = None
    edition_date: date | None = None
    event_date: date | None = None


class NewsResult(BaseModel):
    status: Literal["requested_date", "latest_available", "recent", "unavailable"]
    requested_date: date | None = None
    articles: list[NewsArticle] = Field(default_factory=list)
    failed_engines: list[str] = Field(default_factory=list)


class ToolRun(BaseModel):
    name: str
    status: str
    elapsed_ms: int


class CalculationResult(BaseModel):
    operation: str
    status: Literal["success", "invalid", "limit_exceeded"] = "success"
    answer: str
    values: dict[str, str | int] = Field(default_factory=dict)
    error_code: str | None = None


class ToolResults(BaseModel):
    news: NewsResult | None = None
    weather: WeatherResult | None = None
    nearby: NearbyResult | None = None
    calculations: list[CalculationResult] = Field(default_factory=list)
    runs: list[ToolRun] = Field(default_factory=list)
