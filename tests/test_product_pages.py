import json
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import httpx

from app.product_catalog import direct_criteria
from app.product_pages import PublicProductPages, _metadata
from app.product_schema import ProductResult

_URL = "https://himpelshop.com/product/fan/88/category/25/display/1/"
_IMAGE = "https://himpelshop.com/assets/fan.jpg"
_RULES = "User-agent: *\nDisallow:\n"


def candidate(url=_URL):
    return ProductResult(
        id=1, title="욕실 환풍기 모델 C2", merchant="힘펠 공식몰", source_url=url, product_url=url,
        retrieved_at=datetime.now(timezone.utc), link_type="product_page",
    )


def document(**offer):
    linked = {"@type": "Product", "name": "힘펠 욕실 환풍기 90CMH", "url": _URL,
              "brand": {"@type": "Brand", "name": "힘펠"}, "material": "ABS", "image": "/assets/fan.jpg", "offers": offer}
    recommended = {"@type": "Product", "name": "욕실 환풍기", "url": "https://himpelshop.com/product/fan/89/",
                   "offers": {"price": "6000", "priceCurrency": "KRW"}}
    return f'<script type="application/ld+json">{json.dumps({"@graph": [recommended, linked]})}</script>'


class ProductPageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.criteria = direct_criteria("욕실 환풍기")[1][0]
        self.pages = PublicProductPages()

    def test_structured_metadata_uses_only_the_matching_offer_and_keeps_its_source(self):
        started = datetime.now(timezone.utc)
        status, item = _metadata(document(price="25,000.00", priceCurrency="KRW"), _URL, candidate(), self.criteria)
        self.assertEqual(status, "verified")
        self.assertEqual((item.price, item.currency, item.price_basis), (25000, "KRW", "provider_metadata"))
        self.assertEqual((item.brand, item.material, item.image_url), ("힘펠", "ABS", _IMAGE))
        self.assertEqual(item.image_status, "manufacturer_official")
        self.assertEqual(item.image_evidence.match_basis, "product_page_metadata")
        self.assertEqual(item.specifications, {"product_metadata": "90cmh"})
        self.assertIsNone(item.availability)
        self.assertEqual(item.metadata_source_url, _URL)
        self.assertGreaterEqual(item.metadata_checked_at, started)

    def test_aggregate_price_currency_and_preview_restrictions(self):
        for offer in ({"@type": "AggregateOffer", "lowPrice": "25000", "priceCurrency": "KRW"},
                      {"price": "25", "priceCurrency": "USD"}, {"price": "25000"}):
            _, item = _metadata(document(**offer), _URL, candidate(), self.criteria)
            self.assertIsNone(item.price)
            self.assertIsNone(item.price_basis)
        restricted = '<meta name="robots" content="nosnippet">' + document(price=25000, priceCurrency="KRW")
        self.assertEqual(_metadata(restricted, _URL, candidate(), self.criteria), ("preview_denied", None))

    def test_website_preview_uses_its_canonical_product_and_does_not_upgrade_price_evidence(self):
        html = ('<meta property="og:type" content="website">'
                '<meta property="og:title" content="힘펠 욕실 환풍기 C2">'
                '<meta property="og:url" content="https://himpelshop.com/product/fan/88/">'
                '<meta property="og:image:secure_url" content="/assets/fan.jpg">')
        status, item = _metadata(html, _URL, candidate(), self.criteria)
        self.assertEqual(status, "image_preview_verified")
        self.assertEqual(item.image_url, _IMAGE)
        self.assertEqual(item.verification_status, "search_result_only")
        self.assertIsNone(item.price)
        mismatch = html.replace("/fan/88/", "/fan/89/")
        self.assertEqual(_metadata(mismatch, _URL, candidate(), self.criteria), ("no_structured_product", None))

    async def test_robots_and_access_denied_prevent_followup_http_requests(self):
        with patch.object(self.pages, "_get", new=AsyncMock(return_value=(200, "User-agent: *\nDisallow: /product/"))):
            results, checked = await self.pages.enrich([candidate()], self.criteria, 1, 5)
            self.assertEqual(checked, {"robots_disallowed": 1})
            self.assertEqual(results[0].verification_status, "search_result_only")
            self.pages._get.assert_awaited_once_with("https://himpelshop.com/robots.txt", 65_536)

        pages = PublicProductPages()
        with patch.object(pages, "_get", new=AsyncMock(side_effect=[(200, _RULES), (403, None)])):
            results, checked = await pages.enrich([candidate(), candidate(_URL.replace("/88/", "/89/"))], self.criteria, 1, 5)
            self.assertEqual(checked, {"access_denied": 2})
            self.assertEqual(len(results), 2)
            self.assertEqual(pages._get.await_count, 2)

    async def test_unknown_host_private_resolution_and_redirects_are_never_requested(self):
        with patch("app.product_pages.public_ipv4", new=AsyncMock(return_value=None)) as resolve:
            results, checked = await self.pages.enrich(
                [candidate("https://other-shop.example.com/product/fan/88/"), candidate()], self.criteria, 1, 5,
            )
            self.assertEqual(checked, {"unsupported_metadata_host": 1, "robots_unavailable": 1})
            self.assertEqual(len(results), 2)
            resolve.assert_awaited_once_with("himpelshop.com")

        pages = PublicProductPages()
        actual = httpx.AsyncClient
        visited = []

        def response(request):
            visited.append(request.url)
            self.assertEqual(request.url.host, "8.8.8.8")
            self.assertEqual(request.headers["Host"], "himpelshop.com")
            self.assertEqual(request.extensions["sni_hostname"], "himpelshop.com")
            if request.url.path == "/robots.txt":
                return httpx.Response(200, stream=httpx.ByteStream(_RULES.encode()))
            self.assertNotIn("token", request.url.params)
            return httpx.Response(302, headers={"Location": "http://127.0.0.1/private"})

        with (patch("app.product_pages.public_ipv4", new=AsyncMock(return_value="8.8.8.8")),
              patch("app.product_pages.httpx.AsyncClient", side_effect=lambda **kwargs:
                    actual(transport=httpx.MockTransport(response), **kwargs))):
            _, checked = await pages.enrich([candidate(_URL + "?token=example")], self.criteria, 1, 5)
        self.assertEqual(checked, {"redirect": 1})
        self.assertEqual(len(visited), 2)

    async def test_missing_page_is_removed_but_a_timeout_preserves_indexed_product(self):
        with patch.object(self.pages, "_get", new=AsyncMock(side_effect=[(200, _RULES), (404, None), TimeoutError])):
            second = candidate(_URL.replace("/88/", "/89/"))
            items, checked = await self.pages.enrich([candidate(), second], self.criteria, 1, 5)
        self.assertEqual(items, [second])
        self.assertEqual(checked, {"missing_product_page": 1, "timeout": 1})
