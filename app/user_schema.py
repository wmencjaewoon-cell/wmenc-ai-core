from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

LocationSource = Literal["selected_region", "work_site", "current"]
MAX_RADIUS_M = 30_000


class ChatLocation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    address: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)] | None = Field(
        default=None, repr=False, description="상세 주소를 제외한 행정구역을 확인하는 데 사용하는 앱 주소",
    )
    latitude: float | None = Field(default=None, repr=False, strict=True, ge=-90, le=90, allow_inf_nan=False)
    longitude: float | None = Field(default=None, repr=False, strict=True, ge=-180, le=180, allow_inf_nan=False)
    radius_m: int | None = Field(default=None, strict=True, ge=1, le=MAX_RADIUS_M)
    source: LocationSource = Field(description="이번에 직접 선택한 지역, 시공 현장 또는 현재 위치")
    consent: bool = Field(default=False, strict=True, description="current 위치를 이 요청에 사용하도록 사용자가 허용한 경우 true")

    @model_validator(mode="after")
    def require_address_or_coordinate_pair(self) -> "ChatLocation":
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("latitude and longitude must be provided together")
        if self.address is None and self.latitude is None:
            raise ValueError("an address or a coordinate pair is required")
        return self


LocationInput = ChatLocation | Annotated[list[ChatLocation], Field(min_length=1, max_length=3)]


class RepresentativeRegion(BaseModel):
    region_name: str | None = Field(description="상세 주소를 제외한 행정구역")
    verified: bool | None = Field(description="앱에서 저장한 지역 인증 상태")
    selected_by: Literal["active", "first_saved"]


class UserContextResponse(BaseModel):
    user_id: UUID
    display_name: str | None = None
    role: Literal["user", "admin"] | None = Field(default=None, description="마켓 프로필 역할")
    user_type: Literal["personal", "store"] | None = None
    store_verified: bool = False
    company_access: Literal["unverified"] = "unverified"
    representative_region: RepresentativeRegion | None = None
    radius_m: int | None = None
