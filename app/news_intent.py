import re

from app.weather_dates import WEATHER_TERMS

_NEWS = re.compile(r"뉴스|보도|\bnews\b", re.I)
_JOIN = re.compile(r"\s*(?:[!?。]+|,|\s(?:그리고|또한)\s|(?:날씨|예보|기온)(?:와|과|랑|하고)\s)")


def news_clause(text: str) -> str:
    if WEATHER_TERMS.search(text):
        for part in _JOIN.split(text):
            if _NEWS.search(part) and not WEATHER_TERMS.search(part):
                return part.strip()
    return text
