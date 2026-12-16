"""One off-the-record WebEngine profile serving only an in-memory snapshot."""

import json

from PySide6.QtCore import QBuffer, QIODevice, Qt, QTimer, QUrl, Signal
from PySide6.QtWebEngineCore import (
    QWebEnginePage, QWebEngineProfile, QWebEngineScript, QWebEngineSettings,
    QWebEngineUrlRequestInfo, QWebEngineUrlRequestInterceptor, QWebEngineUrlRequestJob,
    QWebEngineUrlScheme, QWebEngineUrlSchemeHandler,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QWidget

from core.visual_snapshot import Snapshot


_SCHEME = b"spiderlab-preview"
_PAGE = QUrl("spiderlab-preview://snapshot/page")
WORLD = QWebEngineScript.ScriptWorldId.ApplicationWorld.value
_SCRIPT = """
(() => {
  let hover = null, selected = null, matches = [];
  const elements = [...document.querySelectorAll('[data-sl-node]')];
  const counts = new Map();
  const mapped = new Map();
  for (const {dataset: {slNode: id}} of elements) counts.set(id, (counts.get(id) ?? 0) + 1);
  for (const item of elements) {
    const {slNode: id, slParent: expected} = item.dataset;
    const parent = item.parentElement?.closest('[data-sl-node]');
    const actual = parent?.dataset.slNode ?? '';
    if (counts.get(id) === 1 && actual === expected && (!parent || mapped.get(actual) === parent)) {
      mapped.set(id, item);
    }
  }
  function element(event) {
    const target = event.target instanceof Element ? event.target.closest('[data-sl-node]') : null;
    return target && mapped.get(target.dataset.slNode) === target ? target : null;
  }
  document.addEventListener('pointermove', event => {
    const target = element(event);
    if (hover === target) return;
    if (hover) hover.removeAttribute('data-sl-hover');
    hover = target;
    if (hover) hover.setAttribute('data-sl-hover', '');
  }, true);
  document.documentElement.addEventListener('pointerleave', () => {
    if (hover) hover.removeAttribute('data-sl-hover');
    hover = null;
  });
  document.addEventListener('click', event => {
    event.preventDefault();
    event.stopImmediatePropagation();
    const target = element(event);
    if (!target) return;
    if (selected) selected.removeAttribute('data-sl-selected');
    selected = target;
    selected.setAttribute('data-sl-selected', '');
  }, true);
  window.slPicked = () => selected?.dataset.slNode ?? null;
  window.slMapped = () => [...mapped.keys()];
  window.slMark = ids => {
    for (const item of matches) item.removeAttribute('data-sl-similar');
    matches = ids.map(id => mapped.get(id)).filter(Boolean);
    for (const item of matches) item.setAttribute('data-sl-similar', '');
  };
})();
"""


def register_scheme() -> None:
    if QWebEngineUrlScheme.schemeByName(_SCHEME).name():
        return
    scheme = QWebEngineUrlScheme(_SCHEME)
    scheme.setSyntax(QWebEngineUrlScheme.Syntax.Host)
    QWebEngineUrlScheme.registerScheme(scheme)


class _Requests(QWebEngineUrlRequestInterceptor):
    def interceptRequest(self, request) -> None:
        allowed = (
            request.requestUrl() == _PAGE
            and request.requestMethod() == b"GET"
            and request.resourceType() == QWebEngineUrlRequestInfo.ResourceType.ResourceTypeMainFrame
        )
        request.block(not allowed)


class _Document(QWebEngineUrlSchemeHandler):
    def __init__(self, content: bytes, parent) -> None:
        super().__init__(parent)
        self.content = content

    def requestStarted(self, request) -> None:
        if request.requestUrl() != _PAGE or request.requestMethod() != b"GET":
            request.fail(QWebEngineUrlRequestJob.Error.RequestDenied)
            return
        buffer = QBuffer(request)
        buffer.setData(self.content)
        buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        request.reply(b"text/html", buffer)


class _Page(QWebEnginePage):
    def acceptNavigationRequest(self, url, _kind, is_main_frame) -> bool:
        return bool(is_main_frame and url == _PAGE)

    def createWindow(self, _kind):
        return None


class SnapshotView(QWebEngineView):
    picked = Signal(str)
    ready = Signal(object)
    failed = Signal(str)

    def __init__(self, snapshot: Snapshot, parent: QWidget) -> None:
        super().__init__(parent)
        self._pending = False
        self._closed = False
        self._initial_load = True
        self._selected: str | None = None
        self.mapped_ids: set[str] = set()
        self.snapshot = snapshot
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.setAcceptDrops(False)

        self.profile = QWebEngineProfile()
        self.interceptor = _Requests(self.profile)
        self.handler = _Document(snapshot.html, self.profile)
        self.profile.setUrlRequestInterceptor(self.interceptor)
        self.profile.installUrlSchemeHandler(_SCHEME, self.handler)
        self.profile.downloadRequested.connect(lambda download: download.cancel())
        self.document = _Page(self.profile, self)
        settings = self.document.settings()
        attrs = QWebEngineSettings.WebAttribute
        for attribute in (
            attrs.JavascriptEnabled, attrs.JavascriptCanOpenWindows, attrs.JavascriptCanAccessClipboard,
            attrs.LocalContentCanAccessRemoteUrls, attrs.LocalContentCanAccessFileUrls,
            attrs.AutoLoadImages, attrs.LocalStorageEnabled, attrs.DnsPrefetchEnabled, attrs.NavigateOnDropEnabled,
        ):
            settings.setAttribute(attribute, False)
        settings.setUnknownUrlSchemePolicy(QWebEngineSettings.UnknownUrlSchemePolicy.DisallowUnknownUrlSchemes)
        script = QWebEngineScript()
        script.setWorldId(WORLD)
        script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
        script.setRunsOnSubFrames(False)
        script.setSourceCode(_SCRIPT)
        self.document.scripts().insert(script)
        self.document.loadFinished.connect(self._loaded)
        self.document.renderProcessTerminated.connect(self._terminated)
        self.setPage(self.document)
        self.timer = QTimer(self, interval=90)
        self.timer.timeout.connect(self._poll)

    def start(self) -> None:
        self.load(_PAGE)

    def _loaded(self, ok: bool) -> None:
        if self._closed or not self._initial_load:
            return
        self._initial_load = False
        if ok:
            self.document.runJavaScript("JSON.stringify(window.slMapped?.() ?? null)", WORLD, self._mapping)
        else:
            self._fail("静态快照显示失败，请重新加载或返回手动配置。")

    def _mapping(self, payload) -> None:
        if self._closed:
            return
        ids = json.loads(payload) if payload else None
        if not isinstance(ids, list):
            self._fail("静态快照选取脚本无法初始化。")
            return
        self.mapped_ids = self.snapshot.nodes.keys() & set(ids)
        self.ready.emit(self.mapped_ids)
        self.timer.start()

    def _terminated(self, _status, _code) -> None:
        if not self._closed:
            self._fail("网页预览进程已退出。请重新加载或返回手动配置。")

    def _fail(self, message: str) -> None:
        self.timer.stop()
        self.mapped_ids.clear()
        self.failed.emit(message)

    def _poll(self) -> None:
        if not self._pending:
            self._pending = True
            self.document.runJavaScript("window.slPicked?.() ?? null", WORLD, self._on_pick)

    def _on_pick(self, identity) -> None:
        self._pending = False
        if not self._closed and isinstance(identity, str) and identity in self.mapped_ids and identity != self._selected:
            self._selected = identity
            self.picked.emit(identity)

    def highlight(self, ids: tuple[str, ...]) -> None:
        if not self._closed:
            self.document.runJavaScript(f"window.slMark?.({json.dumps(ids)})", WORLD)

    def dispose(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.timer.stop()
        self.stop()
        self.document.destroyed.connect(self.profile.deleteLater)
        self.document.deleteLater()
