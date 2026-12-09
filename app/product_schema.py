from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

ProductStatus = Literal["skipped", "disabled", "blocked", "no_query", "success", "partial", "no_results", "unavailable", "timeout", "error"]


class ProductResult(BaseModel):
    id: int = Field(ge=1)
    title: str
    brand: str | None = None
    merchant: str
    product_url: str | None = None
    image_url: str | None = None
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
    link_type: Literal["product_page", "search_page", "comparison_page"]


class ProductGroup(BaseModel):
    type: Literal["tool", "part", "query"]
    item_id: str | None = None
    name: str
    query: str
    product_ids: list[int] = Field(default_factory=list)
    compatibility_status: Literal["unverified"] = "unverified"
    compatibility_note: str


class ProductSearchResponse(BaseModel):
    query: str
    status: ProductStatus
    results: list[ProductResult] = Field(default_factory=list)
    failed_engines: list[str] = Field(default_factory=list)
    cached: bool = False


class ProductSearchMetadata(BaseModel):
    product_search_used: bool = False
    product_search_status: ProductStatus = "skipped"
    product_queries: list[str] = Field(default_factory=list)
    products: list[ProductResult] = Field(default_factory=list)
    product_groups: list[ProductGroup] = Field(default_factory=list)
