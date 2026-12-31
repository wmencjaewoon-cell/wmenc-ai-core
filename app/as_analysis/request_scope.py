"""Protect the requested action across follow-ups. These hints never grant DIY permission."""
import re
from typing import Literal

from app.as_analysis.targets import compact

Goal = Literal["local_repair", "replacement", "open"]
_REPLACE = re.compile(r"교체|바꾸|바꿔|갈아끼|새것으로|새걸로")
_RESTORE = re.compile(r"보수|메우|메꾸|땜질|덧대|덧붙|때우|다시붙|재부착|복원|부분수리")
_REACH = re.compile(r"손이?닿|닿는|접근(?:이|할|가능|성)|바닥에서|발을딛|높이|사다리|몸을내밀")
_DAMAGE = re.compile(r"손상|파손|찢|주변|번졌|깨졌|금이|부식|균열")
_TOOLS = re.compile(r"공구|도구|장비|드라이버|스패너|렌치|집게|펜치")
_POSSESSION = re.compile(r"보유|가지고|갖고|갖추|준비|구비|있으신|있나|있어|있습|있는지|소지")
_ASK_REPLACE = re.compile(r"교체|탈거|탈착|분해가능|떼어낼|분리가능|재장착")
_ACCESS_POSITIVE = re.compile(r"손이?(?:편하게|쉽게|무리없이|잘)?닿(?:아|는|습|을수있)|접근(?:이)?가능")
_GUARD = re.compile(r"감전|가스|전기|배선|연기|화재|추락|스파크|누전|누수|붕괴|하중|중량|침수|과열|타는냄새")


def original_request(text: str) -> str:
    return text.split("사용자 설명:", 1)[-1].split("\n이전 선택:", 1)[0].strip()


def requested_goal(text: str) -> Goal:
    # A selected answer about replaceability is not a request for replacement.
    key = compact(original_request(text))
    if _REPLACE.search(key):
        return "open" if _RESTORE.search(key) else "replacement"
    return "local_repair" if _RESTORE.search(key) else "open"


def goal_hint(text: str, answers=()) -> str:
    goal = requested_goal(text)
    if goal == "open":
        return ""
    if goal == "local_repair":
        hint = ("원문의 국소 보수 요청을 유지한다. 사용자 교체 표시나 공구 유무로 전체 교체·탈거를 추론하지 않는다. "
                "겉면에서 분해 없이 가능한지 검토하고, 위험·장소가 불분명하면 안전하게 닿는지부터 묻는다. "
                "보수는 purpose=diagnose, 허용할 수 있으면 operation=restore다.")
    else:
        hint = ("요청한 부속의 교체만 검토한다. 사용자 교체형 근거와 고정 부위에 안전하게 접근 가능한지가 중요하다. "
                "가려진 부위에 손을 넣거나 덮개를 열게 하지 않는다. 공구 소유는 안전 근거가 아니다.")
    if answers:
        hint += " 이전 선택은 관찰 사실일 뿐 작업 요청을 바꾸지 않는다. 해결에 필요한 조건만 다시 평가한다."
    return hint


def tool_ownership(text: str) -> bool:
    key = compact(text)
    return bool(_TOOLS.search(key) and _POSSESSION.search(key) and not _REACH.search(key))


def question_issue(text: str, question: str, labels=()) -> str | None:
    q = compact(question)
    if _GUARD.search(q):
        return None
    if tool_ownership(q):
        return "tool_ownership"
    if not q:
        return None
    if requested_goal(text) == "local_repair":
        if _ASK_REPLACE.search(q) or (not (_REACH.search(q) or _DAMAGE.search(q))
                                     and any(_ASK_REPLACE.search(compact(x)) for x in labels)):
            return "changed_goal"
    return None


def access_known(facts: str) -> bool:
    return bool(_ACCESS_POSITIVE.search(compact(facts)))


def unrelated_observation(text: str, card: dict | None, *, safety: bool, facts: str) -> str | None:
    if not card:
        return None
    q = card.get("question", "")
    issue = question_issue(text, q, [x.get("label", "") for x in card.get("options", [])])
    if issue:
        return issue
    if (safety and requested_goal(text) == "local_repair" and not access_known(facts)
            and not (_REACH.search(compact(q)) or _GUARD.search(compact(q)) or _DAMAGE.search(compact(q)))
            and re.search("재질|소재|색상|무슨종류|어떤종류|고정방식|부착방식", compact(q))):
        return "access_first"
    return None
