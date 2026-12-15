import base64
import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass

from app.errors import ApiError
from app.repair_schema import Clarification, ClarificationDraft, ClarificationOption, ClarificationSelection

_SIGNING_KEY = secrets.token_bytes(32)


@dataclass(frozen=True, slots=True)
class SelectedOption:
    question: str
    value: str
    label: str
    prior_values: tuple[str, ...] = ()
    flow: str | None = None


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _decode(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _conversation_digest(user_turns: list[str]) -> str:
    material = json.dumps(user_turns, ensure_ascii=False, separators=(",", ":")).encode()
    return _encode(hashlib.sha256(material).digest())


def _sign(data: str) -> str:
    return _encode(hmac.digest(_SIGNING_KEY, data.encode("ascii"), "sha256"))


def sign_choices(
    question: str, choices: list[dict[str, str]], user_turns: list[str], *,
    prior_values: tuple[str, ...] = (), flow: str | None = None,
) -> tuple[str, list[dict[str, str]]]:
    question_id = secrets.token_urlsafe(18)
    context = _conversation_digest(user_turns)
    options = []
    for choice in choices:
        payload = [question_id, context, question, choice["value"], choice["label"]]
        if flow is not None:
            payload.extend([list(prior_values), flow])
        encoded = _encode(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode())
        options.append({**choice, "id": f"{encoded}.{_sign(encoded)}"})
    return question_id, options


def issue_clarification(
    card: ClarificationDraft, user_turns: list[str], *, prior_values: tuple[str, ...] = (), flow: str | None = None,
) -> Clarification:
    question_id, options = sign_choices(
        card.question, [choice.model_dump() for choice in card.options], user_turns, prior_values=prior_values, flow=flow,
    )
    return Clarification(id=question_id, question=card.question, photo_requested=card.photo_requested,
                         options=[ClarificationOption(**option) for option in options])


def read_selection(selection: ClarificationSelection, previous_user_turns: list[str]) -> SelectedOption:
    encoded, signature = selection.option_id.split(".")
    if hmac.compare_digest(_sign(encoded), signature):
        question_id, context, question, value, label, *prior = json.loads(_decode(encoded))
        if question_id == selection.question_id and context == _conversation_digest(previous_user_turns):
            return SelectedOption(question, value, label, tuple(prior[0]) if prior else (), prior[1] if prior else None)
    raise ApiError(422, "invalid_clarification_answer", "앞선 대화와 추가 질문에 발급된 선택지를 함께 보내 주세요.")
