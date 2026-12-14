import socket
import unittest
from datetime import datetime
from unittest.mock import patch

import httpx

from app.fresh_search import FreshSearch
from app.news import _Lead, _candidate, _enrich, _pick_articles, _policy_leads, _rss_items, NewsQuery
from app.news_content import parse_article, summary_text
from app.news_http import NewsPage, PublicNewsClient, _public_address, permitted_news_url
from app.news_intent import explicit_news_period
from app.schemas import SearchSource
from app.searxng import _parse_results
from app.system_context import SystemContext
from app.weather_dates import KST

CLOCK = SystemContext(datetime(2026, 12, 11, 15, tzinfo=KST))
PLAN = FreshSearch("news", CLOCK, CLOCK.today)


class NewsQualityTests(unittest.TestCase):
    def test_explicit_periods_preserve_calendar_boundaries(self):
        for question, start, end in (
            ("최근 2주 인테리어 뉴스", "2026-11-28", "2026-12-11"),
            ("최근 30일 인테리어 뉴스", "2026-11-12", "2026-12-11"),
            ("11월 24일부터 12월 9일까지 건축 뉴스", "2026-11-24", "2026-12-09"),
            ("12월 1일부터 오늘까지 뉴스", "2026-12-01", "2026-12-11"),
            ("어제부터 오늘까지 뉴스", "2026-12-10", "2026-12-11"),
            ("지난달 건축 뉴스", "2026-11-01", "2026-11-30"),
            ("2026년 11월 경제 뉴스", "2026-11-01", "2026-11-30"),
            ("오늘 뉴스만 알려줘", "2026-12-11", "2026-12-11"),
        ):
            with self.subTest(question=question):
                period = explicit_news_period(question, CLOCK.today)
                self.assertEqual((period.start.isoformat(), period.end.isoformat()), (start, end))
        with self.assertRaises(ValueError):
            explicit_news_period("12월 9일부터 12월 1일까지 뉴스", CLOCK.today)

    def test_newsroom_navigation_is_omitted_when_no_usable_passage_remains(self):
        self.assertEqual(summary_text("뉴스룸 해시태그 #뉴스룸 메뉴 이름 댓글보기 공유하기 스크랩 글자 크기 변경 인쇄하기",
                                      "뉴스룸 해시태그"), "")
        self.assertEqual(summary_text(
            "글자 크기 변경 공유하기. 부산시는 공공 공사 계획을 발표했습니다. 관련 기사 링크와 광고.",
            "부산시 보도",
        ), "부산시는 공공 공사 계획을 발표했습니다.")
        self.assertEqual(summary_text("(서울=연합뉴스) 홍길동 기자 = 국토부는 공공 공사 계획을 발표했습니다.", "국토부 보도"),
                         "국토부는 공공 공사 계획을 발표했습니다.")
        self.assertEqual(summary_text("정부, 수도권 주택 공급 계획 발표, 홍길동 기자, 부동산 - 언론사", "정부, 수도권 주택 공급 계획 발표"), "")
        self.assertEqual(summary_text("민간 정비 현장 지원 관련 보도자료 내용입니다.", "민간 정비 현장 지원"), "")
        self.assertEqual(summary_text("커밍순. 지원이 돌아옵니다. 정부는 청년의 취업과 주거 지원 예산을 확대한다고 밝혔습니다.",
                                     "민생 예산", official=True), "정부는 청년의 취업과 주거 지원 예산을 확대한다고 밝혔습니다.")
        for title in ("Jtbc", "JTBC 뉴스"):
            source = SearchSource(id=1, title=title, content="시의회가 대중교통 지원 예산안을 의결했습니다.",
                                  url="https://news.jtbc.co.kr/article/NB12332464", published_date="2026-12-11")
            self.assertIsNone(_candidate(_Lead(source), PLAN, NewsQuery.from_text("오늘 뉴스", 5), lambda _: True))
        horoscope = SearchSource(id=1, title="12월 11일 띠별 운세", content="오늘의 재물운과 직장운을 한 번에 확인해 보세요.",
                                 url="https://news.example.com/horoscope", published_date="2026-12-11")
        self.assertIsNone(_candidate(_Lead(horoscope), PLAN, NewsQuery.from_text("오늘 뉴스", 5), lambda _: True))

    def test_requested_construction_specialty_filters_unrelated_articles(self):
        materials = NewsQuery.from_text("최근 건축 자재 뉴스 여섯 건만 알려줘", 5)
        law = NewsQuery.from_text("오늘 건축 관련 법령 뉴스 알려줘", 5)
        self.assertEqual((materials.category, materials.limit), ("construction_materials", 6))
        self.assertEqual(law.category, "construction_policy")
        source = SearchSource(id=1, title="아파트 가격", content="아파트 매매 가격이 지난해보다 올랐습니다.",
                              url="https://www.yna.co.kr/view/AKR202612110000", published_date="2026-12-11")
        self.assertIsNone(_candidate(_Lead(source), PLAN, materials, lambda _: True))

    def test_article_metadata_and_public_body_ignore_sidebar_and_comment_text(self):
        content = """
        <meta property="og:title" content="날짜 없는 검색 제목">
        <script type="application/ld+json">{"@graph":[{"@type":"NewsArticle","headline":"건축 계획 공개",
        "datePublished":"2026-12-11T10:00:00+09:00","publisher":{"name":"공식 발행처"}}]}</script>
        <article><p>국토부는 민간 건축 사업 지원 계획을 공개했습니다.</p>
        <aside>댓글 보기 메뉴 스크랩</aside><p class="related-articles">다른 기사 목록</p></article>
        <footer><img src="/images/v5/common/open_type_01.png" alt="공공누리 1유형 출처표시"></footer>
        """
        result = parse_article(content.encode(), collect_body=True)
        self.assertEqual(result.title, "건축 계획 공개")
        self.assertEqual(result.published_at, "2026-12-11T10:00:00+09:00")
        self.assertEqual(result.publisher, "공식 발행처")
        self.assertEqual(result.body, "국토부는 민간 건축 사업 지원 계획을 공개했습니다.")
        self.assertTrue(result.public_body)
        self.assertEqual(parse_article(content.encode()).body, "")

    def test_rss_publisher_scope_and_same_event_dedup_keep_the_actual_requested_count(self):
        fixtures = [
            ("주택 공급 새로운 제도 오늘 발표", "공급 사업의 심사 단계를 조정하는 건축 정책입니다."),
            ("주택 공급 새로운 제도 오늘 공식 발표", "건축 사업의 심사 단계를 개편한다고 발표했습니다."),
            ("반도체 설비 수출 확대", "반도체 수출 증가로 경제 부처가 투자 지원책을 발표했습니다."),
        ]
        rss = "<rss><channel>" + "".join(
            f"<item><title>{title}</title><description>{desc}</description>"
            f"<link>https://www.molit.go.kr/USR/NEWS/m_71/dtl.jsp?id=9500000{i}</link>"
            "<pubDate>Fri, 11 Dec 2026 13:00:00 +0900</pubDate></item>"
            for i,(title,desc) in enumerate(fixtures)
        ) + "</channel></rss>"
        records = _rss_items(rss.encode(), {"www.molit.go.kr"}, "molit rss")
        request = NewsQuery.from_text("오늘 건축 뉴스 5건 알려줘", 5)
        candidates = [candidate for row in records
                      if (candidate := _candidate(_Lead(row, "publisher_feed"), PLAN, request, lambda _: True))]
        articles, exact = _pick_articles(candidates, request, PLAN)
        self.assertTrue(exact)
        self.assertEqual((request.limit, len(articles)), (5, 1))
        self.assertEqual(articles[0].lead.publisher, "국토교통부")
        self.assertEqual(articles[0].lead.basis, "publisher_feed")

    def test_source_title_publication_and_event_dates_do_not_get_interchanged(self):
        source = SearchSource(id=1, title="건축전 발표 | KBS", content="행사일 2026년 12월 12일이며 건축전 티켓 정보를 발표했습니다.",
                              url="https://news.kbs.co.kr/news/pc/view/view.do?ncd=1234", published_date="2026-12-11")
        candidate = _candidate(_Lead(source), PLAN, NewsQuery.from_text("건축 뉴스", 5), lambda _: True)
        self.assertEqual(candidate.lead.source.title, "건축전 발표")
        self.assertEqual(candidate.publication.isoformat(), "2026-12-11")
        self.assertEqual(candidate.event.isoformat(), "2026-12-12")

    def test_searxng_keeps_reason_codes_and_counts_partial_success(self):
        response = _parse_results("뉴스", {"results":[{"url":"https://news.kbs.co.kr/news/pc/view/view.do?ncd=1234",
                                                      "title":"보도 제목입니다.","content":"관련 사건을 확인했습니다."}],
            "unresponsive_engines":[["duckduckgo news","Suspended: access denied"],["google news","CAPTCHA"],
                                     ["reuters","HTTP error: 503"],["bing news","parsing error"]]},5,None)
        self.assertEqual(response.status, "partial")
        failures = response._engine_failures
        self.assertEqual([issue.reason for issue in failures], ["access_denied","captcha","http_error","parsing_error"])
        self.assertTrue(failures[0].suspended)
        self.assertEqual(failures[2].http_status, 503)
        self.assertNotIn("_engine_failures", response.model_dump())


