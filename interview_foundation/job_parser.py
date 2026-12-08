import codecs
import json
import re
import unicodedata
from datetime import datetime
from html import unescape
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from .http_source import CollectionError
from .schemas import CollectedPosting, PostingFields


LABELS = {
    "company_name": ("회사", "회사명", "기업명", "고용주", "company", "employer"),
    "posting_title": ("제목", "공고 제목", "posting title"),
    "job_title": ("직무", "지원 직무", "모집 직무", "채용 직무", "포지션", "job title", "position"),
    "job_category": ("직무 분류", "직무 분야", "직군", "job category"),
    "responsibilities": ("주요 업무", "업무 내용", "담당 업무", "하는 일", "responsibilities", "duties"),
    "required_qualifications": ("필수 자격", "필수 요건", "지원 자격", "자격 요건", "자격", "requirements", "qualifications"),
    "preferred_qualifications": ("우대", "우대 사항", "우대 조건", "우대 요건", "preferred qualifications", "nice to have"),
    "required_skills": ("요구 기술", "필수 기술", "필수 역량", "요구 역량", "기술 스택", "required skills", "skills"),
    "work_arrangement": ("근무 형태", "고용 형태", "employment type", "work arrangement"),
    "experience_requirements": ("경력", "경력 요건", "경력 조건", "experience requirements"),
}
SCALARS = {"company_name", "posting_title", "job_title", "job_category"}
OTHER_HEADINGS = {
    "복리후생", "채용절차", "전형절차", "접수기간", "지원방법", "근무지",
    "benefits", "howtoapply", "jobdescription", "restrictions", "aboutthecompany", "contactinfo",
}
ALIAS = {re.sub(r"\s+", "", alias.casefold()): field for field, aliases in LABELS.items() for alias in aliases}
NOISE = re.compile(r"(?:^|[\s_-])(?:ads?|advertisements?|nav(?:igation)?|related|recommend(?:ed|ations?)?|"
                   r"similar|sidebar|login|log-in|signin|sign-in|cookie|banner|footer|breadcrumb)(?:$|[\s_-])", re.I)
NOISE_TITLE = re.compile(r"^(?:추천\s*공고|유사\s*공고|관련\s*채용공고|similar jobs|related jobs|recommended jobs)\s*$", re.I)
BLOCKS = {
    "address", "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt", "h1", "h2", "h3",
    "h4", "h5", "h6", "hr", "li", "main", "ol", "p", "pre", "section", "table", "td", "th", "tr", "ul",
}
TECH = re.compile(
    r"(?<![A-Za-z0-9_+#])(?:Python|OpenCV|YOLO|PyTorch|TensorRT|C\+\+|C#|\.NET|SQL)(?![A-Za-z0-9_+#])",
    re.I,
)


def decode_source(data: bytes, charset: str | None = None, *, html: bool = False) -> tuple[str, bool]:
    if data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        candidates = ["utf-32"]
    elif data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        candidates = ["utf-16"]
    elif data.startswith(codecs.BOM_UTF8):
        candidates = ["utf-8-sig"]
    else:
        candidates = [charset] if charset else []
        if html:
            match = re.search(rb'<meta\b[^>]{0,512}\bcharset\s*=\s*["\']?\s*([\w.-]+)', data[:4096], re.I)
            if match:
                candidates.append(match[1].decode("ascii"))
    for encoding in dict.fromkeys([*candidates, "utf-8", "cp949"]):
        try:
            text = data.decode(encoding)
        except (LookupError, UnicodeError):
            continue
        if "\0" not in text:
            return text, bool(candidates and encoding not in candidates)
    return data.decode("utf-8", errors="replace").replace("\0", ""), True


def _section(line: str) -> tuple[str, str] | None:
    cleaned = line.strip("#[] ")
    label, _, value = cleaned.replace("：", ":", 1).partition(":")
    key = re.sub(r"\s+", "", label.strip("[] ").casefold())
    if key in ALIAS:
        return ALIAS[key], value.strip()
    if key in OTHER_HEADINGS:
        return "", value.strip()
    return None


