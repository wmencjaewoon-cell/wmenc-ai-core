import re

from app.schemas import SearchSource

_URL = re.compile(
    r"\b(?:[A-Z][A-Z0-9+.-]*://|(?:https?|mailto|javascript|data):|www\.)[^\s<>()\[\]\"'`]*"
    r"|(?<![\w@])(?:[A-Z0-9-]+\.)+(?:[A-Z]{2}|com|org|net|gov|edu|dev|app|info|biz|xyz|site|online|invalid|example|test)"
    r"\b[^\s<>()\[\]\"'`]*",
    re.IGNORECASE,
)
_LINK_TARGET = re.compile(r"(?<=\]\()[^\s)]+(?=\))")
_EMPTY_LINK = re.compile(r"(\[[^\]\n]*\])\(\)")
_CITATION = re.compile(r"\[\s*([0-9]+(?:\s*,\s*[0-9]+)*)\s*\]")
_OPEN_CITATION = re.compile(r"\[\s*(?:[0-9]+\s*,\s*)*(?:[0-9]+\s*)?")
_SPACE = re.compile(r"\s+")


class CitationFilter:
    """Use the same source validation for a full answer and streamed text."""

    def __init__(self, sources: list[SearchSource]) -> None:
        self._source_ids = {str(source.id) for source in sources}
        self._pending = ""

    def feed(self, text: str, *, final: bool = False) -> str:
        self._pending += text
        # URLs and inline links can span multiple model chunks. Flush completed words.
        if final:
            boundary = len(self._pending)
        else:
            boundary = 0
            for match in _SPACE.finditer(self._pending):
                boundary = match.end()
            bracket = self._pending.rfind("[", 0, boundary)
            if bracket >= 0 and _OPEN_CITATION.fullmatch(self._pending[bracket:boundary]):
                boundary = bracket
        content, self._pending = self._pending[:boundary], self._pending[boundary:]
        content = _LINK_TARGET.sub("", content)
        content = _EMPTY_LINK.sub(r"\1", _URL.sub("", content))
        return _CITATION.sub(self._citations, content)

    def _citations(self, match: re.Match[str]) -> str:
        numbers = [part.strip().lstrip("0") for part in match.group(1).split(",")]
        return "".join(f"[{number}]" for number in numbers if number in self._source_ids)
