import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from time import monotonic
from typing import TypeVar

from app.chat_intent import Question
from app.errors import ApiError
from app.model_usage import ModelUsage
from app.fresh_search import FreshSearch, fresh_search
from app.nearby import NearbySearch
from app.system_context import SystemContext
from app.tool_schema import ChatDiagnostics, MemoryDiagnostics, ToolResults, ToolRun
from app.user_context_chat import is_local_purchase
from app.weather import KMAWeather

logger = logging.getLogger(__name__)
Result = TypeVar("Result")


@dataclass(frozen=True, slots=True)
class ToolServices:
    nearby: NearbySearch
    weather: KMAWeather


@dataclass(frozen=True, slots=True)
class ChatToolPlan:
    freshness: FreshSearch | None = None
    weather: bool = False
    nearby: bool = False


def plan_tools(question: Question, context: SystemContext, *, repair: bool, restricted: bool) -> ChatToolPlan:
    if restricted or question.company:
        return ChatToolPlan()
    freshness = fresh_search(question.text, context)
    return ChatToolPlan(freshness if not repair else None, bool(freshness and freshness.topic == "weather"),
                        is_local_purchase(question.text))


class ToolExecution:
    def __init__(self, *, diagnostics_allowed: bool = False) -> None:
        self.results = ToolResults()
        self.started = monotonic()
        self.usage = ModelUsage()
        self.diagnostics_allowed = diagnostics_allowed
        self.memory: MemoryDiagnostics | None = None

    def diagnostics(self, search_status, completion_status, reason) -> ChatDiagnostics | None:
        if not self.diagnostics_allowed:
            return None
        news, weather = self.results.news, self.results.weather
        return ChatDiagnostics(
            elapsed_ms=round((monotonic() - self.started) * 1000),
            model_calls=self.usage.calls, model_elapsed_ms=self.usage.elapsed_ms,
            input_tokens=self.usage.input_tokens, output_tokens=self.usage.output_tokens,
            num_ctx=self.usage.num_ctx, num_predict=self.usage.num_predict, model_done_reason=self.usage.done_reason,
            tools=self.results.runs, search_status=search_status, news_articles=len(news.articles) if news else 0,
            memory=self.memory,
            engine_failures=news._engine_failures if news else [],
            weather_issues=weather.issues if weather else [], weather_cache=weather._cache if weather else {},
            completion_status=completion_status, done_reason=reason,
        )

    def record(self, name: str, status: str, started: float) -> None:
        if status == "skipped":
            return
        elapsed = round((monotonic() - started) * 1000)
        self.results.runs.append(ToolRun(name=name, status=status, elapsed_ms=elapsed))
        logger.info("chat_tool name=%s status=%s elapsed_ms=%d", name, status, elapsed)

    async def run(self, name: str, operation: Callable[[], Awaitable[Result]], status: Callable[[Result], str]) -> Result:
        started = monotonic()
        try:
            result = await operation()
        except ApiError as error:
            self.record(name, error.detail.code, started)
            raise
        self.record(name, status(result), started)
        return result
