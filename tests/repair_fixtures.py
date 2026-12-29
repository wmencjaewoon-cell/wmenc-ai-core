import json

import httpx


def review_verdict(**changes):
    return dict({
        "safe": True, "sufficient": True, "target_matches": True, "operation_allowed": True,
        "concrete": True, "feasible": True, "consistent": True, "decision": "accept",
        "step": None, "detail": None, "clarification": None,
    }, **changes)


def review_fixture(test, request):
    """Separate review traffic from the original generation queue and call counts."""
    payload = json.loads(request.content)
    if (payload.get("format") or {}).get("title") != "Verdict":
        return None
    if not hasattr(test, "reviews"):
        test.reviews = []
    test.reviews.append(payload)
    verdict = test.verdicts.pop(0) if hasattr(test, "verdicts") else review_verdict()
    if isinstance(verdict, httpx.Response):
        return verdict
    return httpx.Response(200, json={
        "model": payload["model"], "done": True, "done_reason": "stop",
        "prompt_eval_count": 105, "eval_count": 40,
        "message": {"role": "assistant", "content": json.dumps(verdict, ensure_ascii=False)},
    })


def repair_draft(**fields):
    return {
        "issue_area": "생활 설비",
        "risk_level": "unknown",
        "difficulty": "unknown",
        "recommended_action": "complex",
        **fields,
    }


def shower_guide():
    return repair_draft(
        issue_area="샤워기 호스", risk_level="low", difficulty="easy", recommended_action="self_repair",
        possible_causes=[{
            "name": "샤워기 호스나 패킹 손상",
            "reason": "호스 교체 요청을 받았으며 연결부 상태에 따라 패킹도 점검할 수 있습니다.",
            "confirming_sign": "호스 겉면 또는 연결부에 물기가 보입니다.",
            "unverified": "사용 중인 제품의 연결 구조와 호환 부품은 확인되지 않았습니다.",
        }],
        guide={
            "target": "샤워기 호스", "operation": "replace", "parts": ["샤워기 호스", "고무 패킹"],
            "tools": ["몽키스패너"],
            "steps": [
                {
                    "phase": "prepare", "title": "급수 차단과 호환 확인",
                    "description": "수전을 잠그고 새 샤워기 호스의 연결 규격과 고무 패킹을 기존 부품 및 설명서와 비교하세요.",
                    "precautions": "물이 계속 나오면 작업을 시작하지 마세요.",
                    "completion_check": "물이 멎고 두 연결부에 호환되는 제품인지 확인합니다.",
                },
                {
                    "phase": "repair", "title": "호스 연결과 패킹 고정",
                    "description": "몽키스패너를 연결 너트에 맞춰 기존 호스를 풀어내고, 고무 패킹을 넣은 새 샤워기 호스를 수전에 연결하세요.",
                    "precautions": "연결부가 고착되면 힘을 더 주지 마세요.",
                    "completion_check": "체결이 끝난 뒤 호스가 비틀리지 않았는지 확인해 주세요.",
                    "source_ids": [1, 999],
                },
                {
                    "phase": "verify", "title": "재급수와 누수 확인",
                    "description": "샤워기 호스를 모두 연결한 뒤 수전을 천천히 다시 열고 호스 양끝 연결부에 물방울이 맺히는지 살펴보세요.",
                    "precautions": "물이 새면 급수를 멈추고 사용하지 마세요.",
                    "completion_check": "연결부에 새는 물이 없고 안정적으로 물이 나오는지 확인하세요.",
                },
            ],
        },
        stop_conditions=["연결 너트가 고착되었거나 기존 접합부가 흔들리면 작업을 중단하세요."],
        source_ids=[1, 999],
    )


def toilet_clarification():
    return repair_draft(
        issue_area="변기 누수", recommended_action="needs_more_info",
        clarification={
            "question": "이미 보신 물기가 처음 어디에 생기나요?",
            "options": [
                {"value": "supply", "label": "급수 호스나 밸브 연결부"},
                {"value": "tank", "label": "물탱크 아래 연결부"},
                {"value": "floor", "label": "변기와 바닥이 만나는 곳"},
                {"value": "floor", "label": "변기 밑 바닥 부분"},
                {"value": "unknown", "label": "잘 모르겠어요"},
            ],
        },
    )


def is_repair_format(content):
    return "recommended_action" in content.get("format", {}).get("properties", {})
