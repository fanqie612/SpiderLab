"""Project a passive page for selection and validate candidates on the original response."""

from dataclasses import dataclass
from email.message import Message
from html import escape as html_escape

from bs4 import BeautifulSoup, NavigableString, Tag

from core.extraction import HtmlExtractor
from interfaces import ExtractionRules, FetchResult, FieldRule
from core.visual_recommendation import Candidate, RuleDesigner


_TAGS = set("""main article aside section header footer nav div p span h1 h2 h3 h4 h5 h6
    ul ol li dl dt dd table thead tbody tfoot tr th td caption figure figcaption blockquote
    pre code b strong i em small mark time a br hr img""".split())
_DROP = set("""head script style template noscript svg math iframe frame object embed
    video audio canvas form input select textarea button link meta base title""".split())
_VOID = {"br", "hr"}
MAX_SNAPSHOT_BYTES = 1_000_000
_ATTRIBUTES = ("href", "src", "title", "alt", "content", "datetime")
_CSP = "default-src 'none'; style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'; frame-src 'none'; object-src 'none'"
_STYLE = """
body{margin:0;background:#fff;color:#18273a;font:15px 'Segoe UI','Microsoft YaHei UI',sans-serif;line-height:1.6}
.sl-document{margin:auto;max-width:1000px;padding:22px 28px 48px;overflow-wrap:anywhere}
h1,h2,h3{line-height:1.25;color:#13223a}h1{font-size:27px}h2{font-size:21px}h3{font-size:16px}
a{color:#126d65}li{margin-block:5px}article{border:1px solid #e0e8ed;border-radius:10px;padding:12px 14px;margin:10px 0}
ol:has(>li>article){display:grid;grid-template-columns:repeat(auto-fit,minmax(min(180px,100%),1fr));gap:12px;padding:0;list-style:none}
ol:has(>li>article)>li{margin:0}ol:has(>li>article) article{height:calc(100% - 28px);margin:0}
.sl-image{display:inline-block;margin:4px 0;color:#5c6d80;background:#f0f5f8;padding:4px 8px;border-radius:4px;font-size:12px}
[data-sl-node]{cursor:crosshair}[data-sl-similar]{background:#d9f6ed;box-shadow:0 0 0 1px #68baa8}
[data-sl-hover]{outline:2px dashed #087c70;outline-offset:2px}
[data-sl-selected]{outline:3px solid #087c70;outline-offset:2px}
"""


@dataclass(frozen=True)
class Pick:
    tag: str
    text: str
    attributes: dict
    exact: str
    similar: str
    match_count: int
    visible_ids: tuple[str, ...]
    values: dict
    candidates: tuple[Candidate, ...]


class Snapshot:
    def __init__(self, response: FetchResult) -> None:
        self.response = response
        header = Message()
        header["Content-Type"] = response.headers.get("Content-Type", "text/html")
        self.original = BeautifulSoup(response.body, "html.parser", from_encoding=header.get_content_charset())
        self.nodes: dict[str, Tag] = {}
        self._ids: dict[int, str] = {}
        content = self._render(self.original.body if self.original.body is not None else self.original, 0)
        self.html = (
            f'<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" '
            f'content="{_CSP}"><style>{_STYLE}</style></head><body><main class="sl-document">'
            f'{content}</main></body></html>'
        ).encode("utf-8")

    def _render(self, node, depth: int, parent: str = "") -> str:
        if depth > 100 or len(self.nodes) >= 4000:
            raise ValueError("静态快照超过原型的结构上限。")
        if type(node) is NavigableString:
            return html_escape(str(node))
        if not isinstance(node, Tag) or node.name in _DROP:
            return ""
        if node.name not in _TAGS:
            return "".join(self._render(child, depth + 1, parent) for child in node.children)
        node_id = str(len(self.nodes) + 1)
        self.nodes[node_id] = node
        self._ids[id(node)] = node_id
        marker = f'data-sl-node="{node_id}" data-sl-parent="{parent}"'
        if node.name == "img":
            caption = html_escape(str(node.get("alt") or "图片"))
            return f'<span class="sl-image" {marker}>▧ {caption}</span>'
        if node.name in _VOID:
            return f"<{node.name} {marker}>"
        body = "".join(self._render(child, depth + 1, node_id) for child in node.children)
        return f"<{node.name} {marker}>{body}</{node.name}>"

    def node_id_for(self, tag: Tag) -> str | None:
        return self._ids.get(id(tag))

    def node_id(self, selector: str) -> str:
        node = self.original.select_one(selector)
        if node is None or (identity := self.node_id_for(node)) is None:
            raise ValueError(f"静态快照中没有对应元素（{selector}）。")
        return identity

    def pick(self, node_id: str) -> Pick:
        node = self.nodes[node_id]
        candidates = RuleDesigner(self).elements(node)
        exact = candidates[-1].css
        similar = candidates[0]
        fields = [FieldRule("文本", exact)]
        for name in _ATTRIBUTES:
            if node.has_attr(name):
                fields.append(FieldRule(name, exact, name))
        checked = HtmlExtractor().extract(
            self.response, self.response.requested_url, ExtractionRules(fields=tuple(fields)),
        )
        return Pick(
            node.name, node.get_text(" ", strip=True), dict(node.attrs), exact, similar.css, similar.count,
            similar.ids, dict(checked.records[0].fields) if checked.records else {}, candidates,
        )