class PublicNewsTests(unittest.IsolatedAsyncioTestCase):
    async def test_redirect_and_robots_never_make_an_unapproved_request(self):
        reader = PublicNewsClient(2)
        visited = []

        async def get(url, limit):
            visited.append(url)
            if url.endswith("/robots.txt"):
                return NewsPage(url, 200, b"User-agent: *\nDisallow: /news/pc/view/view.do\n")
            if "molit.go.kr" in url:
                return NewsPage("http://127.0.0.1/", 302)
            raise AssertionError("Robots rules were ignored")

        with patch.object(reader, "_get", side_effect=get):
            self.assertIsNone(await reader.fetch("https://www.molit.go.kr/dev/board/board_rss.jsp?rss_id=N01", "feed"))
            self.assertIsNone(await reader.fetch("https://news.kbs.co.kr/news/pc/view/view.do?ncd=123", "article"))
        self.assertEqual(visited, ["https://www.molit.go.kr/robots.txt", "https://www.molit.go.kr/dev/board/board_rss.jsp?rss_id=N01",
                                   "https://news.kbs.co.kr/robots.txt"])
        self.assertIsNone(permitted_news_url("https://www.yna.co.kr:444/rss/news.xml", "feed"))
        self.assertIsNone(permitted_news_url("https://www.example.com/rss/news.xml", "feed"))

    async def test_restricted_publisher_content_and_feeds_never_become_fetch_targets(self):
        self.assertIsNone(permitted_news_url("https://www.yna.co.kr/view/AKR20261211000000", "article"))
        self.assertIsNone(permitted_news_url("https://www.fnnews.com/news/202612111200001234", "article"))
        self.assertIsNone(permitted_news_url("https://www.yna.co.kr/rss/news.xml", "feed"))
        self.assertIsNone(permitted_news_url("https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=02", "feed"))

    async def test_private_dns_record_is_blocked_before_connecting(self):
        import asyncio
        loop = asyncio.get_running_loop()
        records = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("203.0.113.17", 443))]
        with patch.object(loop, "getaddrinfo", return_value=records):
            self.assertIsNone(await _public_address("www.yna.co.kr"))

    async def test_pinned_https_keeps_original_host_and_rejects_oversize_payload(self):
        reader = PublicNewsClient(2)
        actual = httpx.AsyncClient
        called = []

        def transport(request):
            called.append(request.url.host)
            self.assertEqual(request.headers["Host"], "www.yna.co.kr")
            self.assertEqual(request.extensions["sni_hostname"], "www.yna.co.kr")
            return httpx.Response(200, headers={"Content-Length":"700000"})

        with (patch("app.news_http._public_address", return_value="8.8.8.8"),
              patch("app.news_http.httpx.AsyncClient", side_effect=lambda **kwargs:
                    actual(transport=httpx.MockTransport(transport), **kwargs))):
            self.assertIsNone(await reader._get("https://www.yna.co.kr/rss/news.xml", 650_000))
        self.assertEqual(called, ["8.8.8.8"])

    async def test_publisher_paywall_is_marked_by_metadata(self):
        content = b'<script type="application/ld+json">{"@type":"NewsArticle","isAccessibleForFree":false}</script>'
        self.assertTrue(parse_article(content).restricted)

    async def test_official_policy_lead_requires_license_on_the_linked_article(self):
        leads = _policy_leads('''
        <a href="/news/policyNewsView.do?newsId=148901234">
        <strong>민생 예산 확정</strong><span class="lead">청년과 취약계층을 위한 예산이 확정되었습니다.</span>
        <span class="source"><span>2026.12.11</span></span></a>''')
        self.assertEqual(leads[0].source.published_date, "2026-12-11")
        reader = PublicNewsClient(2)
        html = '<article><p>정부는 청년 취업과 주거 지원 예산을 확정했습니다.</p></article>'
        with patch.object(reader, "fetch", return_value=NewsPage(leads[0].source.url, 200,
                                                                 (html + "<p>공공누리 제1유형 관련 안내</p>").encode())):
            self.assertIsNone(await _enrich(leads[0], reader, require_open_license=True))
        with patch.object(reader, "fetch", return_value=NewsPage(leads[0].source.url, 200,
                               (html + '<a href="https://www.kogl.or.kr/info/licenseType1.do">공공누리</a>').encode())):
            evidence = await _enrich(leads[0], reader, require_open_license=True)
        self.assertEqual(evidence.basis, "public_article")

