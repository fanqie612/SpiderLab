"""M2 offline unit tests and real HTTP checks against the loopback fixture."""

from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from gzip import compress
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from threading import Event, Timer
from time import monotonic
import unittest
from unittest.mock import patch

from core.extraction import HtmlExtractor, InvalidSelector, validate_selectors
from core.fetching import PageFetcher
from core.http import Downloader, FetchError
from core.rate_limit import RateLimiter, retry_after_seconds
from core.robots import RobotsPolicy
from core.safety import UnsafeTarget, UrlSafetyGuard
from core.urls import UrlPolicy
from database.connection import Database
from database.frontier import FrontierStore
from database.runs import RunRepository
from http_fixture import Reply, article_site, html, redirect, robots, site
from interfaces import ArticleData, DiscoveredUrl, ExtractionRules, TaskDraft, TaskSnapshot
from services.tasks import TaskService


class Stop:
    def __init__(self) -> None:
        self.event = Event()

    def is_stop_requested(self) -> bool:
        return self.event.is_set()


def snapshot(seed: str, **options) -> TaskSnapshot:
    config = asdict(TaskDraft("Fixture", seed, request_interval_ms=1000))
    del config["name"]
    config.update(options)
    return TaskSnapshot(task_id=1, rules=ExtractionRules(), **config)


def fetcher(seed: str, **options) -> PageFetcher:
    return PageFetcher(snapshot(seed, **options), UrlSafetyGuard("LOCAL_DEMO"), Stop())


class UrlAndPolicyTests(unittest.TestCase):
    def test_url_canonicalization_and_scope(self) -> None:
        urls = UrlPolicy()
        self.assertEqual(
            urls.normalize("HTTP://EXAMPLE.ORG.:80/a/./b/../%7e?z=2&z=1&k=%2f#top"),
            "http://example.org/a/~?z=2&z=1&k=%2F",
        )
        self.assertEqual(urls.normalize("../d//é", "https://example.org/a/b/c"),
                         "https://example.org/a/d//%C3%A9")
        self.assertEqual(urls.normalize("#top", "https://example.org/?a=1"), "https://example.org/?a=1")
        self.assertEqual(urls.normalize("//例子.测试:443/a", "https://example.org/"),
                         "https://xn--fsqu00a.xn--0zwm56d/a")
        self.assertTrue(urls.within_scope("http://EXAMPLE.org:8080", "https://example.org/"))
        self.assertFalse(urls.within_scope("https://sub.example.org", "https://example.org/"))
        self.assertTrue(urls.is_pdf_url("https://example.org/Book.%50DF?x=1#x"))
        for raw in ("https://me:secret@example.org", "javascript:alert(0)", "https://[::1]suffix/",
                    "https://bad%20host.test", "https://[fe80::1%25eth0]/", "http:relative",
                    "https://example.org/\n"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                urls.normalize(raw, "https://example.org/")

    def test_safety_profiles_and_mixed_dns(self) -> None:
        normal = UrlSafetyGuard()
        demo = UrlSafetyGuard("LOCAL_DEMO")
        for host in ("127.0.0.1", "[::1]", "127.0.0.2", "10.0.0.1", "100.64.0.1", "169.254.169.254",
                     "224.0.0.1", "192.0.2.1", "[ff02::1]", "[fc00::1]", "[::ffff:127.0.0.1]",
                     "[2002:7f00:1::1]", "[64:ff9b::a00:1]"):
            with self.subTest(host=host), self.assertRaises(UnsafeTarget):
                normal.validate_public_target(f"http://{host}/")
        self.assertEqual(demo.resolve("http://127.0.0.1/"), ("127.0.0.1",))
        self.assertEqual(demo.resolve("http://[::1]/"), ("::1",))
        with self.assertRaises(UnsafeTarget):
            demo.validate_public_target("http://127.0.0.2/")
        answers = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 80))
            for address in ("8.8.8.8", "192.168.0.8")
        ]
        with patch("core.safety.socket.getaddrinfo", return_value=answers):
            with self.assertRaises(FetchError) as raised:
                PageFetcher(snapshot("http://fixture.test"), normal, Stop()).fetch("http://fixture.test/")
        self.assertEqual(raised.exception.code, "SCOPE_OR_IP_BLOCKED")

    def test_rate_limit_cancellation_does_not_reserve_another_request(self) -> None:
        token = Stop()
        limiter = RateLimiter()
        self.assertTrue(limiter.wait("a", 1000, token))
        started = monotonic()
        timer = Timer(0.10, token.event.set)
        timer.start()
        try:
            self.assertFalse(limiter.wait("a", 1000, token))
            self.assertLess(monotonic() - started, 0.8)
        finally:
            timer.join()
        token.event.clear()
        self.assertTrue(limiter.wait("b", 1000, token))

    def test_retry_after_supports_http_date_and_invalid_values(self) -> None:
        future = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=10), usegmt=True)
        self.assertGreater(retry_after_seconds(future), 8)
        self.assertLessEqual(retry_after_seconds(future), 10)
        self.assertEqual(retry_after_seconds("invalid"), 0)
        self.assertEqual(retry_after_seconds("3"), 3)

    def test_invalid_or_unmatched_css_and_invalid_markup(self) -> None:
        extractor = HtmlExtractor()
        with self.assertRaises(InvalidSelector) as raised:
            validate_selectors(ExtractionRules(author_selector="p["))
        self.assertEqual(raised.exception.field, "author_selector")
        result = extractor.extract_on_html("<h1>Title<p unclosed", "https://example.org/",
                                           ExtractionRules(title_selector=".absent"))
        self.assertIsNone(result.article)
        self.assertIn("title 字段缺失", result.parse_warnings)


