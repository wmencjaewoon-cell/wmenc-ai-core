import argparse
import asyncio
import getpass
import json
import logging
import sys
import warnings
from contextlib import aclosing
from time import monotonic

from pydantic import SecretStr

from app.config import Settings, load_settings
from app.kakao import KakaoLocalClient
from app.provider_http import without_private_urls
from app.system_context import SystemContext
from app.weather import KMAWeather

_PROBES = (
    ("current", "부산 현재 날씨와 시간대별 예보를 알려줘."),
    ("tomorrow", "부산 내일 날씨 알려줘."),
    ("day_after_tomorrow", "부산 모레 날씨 알려줘."),
    ("third_day", "부산 글피 날씨 알려줘."),
    ("mid", "부산 7일 뒤 날씨 알려줘."),
    ("ten_days", "부산 향후 10일간 날씨 알려줘."),
)


async def verify(settings: Settings) -> int:
    logging.getLogger("httpx").addFilter(without_private_urls)
    short = mid = False
    async with aclosing(KakaoLocalClient(settings)) as kakao, aclosing(KMAWeather(settings, kakao)) as weather:
        for test, question in (*_PROBES, ("cached_ten_days", _PROBES[-1][1])):
            started = monotonic()
            result = await weather.report(question, None, SystemContext.capture(settings.system_timezone))
            summary = result.model_dump(mode="json", include={
                "status": True, "area": True, "observation": True, "requested_start_date": True,
                "requested_end_date": True, "missing_dates": True, "issues": True,
                "outlook": {"source"}, "daily_forecasts": {"__all__": {
                    "date", "minimum_c", "maximum_c", "minimum_source", "maximum_source",
                    "periods", "period_source", "precipitation_probability_percent", "precipitation_probability_basis",
                }},
            })
            summary["hourly_slots"] = sum(len(day.hourly) for day in result.daily_forecasts)
            print(json.dumps({"probe": test, "seconds": round(monotonic() - started, 3), **summary}, ensure_ascii=False))
            short |= bool(result.observation or any(day.hourly for day in result.daily_forecasts))
            mid |= bool(result.outlook or any(
                source and source.service == "mid" for day in result.daily_forecasts
                for source in (day.period_source, day.minimum_source, day.maximum_source)
            ))
    return 0 if short and mid else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="기상청 API를 실제 호출해 예보와 실패 코드를 확인합니다.")
    parser.add_argument("--prompt-key", action="store_true", help="터미널에서만 일반 인증키를 숨김 입력합니다.")
    args = parser.parse_args()
    settings = load_settings()
    if args.prompt_key:
        if not sys.stdin.isatty():
            print("숨김 입력을 지원하는 터미널에서 실행해 주세요.", file=sys.stderr)
            return 2
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                key = getpass.getpass("공공데이터포털 기상청 인증키: ").strip()
        except (EOFError, getpass.GetPassWarning, KeyboardInterrupt):
            return 2
        if not key:
            return 2
        settings = settings.model_copy(update={"kma_service_key": SecretStr(key)})
    if not settings.kma_service_key:
        print('{"status":"unconfigured","code":"kma_unconfigured"}')
        return 2
    return asyncio.run(verify(settings))


if __name__ == "__main__":
    raise SystemExit(main())
