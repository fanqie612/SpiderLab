"""Recommend candidates against original HTML and verify existing collection rules."""

from dataclasses import dataclass, replace
import re
from typing import TYPE_CHECKING

from bs4 import Tag
from soupsieve import SoupSieve, compile as compile_css, escape
from soupsieve.util import SelectorSyntaxError

from core.extraction import HtmlExtractor
from interfaces import ExtractionResult, ExtractionRules, FieldRule

if TYPE_CHECKING:
    from core.visual_snapshot import Snapshot


_DOCUMENT = {"[document]", "html", "body"}
_MAX_CONTAINERS = 160
_DYNAMIC = re.compile(r"\d{3,}|[0-9a-f]{8,}", re.IGNORECASE)


@dataclass(frozen=True)
class Candidate:
    css: str
    ids: tuple[str, ...]
    count: int
    positional: bool = False


@dataclass(frozen=True)
class FieldCheck:
    name: str
    missing: int
    ambiguous: int
    nonempty: int = 0


@dataclass(frozen=True)
class RuleCheck:
    result: ExtractionResult
    fields: tuple[FieldCheck, ...]
    links: Candidate | None
    nested: bool


@dataclass(frozen=True)
class Container:
    candidate: Candidate
    fields: tuple[FieldRule, ...]
    checks: tuple[FieldCheck, ...]


def _classes(node: Tag) -> tuple[str, ...]:
    return tuple(value for value in node.get("class", ()) if value and not _DYNAMIC.search(value))[:4]


def _parts(node: Tag) -> tuple[str, ...]:
    tag = escape(node.name)
    classes = _classes(node)
    choices = [tag + "." + escape(value) for value in classes]
    if len(classes) > 1:
        choices.append(tag + "".join("." + escape(value) for value in classes[:2]))
    identity = node.get("id")
    if identity and not _DYNAMIC.search(identity):
        choices.append("#" + escape(identity))
    return tuple(choices)


def _parents(node: Tag):
    return (parent for parent in node.parents if parent.name not in _DOCUMENT)


def _position(node: Tag) -> str:
    parts = []
    while node.name != "[document]":
        rank = 1 + len(node.find_previous_siblings(node.name))
        parts.append(f"{escape(node.name)}:nth-of-type({rank})")
        node = node.parent
    return " > ".join(reversed(parts))


def _options(node: Tag, boundary: Tag | None = None) -> tuple[str, ...]:
    direct = _parts(node)
    # A named target keeps its name in structural variants. This avoids filling
    # missing fields with an unrelated element of the same tag.
    preferred = tuple(part for part in direct if not part.startswith("#"))
    tails = preferred or (escape(node.name),)
    options = list(direct or tails)
    path: list[str] = []
    for parent in _parents(node):
        if parent is boundary:
            options.extend(" > ".join((":scope", *reversed(path), tail)) for tail in tails)
            break
        if len(path) < 3:
            options.extend(
                " > ".join((anchor, *reversed(path), tail))
                for anchor in _parts(parent) for tail in tails
            )
        path.append(escape(parent.name))
    return tuple(dict.fromkeys(options))


def _compile(css: str) -> SoupSieve:
    try:
        return compile_css(css)
    except (SelectorSyntaxError, NotImplementedError) as error:
        raise ValueError("CSS 选择器无效。") from error


def _field_matches(css: SoupSieve, scope: Tag, *, is_record: bool) -> list[Tag]:
    # HtmlExtractor gives a matching record root priority over its descendants.
    descendants = css.select(scope, limit=2)
    if is_record and css.match(scope):
        return [scope, *descendants]
    return descendants


def _nested(scopes: list[Tag]) -> bool:
    ids = {id(scope) for scope in scopes}
    return any(any(id(parent) in ids for parent in scope.parents) for scope in scopes)


def _counts(field: FieldRule, matches: list[list[Tag]]) -> FieldCheck:
    return FieldCheck(field.name, sum(not row for row in matches), sum(len(row) > 1 for row in matches))


