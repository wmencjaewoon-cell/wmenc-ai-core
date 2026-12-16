import base64
import hashlib
import hmac
import json
import secrets
from collections import OrderedDict
from dataclasses import dataclass
from time import time
from uuid import UUID

from app.errors import ApiError
from app.repair_schema import Clarification, ClarificationDraft, ClarificationOption, ClarificationSelection

_SIGNING_KEY = secrets.token_bytes(32)
_REVIEW_TTL_SECONDS = 1800
_REVIEWS: OrderedDict[tuple[UUID | None, UUID], str] = OrderedDict()


@dataclass(frozen=True, slots=True)
class SelectedOption:
    question: str
    value: str
    label: str
    prior_values: tuple[str, ...] = ()
    flow: str | None = None


@dataclass(frozen=True, slots=True)
class ReviewedState:
    guide_id: str
    fixture: str
    scope: str | None
    flicker: bool
    expires_at: int
    signature: str


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _decode(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _conversation_digest(user_turns: list[str]) -> str:
    material = json.dumps(user_turns, ensure_ascii=False, separators=(",", ":")).encode()
    return _encode(hashlib.sha256(material).digest())


def _sign(data: str, purpose: str = "") -> str:
    return _encode(hmac.digest(_SIGNING_KEY, (purpose + data).encode("ascii"), "sha256"))


def chat_choice_scope(conversation_id: UUID | None, user_id: UUID | None) -> str | None:
    if conversation_id is None and user_id is None:
        return None
    return _sign(f"{conversation_id}/{user_id}", "choice-scope:")


def issue_review_state(
    conversation_id: UUID, user_id: UUID | None, user_turns: list[str],
    *, guide_id: str, fixture: str, scope: str | None, flicker: bool, previous: ReviewedState | None = None,
) -> str | None:
    key = user_id, conversation_id
    if previous and _REVIEWS.get(key) != previous.signature:
        return None
    expires_at = previous.expires_at if previous else int(time()) + _REVIEW_TTL_SECONDS
    payload = [str(conversation_id), _sign(str(user_id), "owner:"), _conversation_digest(user_turns),
               guide_id, fixture, scope, flicker, expires_at]
    encoded = _encode(json.dumps(payload, separators=(",", ":")).encode())
    signature = _sign(encoded, "review:")
    _REVIEWS[key] = signature
    _REVIEWS.move_to_end(key)
    if len(_REVIEWS) > 1024:
        _REVIEWS.popitem(last=False)
    return f"{encoded}.{signature}"


def clear_review_state(conversation_id: UUID | None, user_id: UUID | None) -> None:
    if conversation_id is not None:
        _REVIEWS.pop((user_id, conversation_id), None)


def read_review_state(
    token: str | None, conversation_id: UUID | None, user_id: UUID | None, previous_user_turns: list[str],
) -> ReviewedState | None:
    if token is None or conversation_id is None:
        return None
    encoded, signature = token.split(".")
    if (_REVIEWS.get((user_id, conversation_id)) != signature
            or not hmac.compare_digest(_sign(encoded, "review:"), signature)):
        return None
    conversation, owner, digest, guide_id, fixture, scope, flicker, expires_at = json.loads(_decode(encoded))
    if (conversation != str(conversation_id) or owner != _sign(str(user_id), "owner:") or expires_at <= time()
            or digest != _conversation_digest(previous_user_turns)):
        return None
    return ReviewedState(guide_id, fixture, scope, flicker, expires_at, signature)


def sign_choices(
    question: str, choices: list[dict[str, str]], user_turns: list[str], *,
    prior_values: tuple[str, ...] = (), flow: str | None = None, scope: str | None = None,
) -> tuple[str, list[dict[str, str]]]:
    question_id = secrets.token_urlsafe(18)
    context = _conversation_digest(user_turns)
    options = []
    for choice in choices:
        payload = [question_id, context, question, choice["value"], choice["label"]]
        if flow is not None or scope is not None:
            payload.extend([list(prior_values), flow, scope])
        encoded = _encode(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode())
        options.append({**choice, "id": f"{encoded}.{_sign(encoded)}"})
    return question_id, options


def issue_clarification(
    card: ClarificationDraft, user_turns: list[str], *,
    prior_values: tuple[str, ...] = (), flow: str | None = None, scope: str | None = None,
) -> Clarification:
    question_id, options = sign_choices(
        card.question, [choice.model_dump() for choice in card.options], user_turns,
        prior_values=prior_values, flow=flow, scope=scope,
    )
    return Clarification(id=question_id, question=card.question, photo_requested=card.photo_requested,
                         options=[ClarificationOption(**option) for option in options])


def read_selection(
    selection: ClarificationSelection, previous_user_turns: list[str], *, scope: str | None = None,
) -> SelectedOption:
    encoded, signature = selection.option_id.split(".")
    if hmac.compare_digest(_sign(encoded), signature):
        question_id, context, question, value, label, *prior = json.loads(_decode(encoded))
        signed_scope = prior[2] if len(prior) > 2 else None
        if question_id == selection.question_id and context == _conversation_digest(previous_user_turns) and signed_scope == scope:
            return SelectedOption(question, value, label, tuple(prior[0]) if prior else (), prior[1] if prior else None)
    raise ApiError(422, "invalid_clarification_answer", "앞선 대화와 추가 질문에 발급된 선택지를 함께 보내 주세요.")
