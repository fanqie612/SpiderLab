"""Exercise B2 recommendation against the raw fixture and production extractor."""

from dataclasses import replace
from pathlib import Path
import unittest

HERE = Path(__file__).resolve().parent

from core.extraction import InvalidSelector
from interfaces import ExtractionRules, FetchResult, FieldRule
from core.visual_recommendation import RuleDesigner
from core.visual_snapshot import Snapshot


def complex_response(url="https://example.org/catalog") -> FetchResult:
    return FetchResult(url, 200, {"Content-Type": "text/html; charset=utf-8"},
                       (HERE / "fixtures" / "visual_catalog.html").read_bytes())


class RecommendationTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = Snapshot(complex_response())
        self.designer = RuleDesigner(self.snapshot)

    def sample(self, name, css, attribute=None):
        identity = self.snapshot.node_id(css)
        candidate = self.designer.elements(self.snapshot.nodes[identity])[0]
        return FieldRule(name, candidate.css, attribute), identity

    def test_stable_selector_uses_context_to_exclude_similar_headline(self):
        identity = self.snapshot.node_id("article h2")
        candidates = self.designer.elements(self.snapshot.nodes[identity])
        self.assertEqual(candidates[0].css, "article.entry > h2.title")
        self.assertEqual(candidates[0].count, 3)
        self.assertEqual(self.designer.match("h2.title").count, 4)
        result = self.designer.verify(ExtractionRules(fields=(FieldRule("标题", candidates[0].css),)))
        self.assertEqual(result.result.records[0].fields["标题"], "河道水文记录")

    def test_stable_ids_and_escaped_class_tokens_match_original_elements(self):
        snap = Snapshot(FetchResult("https://example.org/", 200, {},
                                    b'<article id="note:one"><p class="type:odd">Value</p></article>'))
        designer = RuleDesigner(snap)
        for locator, expected, value in (("article", r"#note\:one", "Value"),
                                         ("p", r"p.type\:odd", "Value")):
            tag = snap.nodes[snap.node_id(locator)]
            candidate = designer.elements(tag)[0]
            self.assertEqual(candidate.css, expected)
            check = designer.verify(ExtractionRules(fields=(FieldRule("值", candidate.css),)))
            self.assertEqual(check.result.records[0].fields["值"], value)

    def test_position_fallback_is_explicit_and_matches_exactly(self):
        identity = self.snapshot.node_id("i + i")
        (choice,) = self.designer.elements(self.snapshot.nodes[identity])
        self.assertTrue(choice.positional)
        self.assertEqual(choice.ids, (identity,))
        result = self.designer.verify(ExtractionRules(fields=(FieldRule("说明", choice.css),)))
        self.assertEqual(result.result.records[0].fields["说明"], "说明乙")

    def test_repeated_container_keeps_optional_fields_and_record_root_attribute(self):
        samples = (
            self.sample("标题", "article h2"), self.sample("年份", "article .year"),
            self.sample("图片", "article img", "src"), self.sample("图注", "article img", "alt"),
            self.sample("馆藏号", "article.entry", "data-code"),
        )
        option = self.designer.containers(samples)[0]
        self.assertEqual(option.candidate.css, "article.entry")
        self.assertEqual(option.fields[-1].selector, ":scope")
        result = self.designer.verify(ExtractionRules(fields=option.fields, record_selector=option.candidate.css))
        self.assertEqual([dict(record.fields) for record in result.result.records], [
            {"标题": "河道水文记录", "年份": "1934", "图片": "/covers/river.png", "图注": "河道图", "馆藏号": "D01"},
            {"标题": "石桥勘察笔记", "年份": "1942", "图片": "/covers/bridge.png", "图注": "石桥图", "馆藏号": "D02"},
            {"标题": "道路修缮清册", "年份": None, "图片": "/covers/road.png", "图注": None, "馆藏号": "D03"},
        ])
        self.assertEqual([(check.missing, check.ambiguous, check.nonempty) for check in result.fields],
                         [(0, 0, 3), (1, 0, 2), (0, 0, 3), (0, 0, 2), (0, 0, 3)])

    def test_ambiguous_fields_and_nested_or_disjoint_records(self):
        samples = (self.sample("标题", "article h2"), self.sample("标签", "article .tag"))
        self.assertEqual(self.designer.containers(samples), ())
        sample = self.sample("后续页", "li.next a")
        self.assertEqual(self.designer.containers((samples[0], sample)), ())
        fields = (FieldRule("标签", "span.tag"),)
        rules = ExtractionRules(fields=fields, record_selector="article.entry")
        result = self.designer.verify(rules)
        self.assertEqual(result.fields[0].ambiguous, 1)
        self.assertEqual([record.fields["标签"] for record in result.result.records], ["水文", "桥梁", "道路"])
        self.assertTrue(self.designer.verify(replace(rules, record_selector="section.catalog, article.entry")).nested)

    def test_container_fields_must_cooccur_in_distinct_records(self):
        response = FetchResult("https://example.org/", 200, {}, b"""
        <div class="entry"><span class="phrase">First</span><span><small class="author">A</small></span></div>
        <div class="entry"><span class="phrase">Second</span><span><small class="author">B</small></span></div>
        """)
        snapshot = Snapshot(response)
        designer = RuleDesigner(snapshot)
        samples = ((FieldRule("名言", ".phrase"), snapshot.node_id(".phrase")),
                   (FieldRule("作者", ".author"), snapshot.node_id(".author")))
        self.assertEqual([option.candidate.css for option in designer.containers(samples)], ["div.entry"])
        report = designer.verify(ExtractionRules(fields=tuple(field for field, _ in samples),
                                                record_selector="div.entry"))
        self.assertEqual([dict(record.fields) for record in report.result.records],
                         [{"名言": "First", "作者": "A"}, {"名言": "Second", "作者": "B"}])

    def test_pagination_and_page_filter_share_html_extractor(self):
        field, _ = self.sample("名称", "article h2")
        link, _ = self.sample("后续页", "li.next a", "href")
        check = self.designer.verify(ExtractionRules(
            fields=(field,), page_selector="main.missing", link_selector=link.selector,
        ))
        self.assertEqual(link.selector, "li.next > a")
        self.assertFalse(check.result.page_matched)
        self.assertEqual(check.result.records, ())
        self.assertEqual(check.links.count, 1)
        self.assertEqual(check.result.html_links, ("https://example.org/edition/index-2.html",))
        with self.assertRaises(InvalidSelector):
            self.designer.verify(ExtractionRules(fields=(replace(field, selector="article["),)))