class RuleDesigner:
    def __init__(self, snapshot: "Snapshot") -> None:
        self.snapshot = snapshot

    @property
    def page(self) -> Tag:
        return self.snapshot.original

    def _candidate(self, css: str, tags: list[Tag], positional: bool = False) -> Candidate:
        ids = tuple(identity for tag in tags if (identity := self.snapshot.node_id_for(tag)) is not None)
        return Candidate(css, ids, len(tags), positional)

    def match(self, css: str) -> Candidate:
        return self._candidate(css, _compile(css).select(self.page))

    def elements(self, node: Tag) -> tuple[Candidate, ...]:
        options = []
        peers = None
        parent_units = {part for parent in list(_parents(node))[:3] for part in _parts(parent)}
        for css in _options(node):
            matches = _compile(css).select(self.page)
            if not any(tag is node for tag in matches):
                continue
            ids = {id(tag) for tag in matches}
            anchor, _, _ = css.partition(" > ")
            if peers is None and anchor in parent_units and len(matches) > 1:
                units = _compile(anchor)
                roots = [next((id(parent) for parent in _parents(tag) if units.match(parent)), None)
                         for tag in matches]
                if None not in roots and len(set(roots)) == len(matches):
                    peers = ids
            options.append((css, matches, ids))

        # With no named evidence a broad tag is a manual option, not a recommendation.
        eligible = [(css, tags, ids) for css, tags, ids in options
                    if len(tags) == 1 or peers is not None or css != escape(node.name)]
        eligible.sort(key=lambda item: (
            len(item[2] ^ peers) if peers is not None else 0,
            len(item[0]), item[0],
        ))
        exact = _position(node)
        found = _compile(exact).select(self.page, limit=2)
        if len(found) != 1 or found[0] is not node:
            raise ValueError("无法将位置选择器对应到原始 HTML。")
        return tuple(self._candidate(css, tags) for css, tags, _ in eligible[:8]) + (
            self._candidate(exact, found, positional=True),
        )

    def containers(self, samples: tuple[tuple[FieldRule, str], ...]) -> tuple[Container, ...]:
        if not samples:
            return ()
        nodes = [self.snapshot.nodes[identity] for _, identity in samples]
        ancestors = [{id(node), *(id(parent) for parent in _parents(node))} for node in nodes]
        expressions = {
            css for node in nodes for parent in (node, *list(_parents(node))[:6])
            for css in (*_parts(parent), *(
                f"{anchor} > {part}" for anchor in _parts(parent.parent)
                for part in (_parts(parent) or (escape(parent.name),))
            ))
        }
        options = []
        seen = set()
        for css in sorted(expressions, key=lambda value: (len(value), value)):
            scopes = _compile(css).select(self.page, limit=_MAX_CONTAINERS + 1)
            ids = tuple(map(id, scopes))
            if ids in seen or not 2 <= len(scopes) <= _MAX_CONTAINERS or _nested(scopes):
                continue
            selected = [next((scope for scope in scopes if id(scope) in line), None) for line in ancestors]
            if any(scope is None for scope in selected):
                continue
            seen.add(ids)
            fields = []
            checks = []
            coverage = []
            for (field, _), node, scope in zip(samples, nodes, selected):
                relative = self._relative(field, node, scope, scopes)
                if relative is None:
                    break
                configured, check, present = relative
                coverage.append(present)
                fields.append(configured)
                checks.append(check)
            if len(fields) != len(samples) or any(check.ambiguous for check in checks):
                continue
            complete = {id(scopes[index]) for index in set.intersection(*coverage)}
            if len(complete) < 2 or not {id(scope) for scope in selected}.issubset(complete):
                continue
            distance = sum(next(index for index, parent in enumerate((node, *node.parents))
                                if parent is scope) for node, scope in zip(nodes, selected))
            option = Container(self._candidate(css, scopes), tuple(fields), tuple(checks))
            score = (sum(check.missing for check in checks) / len(scopes), distance, -len(scopes), len(css))
            options.append((score, option))

        options.sort(key=lambda entry: entry[0])
        return tuple(option for _, option in options[:6])

    def _relative(self, field: FieldRule, node: Tag, chosen: Tag, scopes: list[Tag]):
        options = (":scope",) if node is chosen else _options(node, chosen)
        evaluated = []
        chosen_index = next(index for index, scope in enumerate(scopes) if scope is chosen)
        for css in options:
            compiled = _compile(css)
            matches = [_field_matches(compiled, scope, is_record=True) for scope in scopes]
            clicked = matches[chosen_index]
            if clicked and clicked[0] is node:
                check = _counts(field, matches)
                if check.missing < len(scopes) - 1:
                    present = {index for index, row in enumerate(matches) if row}
                    evaluated.append((replace(field, selector=css), check, present))
        return min(evaluated, key=lambda entry: (entry[1].ambiguous, entry[1].missing,
                                                len(entry[0].selector)), default=None)

    def verify(self, rules: ExtractionRules) -> RuleCheck:
        response = self.snapshot.response
        result = HtmlExtractor().extract(response, response.requested_url, rules)
        scopes = []
        if result.page_matched:
            scopes = _compile(rules.record_selector).select(self.page) if rules.record_selector else [self.page]
        checks = []
        for field in rules.fields:
            css = _compile(field.selector)
            matches = [_field_matches(css, scope, is_record=bool(rules.record_selector)) for scope in scopes]
            count = _counts(field, matches)
            nonempty = sum(record.fields.get(field.name) is not None for record in result.records)
            checks.append(replace(count, nonempty=nonempty))
        links = self.match(rules.link_selector) if rules.link_selector else None
        return RuleCheck(result, tuple(checks), links, bool(rules.record_selector and _nested(scopes)))
