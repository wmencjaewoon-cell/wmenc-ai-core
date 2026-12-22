from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, PrivateAttr, computed_field

SHORT_WEATHER_SOURCE = "https://www.data.go.kr/data/15084084/openapi.do"
MID_WEATHER_SOURCE = "https://www.data.go.kr/data/15059468/openapi.do"
WeatherLocationSource = Literal["selected_region", "current", "home", "representative_region", "work_site"]


class WeatherSource(BaseModel):
    service: Literal["observation", "ultra_short", "short", "mid"]
    issued_at: datetime
    url: str
    area: str | None = None


class Observation(BaseModel):
    observed_at: datetime
    temperature_c: float | None = None
    humidity_percent: int | None = None
    precipitation: str | None = None
    wind_speed_mps: float | None = None
    precipitation_mm_1h: float | None = None
    source: WeatherSource | None = None


class Forecast(BaseModel):
    valid_at: datetime
    temperature_c: float | None = None
    precipitation_probability_percent: int | None = None
    sky: str | None = None
    precipitation: str | None = None
    precipitation_amount: str | None = None
    source: WeatherSource | None = None


class WeatherPeriod(BaseModel):
    period: Literal["am", "pm", "day"]
    conditions: str | None = None
    precipitation_probability_percent: int | None = None


class DailyForecast(BaseModel):
    date: date
    minimum_c: float | None = None
    maximum_c: float | None = None
    minimum_source: WeatherSource | None = None
    maximum_source: WeatherSource | None = None
    period_source: WeatherSource | None = None
    precipitation_probability_percent: int | None = None
    precipitation_probability_basis: Literal["day", "period_max", "hourly_max"] | None = None
    periods: list[WeatherPeriod] = Field(default_factory=list)
    hourly: list[Forecast] = Field(default_factory=list)
    hourly_periods: list[WeatherPeriod] = Field(default_factory=list)

    @computed_field
    @property
    def weekday(self) -> str:
        return "월화수목금토일"[self.date.weekday()] + "요일"


class WeatherOutlook(BaseModel):
    text: str
    source: WeatherSource


class WeatherIssue(BaseModel):
    code: str
    endpoint: str | None = None
    provider_code: str | None = None
    http_status: int | None = None
    category: str | None = None


class WeatherResult(BaseModel):
    status: Literal["success", "partial", "unconfigured", "location_required", "unavailable"]
    area: str | None = None
    location_source: WeatherLocationSource | None = None
    source_url: str = SHORT_WEATHER_SOURCE
    observation: Observation | None = None
    forecast_issued_at: datetime | None = None
    temperature_range_issued_at: datetime | None = None
    forecast_date: date | None = None
    minimum_c: float | None = None
    maximum_c: float | None = None
    forecasts: list[Forecast] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    requested_start_date: date | None = None
    requested_end_date: date | None = None
    requested_forecast_at: datetime | None = None
    daily_forecasts: list[DailyForecast] = Field(default_factory=list)
    missing_dates: list[date] = Field(default_factory=list)
    outlook: WeatherOutlook | None = None
    issues: list[WeatherIssue] = Field(default_factory=list)
    _cache: dict[str, int] = PrivateAttr(default_factory=dict)


class NearbyPlace(BaseModel):
    name: str
    category: str
    distance_m: int
    address: str
    phone: str | None = None
    latitude: float
    longitude: float
    place_url: str | None = None
    category_group_code: str | None = None
    store_type: str | None = None
    product_availability: Literal["unverified"] | None = None


class NearbyResult(BaseModel):
    status: Literal["success", "partial", "no_results", "unconfigured", "location_required", "unsupported_query", "unavailable"]
    location_source: Literal["home", "selected_region", "work_site", "current"] | None = None
    area: str | None = None
    radius_m: int | None = None
    requested_radius_m: int | None = None
    radius_source: Literal["request", "location", "account", "default"] | None = None
    trade_basis: Literal["catalog", "model_classified"] | None = None
    queries: list[str] = Field(default_factory=list)
    places: list[NearbyPlace] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    kind: Literal["retail", "product_store", "repair_service"] | None = None
    notice: str | None = None
    radius_expansion_suggested: bool = False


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
    category: str | None = None
    evidence_basis: Literal["public_article", "publisher_metadata", "publisher_feed", "search_excerpt"] = "search_excerpt"


class SearchEngineFailure(BaseModel):
    engine: str
    reason: Literal["timeout", "http_error", "access_denied", "captcha", "rate_limited", "parsing_error", "unavailable", "unknown"]
    suspended: bool = False
    http_status: int | None = None


class NewsResult(BaseModel):
    status: Literal["requested_date", "latest_available", "recent", "unavailable"]
    requested_date: date | None = None
    articles: list[NewsArticle] = Field(default_factory=list)
    failed_engines: list[str] = Field(default_factory=list)
    category: str = "general"
    requested_count: int | None = None
    requested_start_date: date | None = None
    requested_end_date: date | None = None
    searched_start_date: date | None = None
    searched_end_date: date | None = None
    period_expanded: bool = False
    results_limited: bool = False
    notice: str | None = None
    _engine_failures: list[SearchEngineFailure] = PrivateAttr(default_factory=list)


class ToolRun(BaseModel):
    name: str
    status: str
    elapsed_ms: int


class MemoryDiagnostics(BaseModel):
    """Counts and internal reason codes only. Never include query text or account identifiers."""
    enabled: bool
    field: str = "product"
    status: str = "not_requested"
    rpc: Literal["not_called", "v2", "legacy"] = "not_called"
    error: str | None = None
    has_history: bool | None = None
    same_room_candidates: int | None = None
    related_candidates: int | None = None
    returned: int = 0
    product_candidates: int = 0
    excluded: dict[str, int] = Field(default_factory=dict)

    def exclude(self, reason: str, count: int = 1) -> None:
        if count:
            self.excluded[reason] = self.excluded.get(reason, 0) + count


class ChatDiagnostics(BaseModel):
    elapsed_ms: int
    model_calls: int
    model_elapsed_ms: int
    input_tokens: int | None = None
    output_tokens: int | None = None
    num_ctx: int | None = None
    num_predict: int | None = None
    model_done_reason: str | None = None
    tools: list[ToolRun] = Field(default_factory=list)
    memory: MemoryDiagnostics | None = None
    search_status: str
    news_articles: int
    engine_failures: list[SearchEngineFailure] = Field(default_factory=list)
    weather_issues: list[WeatherIssue] = Field(default_factory=list)
    weather_cache: dict[str, int] = Field(default_factory=dict)
    completion_status: Literal["complete", "incomplete"]
    done_reason: str | None = None


class CalculationResult(BaseModel):
    operation: str
    status: Literal["success", "invalid", "limit_exceeded"] = "success"
    answer: str
    values: dict[str, str | int] = Field(default_factory=dict)
    error_code: str | None = None


class FollowupResolution(BaseModel):
    action: str
    subject: str | None = None
    status: Literal["resolved", "clarification_required"]


class ToolResults(BaseModel):
    news: NewsResult | None = None
    weather: WeatherResult | None = None
    nearby: NearbyResult | None = None
    calculations: list[CalculationResult] = Field(default_factory=list)
    runs: list[ToolRun] = Field(default_factory=list)
    section_order: list[Literal["repair", "nearby"]] = Field(default_factory=list)
    followup: FollowupResolution | None = None
