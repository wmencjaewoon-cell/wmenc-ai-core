"""Server-owned component identities and service trades used by both A/S entry points."""

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache


def compact(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).casefold()


@dataclass(frozen=True, slots=True)
class Target:
    id: str
    names: tuple[str, ...]
    trade: str | None = None

    @property
    def name(self) -> str:
        return self.names[0]


TARGETS = (
    Target("shower_hose", ("샤워기 호스", "샤워 호스", "샤워기 연결 호스", "샤워기 연결줄"), "욕실 수전 수리"),
    Target("shower_connection", ("샤워기 호스 연결부", "샤워 호스 연결부"), "욕실 수전 수리"),
    Target("shower_head_outlet", ("헤드 출수구", "샤워기 헤드 출수구", "샤워기 헤드 분사구"), "욕실 수전 수리"),
    Target("shower_head", ("샤워기 헤드", "샤워 헤드"), "욕실 수전 수리"),
    Target("faucet_body", ("수전 몸통", "수전 본체"), "수전 누수 점검"),
    Target("cabinet_handle", ("서랍 손잡이", "서랍장 손잡이", "서랍 앞 손잡이"), "가구 손잡이 수리"),
    Target("cupboard_handle", ("수납장 손잡이", "수납장 문 손잡이", "싱크대 수납장 손잡이"), "가구 손잡이 수리"),
    Target("wood_door_handle", ("방문 손잡이", "실내 방문 손잡이", "실내 문손잡이"), "방문 손잡이 수리"),
    Target("cabinet_hinge", ("가구 경첩", "가구 힌지", "수납장 경첩", "수납장 힌지", "싱크대 경첩", "싱크대 힌지"), "가구 경첩 수리"),
    Target("cabinet_hinge_screw", ("가구 경첩 고정 나사", "가구 경첩 나사", "수납장 경첩 나사", "싱크대 경첩 나사"), "가구 경첩 수리"),
    Target("room_door_hinge", ("방문 경첩", "방문 힌지", "문 경첩"), "방문 경첩 수리"),
    Target("drain_strainer", ("배수 거름망", "배수구 거름망", "싱크대 거름망", "싱크대 배수 거름망"), "배수구 막힘 수리"),
    Target("wallpaper_seam", ("벽지 이음부", "벽지 이음매", "벽지 접합부"), "벽지 부분 보수"),
    Target("furniture_felt_pad", ("가구 바닥 펠트 패드", "가구 다리 펠트 패드", "가구 바닥 보호 패드"), "가구 보호 패드 교체"),
    Target("replaceable_bulb", ("교체형 전구", "교체형 광원"), "조명 수리"),
)
TARGET_BY_ID = {target.id: target for target in TARGETS}
_BY_NAME = {compact(name): target for target in TARGETS for name in target.names}


def target_identity(name: str) -> Target:
    key = compact(name)
    return _BY_NAME.get(key) or Target(f"local_{hashlib.sha256(key.encode()).hexdigest()[:16]}", (name,))


def approved_targets(scope: list[dict]) -> dict[str, Target]:
    return {target.id: target for target in (target_identity(permission["target"]) for permission in scope)}


def target_reference(value: str | None, targets: dict[str, Target]) -> Target | None:
    if value is None:
        return None
    return targets.get(value) or targets.get(target_identity(value).id)


@lru_cache(maxsize=128)
def _known_name_pattern(name: str) -> re.Pattern[str]:
    characters = r"\s*".join(map(re.escape, compact(name)))
    particle = r"(?:에서|으로|부터|까지|에는|에도|의|을|를|은|는|이|가|에|와|과|도|로)?"
    return re.compile(rf"(?<![\w]){characters}{particle}(?![\w])", re.IGNORECASE)


def mentions_target(text: str, target: Target) -> bool:
    if target.id not in TARGET_BY_ID:
        return compact(target.name) in compact(text)
    return any(_known_name_pattern(name).search(text) for name in target.names)
