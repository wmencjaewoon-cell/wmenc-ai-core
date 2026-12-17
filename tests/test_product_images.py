import asyncio
import unittest
from datetime import datetime, timezone
from io import BytesIO
from unittest.mock import AsyncMock, patch

import httpx
from PIL import Image

from app.config import Settings
from app.product_catalog import direct_criteria
from app.product_image_assets import PublicProductImageAssets, approved_image_asset
from app.product_images import ProductImages, _image_match, distinct_product_images
from app.product_schema import ProductImageEvidence, ProductResult
from app.searxng import SearXNGClient

_COUPANG = "https://www.coupang.com/vp/products/987654321"
_ASSET = "https://thumbnail.coupangcdn.com/thumbnails/remote/492x492ex/image/product/card.jpg"
_GALLERY = "https://gi.esmplus.com/seller/hinge.jpg"


def product(title, url=_COUPANG, **fields):
    return ProductResult(id=1, title=title, merchant="판매처", product_url=url, source_url=url,
                         retrieved_at=datetime.now(timezone.utc), link_type="product_page", **fields)


def hit(title, url=_COUPANG, asset=_ASSET):
    return {"title": title, "url": url, "img_src": asset, "engine": "bing images"}


class ProductImageMatchingTests(unittest.TestCase):
    def test_real_mobile_listing_id_must_match_its_merchant_and_material(self):
        item = product("PVC 샤워기 호스 1.5m", "https://item.gmarket.co.kr/Item?goodsCode=321987")
        request = direct_criteria("샤워기 호스 1.5m")[1][0]
        mobile = "https://m.gmarket.co.kr/vi/product/321987?utm_source=fixture"
        match = _image_match(item, request, hit("PVC 샤워기 호스 150cm", mobile, _GALLERY))
        self.assertEqual(match.evidence.match_basis, "same_listing_id")
        self.assertEqual(match.evidence.source_url, mobile.split("?")[0])
        self.assertIsNone(_image_match(item, request, hit("스텐 샤워기 호스 1.5m", mobile, _GALLERY)))
        self.assertIsNone(_image_match(item, request, hit("PVC 샤워기 호스 2m", mobile, _GALLERY)))
        other_shop = "https://itempage3.auction.co.kr/DetailView.aspx?itemno=321987"
        self.assertIsNone(_image_match(item, request, hit(item.title, other_shop, _GALLERY)))

    def test_variants_with_incompatible_options_and_unrelated_sources_stay_unconfirmed(self):
        title = "비츠온 LED 전구 E26 8W, 주광색, 4개"
        request = direct_criteria("LED 전구")[1][0]
        selected = _COUPANG + "?itemId=42&vendorItemId=53"
        item = product(title, selected)
        self.assertIsNotNone(_image_match(item, request, hit(title, selected)))
        for candidate in (
            hit(title, _COUPANG), hit(title, selected.replace("itemId=42", "itemId=41")),
            hit(title.replace("4개", "8개"), selected), hit(title.replace("주광색", "전구색"), selected),
            hit(title, selected.replace("987654321", "987654322")), hit(title, "https://blog.naver.com/example/801"),
            hit(title, selected, "https://example.com/assets/image.jpg"),
        ):
            self.assertIsNone(_image_match(item, request, candidate), candidate)

    def test_discovered_manufacturer_image_requires_brand_model_and_specification(self):
        title = "힘펠 플렉스 C2-100LW 욕실 환풍기 90CMH"
        item = product(title, brand="힘펠")
        request = direct_criteria("욕실 환풍기")[1][0]
        source = "https://himpelshop.com/product/fan/88/category/25/display/1/"
        asset = "https://himpelshop.com/web/product/fan.jpg"
        match = _image_match(item, request, hit(title, source, asset))
        self.assertEqual((match.status, match.evidence.match_basis), ("manufacturer_official", "official_brand_model"))
        self.assertIsNone(_image_match(item, request, hit(title.replace("90CMH", "70CMH"), source, asset)))
        self.assertIsNone(_image_match(item, request, hit(title.replace("100LW", "100LF"), source, asset)))

    def test_deduplicates_cdn_resize_urls_without_displacing_the_official_image(self):
        indexed = product("샤워기 호스", image_url=_ASSET, image_status="matched_search")
        publisher = product("다른 호스", image_url=_ASSET.replace("492x492ex", "640x640ex"), image_status="merchant_official")
        first, second = distinct_product_images([indexed, publisher])
        self.assertIsNone(first.image_url)
        self.assertEqual(second.image_url, publisher.image_url)
        self.assertEqual(indexed.image_url, _ASSET)


