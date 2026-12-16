"""Extract configured records and links without executing page content."""

from dataclasses import dataclass
from datetime import date, datetime
from email.message import Message
import re

from bs4 import BeautifulSoup, Tag
from soupsieve import SoupSieve, compile as compile_selector
from soupsieve.util import SelectorSyntaxError

from core.http import FetchError
from core.urls import UrlPolicy
from interfaces import ArticleData, ExtractionResult, ExtractionRules, FetchResult, FieldRule, RecordData


_FIELDS = {
    "title": ('meta[name="citation_title" i]', 'meta[property="og:title" i]', "title", "h1"),
    "author": ('meta[name="citation_author" i]', 'meta[name="author" i]', '[itemprop="author"]'),
    "summary": ('meta[name="description" i]', 'meta[property="og:description" i]', '[itemprop="abstract"]'),
    "keywords": ('meta[name="keywords" i]', 'meta[name="citation_keywords" i]', '[itemprop="keywords"]'),
    "published": (
        'meta[name="citation_publication_date" i]', 'meta[property="article:published_time" i]',
        '[itemprop="datePublished"]', "time[datetime]",
    ),
}
_MAX_FIELD_LENGTH = 16_384
_MAX_KEYWORDS = 100
_LINK_TAGS = compile_selector('a[href], area[href], meta[name="citation_pdf_url" i][content]')
_SELECTOR_NAMES = {
    "title_selector": "标题", "author_selector": "作者", "summary_selector": "摘要",
    "keywords_selector": "关键词", "published_selector": "发表时间", "record_selector": "重复记录容器",
    "page_selector": "页面收录条件", "link_selector": "链接发现选择器",
}


class InvalidSelector(ValueError):
    def __init__(self, field: str) -> None:
        caption = _SELECTOR_NAMES.get(field, field)
        super().__init__(f"{caption}的 CSS 选择器无效")
        self.field = field


def _compile(expression: str, field: str) -> SoupSieve:
    if not isinstance(expression, str) or not expression.strip():
        raise InvalidSelector(field)
    try:
        return compile_selector(expression)
    except (SelectorSyntaxError, NotImplementedError) as exc:
        raise InvalidSelector(field) from exc


def _selector(expression: str | None, field: str) -> SoupSieve | None:
    if expression is None or (isinstance(expression, str) and not expression.strip()):
        return None
    return _compile(expression, field)


@dataclass
class _Selectors:
    article: dict[str, SoupSieve]
    custom: tuple[tuple[FieldRule, SoupSieve], ...]
    record: SoupSieve | None
    page: SoupSieve | None
    link: SoupSieve | None


def _selectors(rules: ExtractionRules) -> _Selectors:
    article = {}
    for name in _FIELDS:
        if selector := _selector(getattr(rules, f"{name}_selector"), f"{name}_selector"):
            article[name] = selector
    custom = []
    names = {"source_url"}
    for field in rules.fields:
        name = field.name
        if not isinstance(name, str) or not name.strip() or name != name.strip():
            raise ValueError("自定义字段名不能为空，首尾不能有空白")
        if name.casefold() in names:
            raise ValueError(f"字段名重复或已保留（{name}）")
        names.add(name.casefold())
        if field.attribute is not None and (
            not isinstance(field.attribute, str) or not re.fullmatch(r"[^\s\"'<>/=]+", field.attribute)
        ):
            raise ValueError(f"{name} 的 HTML 属性名无效")
        custom.append((field, _compile(field.selector, f"字段「{name}」")))
    record = _selector(rules.record_selector, "record_selector")
    if record and not custom:
        raise ValueError("重复记录容器需要至少一个自定义字段")
    return _Selectors(
        article, tuple(custom), record, _selector(rules.page_selector, "page_selector"),
        _selector(rules.link_selector, "link_selector"),
    )


def validate_selectors(rules: ExtractionRules) -> None:
    """Validate optional selectors offline before saving or using a rule."""
    _selectors(rules)


def _tag_value(tag: Tag | None) -> str | None:
    if tag is None:
        return None
    value = tag.get("content") or tag.get("datetime") or tag.get_text(" ", strip=True)
    return " ".join(value.split())[:_MAX_FIELD_LENGTH] or None


def _published_at(raw: str | None) -> str | None:
    if raw:
        try:
            if len(raw) == 10:
                return date.fromisoformat(raw).isoformat()
            return datetime.fromisoformat(raw).isoformat()
        except ValueError:
            pass
    return None


