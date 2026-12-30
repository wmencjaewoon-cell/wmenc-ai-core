import asyncio
import re
from dataclasses import dataclass
from itertools import zip_longest

from app.chat_intent import Question
from app.errors import ApiError
from app.schemas import ChatRequest, ImageCategory, ImageGroup, ImageSearchMetadata, ImageSearchResponse, SearchStatus
from app.search_query import build_search_query, check_search_privacy
from app.search_results import url_key
from app.searxng import SearXNGClient
from app.work_guidance import LEAK_SYMPTOM

_NO_IMAGES = re.compile(r"(?:사진|이미지)(?:은|는|를|을)?\s*(?:검색을?\s*)?(?:없이|빼고|제외|하지\s*(?:마|말))")
_VISUAL_SUFFIX = re.compile(
    r"\s*(?:(?:참고\s*)?(?:사진|이미지|실물|모습|형태)(?:을|를|로)?\s*)?"
    r"(?:(?:보여|찾아|검색해)\s*(?:줘|주세요|주실래요)?|볼\s*수\s*있(?:어|나요)|볼래(?:요)?|보고\s*싶어)"
    r"[.?!\s]*$"
    r"|(?:이|가)?\s*(?:어떻게\s*생겼|어떤\s*(?:모양|형태)(?:인)?)"
    r"(?:어|나요|는지|지|야)?[.?!\s]*$"
    r"|(?:이|가)?\s*어떻게\s*생겨(?:요)?[.?!\s]*$"
)
_VISUAL_PREFIX = re.compile(r"^(?:show me|images? of|photos? of)\s+", re.IGNORECASE)
_TOOL = re.compile(
    r"(?:몽키|멍키)\s*(?:스패너|렌치)|(?:조절식|가변)\s*스패너|육각\s*렌치|드라이버|스패너"
    r"|플라이어|펜치|드릴|수평계|줄자|렌치|톱|망치|공구"
)
_POSITION = re.compile(
    r"앞쪽|뒤쪽|왼쪽|오른쪽|안쪽|바깥쪽|외부|내부|중간|한가운데|바닥|아래쪽|위쪽|아래|밑(?:부분)?|하부|상부"
)
_TOILET_TANK = re.compile(r"물\s*탱크|수조|물통")
_SHOWER_HOSE = re.compile(r"샤워(?:기)?\s*호스")
_CABINET = re.compile(r"싱크대|수납장|가구|캐비닛")
_CABINET_DOOR = re.compile(r"문짝|문이|문을")
_HINGE = re.compile(r"경첩|힌지")
_BUILDING = re.compile(r"건축|인테리어|욕실|샤워|싱크대|경첩|수전|변기|문짝|타일|배수|배관|벽체|가구|창문|벽지|도어|호스")
_IMAGE_ERRORS: dict[str, SearchStatus] = {
    "searxng_timeout": "timeout", "searxng_unavailable": "unavailable",
    "web_search_blocked": "blocked", "invalid_search_query": "no_query",
    "image_search_disabled": "disabled",
}


@dataclass(frozen=True, slots=True)
class ImageQuery:
    type: ImageCategory
    title: str
    query: str


def _generic_query(question: str) -> str:
    query = _VISUAL_PREFIX.sub("", _VISUAL_SUFFIX.sub("", question))
    return build_search_query(query)


def _leak_queries(text: str) -> list[ImageQuery]:
    position = next((match.group() for match in _POSITION.finditer(text)), "")
    if "변기" in text:
        target = "변기 물탱크" if _TOILET_TANK.search(text) else "변기"
        if _TOILET_TANK.search(text):
            part = "물탱크 연결부 패킹"
        elif position in {"앞쪽", "바닥", "아래", "아래쪽", "하부", "밑", "밑부분"}:
            part = "바닥 연결부" if position == "바닥" else f"{position} 바닥 연결부"
        else:
            part = " ".join(filter(None, (position, "급수 밸브 호스 연결부")))
        return [
            ImageQuery("cause", "변기 누수 위치 참고", " ".join(filter(None, (target, position, "누수")))),
            ImageQuery("part", "변기 연결 부품 참고", f"변기 {part}"),
        ]
    if _SHOWER_HOSE.search(text):
        return [
            ImageQuery("cause", "샤워기 호스 누수 위치 참고",
                       " ".join(filter(None, ("샤워기 호스", position, "누수")))),
            ImageQuery("part", "샤워기 호스 부품 참고", "샤워기 호스 교체 부품"),
        ]
    return []


def images_declined(text: str) -> bool:
    return bool(_NO_IMAGES.search(text))


