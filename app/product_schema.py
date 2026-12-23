from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, PrivateAttr, computed_field

from app.tool_schema import SearchEngineFailure

ProductStatus = Literal["skipped", "disabled", "blocked", "no_query", "success", "partial", "no_results", "unavailable", "timeout", "error"]
ProductImageStatus = Literal["merchant_official", "manufacturer_official", "matched_search", "reference", "unverified"]
ProductLinkStatus = Literal[
    "verified", "search_result_only", "access_restricted", "removed_or_discontinued", "unverified", "official_search",
]


class ProductImageEvidence(BaseModel):
    source_url: str
    match_basis: Literal["product_page_metadata", "indexed_listing", "same_product_url", "same_listing_id", "official_brand_model"]
    engine: str | None = None
    checked_at: datetime | None = None


class ProductLinkEvidence(BaseModel):
    reason: str
    scope: Literal["core_server"] = "core_server"
    http_status: int | None = None
    robots_http_status: int | None = None
    checked_at: datetime | None = None


class ProductResult(BaseModel):
    _image_digest: str | None = PrivateAttr(default=None)

    id: int = Field(ge=1)
    title: str
    brand: str | None = None
    material: str | None = None
    merchant: str
    merchant_id: str | None = None
    product_url: str | None = None
    listing_number: str | None = None
    link_status: ProductLinkStatus = "search_result_only"
    link_evidence: ProductLinkEvidence | None = None
    fallback_search_url: str | None = None
    image_url: str | None = None
    image_status: ProductImageStatus = "unverified"
    image_evidence: ProductImageEvidence | None = None
    price: int | float | None = None
    currency: str | None = None
    price_basis: Literal["search_snippet", "provider_metadata"] | None = None
    description: str | None = None
    specifications: dict[str, str] | None = None
    specification_match: Literal["not_requested", "matched_in_search_metadata", "unconfirmed"] = "not_requested"
    availability: str | None = None
    source_url: str
    engine: str | None = None
    retrieved_at: datetime
    verification_status: Literal["search_result_only", "sale_page_verified"] = "search_result_only"
    metadata_source_url: str | None = None
    metadata_checked_at: datetime | None = None
    link_type: Literal["product_page", "search_page", "comparison_page"]

    @computed_field
    @property
    def preferred_url(self) -> str | None:
        """The main card action. source_url is evidence, not a fallback purchase link."""
        if self.link_type != "product_page":
            return self.source_url
        if self.link_status in {"access_restricted", "removed_or_discontinued"}:
            return self.fallback_search_url
        if self.link_status == "verified":
            return self.product_url
        return self.fallback_search_url or self.product_url


class ProductGroup(BaseModel):
    type: Literal["tool", "part", "query"]
    item_id: str | None = None
    name: str
    query: str
    product_ids: list[int] = Field(default_factory=list)
    compatibility_status: Literal["unverified"] = "unverified"
    compatibility_note: str


class ProductSearchAttempt(BaseModel):
    query: str
    merchant_id: str | None = None
    scope: str | None = None
    status: ProductStatus
    provider_candidates: int = 0
    indexed_detail_pages: int = 0
    results: int = 0
    detail_pages: int = 0
    engines: list[str] = Field(default_factory=list)
    engine_hits: dict[str, int] = Field(default_factory=dict)
    exclusions: dict[str, int] = Field(default_factory=dict)
    elapsed_ms: int | None = None
    failed_engines: list[str] = Field(default_factory=list)
    engine_failures: list[SearchEngineFailure] = Field(default_factory=list)
    error_code: str | None = None


class MerchantSearchLink(BaseModel):
    merchant_id: str
    merchant: str
    url: str
    link_type: Literal["search_page"] = "search_page"
    link_status: Literal["official_search"] = "official_search"
    product_id: int | None = None
    product_title: str | None = None


class ProductSearchResponse(BaseModel):
    query: str
    status: ProductStatus
    results: list[ProductResult] = Field(default_factory=list)
    failed_engines: list[str] = Field(default_factory=list)
    cached: bool = False
    attempts: list[ProductSearchAttempt] = Field(default_factory=list)
    merchant_search_links: list[MerchantSearchLink] = Field(default_factory=list)
    metadata_checks: dict[str, int] = Field(default_factory=dict)
    image_checks: dict[str, int] = Field(default_factory=dict)


class ProductSearchMetadata(BaseModel):
    product_search_used: bool = False
    product_search_status: ProductStatus = "skipped"
    product_queries: list[str] = Field(default_factory=list)
    products: list[ProductResult] = Field(default_factory=list)
    product_groups: list[ProductGroup] = Field(default_factory=list)
    product_attempts: list[ProductSearchAttempt] = Field(default_factory=list)
    merchant_search_links: list[MerchantSearchLink] = Field(default_factory=list)
    product_price_order: bool = False
    product_metadata_checks: dict[str, int] = Field(default_factory=dict)
    product_image_checks: dict[str, int] = Field(default_factory=dict)
