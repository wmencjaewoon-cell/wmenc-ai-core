import asyncio
import json
import logging
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import PropertyMock, patch

import httpx

from app.config import Settings
from app.main import app
from app.provider_http import without_private_urls
from app.weather_dates import KST, weather_days
from app.weather_forecasts import mid_days, mid_release, observation_release, short_last_day, short_release, ultra_release
from app.weather_provider import KMAProvider
from app.weather_regions import coordinate_area, named_weather_region, weather_area

NOW = datetime(2026, 12, 11, 14, 38, tzinfo=KST)
GRID = (98, 76)
SAMPLE_KEY = "weather-key+division/value="
SHORT = "VilageFcstInfoService_2.0"
MID = "MidFcstInfoService"


def service_response(items=(), *, code="00", total=None):
    return httpx.Response(200, json={"response": {
        "header": {"resultCode": code}, "body": {"totalCount": len(items) if total is None else total,
                                                 "items": {"item": list(items)}},
    }})


class WeatherPlanningTests(unittest.TestCase):
    def test_dates_follow_korea_at_midnight_even_if_server_timezone_differs(self):
        utc = datetime(2026, 12, 31, 16, 0, tzinfo=timezone.utc)
        for material, expected in (("오늘", 1), ("내일", 2), ("모레", 3), ("글피", 4), ("그글피", 5)):
            with self.subTest(material=material):
                window = weather_days(f"{material} 부산 날씨", utc)
                self.assertEqual((window.start, window.end), (date(2027, 1, expected),) * 2)
        self.assertEqual(weather_days("부산 1월 2일 날씨", utc - timedelta(days=1)).start, date(2027, 1, 2))
        self.assertTrue(weather_days("부산 2026년 2월 29일 날씨", utc).invalid)
        self.assertTrue(weather_days("부산 오늘 25시 날씨", utc).invalid)

    def test_week_duration_and_time_requests_have_explicit_meanings(self):
        for question, start, end in (
            ("부산 향후 10일간 날씨", 11, 20), ("내일부터 열흘간 부산 날씨", 12, 21),
            ("부산 다음 주 날씨", 14, 20), ("다음 주 수요일 부산 기온", 16, 16),
            ("다음 주말 부산 날씨", 19, 20), ("부산 12월 13일부터 12월 15일까지 날씨", 13, 15),
        ):
            with self.subTest(question=question):
                result = weather_days(question, NOW)
                self.assertEqual((result.start, result.end), (date(2026, 12, start), date(2026, 12, end)))
        timestamp = weather_days("부산 오늘 오후 3시 30분 날씨", NOW)
        self.assertEqual((timestamp.hour, timestamp.minute, timestamp.near_term), (15, 30, True))
        rain = weather_days("부산 내일 오후 3시에 비 와?", NOW)
        self.assertEqual((rain.start, rain.hour, rain.minute, rain.near_term), (date(2026, 12, 12), 15, 0, False))
        self.assertEqual(weather_days("부산 일주일 뒤 날씨", NOW).start, date(2026, 12, 18))
        comparison = weather_days("부산 오늘이랑 내일 기온 비교해줘", NOW)
        self.assertEqual((comparison.start, comparison.end), (date(2026, 12, 11), date(2026, 12, 12)))

    def test_forecast_range_parses_start_and_end_expressions(self):
        for expression, first, last in (
            ("오늘부터 다음 주까지", 11, 20),
            ("오늘부터 다음주까지", 11, 20),
            ("내일부터 다음 주까지", 12, 20),
            ("오늘부터 다음 주 금요일까지", 11, 18),
            ("오늘부터 이번 주말까지", 11, 13),
            ("이번 주부터 다음 주까지", 11, 20),
            ("내일부터 모레까지", 12, 13),
            ("다음 주 월요일부터 금요일까지", 14, 18),
            ("앞으로 10일간", 11, 20),
            ("12월 13일부터 12월 20일까지", 13, 20),
        ):
            with self.subTest(expression=expression):
                result = weather_days(f"{expression} 부산 날씨 알려줘", NOW)
                self.assertEqual((result.start, result.end), (date(2026, 12, first), date(2026, 12, last)))
                self.assertFalse(result.invalid)

    def test_forecast_range_handles_year_boundary_and_reversed_dates(self):
        clock = NOW.replace(day=30).astimezone(timezone.utc)
        result = weather_days("12월 31일부터 1월 2일까지 부산 날씨", clock)
        self.assertEqual((result.start, result.end), (date(2026, 12, 31), date(2027, 1, 2)))
        self.assertFalse(result.invalid)
        self.assertTrue(weather_days("모레부터 내일까지 부산 날씨", NOW).invalid)

    def test_short_and_mid_publication_boundaries_match_the_guides(self):
        self.assertEqual(observation_release(NOW.replace(hour=0, minute=9)), datetime(2026, 12, 10, 23, tzinfo=KST))
        self.assertEqual(ultra_release(NOW.replace(minute=44)).strftime("%H:%M"), "13:30")
        self.assertEqual(ultra_release(NOW.replace(minute=45)).strftime("%H:%M"), "14:30")
        self.assertEqual(short_last_day(short_release(NOW.replace(hour=17, minute=9))), date(2026, 12, 14))
        self.assertEqual(short_last_day(short_release(NOW.replace(hour=17, minute=10))), date(2026, 12, 15))
        self.assertEqual(mid_release(datetime(2026, 11, 26, 7, 0, tzinfo=KST)).hour, 6)
        self.assertEqual(mid_release(datetime(2026, 11, 27, 7, 0, tzinfo=KST)),
                         datetime(2026, 11, 26, 18, 0, tzinfo=KST))
        self.assertEqual(mid_release(NOW), datetime(2026, 12, 10, 18, tzinfo=KST))
        self.assertEqual(mid_release(NOW.replace(hour=18, minute=0)), datetime(2026, 12, 11, 18, tzinfo=KST))
        self.assertEqual(list(mid_days(mid_release(NOW))), [5, 6, 7, 8, 9, 10])

    def test_official_grid_codes_distinguish_city_district_and_forecast_region(self):
        self.assertEqual(named_weather_region("향후 10일간 부산 기장읍 날씨"), "부산 기장읍")
        self.assertEqual(weather_area("부산 기장읍").grid, (100, 77))
        self.assertEqual(weather_area("부산 기장읍").mid.temperature_code, "11H20201")
        self.assertEqual(weather_area("성남").mid.temperature_code, "11B20605")
        self.assertEqual(weather_area("춘천").mid.land_code, "11D10000")
        self.assertEqual(weather_area("강릉").mid.land_code, "11D20000")
        self.assertNotEqual(weather_area("광주").mid.temperature_code, weather_area("경기 광주시").mid.temperature_code)
        self.assertIsNone(weather_area("중구").grid)
        self.assertIsNone(weather_area("울릉군").mid.land_code)
        self.assertEqual(coordinate_area(35.1796, 129.0756).mid.land_code, "11H20000")


class KMAProviderTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.seen = []
        self.handler = lambda request: service_response([{"row": 1}])
        actual_client = httpx.AsyncClient

        async def send(request):
            self.seen.append((request.url.path, dict(request.url.params)))
            self.assertEqual(request.url.params.get("serviceKey"), SAMPLE_KEY)
            response = self.handler(request)
            return await response if asyncio.iscoroutine(response) else response

        with patch.object(httpx, "AsyncClient", side_effect=lambda **kwargs:
                          actual_client(transport=httpx.MockTransport(send), **kwargs)):
            self.provider = KMAProvider(Settings(KMA_SERVICE_KEY="weather-key%2Bdivision%2Fvalue%3D"))
        self.addAsyncCleanup(self.provider.aclose)

    async def test_pagination_and_same_release_cache_keep_all_rows(self):
        self.handler = lambda request: service_response([{"row": int(request.url.params["pageNo"])}], total=2)
        values = await self.provider.short("getVilageFcst", NOW, GRID)
        self.assertEqual(values, (({"row": 1}, {"row": 2}), None))
        self.assertEqual(await self.provider.short("getVilageFcst", NOW, GRID), values)
        self.assertEqual([entry[1]["pageNo"] for entry in self.seen], ["1", "2"])
        self.assertEqual(self.seen[0][0], f"/1360000/{SHORT}/getVilageFcst")

    async def test_same_region_calls_coalesce_and_cancelled_reader_does_not_cancel_shared_request(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def defer(_request):
            started.set()
            await release.wait()
            return service_response([{"data": 1}])

        self.handler = defer
        first = asyncio.create_task(self.provider.mid("getMidFcst", NOW, 159))
        await started.wait()
        second = asyncio.create_task(self.provider.mid("getMidFcst", NOW, 159))
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        release.set()
        self.assertEqual(await second, (({"data": 1},), None))
        self.assertEqual(len(self.seen), 1)

    async def test_xml_error_reason_is_kept_and_key_and_provider_message_are_excluded(self):
        self.handler = lambda _: httpx.Response(401, text=(
            f"<OpenAPI_ServiceResponse><cmmMsgHeader><errMsg>{SAMPLE_KEY}</errMsg>"
            "<returnReasonCode>30</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>"
        ))
        rows, issue = await self.provider.mid("getMidTa", NOW, "11H20201")
        self.assertEqual(rows, ())
        self.assertEqual(issue.model_dump(), {"code":"kma_credentials","endpoint":"getMidTa","provider_code":"30","http_status":401,
                                              "category":"invalid_key"})
        self.assertNotIn(SAMPLE_KEY, issue.model_dump_json())
        record = logging.LogRecord("httpx", logging.INFO, "", 0, "%s",
                                   (httpx.URL("https://apis.data.go.kr/1360000/?serviceKey=" + SAMPLE_KEY),), None)
        self.assertFalse(without_private_urls(record))

    async def test_provider_distinguishes_denial_quota_timeout_no_data_and_bad_response(self):
        for index, (upstream, expected) in enumerate((
            (service_response(code="20"), ("kma_credentials", "20")),
            (service_response(code="22"), ("kma_quota", "22")),
            (service_response(code="05"), ("kma_timeout", "05")),
            (service_response(code="03"), ("kma_no_data", "03")),
            (httpx.Response(429), ("kma_quota", None)),
            (httpx.Response(200, text="<html>invalid</html>"), ("kma_invalid_response", None)),
        )):
            with self.subTest(code=expected):
                self.handler = lambda _request: upstream
                _, issue = await self.provider.short("getVilageFcst", NOW + timedelta(hours=index), GRID)
                self.assertEqual((issue.code, issue.provider_code), expected)

    async def test_rate_limit_does_not_charge_cache_hits(self):
        with patch("app.weather_provider._MAX_CALLS_PER_MINUTE", 1):
            self.assertIsNone((await self.provider.short("getVilageFcst", NOW, GRID))[1])
            self.assertIsNone((await self.provider.short("getVilageFcst", NOW, GRID))[1])
            _, issue = await self.provider.short("getVilageFcst", NOW, (60, 127))
        self.assertEqual(issue.code, "kma_local_rate_limited")
        self.assertEqual(len(self.seen), 1)

    async def test_double_encoded_key_is_rejected_before_making_an_upstream_call(self):
        self.provider._key = Settings(KMA_SERVICE_KEY="weather-key%252Bdivision%252Fvalue%253D").kma_service_key
        rows, issue = await self.provider.short("getVilageFcst", NOW, GRID)
        self.assertEqual(rows, ())
        self.assertEqual(issue.code, "kma_key_encoding")
        self.assertFalse(self.seen)


class WeatherIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.seen = []
        self.refuse_short = False
        self.refuse_land = False
        self.delay_mid = False
        self.delay_short = False
        self.settings = Settings(KMA_SERVICE_KEY=SAMPLE_KEY, WEB_SEARCH_ENABLED=False)
        actual_client = httpx.AsyncClient
        self.enterContext(patch("app.main.load_settings", return_value=self.settings))
        self.enterContext(patch.object(httpx, "AsyncClient", side_effect=lambda **kwargs:
                          actual_client(transport=httpx.MockTransport(self.send), **kwargs)))
        self.clock = self.enterContext(patch("app.system_context.datetime"))
        self.clock.now.return_value = NOW
        await self.enterAsyncContext(app.router.lifespan_context(app))
        self.http = await self.enterAsyncContext(actual_client(base_url="http://127.0.0.1", transport=httpx.ASGITransport(app=app)))

    def send(self, request):
        self.assertEqual(request.url.host, "apis.data.go.kr")
        endpoint = request.url.path.rsplit("/", 1)[1]
        params = dict(request.url.params)
        self.assertEqual(params.pop("serviceKey"), SAMPLE_KEY)
        self.seen.append((endpoint, params))
        if endpoint.startswith("getMid"):
            if self.delay_mid and params["tmFc"] == "202612111800":
                return service_response(code="03")
            if endpoint == "getMidFcst":
                return service_response([{"stnId":int(params["stnId"]), "wfSv":"부산·울산·경남의 기상 전망입니다."}])
            if endpoint == "getMidLandFcst" and self.refuse_land:
                return service_response(code="20")
            row = {"regId":params["regId"]}
            for day in range(4, 11):
                if endpoint == "getMidLandFcst":
                    for suffix in ("Am", "Pm") if day <= 7 else ("",):
                        row.update({f"rnSt{day}{suffix}": 30 if suffix == "Am" else 0, f"wf{day}{suffix}":"맑음"})
                else:
                    row.update({f"taMin{day}": 1, f"taMax{day}": 11})
            return service_response([row])
        if self.refuse_short:
            return service_response(code="20")
        if self.delay_short and endpoint == "getVilageFcst" and params["base_time"] == "1400":
            return service_response(code="03")
        common = {"baseDate":params["base_date"], "baseTime":params["base_time"]}
        release = datetime.strptime(common["baseDate"]+common["baseTime"], "%Y%m%d%H%M").replace(tzinfo=KST)
        if endpoint == "getUltraSrtNcst":
            return service_response([{**common, "category":"T1H", "obsrValue":"8.1"}])
        if endpoint == "getUltraSrtFcst":
            return service_response([{**common, "fcstDate":release.strftime("%Y%m%d"),"fcstTime":"1500", "category":key,"fcstValue":value}
                                     for key,value in {"T1H":"15", "POP":40, "PTY":1, "RN1":"1mm 미만"}.items()])
        self.assertEqual(endpoint, "getVilageFcst")
        rows = []
        for offset in range(5 if release.hour >=17 else 4):
            target = release.date() + timedelta(days=offset)
            values = {"TMP":"10","POP":60,"SKY":4,"PTY":1,"PCP":2 if offset == 3 else "2.0mm", "TMN":-2,"TMX":12}
            rows.extend({**common, "fcstDate":target.strftime("%Y%m%d"), "fcstTime":"1500", "category":key, "fcstValue":value}
                        for key,value in values.items())
        return service_response(rows)

    async def weather(self, question, *, stream=False, location=None):
        response = await self.http.post("/api/v1/chat", json={"messages":[{"role":"user","content":question}],
                                                              "stream":stream, "location":location})
        response.raise_for_status()
        self.assertNotIn(SAMPLE_KEY, response.text)
        if stream:
            events = [json.loads(line) for line in response.text.splitlines()]
            self.assertEqual(events[-1]["type"], "done")
            self.assertEqual("".join(line["content"] for line in events[:-1]), events[-1]["answer"])
            return events[-1], events[-1]["tools"]["weather"]
        data = response.json()
        return data, data["tools"]["weather"]

    async def test_short_horizons_and_hourly_amount_without_unneeded_mid_calls(self):
        for offset, name in enumerate(("내일", "모레", "글피"), 1):
            self.seen.clear()
            response, weather = await self.weather(f"부산 {name} 날씨")
            self.assertEqual(response["done_reason"], "weather")
            self.assertEqual(weather["status"], "success")
            self.assertIsNone(weather["observation"])
            self.assertEqual(weather["daily_forecasts"][0]["date"], f"2026-12-{11 + offset:02}")
            self.assertEqual(weather["daily_forecasts"][0]["hourly"][0]["precipitation_amount"],
                             "보통 비" if offset == 3 else "2.0mm")
        # The cached common issue feeds all three requests with one upstream call.
        self.assertEqual(self.seen, [])

    async def test_current_explicit_hour_uses_ultra_issued_time_and_short_temperature_range(self):
        answer, weather = await self.weather("부산 오늘 오후 3시 날씨 알려줘.")
        self.assertEqual(weather["requested_forecast_at"], "2026-12-11T15:00:00+09:00")
        self.assertEqual(weather["observation"]["temperature_c"], 8.1)
        hourly = weather["daily_forecasts"][0]["hourly"][0]
        self.assertEqual(hourly["source"]["service"], "ultra_short")
        self.assertEqual(hourly["source"]["issued_at"], "2026-12-11T13:30:00+09:00")
        self.assertEqual(hourly["precipitation_probability_percent"], 40)
        self.assertEqual(weather["daily_forecasts"][0]["maximum_source"]["service"], "short")
        self.assertEqual(len([entry for entry in self.seen if entry[0] == "getUltraSrtFcst"]), 1)
        self.assertIn("기상청 단기예보", answer["answer"])

    async def test_ten_days_merge_with_previous_evening_mid_and_ndjson_matches_json(self):
        json_answer, json_weather = await self.weather("부산 향후 10일간 날씨 알려줘.")
        stream_answer, stream_weather = await self.weather("부산 향후 10일간 날씨 알려줘.", stream=True)
        self.assertEqual(json_weather, stream_weather)
        self.assertEqual(json_answer["answer"], stream_answer["answer"])
        days = json_weather["daily_forecasts"]
        self.assertEqual((json_weather["status"], len(days), json_weather["missing_dates"]), ("success", 10, []))
        self.assertEqual([row["date"] for row in days], [f"2026-12-{day:02}" for day in range(11, 21)])
        self.assertEqual(days[3]["minimum_source"]["service"], "short")
        self.assertEqual(days[4]["period_source"]["issued_at"], "2026-12-10T18:00:00+09:00")
        self.assertEqual(days[4]["period_source"]["area"], "부산·울산·경남")
        self.assertEqual(days[4]["minimum_source"]["area"], "부산")
        self.assertEqual([period["period"] for period in days[4]["periods"]], ["am", "pm"])
        self.assertEqual(days[-1]["periods"][0]["period"], "day")
        self.assertEqual(days[-1]["precipitation_probability_percent"], 0)
        self.assertEqual(days[-1]["hourly"], [])
        mid = {name:params for name,params in self.seen if name.startswith("getMid")}
        self.assertEqual({params["tmFc"] for params in mid.values()}, {"202612101800"})
        self.assertEqual(mid["getMidLandFcst"]["regId"], "11H20000")
        self.assertEqual(mid["getMidTa"]["regId"], "11H20201")
        self.assertEqual(mid["getMidFcst"]["stnId"], "159")
        self.assertEqual(len(self.seen), 5)

    async def test_today_through_next_week_returns_short_and_mid_forecasts_in_json_and_ndjson(self):
        question = "오늘부터 다음주까지 부산 날씨 알려줘"
        _, result = await self.weather(question)
        _, streamed = await self.weather(question, stream=True)
        self.assertEqual(result, streamed)
        self.assertEqual((result["requested_start_date"], result["requested_end_date"]), ("2026-12-11", "2026-12-20"))
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["missing_dates"], [])
        days = result["daily_forecasts"]
        self.assertEqual([day["date"] for day in days], [f"2026-12-{day:02}" for day in range(11, 21)])
        self.assertEqual([day["minimum_source"]["service"] for day in days], ["short"] * 4 + ["mid"] * 6)

    async def test_tomorrow_through_next_week_lists_dates_without_forecast(self):
        self.refuse_short = True
        _, result = await self.weather("내일부터 다음 주까지 부산 날씨 알려줘")
        self.assertEqual((result["requested_start_date"], result["requested_end_date"]), ("2026-12-12", "2026-12-20"))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["missing_dates"], ["2026-12-12", "2026-12-13", "2026-12-14"])
        self.assertEqual([day["date"] for day in result["daily_forecasts"]], [f"2026-12-{day:02}" for day in range(15, 21)])

    async def test_new_evening_mid_does_not_use_obsolete_day_four_fields(self):
        self.clock.now.return_value = NOW.replace(hour=18, minute=20)
        _, result = await self.weather("부산 4일 뒤 날씨 알려줘.")
        self.assertEqual(result["daily_forecasts"][0]["minimum_source"]["service"], "short")
        self.assertEqual([endpoint for endpoint, _ in self.seen], ["getVilageFcst"])
        self.seen.clear()
        _, result = await self.weather("부산 다음 주 날씨 알려줘.")
        selected = {item["date"]:item for item in result["daily_forecasts"]}
        self.assertEqual(selected["2026-12-15"]["periods"], [])
        self.assertEqual(selected["2026-12-16"]["period_source"]["issued_at"], "2026-12-11T18:00:00+09:00")

    async def test_only_mid_approved_fills_available_days_and_preserves_short_access_error(self):
        self.refuse_short = True
        _, result = await self.weather("부산 10일간 일기예보 알려줘.")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["missing_dates"], ["2026-12-11","2026-12-12","2026-12-13","2026-12-14"])
        self.assertEqual({issue["endpoint"] for issue in result["issues"]}, {"getUltraSrtNcst", "getVilageFcst"})
        self.assertEqual({issue["provider_code"] for issue in result["issues"]}, {"20"})
        self.assertFalse(any(name == "getUltraSrtFcst" for name, _ in self.seen))

    async def test_delayed_release_only_displays_previous_forecast_with_its_actual_timestamp(self):
        self.delay_short = True
        _, short = await self.weather("내일 부산 날씨 알려줘.")
        self.assertEqual(short["errors"], ["kma_previous_issuance"])
        self.assertEqual(short["daily_forecasts"][0]["minimum_source"]["issued_at"], "2026-12-11T11:00:00+09:00")
        await self.weather("부산 일주일 뒤 날씨 알려줘.")
        self.clock.now.return_value = NOW.replace(hour=18, minute=5)
        self.delay_mid = True
        self.seen.clear()
        _, mid = await self.weather("부산 일주일 뒤 날씨 알려줘.")
        self.assertEqual(mid["status"], "partial")
        self.assertEqual(set(mid["errors"]), {"kma_previous_issuance"})
        self.assertEqual(mid["daily_forecasts"][0]["period_source"]["issued_at"], "2026-12-10T18:00:00+09:00")
        self.assertEqual({params["tmFc"] for _, params in self.seen}, {"202612111800"})

    async def test_work_schedule_uses_only_returned_days_and_skips_model(self):
        _, result = await self.weather("부산 다음 주 날씨를 보고 공사 일정을 추천해줘.")
        self.assertEqual(result["daily_forecasts"][1]["precipitation_probability_percent"], 30)
        data, _ = await self.weather("부산 다음 주 날씨를 보고 공사 일정을 추천해줘.", stream=True)
        self.assertIn("실외 작업 후보일", data["display_answer"])
        self.assertIn("12월 18일", data["display_answer"])
        self.assertNotIn("최저", data["display_answer"])
        self.assertEqual(data["done_reason"], "weather")
        self.assertEqual({run["name"] for run in data["tools"]["runs"]}, {"weather"})

    async def test_mid_land_error_preserves_city_temperatures_and_outlook(self):
        self.refuse_land = True
        _, result = await self.weather("부산 7일 후 강수확률과 날씨 알려줘.")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["daily_forecasts"][0]["minimum_c"], 1)
        self.assertIsNone(result["daily_forecasts"][0]["precipitation_probability_percent"])
        self.assertIsNotNone(result["outlook"])
        self.assertEqual(result["issues"][0]["endpoint"], "getMidLandFcst")
        self.assertIsNone(result["forecast_issued_at"])

    async def test_future_forecast_without_a_key_or_beyond_range_does_not_search_or_call_ollama(self):
        with patch.object(KMAProvider, "enabled", new_callable=PropertyMock, return_value=False):
            data, result = await self.weather("부산 10일간 날씨 알려줘.")
        self.assertEqual((data["done_reason"], result["status"]), ("weather", "unconfigured"))
        data, result = await self.weather("부산 30일 후 날씨 알려줘.")
        self.assertEqual(data["done_reason"], "weather")
        self.assertIn("kma_date_out_of_range", result["errors"])
        self.assertEqual(self.seen, [])

    async def test_exact_hour_without_a_forecast_is_marked_partial(self):
        answer, result = await self.weather("부산 글피 오후 4시 날씨 알려줘.")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["requested_forecast_at"], "2026-12-14T16:00:00+09:00")
        self.assertIn("kma_hour_unavailable", result["errors"])
        self.assertIn("요청한 시각의 별도 예보", answer["answer"])

    async def test_not_yet_published_tenth_future_day_is_distinct_before_evening(self):
        data, result = await self.weather("부산 10일 뒤 날씨")
        self.assertEqual(data["done_reason"], "weather")
        self.assertEqual(result["missing_dates"], ["2026-12-21"])
        self.assertIn("kma_forecast_not_published", result["errors"])
        self.assertEqual(self.seen, [])

    async def test_next_week_with_dates_outside_the_horizon_keeps_available_days(self):
        self.clock.now.return_value = NOW.replace(day=14)
        _, result = await self.weather("부산 다음 주 날씨")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["requested_end_date"], "2026-12-27")
        self.assertIn("kma_date_out_of_range", result["errors"])
        self.assertEqual([day["date"] for day in result["daily_forecasts"]],
                         ["2026-12-21", "2026-12-22", "2026-12-23"])

