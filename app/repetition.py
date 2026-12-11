import hashlib
import re
from collections import deque

from app.search_query import normalize_query

_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_PROTECTED_LINE = re.compile(r"^(?: {4}|\t| {0,3}\||\s*[^|\n]{0,80}\|[^|\n]+\||[^|\n]{1,80}\s\|\s\S)")
_PROSE_END = re.compile(r"[!?。]+(?=\s|$)|\.(?=[ \t]+\S)")
_LIST_ITEM = re.compile(r"^\s*(?:[-*+]\s|[0-9]{1,4}[.)]\s|>)")
_NUMERIC_ANSWER = re.compile(
    r"[0-9]+(?:[.,][0-9]+)*\s*(?:일|시간|분|년|개월|원|%|퍼센트|평|㎡)?\s*(?:이|가)?\s*"
    r"(?:남았|남아|지났|경과했|입니다\s*$|이에요\s*$|예요\s*$)"
    r"|(?:계산\s*)?결과(?:는|가)\s*[-+]?\d"
)
_NUMBER = re.compile(r"[+-]?\d+(?:[.,]\d+)*")
_LOOP_CHECK_INTERVAL = 32


class RepetitionGuard:
    """Detect repeated prose across chunks while preserving Markdown code and tables."""

    def __init__(self) -> None:
        self.stopped = False
        self._pending = ""
        self._recent: deque[str] = deque(maxlen=10)
        self._fence = ""
        self._line_start = True
        self._list_line = False
        self._checked_size = 0

    def feed(self, content: str, *, final: bool = False) -> str:
        if self.stopped:
            return ""
        self._pending += content
        pieces = []
        while self._pending:
            newline = self._pending.find("\n")
            line = self._pending if newline == -1 else self._pending[:newline]
            fence = _FENCE.match(line) if self._line_start else None
            protected = bool(self._fence or fence or (self._line_start and _PROTECTED_LINE.match(line)))
            listed = self._list_line or bool(self._line_start and _LIST_ITEM.match(line))

            if protected:
                if newline == -1 and not final:
                    break
                if fence:
                    marker = fence[1]
                    if not self._fence:
                        self._fence = marker
                    elif marker.startswith(self._fence) and not line[fence.end():].strip():
                        self._fence = ""
                    self._recent.clear()
                size = newline + 1 if newline >= 0 else len(line)
            else:
                sentence = _PROSE_END.search(line) if not listed else None
                if sentence and (sentence.end() < len(line) or newline >= 0 or final):
                    size = sentence.end()
                elif newline >= 0 or final:
                    size = newline + 1 if newline >= 0 else len(line)
                else:
                    if not listed and len(line) - self._checked_size >= _LOOP_CHECK_INTERVAL:
                        self._checked_size = len(line)
                        if self._cyclic_tail(line):
                            self.stopped = True
                    break
            unit = self._pending[:size]
            self._pending = self._pending[size:]
            if not protected and (self._repeats(unit, listed=listed) or (not listed and self._cyclic_tail(unit))):
                self.stopped = True
                break
            pieces.append(unit)
            self._checked_size = 0
            self._line_start = unit.endswith("\n")
            self._list_line = listed and not self._line_start
        if self.stopped:
            self._pending = ""
        return "".join(pieces)

    def _repeats(self, unit: str, *, listed: bool) -> bool:
        if "`" in unit:
            return False
        if listed:
            unit = _LIST_ITEM.sub("", unit)
        text = normalize_query(unit).strip(" .!*?#_>-…").casefold()
        if len(text) < (16 if listed else 10) or not any(char.isalpha() for char in text):
            return False
        if not listed and _NUMERIC_ANSWER.search(text):
            text = _NUMBER.sub("#", text)
        if len(text) > 500:
            text = hashlib.sha256(text.encode()).hexdigest()
        if self._recent.count(text) >= (3 if listed else 2):
            return True
        self._recent.append(text)
        return False

    @staticmethod
    def _cyclic_tail(text: str) -> bool:
        if len(text) < 60 or "`" in text[-360:]:
            return False
        tail = normalize_query(text[-360:]).casefold().rstrip(".!?。")
        for width in range(10, min(120, len(tail) // 3) + 1):
            phrase = tail[-width:]
            if tail[-3 * width:] == phrase * 3 and sum(char.isalpha() for char in phrase) >= 6:
                return True
        return False