class RealHttpTests(unittest.TestCase):
    def test_robots_nonstandard_agent_does_not_leak_rules_between_groups(self) -> None:
        spec = """User-agent: *
Disallow: /search
User-agent: Wandoujia Spider
Disallow: /
User-agent: NamedBot
Disallow: /named
"""
        agent = "SpiderLabBot/1.0 (+course project)"
        with site({"/robots.txt": robots(spec)}) as server:
            policy = RobotsPolicy(Downloader(UrlSafetyGuard("LOCAL_DEMO"), agent), RateLimiter(), Stop(), 1000, 1000)
            self.assertTrue(policy.check(server.origin + "/doulist/46283778/", agent).allowed)
            denied = policy.check(server.origin + "/search", agent)
            self.assertFalse(denied.allowed)
            self.assertIn("Disallow: /search", denied.reason)
            self.assertIn("User-agent: *", denied.reason)
            self.assertFalse(policy.check(server.origin + "/named", "NamedBot/1.0").allowed)
            self.assertTrue(policy.check(server.origin + "/named", agent).allowed)
            self.assertEqual(server.paths, ["/robots.txt"])

    def test_robots_specific_groups_wildcards_longest_match_and_cache(self) -> None:
        spec = """User-agent: *
Disallow: /
User-agent: SpiderLabBot
Disallow: /*.pdf$
Disallow: /secret/
Allow: /secret/public
Disallow: /same
Allow: /same
Crawl-delay: 1.25
User-agent: SPIDERLABBOT
Disallow: /%E6%96%87
Disallow: /query?private=
Disallow: /x%2Fy
Disallow: /token
Allow: /token*A$
"""
        with site({"/robots.txt": robots(spec)}) as server:
            policy = RobotsPolicy(Downloader(UrlSafetyGuard("LOCAL_DEMO"), "SpiderLabBot/1.0"),
                                  RateLimiter(), Stop(), 1000, 1000)
            expectations = {
                "/a.pdf": False, "/a.pdf?view=1": True, "/secret/x": False, "/secret/public": True,
                "/same": True, "/文": False, "/query?private=1": False, "/x%2fy": False, "/x/y": True,
                "/tokenA": True, "/token%FA": False,
            }
            for path, allowed in expectations.items():
                with self.subTest(path=path):
                    decision = policy.check(server.origin + path, "SpiderLabBot/1.0")
                    self.assertEqual(decision.allowed, allowed)
                    self.assertEqual(decision.crawl_delay_ms, 1250)
            self.assertFalse(policy.check(server.origin + "/same", "OtherBot/1.0").allowed)
            self.assertEqual(server.paths, ["/robots.txt"])
            with patch("core.robots.monotonic", return_value=monotonic() + 86_401):
                self.assertTrue(policy.check(server.origin + "/same", "SpiderLabBot/1.0").allowed)
            self.assertEqual(server.paths, ["/robots.txt", "/robots.txt"])

    def test_robots_denial_missing_and_transport_failures(self) -> None:
        cases = [(Reply(status), f"HTTP {status}") for status in (401, 403, 429, 500)]
        cases.extend([
            (Reply(delay=1.2), "超时"),
            (robots("User-agent: *\nDisallow: /secret/"), "Disallow: /secret/"),
        ])
        for reply, reason in cases:
            with self.subTest(reply=reply), site({"/robots.txt": reply, "/secret/page": html("private")}) as server:
                with self.assertRaises(FetchError) as raised:
                    fetcher(server.origin, timeout_ms=1000).fetch(server.origin + "/secret/page")
                self.assertEqual(raised.exception.code, "ROBOTS_DENIED")
                self.assertIn(reason, str(raised.exception))
                self.assertEqual(server.paths, ["/robots.txt"])
        with site({"/ok": html("<title>OK</title>")}) as server:
            self.assertEqual(fetcher(server.origin).fetch(server.origin + "/ok").status_code, 200)
            self.assertEqual(server.paths, ["/robots.txt", "/ok"])

    def test_cross_origin_robots_redirect_belongs_to_initial_origin(self) -> None:
        with site({"/rules": robots("User-agent: *\nDisallow: /secret/\n")}) as destination:
            with site({"/robots.txt": redirect(destination.origin + "/rules")}) as source:
                client = fetcher(source.origin)
                with self.assertRaises(FetchError) as raised:
                    client.fetch(source.origin + "/secret/page")
                self.assertEqual(raised.exception.code, "ROBOTS_DENIED")
                self.assertEqual(source.paths, ["/robots.txt"])
                self.assertEqual(destination.paths, ["/rules"])
            with site({"/robots.txt": redirect("http://169.254.169.254/rules")}) as source:
                with self.assertRaises(FetchError) as raised:
                    fetcher(source.origin).fetch(source.origin + "/secret/page")
                self.assertEqual(raised.exception.code, "ROBOTS_DENIED")
                self.assertEqual(source.paths, ["/robots.txt"])

    def test_page_redirect_checks_scope_robots_and_hop_limit(self) -> None:
        routes = {
            "/robots.txt": robots("User-agent: *\nDisallow: /secret/"),
            "/begin": redirect("/done?x=1"),
            "/done?x=1": html("<title>Resolved</title>"),
            "/banned": redirect("/secret/page"),
            "/outside": redirect("http://different.invalid/"),
            "/private": redirect("http://169.254.169.254/"),
            **{f"/r{i}": redirect(f"/r{i + 1}") for i in range(6)},
        }
        with site(routes) as server:
            client = fetcher(server.origin)
            self.assertEqual(client.fetch(server.origin + "/begin").requested_url, server.origin + "/done?x=1")
            for path, code in (("/banned", "ROBOTS_DENIED"), ("/outside", "SCOPE_OR_IP_BLOCKED"),
                               ("/private", "SCOPE_OR_IP_BLOCKED"), ("/r0", "HTTP_CLIENT_ERROR")):
                with self.subTest(path=path):
                    with self.assertRaises(FetchError) as raised:
                        client.fetch(server.origin + path)
                    self.assertEqual(raised.exception.code, code)
            self.assertEqual(server.paths, ["/robots.txt", "/begin", "/done?x=1", "/banned", "/outside",
                                            "/private", *(f"/r{i}" for i in range(6))])

    def test_direct_ip_connection_preserves_host_and_ignores_environment_proxy(self) -> None:
        with site({
            "/robots.txt": robots(""), "/one": Reply(headers={"Set-Cookie": "fixture=1"}),
            "/two": html("OK"),
        }) as server:
            actual_getaddrinfo = socket.getaddrinfo
            requested_hosts: list[str] = []

            def local_answer(host, port, *args, **kwargs):
                requested_hosts.append(host)
                return actual_getaddrinfo("127.0.0.1" if host == "fixture.test" else host, port, *args, **kwargs)

            url = f"http://fixture.test:{server.server_port}"
            with patch("socket.getaddrinfo", side_effect=local_answer), patch.dict("os.environ", {
                "HTTP_PROXY": "http://127.0.0.1:1", "NO_PROXY": "",
            }):
                client = fetcher(url)
                client.fetch(url + "/one")
                client.fetch(url + "/two")
            self.assertEqual(requested_hosts.count("fixture.test"), 3)
            self.assertEqual(requested_hosts.count("127.0.0.1"), 3)
            self.assertEqual({visit.host for visit in server.visits}, {f"fixture.test:{server.server_port}"})
            self.assertTrue(all(visit.cookie is None for visit in server.visits))
            self.assertEqual({visit.user_agent for visit in server.visits}, {snapshot(url).user_agent})

    def test_robots_preflight_covers_leading_slash_alias(self) -> None:
        with site({"/robots.txt": robots("User-agent: *\nDisallow: /secret/"),
                   "/secret/page": html("private")}) as server:
            with self.assertRaises(FetchError) as raised:
                fetcher(server.origin).fetch(server.origin + "//secret/page")
            self.assertEqual(raised.exception.code, "ROBOTS_DENIED")
            self.assertEqual(server.paths, ["/robots.txt"])

    def test_configured_delay_and_stricter_crawl_delay(self) -> None:
        for requested_ms, site_delay, effective in ((2000, 1, 2.0), (1000, 1.25, 1.25)):
            with self.subTest(requested_ms=requested_ms), site({
                "/robots.txt": robots(f"User-agent: *\nCrawl-delay: {site_delay}"),
                "/a": html("a"), "/b": html("b"),
            }) as server:
                client = fetcher(server.origin, request_interval_ms=requested_ms)
                client.fetch(server.origin + "/a")
                client.fetch(server.origin + "/b")
                gaps = [right.time - left.time for left, right in zip(server.visits, server.visits[1:])]
                self.assertEqual(len(gaps), 2)
                self.assertTrue(all(gap >= effective - 0.05 for gap in gaps), gaps)
                print(f"NET06 requested={requested_ms}ms robots={site_delay}s fixture_gaps={gaps}")

    def test_retry_after_and_bounded_429_503_retries(self) -> None:
        with site({
            "/retry": (Reply(429, headers={"Retry-After": "2"}), Reply(503, headers={"Retry-After": "2"}), Reply(503)),
            "/later": Reply(429, headers={"Retry-After": "99999"}),
        }) as server:
            client = fetcher(server.origin, max_retries=2)
            with self.assertRaises(FetchError) as raised:
                client.fetch(server.origin + "/retry")
            self.assertEqual((raised.exception.code, raised.exception.http_status), ("HTTP_SERVER_ERROR", 503))
            self.assertEqual(server.paths, ["/robots.txt", "/retry", "/retry", "/retry"])
            visits = server.visits[1:]
            self.assertTrue(all(b.time - a.time >= 1.95 for a, b in zip(visits, visits[1:])))
            with self.assertRaises(FetchError) as raised:
                client.fetch(server.origin + "/later")
            self.assertEqual((raised.exception.code, raised.exception.http_status), ("RATE_LIMITED", 429))
            self.assertEqual(server.paths.count("/later"), 1)
            with self.assertRaises(FetchError) as raised:
                client.fetch(server.origin + "/another")
            self.assertEqual(raised.exception.code, "RATE_LIMITED")
            self.assertNotIn("/another", server.paths)

    def test_oversized_content_length_is_classified(self) -> None:
        with site({"/extreme": Reply(headers={"Content-Length": "9" * 5000}, include_length=False)}) as server:
            with self.assertRaises(FetchError) as raised:
                fetcher(server.origin).fetch(server.origin + "/extreme")
            self.assertEqual(raised.exception.code, "BODY_TOO_LARGE")

    def test_gzip_respects_decoded_and_wire_limits_and_validates_stream(self) -> None:
        body = b"x" * 256
        encoded = compress(body)

        def gzip_reply(payload: bytes, *, include_length: bool = True) -> Reply:
            return Reply(body=payload, headers={"Content-Encoding": "gzip"}, include_length=include_length)

        routes = {
            "/exact": gzip_reply(encoded),
            "/decoded-limit": gzip_reply(compress(body + b"x"), include_length=False),
            "/wire-limit": gzip_reply(compress(b"") * 20, include_length=False),
            "/truncated": gzip_reply(encoded[:-1]),
            "/empty-wire": gzip_reply(b""),
            "/empty": gzip_reply(compress(b"")),
            "/members": gzip_reply(compress(b"first") + compress(b"second")),
            "/other-encoding": Reply(headers={"Content-Encoding": "br"}),
        }
        with site(routes) as server:
            client = Downloader(UrlSafetyGuard("LOCAL_DEMO"), "SpiderLabBot/1.0")
            for path, expected in (("/exact", body), ("/members", b"firstsecond"), ("/empty", b"")):
                self.assertEqual(client.fetch(server.origin + path, 1000, 256).body, expected)
            for path, code in (("/decoded-limit", "BODY_TOO_LARGE"), ("/wire-limit", "BODY_TOO_LARGE"),
                               ("/truncated", "UNSUPPORTED_CONTENT"), ("/empty-wire", "UNSUPPORTED_CONTENT"),
                               ("/other-encoding", "UNSUPPORTED_CONTENT")):
                with self.subTest(path=path), self.assertRaises(FetchError) as raised:
                    client.fetch(server.origin + path, 1000, 256)
                self.assertEqual((raised.exception.code, raised.exception.http_status), (code, 200))

    def test_gzip_robots_preserves_disallow_and_rejects_unreadable_rules(self) -> None:
        rules = robots("User-agent: *\nDisallow: /private")
        encoded = replace(rules, body=compress(rules.body), headers={"Content-Encoding": "gzip"})
        with site({"/robots.txt": encoded, "/public": html("<title>Public</title>")}) as server:
            client = fetcher(server.origin)
            with self.assertRaises(FetchError) as raised:
                client.fetch(server.origin + "/private")
            self.assertEqual(raised.exception.code, "ROBOTS_DENIED")
            self.assertIn("Disallow: /private", str(raised.exception))
            self.assertEqual(client.fetch(server.origin + "/public").status_code, 200)
            self.assertEqual(server.paths, ["/robots.txt", "/public"])
        with site({"/robots.txt": replace(encoded, body=encoded.body[:-1])}) as server:
            with self.assertRaises(FetchError) as raised:
                fetcher(server.origin).fetch(server.origin + "/public")
            self.assertEqual(raised.exception.code, "ROBOTS_DENIED")
            self.assertEqual(server.paths, ["/robots.txt"])

    def test_timeout_404_size_and_type_classification(self) -> None:
        with site({
            "/slow": Reply(delay=1.2), "/pdf": Reply(content_type="application/pdf"),
            "/large": Reply(body=b"x" * 5_000_001),
            "/stream": Reply(body=b"x" * 2049, include_length=False),
        }) as server:
            client = fetcher(server.origin, max_retries=0, timeout_ms=1000)
            for path, code in (("/missing", "HTTP_CLIENT_ERROR"), ("/slow", "REQUEST_TIMEOUT"),
                               ("/pdf", "UNSUPPORTED_CONTENT"), ("/large", "BODY_TOO_LARGE")):
                with self.subTest(path=path), self.assertRaises(FetchError) as raised:
                    client.fetch(server.origin + path)
                self.assertEqual(raised.exception.code, code)
            small = fetcher(server.origin, max_html_bytes=2048)
            with self.assertRaises(FetchError) as raised:
                small.fetch(server.origin + "/stream")
            self.assertEqual(raised.exception.code, "BODY_TOO_LARGE")
            self.assertEqual(server.paths.count("/missing"), 1)

    def test_real_access_order_and_extracted_article(self) -> None:
        urls, extractor = UrlPolicy(), HtmlExtractor()
        expected = {"BFS": list("ABCDEF"), "DFS": list("ABDECF")}
        for strategy, order in expected.items():
            with self.subTest(strategy=strategy), site(article_site()) as server, TemporaryDirectory() as directory:
                seed = server.origin + "/A"
                database = Database(Path(directory) / "m2.sqlite3")
                database.initialize()
                tasks = TaskService(database)
                run = tasks.start_task(tasks.create_task(TaskDraft("Fixture", seed, strategy, request_interval_ms=1000)))
                runs = RunRepository(database)
                frontier = FrontierStore(database)
                self.assertIsNone(frontier.claim_next(run, strategy))
                self.assertTrue(runs.transition(run, "PENDING", "RUNNING"))
                client = fetcher(seed, strategy=strategy)
                articles = {}
                while item := frontier.claim_next(run, strategy):
                    response = client.fetch(item.normalized_url, lambda: frontier.note_attempt_start(item))
                    result = extractor.extract(response, response.requested_url, ExtractionRules())
                    articles[item.normalized_url.rsplit("/", 1)[-1]] = (response, result)
                    frontier.enqueue_many(run, tuple(
                        DiscoveredUrl(url, url, item.depth + 1, item.id)
                        for url in result.html_links if urls.within_scope(url, seed)
                    ), strategy)
                self.assertEqual(server.paths, ["/robots.txt", *("/" + name for name in order)])
                self.assertEqual(runs.stats(run).attempted, 6)
                self.assertEqual(runs.stats(run).discovered, 6)
                self.assertEqual(runs.stats(run).queued, 0)
                response, result = articles["B"]
                self.assertEqual(result.article, ArticleData(
                    server.origin + "/B", "城市观测笔记", "林清", "记录本地教学站点中的城市观测样例。",
                    ("城市", "观测", "教学"), "2026-11-22T08:30:00+08:00", "2026-11-22T08:30:00+08:00",
                ))
                self.assertEqual(result.pdf_links, (server.origin + "/files/map.PDF?download=1",))
                rules = ExtractionRules(author_selector=".display-author")
                validate_selectors(rules)
                self.assertEqual(extractor.extract(response, response.requested_url, rules).article.author, "课程编辑组")
                _, incomplete = articles["D"]
                self.assertIsNone(incomplete.article.author)
                self.assertIsNone(incomplete.article.published_at)
                self.assertEqual(incomplete.article.published_raw, "去年秋季")
                self.assertIn("author 字段缺失", incomplete.parse_warnings)
                print(f"{strategy} actual={server.paths[1:]} first_4={server.paths[1:5]}")
                if strategy == "BFS":
                    print("Extracted:", json.dumps(asdict(result.article), ensure_ascii=False))
                    print("PDF:", result.pdf_links[0])

    def test_dynamic_markup_does_not_execute_scripts(self) -> None:
        with site(article_site()) as server:
            response = fetcher(server.origin).fetch(server.origin + "/dynamic")
            result = HtmlExtractor().extract(response, response.requested_url, ExtractionRules())
            self.assertIsNone(result.article)
            self.assertIn("title 字段缺失", result.parse_warnings)
            self.assertTrue(any("JavaScript 渲染" in warning for warning in result.parse_warnings))


if __name__ == "__main__":
    unittest.main()
