import re
import unicodedata


TECH_ALIASES = {"c++": "techcpp", "c#": "techcsharp", ".net": "techdotnet"}
WORDS = re.compile(r"(?<![a-z0-9_])(?:c\+\+|c#|\.net)(?![a-z0-9_+#])|[가-힣]+|[a-z0-9_]+")
PARTICLES = {"을", "를", "이", "가", "에", "에서", "로", "으로", "와", "과", "의", "은", "는", "도"}
OBJECT_FORM = re.compile(r"객체(?:를|가|는|의|에|로|와|도)?\Z")


def keyword_terms(text: str) -> list[str]:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    normalized = re.sub(r"영상\s*처리", " 영상처리 ", normalized)
    tokens = []
    for match in WORDS.finditer(normalized):
        term = match.group()
        if term in PARTICLES:
            continue
        if OBJECT_FORM.fullmatch(term):
            tokens.append("객체")
        elif re.fullmatch(r"객체검출(?:을|이|은|로|의)?", term):
            tokens.extend(("객체", "검출"))
        else:
            tokens.append(TECH_ALIASES.get(term, term))
    return tokens


def keyword_text(text: str) -> str:
    return " ".join(keyword_terms(text))


def fts_query(text: str) -> str:
    terms = list(dict.fromkeys(keyword_terms(text)))[:64]
    return " OR ".join(f'"{term}"' for term in terms)
