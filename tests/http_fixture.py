"""A reproducible loopback-only HTTP site for M2 tests."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from time import monotonic, sleep


@dataclass(frozen=True, slots=True)
class Reply:
    status: int = 200
    body: bytes = b""
    content_type: str = "text/html; charset=utf-8"
    headers: Mapping[str, str] = field(default_factory=dict)
    delay: float = 0
    include_length: bool = True


def html(body: str) -> Reply:
    return Reply(body=body.encode("utf-8"))


def robots(body: str) -> Reply:
    return Reply(body=body.encode("utf-8"), content_type="text/plain; charset=utf-8")


def redirect(location: str) -> Reply:
    return Reply(302, headers={"Location": location})


@dataclass(frozen=True, slots=True)
class Visit:
    path: str
    time: float
    host: str
    user_agent: str
    cookie: str | None


class Site(ThreadingHTTPServer):
    def __init__(self, routes: Mapping[str, Reply | tuple[Reply, ...]]) -> None:
        self.routes = routes
        self.visits: list[Visit] = []
        super().__init__(("127.0.0.1", 0), Handler)

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"

    @property
    def paths(self) -> list[str]:
        return [visit.path for visit in self.visits]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        pass

    def do_GET(self) -> None:
        hit = self.server.paths.count(self.path)
        self.server.visits.append(Visit(
            self.path, monotonic(), self.headers["Host"], self.headers["User-Agent"], self.headers.get("Cookie"),
        ))
        response = self.server.routes.get(self.path, Reply(404))
        if isinstance(response, tuple):
            response = response[min(hit, len(response) - 1)]
        sleep(response.delay)
        try:
            self.send_response(response.status)
            self.send_header("Content-Type", response.content_type)
            if response.include_length:
                self.send_header("Content-Length", str(len(response.body)))
            for name, value in response.headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(response.body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass


@contextmanager
def site(routes: Mapping[str, Reply | tuple[Reply, ...]]) -> Iterator[Site]:
    with Site(routes) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join()


def article_site() -> dict[str, Reply]:
    return {
        "/robots.txt": robots("User-agent: *\nDisallow: /secret/\n"),
        "/A": html('<a href="B">B</a><a href="./B#duplicate">B again</a><a href="/C">C</a>'),
        "/B": html(
            """<title>城市观测笔记</title><meta name="author" content="林清">
            <meta name="description" content="记录本地教学站点中的城市观测样例。">
            <meta name="keywords" content="城市, 观测；教学">
            <meta property="article:published_time" content="2026-11-22T08:30:00+08:00">
            <p class="display-author">课程编辑组</p>
            <a href="D">D</a><a href="E">E</a>
            <a href="/files/map.PDF?download=1#page=2">PDF</a>
            <a href="/files/map.PDF?download=1">Duplicate PDF</a>"""
        ),
        "/C": html('<a href="F">F</a>'),
        "/D": html('<h1>缺失字段示例</h1><time itemprop="datePublished">去年秋季</time><a href="A#loop">A</a>'),
        "/E": html('<a href="C">C</a>'),
        "/F": html('<a href="B">B</a>'),
        "/files/map.PDF?download=1": Reply(body=b"%PDF-fixture", content_type="application/pdf"),
        "/secret/page": html("Disallowed fixture content"),
        "/dynamic": html('<div id="app"></div><script>document.title = "dynamic";</script>'),
    }


if __name__ == "__main__":
    with Site(article_site()) as server:
        print(server.origin + "/A", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
