import re
from dataclasses import dataclass
from decimal import Decimal
from typing import TypeVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, ValidationError

from app.errors import ApiError
from app.search_query import check_search_privacy, normalize_query
from app.search_results import clean_text
from app.supabase import SupabaseSession, UserTable
from app.user_schema import MAX_RADIUS_M, RepresentativeRegion, UserContextResponse

_ADMIN_AREA = re.compile(r"[가-힣][가-힣0-9·]{0,23}(?:특별자치시|특별자치도|광역시|특별시|[시도군구읍면동리가])")
_BUILDING_LABEL = re.compile(r"아파트|오피스텔|빌라|타워|센터|관리동|별관|현관|건물|단지|필지|상가|공장|\d{3,}동$")
_SHORT_PROVINCES = set("서울 부산 대구 인천 광주 대전 울산 세종 경기 강원 충북 충남 전북 전남 경북 경남 제주".split())


def coarse_region(value: str | None) -> str | None:
    """Keep administrative names. App GPS labels can also contain streets and building names."""
    parts = []
    for word in normalize_query(value or "").split():
        if word == "대한민국" and not parts:
            continue
        if _BUILDING_LABEL.search(word) or (word not in _SHORT_PROVINCES and not _ADMIN_AREA.fullmatch(word)):
            break
        parts.append(word)
        if word.endswith(("동", "읍", "면", "리", "가")):
            break
        if len(parts) == 4:
            break
    return " ".join(parts) or None


class _DatabaseRow(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)


class _AccountRow(_DatabaseRow):
    id: UUID
    status: str | None


class _ProfileRow(_AccountRow):
    display_name: str | None
    role: str | None
    user_type: str | None
    business_verified: bool | None
    store_verification_status: str | None


class _RegionSettingsRow(_DatabaseRow):
    user_id: UUID
    active_region_id: StrictInt | None
    radius_km: Decimal | None


class _RegionRow(_DatabaseRow):
    id: StrictInt
    user_id: UUID
    region_name: str | None
    verified: bool | None


class _HomeRow(_DatabaseRow):
    id: UUID
    user_id: UUID
    is_default: StrictBool
    latitude: float | None = Field(ge=-90, le=90, allow_inf_nan=False, repr=False)
    longitude: float | None = Field(ge=-180, le=180, allow_inf_nan=False, repr=False)


_OwnedRow = TypeVar("_OwnedRow", bound=_DatabaseRow)


@dataclass(frozen=True, slots=True)
class SavedRegion:
    region: RepresentativeRegion | None
    radius_m: int | None


class UserContextService:
    def __init__(self, session: SupabaseSession) -> None:
        self._session = session

    async def _one(
        self, table: UserTable, model: type[_OwnedRow], *, owner: str, columns: str,
        filters: dict[str, str] | None = None,
    ) -> _OwnedRow | None:
        data = await self._session.select(table, {
            "select": columns, "limit": "1", **(filters or {}), owner: f"eq.{self._session.user_id}",
        })
        if not isinstance(data, list) or len(data) > 1:
            raise ApiError(502, "supabase_invalid_response", "사용자 정보의 형식을 확인할 수 없습니다.")
        if not data:
            return None
        try:
            row = model.model_validate(data[0])
        except ValidationError:
            raise ApiError(502, "supabase_invalid_response", "사용자 정보의 형식을 확인할 수 없습니다.") from None
        if getattr(row, owner) != self._session.user_id:
            raise ApiError(403, "user_scope_violation", "현재 계정의 정보만 조회할 수 있습니다.")
        return row

    @staticmethod
    def _check_account(profile: _AccountRow | None) -> None:
        if profile is not None and profile.status not in {None, "active"}:
            raise ApiError(403, "account_access_denied", "현재 계정 상태에서는 사용자 정보를 이용할 수 없습니다.")

    async def home_coordinates(self, home_id: UUID | None) -> tuple[float, float] | None:
        row = await self._one(
            "user_homes", _HomeRow, owner="user_id", columns="id,user_id,is_default,latitude,longitude",
            filters={"id": f"eq.{home_id}"} if home_id is not None else {"is_default": "eq.true"},
        )
        if (home_id is not None and (row is None or row.id != home_id)) or (row is not None and home_id is None and not row.is_default):
            raise ApiError(403, "home_access_denied", "현재 계정이 소유한 집을 선택해 주세요.")
        if row is not None and row.latitude is not None and row.longitude is not None:
            return row.latitude, row.longitude
        return None

    async def profile(self) -> UserContextResponse:
        profile = await self._one(
            "profiles", _ProfileRow, owner="id",
            columns="id,status,display_name,role,user_type,business_verified,store_verification_status",
        )
        self._check_account(profile)
        if profile is None:
            return UserContextResponse(user_id=self._session.user_id)

        display_name = clean_text(profile.display_name, 100) or None
        if display_name:
            try:
                check_search_privacy(display_name)
            except ApiError:
                display_name = None
        role = profile.role if profile.role in {"user", "admin"} else None
        account_type = profile.user_type if profile.user_type in {"personal", "store"} else None
        return UserContextResponse(
            user_id=profile.id, display_name=display_name, role=role, user_type=account_type,
            store_verified=(account_type == "store" and profile.business_verified is True
                            and profile.store_verification_status == "approved"),
        )

    async def saved_region(self) -> SavedRegion:
        account = await self._one("profiles", _AccountRow, owner="id", columns="id,status")
        self._check_account(account)
        return await self._saved_region()

    async def _region_settings(self) -> _RegionSettingsRow | None:
        return await self._one(
            "user_region_settings", _RegionSettingsRow, owner="user_id", columns="user_id,active_region_id,radius_km",
        )

    @staticmethod
    def _radius_metres(settings: _RegionSettingsRow | None) -> int | None:
        radius = settings.radius_km if settings else None
        return int(radius * 1000) if radius is not None and Decimal("0.001") <= radius <= MAX_RADIUS_M // 1000 else None

    async def saved_search_radius(self) -> int | None:
        return self._radius_metres(await self._region_settings())

    async def _saved_region(self) -> SavedRegion:
        settings = await self._region_settings()
        metres = self._radius_metres(settings)
        active_id = settings.active_region_id if settings else None
        columns = "id,user_id,region_name,verified"
        if active_id is not None:
            region = await self._one("user_regions", _RegionRow, owner="user_id", columns=columns, filters={"id": f"eq.{active_id}"})
            if region is not None:
                if region.id != active_id:
                    raise ApiError(502, "supabase_invalid_response", "대표동네 설정과 등록된 지역을 일치시킬 수 없습니다.")
                return SavedRegion(RepresentativeRegion(
                    region_name=coarse_region(region.region_name), verified=region.verified, selected_by="active",
                ), metres)
        region = await self._one(
            "user_regions", _RegionRow, owner="user_id", columns=columns, filters={"order": "created_at.asc,id.asc"},
        )
        representative = RepresentativeRegion(
            region_name=coarse_region(region.region_name), verified=region.verified, selected_by="first_saved",
        ) if region else None
        return SavedRegion(representative, metres)

    async def context(self) -> UserContextResponse:
        profile = await self.profile()
        saved = await self._saved_region()
        return profile.model_copy(update={"representative_region": saved.region, "radius_m": saved.radius_m})