def _line(value: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", value)).strip()


def _structured_text(value: object) -> list[str]:
    if isinstance(value, str):
        soup = BeautifulSoup(value, "html.parser") if "<" in value and re.search(r"<[/!a-zA-Z]", value) else None
        if soup is not None:
            _remove_noise(soup)
        content = _visible_text(soup) if soup is not None else unescape(value)
        return [cleaned for line in content.splitlines() if (cleaned := _line(line))]
    if isinstance(value, list):
        return [item for entry in value for item in _structured_text(entry)]
    if isinstance(value, dict):
        return _structured_text(value.get("name") or value.get("description"))
    return []


def _visible_text(root: Tag) -> str:
    parts = []
    for node in root.descendants:
        if isinstance(node, Tag) and node.name in BLOCKS:
            parts.append("\n")
        elif isinstance(node, NavigableString) and not isinstance(node, Comment):
            parts.append(re.sub(r"[ \t\r\n]+", " ", str(node)))
    return "".join(parts)


def _remove_noise(soup: BeautifulSoup) -> None:
    for node in soup.select("nav, footer, aside, script, style, noscript, iframe, form, template, "
                            "head, body > header, [hidden], [aria-hidden='true'], [role='navigation']"):
        if node.parent is not None:
            node.decompose()
    for node in soup.find_all(["div", "section", "ul", "article"]):
        if node.attrs is None:
            continue
        markers = [node.get("id") or "", *(node.get("class") or [])]
        heading = node.find(["h2", "h3", "h4"], recursive=False)
        if any(NOISE.match(marker) for marker in markers) or (
            heading is not None and NOISE_TITLE.fullmatch(_line(heading.get_text(" ")))
        ):
            node.decompose()


def _json_postings(soup: BeautifulSoup) -> list[dict]:
    found = []
    for script in soup.find_all("script", type=re.compile(r"^application/ld\+json\b", re.I)):
        try:
            payload = json.loads(script.string or script.get_text())
        except (ValueError, RecursionError):
            continue
        pending = [payload]
        while pending:
            item = pending.pop()
            if isinstance(item, list):
                pending.extend(reversed(item))
            elif isinstance(item, dict):
                kinds = item.get("@type")
                if isinstance(kinds, str):
                    kinds = [kinds]
                if isinstance(kinds, list) and any(
                    isinstance(kind, str) and kind.rsplit("/", 1)[-1] == "JobPosting" for kind in kinds
                ):
                    if item not in found:
                        found.append(item)
                pending.extend(reversed(list(item.values())))
    return found


def _posting_url_matches(source_url: str | None, candidate: dict) -> bool:
    if source_url is None or not isinstance(candidate.get("url"), str):
        return False
    try:
        return urljoin(source_url, candidate["url"]) == source_url
    except ValueError:
        return False


def _source_fields(posting: dict) -> dict:
    fields = {}
    mapped = {
        "company_name": posting.get("hiringOrganization"), "posting_title": posting.get("name") or posting.get("title"),
        "job_title": posting.get("title"), "job_category": posting.get("occupationalCategory"),
        "responsibilities": posting.get("responsibilities"),
        "required_qualifications": posting.get("qualifications"),
        "preferred_qualifications": posting.get("preferredQualifications"),
        "required_skills": posting.get("skills"),
        "work_arrangement": [posting.get("employmentType"), posting.get("jobLocationType")],
        "experience_requirements": posting.get("experienceRequirements"),
    }
    for key, raw_value in mapped.items():
        values = _structured_text(raw_value)
        if values:
            fields[key] = values[0] if key in SCALARS else values
    experience = posting.get("experienceRequirements")
    if isinstance(experience, dict) and type(experience.get("monthsOfExperience")) is int:
        months = experience["monthsOfExperience"]
        if months >= 0:
            fields.setdefault("experience_requirements", []).append(f"{months}개월")
    return fields


def _primary_html(soup: BeautifulSoup) -> Tag:
    descriptions = soup.select('[itemprop="description"], [data-job-description], #job-description, .job-description')
    for description in descriptions:
        if any((section := _section(heading.get_text(" ", strip=True))) is not None
               and section[0] in {"responsibilities", "required_qualifications"}
               for heading in description.find_all(["h2", "h3", "h4"])):
            return description
    return (soup.find("article") or soup.find("main") or soup.select_one('[role="main"]')
            or (descriptions[0] if descriptions else None) or soup.body or soup)


def _html_identity(primary: Tag, fields: dict) -> None:
    for heading in primary.find_all(["h2", "h3", "h4"]):
        section = _section(heading.get_text(" ", strip=True))
        if section is None or section[0] not in SCALARS:
            continue
        value = section[1]
        if not value:
            for sibling in heading.next_siblings:
                if isinstance(sibling, Tag) and sibling.name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                    break
                if isinstance(sibling, Comment):
                    continue
                value = _line(sibling.get_text(" ", strip=True) if isinstance(sibling, Tag) else str(sibling))
                if value:
                    break
        if value and len(value) <= 160:
            fields.setdefault(section[0], value)
    headline = primary.find("h1")
    if headline is not None:
        heading = _line(headline.get_text(" ", strip=True))
        if heading:
            fields.setdefault("posting_title", fields.get("job_title", heading))
    company = primary.select_one('[itemprop="hiringOrganization"] [itemprop="name"], [data-company-name], .company-name')
    if company is not None:
        text = company.get("data-company-name") or _visible_text(company)
        lines = [value for line in text.splitlines() if (value := _line(line))]
        if len(lines) == 2 and lines[0] == fields.get("job_title"):
            lines = lines[1:]
        if len(lines) == 1:
            fields.setdefault("company_name", lines[0])
    job_title = primary.select_one('[itemprop="title"], [data-job-title], .job-title')
    if job_title is not None:
        role = _line(job_title.get("data-job-title") or job_title.get_text(" ", strip=True))
        if role:
            fields.setdefault("job_title", role)


def _html_body(raw: str, source_url: str | None) -> tuple[str, dict, list[str]]:
    soup = BeautifulSoup(raw, "html.parser")
    postings = _json_postings(soup)
    matching = [candidate for candidate in postings if _posting_url_matches(source_url, candidate)]
    posting = postings[0] if len(postings) == 1 else matching[0] if len(matching) == 1 else {}
    issues = ["multiple_job_postings"] if len(postings) > 1 and not posting else []
    fields = _source_fields(posting)
    _remove_noise(soup)
    primary = _primary_html(soup)
    _html_identity(primary.find_parent("article") or primary, fields)
    description = posting.get("description")
    if isinstance(description, str) and description.strip():
        fragment = BeautifulSoup(description, "html.parser")
        _remove_noise(fragment)
        body = _visible_text(fragment)
    else:
        body = ""
    if not body.strip():
        body = _visible_text(primary)
    return body, fields, issues


def _prepare_text(extracted: str, seed: dict, *, decode_entities: bool) -> tuple[str, PostingFields]:
    fields = {key: value if isinstance(value, str) else list(dict.fromkeys(value)) for key, value in seed.items()}
    current = ""
    lines = []
    seen: set[tuple[str, str]] = set()
    for raw_line in extracted.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        decoded = unescape(raw_line) if decode_entities else raw_line
        line = _line(decoded.translate({0: None, 0x200B: None, 0xFEFF: None}))
        if not line:
            continue
        section = _section(line)
        if section is not None:
            current, item = section
        else:
            item = line.lstrip("•▪").strip()
            if item.startswith(("- ", "* ")):
                item = item[2:].strip()
        key = (current, line)
        if key not in seen:
            lines.append(line)
            seen.add(key)
        if item and current in SCALARS:
            fields.setdefault(current, item)
        elif item and current:
            values = fields.setdefault(current, [])
            if item not in values:
                values.append(item)
    body = "\n".join(lines)
    for key, values in seed.items():
        values = [values] if isinstance(values, str) else values
        entries = [value for value in values if value not in body]
        if entries:
            lines.append(f"{LABELS[key][0]}: " + "\n".join(entries))
    skills = fields.setdefault("required_skills", [])
    for qualification in fields.get("required_qualifications", []):
        for match in TECH.finditer(qualification):
            item = match.group()
            if not any(skill.casefold() == item.casefold() for skill in skills):
                skills.append(item)
    return "\n".join(lines), PostingFields.model_validate(fields)


def parse_job_document(
    raw_text: str, *, is_html: bool, source_url: str | None, collected_at: datetime,
    public: bool, encoding_uncertain: bool = False, hints: dict[str, str] | None = None,
) -> CollectedPosting:
    extracted, seed, issues = _html_body(raw_text, source_url) if is_html else (raw_text, {}, [])
    if not extracted.strip() and not any(seed.get(key) for key in ("responsibilities", "required_qualifications")):
        raise CollectionError("empty_document", "채용공고 본문을 찾을 수 없습니다. 내용을 직접 입력할 수 있습니다.")
    seed.update(hints or {})
    processed, fields = _prepare_text(extracted, seed, decode_entities=not is_html)
    if not processed:
        raise CollectionError("empty_document", "채용공고 본문을 찾을 수 없습니다. 내용을 직접 입력할 수 있습니다.")
    if fields.company_name is None:
        issues.append("company_unconfirmed")
    if fields.job_title is None and fields.posting_title is None:
        issues.append("title_unconfirmed")
    if not any((fields.responsibilities, fields.required_qualifications, fields.required_skills)):
        issues.append("job_content_unconfirmed")
    if encoding_uncertain:
        issues.append("encoding_unconfirmed")
    return CollectedPosting(
        fields=fields, raw_format="html" if is_html else "text", raw_text=raw_text,
        extracted_text=extracted, processed_text=processed, source_kind="public_posting" if public else "user_input",
        source_url=source_url, collected_at=collected_at, issues=issues,
    )