class PublicProductImageTests(unittest.IsolatedAsyncioTestCase):
    def test_non_public_assets_and_disguised_downloads_are_rejected_before_network_io(self):
        for url in (
            "http://thumbnail.coupangcdn.com/images/photo.jpg",
            "https://127.0.0.1/photo.jpg",
            "https://thumbnail.coupangcdn.com@private.example.com/photo.jpg",
            "https://thumbnail.coupangcdn.com/%252e%252e/private.jpg",
            "https://thumbnail.coupangcdn.com/public/photo.svg",
            "https://thumbnail.coupangcdn.com/public/photo.jpg?file=private",
            "https://thumbnail.coupangcdn.com/public/photo.jpg?token=secret",
            "https://search.pstatic.net/sunny?src=https%3A%2F%2Fthumbnail.coupangcdn.com%2Fphoto.jpg&type=%2Fprivate",
        ):
            self.assertIsNone(approved_image_asset(url, _COUPANG), url)

    async def test_robots_disallowed_image_is_not_requested(self):
        assets = PublicProductImageAssets()
        blocked = ("ok", b"User-agent: *\nDisallow: /thumbnails/\n", None)
        with patch.object(assets, "_get", new=AsyncMock(return_value=blocked)) as fetch:
            self.assertEqual(await assets.verify(_ASSET, _COUPANG), ("robots_disallowed", None, None))
            fetch.assert_awaited_once_with("https://thumbnail.coupangcdn.com/robots.txt", robots=True)

    async def test_public_dns_pin_only_decodes_bounded_raster_responses(self):
        body = BytesIO()
        Image.new("RGB", (64, 64), "blue").save(body, "PNG")
        actual = httpx.AsyncClient
        visited = []

        def response(request):
            visited.append(request.url.path)
            self.assertEqual(request.url.host, "8.8.8.8")
            self.assertEqual(request.headers["Host"], "thumbnail.coupangcdn.com")
            self.assertEqual(request.extensions["sni_hostname"], "thumbnail.coupangcdn.com")
            if request.url.path == "/robots.txt":
                return httpx.Response(404)
            if request.url.path.endswith("redirect.jpg"):
                return httpx.Response(302, headers={"Location": "http://127.0.0.1/secret.jpg"})
            if request.url.path.endswith("invalid.jpg"):
                return httpx.Response(200, headers={"Content-Type": "image/png"}, stream=httpx.ByteStream(b"<html>"))
            if request.url.path.endswith("oversize.jpg"):
                return httpx.Response(200, headers={"Content-Type": "image/png", "Content-Length": "10000000"})
            return httpx.Response(200, headers={"Content-Type": "image/png"}, stream=httpx.ByteStream(body.getvalue()))

        assets = PublicProductImageAssets()
        with (patch("app.product_image_assets.public_ipv4", new=AsyncMock(return_value="8.8.8.8")),
              patch("app.product_image_assets.httpx.AsyncClient", side_effect=lambda **options:
                    actual(transport=httpx.MockTransport(response), **options))):
            status, url, digest = await assets.verify(_ASSET, _COUPANG)
            self.assertEqual((status, url), ("loadable", _ASSET))
            self.assertEqual(len(digest), 64)
            for name, expected in (("redirect", "asset_unavailable"), ("invalid", "invalid_image"), ("oversize", "asset_size_limit")):
                self.assertEqual((await assets.verify(_ASSET.replace("card", name), _COUPANG))[0], expected)
        self.assertEqual(visited.count("/robots.txt"), 1)
        self.assertEqual(len(visited), 5)

    async def test_nonpublic_dns_result_never_opens_a_connection(self):
        with (patch("app.product_image_assets.public_ipv4", new=AsyncMock(return_value=None)),
              patch("app.product_image_assets.httpx.AsyncClient") as client):
            status, url, _ = await PublicProductImageAssets().verify(_ASSET, _COUPANG)
        self.assertEqual((status, url), ("robots_unavailable", None))
        client.assert_not_called()


class ProductImageEnrichmentTests(unittest.IsolatedAsyncioTestCase):
    async def test_cached_listing_image_reuses_verified_asset_and_keeps_preexisting_image(self):
        request = direct_criteria("샤워기 호스 1.5m")[1][0]
        item = product("PVC 샤워기 호스 1.5m", material="PVC")
        existing = product("스텐 샤워기 호스", _COUPANG + "1", image_url=_GALLERY, image_status="merchant_official",
                           image_evidence=ProductImageEvidence(source_url=_COUPANG, match_basis="product_page_metadata"))
        client = SearXNGClient(Settings.model_validate({"PRODUCT_IMAGE_MAX_QUERIES": 1}))
        images = ProductImages(client)
        with (patch.object(client, "image_hits", new=AsyncMock(return_value=([hit(item.title)], [], False))) as search,
              patch.object(images._assets, "verify", new=AsyncMock(return_value=("loadable", _ASSET, "digest"))) as asset):
            rows, checks = await images.enrich([existing, item], request, 1, 5)
            repeated, cached = await images.enrich([existing, item], request, 1, 5)
        self.assertEqual(rows[0].image_url, _GALLERY)
        self.assertEqual(rows[1].image_status, "matched_search")
        self.assertIsNotNone(rows[1].image_evidence.checked_at)
        self.assertEqual(repeated[1].image_url, _ASSET)
        self.assertEqual((checks["queries"], checks["filled"], cached["cached"]), (1, 1, 1))
        self.assertIn("987654321", search.call_args.args[0])
        self.assertIn("1.5m", search.call_args.args[0])
        search.assert_awaited_once()
        asset.assert_awaited_once()

    async def test_slow_image_lookup_is_cancelled_without_removing_a_product_card(self):
        request = direct_criteria("샤워기 호스")[1][0]
        item = product("샤워기 호스", price=5500)
        client = SearXNGClient(Settings())
        images = ProductImages(client)
        cancelled = asyncio.Event()

        async def slow(*args, **kwargs):
            try:
                await asyncio.sleep(5)
            finally:
                cancelled.set()

        with patch.object(client, "image_hits", side_effect=slow):
            rows, summary = await images.enrich([item], request, .25, 5)
        self.assertEqual(summary["budget_exhausted"], 1)
        self.assertTrue(cancelled.is_set())
        self.assertIsNone(rows[0].image_url)
        self.assertEqual(rows[0].price, 5500)