def _article(
    page: BeautifulSoup, source_url: str, selectors: dict[str, SoupSieve],
) -> tuple[tuple[RecordData, ...], list[str]]:
    values = {}
    for field, defaults in _FIELDS.items():
        if field in selectors:
            value = _tag_value(selectors[field].select_one(page))
        else:
            value = next((text for css in defaults if (text := _tag_value(page.select_one(css))) is not None), None)
        values[field] = value
    warnings = [f"{name} 字段缺失" for name, value in values.items() if value is None]
    if not any(values.values()):
        if page.find("script") is not None and not page.get_text(strip=True):
            warnings.append("页面可能依赖 JavaScript 渲染，当前采集方式仅解析返回的 HTML")
        return (), warnings
    keywords = tuple(dict.fromkeys(
        part.strip() for part in re.split(r"[,;，；]", values["keywords"] or "") if part.strip()
    ))[:_MAX_KEYWORDS]
    published = values["published"]
    article = ArticleData(
        source_url, values["title"], values["author"], values["summary"],
        keywords, _published_at(published), published,
    )
    return (article.to_record(),), warnings


def _field_value(tag: Tag | None, attribute: str | None) -> str | None:
    if tag is None:
        return None
    if attribute is None:
        value = " ".join(tag.get_text(" ", strip=True).split())
    else:
        value = tag.get(attribute.lower(), "")
        if isinstance(value, list):
            value = " ".join(value)
    return value.strip()[:_MAX_FIELD_LENGTH] or None


def _custom_records(
    page: BeautifulSoup, source_url: str, selectors: _Selectors,
) -> tuple[tuple[RecordData, ...], int]:
    records = []
    count = 0
    scopes = selectors.record.iselect(page) if selectors.record else (page,)
    for scope in scopes:
        count += 1
        values = {}
        for field, selector in selectors.custom:
            tag = scope if scope is not page and selector.match(scope) else selector.select_one(scope)
            values[field.name] = _field_value(tag, field.attribute)
        if any(values.values()):
            records.append(RecordData(source_url, "custom", values))
    return tuple(records), count


class HtmlExtractor:
    def __init__(self, urls: UrlPolicy | None = None) -> None:
        self._urls = urls or UrlPolicy()

    def extract(self, response: FetchResult, final_url: str, rules: ExtractionRules) -> ExtractionResult:
        header = Message()
        header["Content-Type"] = response.headers.get("Content-Type", "text/html")
        return self._extract(response.body, final_url, rules, header.get_content_charset())

    def extract_on_html(self, html: str, source_url: str, rules: ExtractionRules) -> ExtractionResult:
        return self._extract(html, source_url, rules)

    def _extract(
        self, html: bytes | str, source_url: str, rules: ExtractionRules, encoding: str | None = None,
    ) -> ExtractionResult:
        selectors = _selectors(rules)
        source_url = self._urls.normalize(source_url)
        try:
            page = BeautifulSoup(html, "html.parser", from_encoding=encoding)
            html_links, pdf_links = self._links(page, source_url, selectors.link)
            records = ()
            warnings = []
            page_matched = selectors.page is None or selectors.page.select_one(page) is not None
            matched_records = 0
            if page_matched:
                if selectors.custom:
                    records, matched_records = _custom_records(page, source_url, selectors)
                else:
                    records, warnings = _article(page, source_url, selectors.article)
                    matched_records = 1
        except (TypeError, ValueError, RecursionError) as exc:
            raise FetchError("PARSE_ERROR", "无法解析网页 HTML") from exc
        return ExtractionResult(records, html_links, pdf_links, tuple(warnings), page_matched, matched_records)

    def _links(
        self, page: BeautifulSoup, source_url: str, selector: SoupSieve | None,
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        base = page.find("base", href=True)
        if base is not None:
            try:
                source_url = self._urls.normalize(base["href"].strip(), source_url)
            except ValueError:
                pass
        html: dict[str, None] = {}
        pdf: dict[str, None] = {}
        for tag in (selector or _LINK_TAGS).iselect(page):
            if selector is not None and not _LINK_TAGS.match(tag):
                continue
            is_pdf = tag.name == "meta"
            href = tag["content" if is_pdf else "href"].strip()
            if not href:
                continue
            try:
                url = self._urls.normalize(href, source_url)
            except ValueError:
                continue
            links = pdf if is_pdf or self._urls.is_pdf_url(url) else html
            links.setdefault(url, None)
        return tuple(html), tuple(pdf)