def _image_queries(question: Question, *, force: bool) -> list[ImageQuery]:
    text = question.text
    visual = question.visual
    repair = question.intent == "repair"
    if not force and (images_declined(text) or question.risk and not visual):
        return []
    if question.intent == "design":
        return [ImageQuery("interior_reference", "인테리어 참고 이미지", _generic_query(text))]

    if LEAK_SYMPTOM.search(text):
        queries = _leak_queries(text)
        if queries:
            return queries
    if _SHOWER_HOSE.search(text) and (repair or visual):
        return [
            ImageQuery("repair_step", "샤워기 호스 교체 참고", "샤워기 호스 교체 방법"),
            ImageQuery("part", "샤워기 호스와 고무 패킹", "샤워기 호스 고무 패킹 연결부"),
            ImageQuery("tool", "호스 연결부 작업에 쓰이는 공구 참고", "샤워기 호스 교체 몽키스패너"),
        ] if repair else [ImageQuery("part", "샤워기 호스 참고", "샤워기 호스")]
    cabinet = _CABINET.search(text)
    if cabinet and _HINGE.search(text) and (repair or visual):
        target = f"{cabinet.group()} 경첩"
        queries = [ImageQuery("part", "가구 경첩 부품 참고", f"{target} 숨은 경첩 종류")]
        if repair:
            queries.insert(0, ImageQuery("repair_step", "가구 경첩 작업 참고", f"{target} 교체 방법"))
        return queries
    if cabinet and _CABINET_DOOR.search(text) and question.intent == "symptom":
        target = f"{cabinet.group()} 문짝"
        # During diagnosis, avoid presenting an unconfirmed replacement part as the fix.
        plans = [ImageQuery("cause", "가구 문짝 위치 참고", f"{target} 처짐 틈새")]
        if visual or force or _HINGE.search(text):
            plans.append(ImageQuery("part", "가구 경첩 부품 참고", f"{cabinet.group()} 경첩"))
        return plans
    tool = _TOOL.search(text)
    if visual and tool:
        return [ImageQuery("tool", "공구 모양 참고", tool.group(0))]
    if _HINGE.search(text) and (visual or re.search(r"경첩\s*(?:의\s*)?종류", text)):
        return [ImageQuery("part", "경첩 참고 이미지", _generic_query(text))]
    if repair and _BUILDING.search(text):
        return [ImageQuery("repair_step", "수리·시공 참고 이미지", _generic_query(text))]
    if visual or force:
        category = "overview" if _BUILDING.search(text) else "general"
        return [ImageQuery(category, "참고 이미지", _generic_query(text))]
    return []


def _combine_images(
    plans: list[ImageQuery], responses: list[ImageSearchResponse | ApiError], maximum: int
) -> ImageSearchMetadata:
    images = []
    used = {}
    group_ids: list[list[int]] = [[] for _ in plans]
    matches = [response.results if isinstance(response, ImageSearchResponse) else [] for response in responses]
    for row in zip_longest(*matches):
        for index, result in enumerate(row):
            if result is None:
                continue
            key = url_key(result.image_url)
            if key not in used:
                if len(images) >= maximum:
                    continue
                used[key] = len(images) + 1
                images.append(result.model_copy(update={"id": used[key]}))
            if used[key] not in group_ids[index]:
                group_ids[index].append(used[key])
    groups = [
        ImageGroup(type=plan.type, title=plan.title, image_ids=ids)
        for plan, ids in zip(plans, group_ids) if ids
    ]
    errors = [response for response in responses if isinstance(response, ApiError)]
    partial = any(isinstance(response, ImageSearchResponse) and response.status == "partial" for response in responses)
    if images:
        status = "partial" if errors or partial else "success"
    else:
        status = _IMAGE_ERRORS.get(errors[0].detail.code, "error") if errors else "no_results"
    return ImageSearchMetadata(
        image_search_used=bool(images), image_search_status=status, image_queries=[plan.query for plan in plans],
        images=images, image_groups=groups,
    )


async def prepare_image_search(body: ChatRequest, question: Question, search: SearXNGClient) -> ImageSearchMetadata:
    if body.image_search == "off":
        return ImageSearchMetadata()
    try:
        plans = _image_queries(question, force=body.image_search == "on")
        if not plans:
            return ImageSearchMetadata()
        if not search.image_enabled:
            return ImageSearchMetadata(image_search_status="disabled")
        check_search_privacy(question.text)
    except ApiError as exc:
        return ImageSearchMetadata(image_search_status=_IMAGE_ERRORS.get(exc.detail.code, "error"))

    async def lookup(query: str) -> ImageSearchResponse | ApiError:
        try:
            return await search.search_images(query)
        except ApiError as exc:
            return exc

    plans = plans[:search.settings.image_search_max_queries]
    responses = await asyncio.gather(*(lookup(plan.query) for plan in plans))
    return _combine_images(plans, responses, search.settings.image_search_max_total)
