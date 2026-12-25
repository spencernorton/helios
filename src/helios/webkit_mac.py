"""WKWebView with WebKitGTK's names (see webkit.py). Loaded only on macOS."""

from __future__ import annotations

import weakref
from types import SimpleNamespace
from urllib.parse import urldefrag

import objc
from AppKit import (
    NSApp,
    NSApplication,
    NSBitmapImageFileTypePNG,
    NSBitmapImageRep,
    NSEventMaskMouseMoved,
    NSEventTypeFlagsChanged,
    NSEventTypeKeyDown,
    NSEventTypeKeyUp,
    NSEventTypeLeftMouseDown,
    NSEventTypeLeftMouseDragged,
    NSEventTypeLeftMouseUp,
    NSEventTypeMagnify,
    NSEventTypeOtherMouseDown,
    NSEventTypeOtherMouseDragged,
    NSEventTypeOtherMouseUp,
    NSEventTypeRightMouseDown,
    NSEventTypeRightMouseDragged,
    NSEventTypeRightMouseUp,
    NSEventTypeScrollWheel,
    NSEventTypeSmartMagnify,
    NSOpenPanel,
    NSView,
)
from Foundation import (
    NSURL,
    NSData,
    NSDate,
    NSDefaultRunLoopMode,
    NSError,
    NSHTTPURLResponse,
    NSLocalizedDescriptionKey,
    NSObject,
    NSURLErrorCancelled,
    NSURLErrorDomain,
    NSURLRequest,
)
from gi.repository import GLib, GObject
from WebKit import (
    WKContentWorld,
    WKNavigationActionPolicyAllow,
    WKNavigationActionPolicyCancel,
    WKNavigationResponsePolicyAllow,
    WKNavigationResponsePolicyCancel,
    WKSnapshotConfiguration,
    WKUserScript,
    WKUserScriptInjectionTimeAtDocumentStart,
    WKWebsiteDataStore,
    WKWebView,
    WKWebViewConfiguration,
)

from helios import mac
from helios.webkit import (  # noqa: F401  the panes use these names from the engine
    FileRequest,
    LoadEvent,
    NativeWebView,
    NetworkError,
    NetworkSession,
    PolicyDecisionType,
    ResponseDecision,
    ScriptDialog,
    SnapshotOptions,
    SnapshotRegion,
    UserContentInjectedFrames,
    UserScript,
    UserScriptInjectionTime,
    WebContext,
    network_error,
    network_error_quark,
)

_WEB_SCHEMES = {"http", "https", "file", "about", "data", "blob"}
_TALLEST_PICTURE = 16_000

# ── events ───────────────────────────────────────────────────────────────
#
# GTK takes every click, scroll and key in its windows before AppKit sees them,
# also those over a view of someone else's. Its event loop gets them all from one
# call, so that is where the ones for a web page are handed to AppKit instead.
# Pointer movement needs nothing: GTK passes that on by itself.

_KEYS = {NSEventTypeKeyDown, NSEventTypeKeyUp, NSEventTypeFlagsChanged}
_PRESSES = {NSEventTypeLeftMouseDown, NSEventTypeRightMouseDown, NSEventTypeOtherMouseDown}
_HELD = {
    NSEventTypeLeftMouseDragged, NSEventTypeRightMouseDragged, NSEventTypeOtherMouseDragged,
    NSEventTypeLeftMouseUp, NSEventTypeRightMouseUp, NSEventTypeOtherMouseUp,
}
_POINTED = {NSEventTypeScrollWheel, NSEventTypeMagnify, NSEventTypeSmartMagnify}
_NEXT_EVENT = b"nextEventMatchingMask:untilDate:inMode:dequeue:"

_shown: weakref.WeakSet[WebView] = weakref.WeakSet()
_pressed_page = False


def _for_a_page(event) -> bool:
    global _pressed_page
    kind = event.type()
    window = event.window()
    if window is None or not (views := [v for v in _shown if v.web.window() is window]):
        return False
    if kind in _KEYS:
        focus = window.firstResponder()
        return isinstance(focus, NSView) and any(focus.isDescendantOf_(v.web) for v in views)
    if kind in _HELD:
        return _pressed_page  # a drag belongs to where it began
    if kind not in _PRESSES and kind not in _POINTED:
        return False
    hit = window.contentView().superview().hitTest_(event.locationInWindow())
    over = next((v for v in views if hit is not None and hit.isDescendantOf_(v.web)), None)
    if kind in _PRESSES:
        _pressed_page = over is not None
        if over is not None:
            over.grab_focus()
    return over is not None


def _share_events() -> None:
    original = NSApplication.instanceMethodForSelector_(_NEXT_EVENT)

    def movement_before(app, press):
        """The pointer's last one, if it still waits behind the press. On macOS 26, the
        bubble that corrects a word in a page takes the click that closes it and puts it
        back in front. GTK would give that click to whatever the pointer was over before."""
        def moved(dequeue):
            return original(app, NSEventMaskMouseMoved, NSDate.distantPast(), NSDefaultRunLoopMode, dequeue)

        last = None
        while (waiting := moved(False)) is not None and waiting.timestamp() <= press.timestamp():
            last = moved(True)
        return last

    def next_event(app, mask, until, mode, dequeue):
        event = original(app, mask, until, mode, dequeue)
        if event is None or not dequeue or not _shown or mode != NSDefaultRunLoopMode:
            return event
        if _for_a_page(event):
            app.sendEvent_(event)
            return None  # GTK asks again
        if event.type() in _PRESSES and (movement := movement_before(app, event)) is not None:
            app.postEvent_atStart_(event, True)
            return movement
        return event

    objc.classAddMethods(NSApplication, [
        objc.selector(next_event, selector=_NEXT_EVENT, signature=original.signature)
    ])


_share_events()


# ── what WebKit calls back ───────────────────────────────────────────────

class _Box(NSView):
    """Clips a page to the part of it that GTK shows."""

    def isFlipped(self):
        return True


class _Files(NSObject):
    """Answers requests for an address scheme of Helios's own."""

    def initWithServe_(self, serve):
        self = objc.super(_Files, self).init()
        self.serve, self.open = serve, set()
        return self

    def webView_startURLSchemeTask_(self, web, task):
        url = task.request().URL()
        self.open.add(task)

        def answer(data: bytes, mime: str, error: GLib.Error | None) -> None:
            if task not in self.open:
                return  # the page stopped waiting; WebKit raises if it hears more
            self.open.discard(task)
            if error is not None:
                task.didFailWithError_(NSError.errorWithDomain_code_userInfo_(
                    "Helios", 1, {NSLocalizedDescriptionKey: error.message}))
                return
            # Agent-written reports often leave the charset out.
            if mime == "text/html" and b"charset" not in data[:1024].lower():
                mime += "; charset=utf-8"
            task.didReceiveResponse_(
                NSHTTPURLResponse.alloc().initWithURL_statusCode_HTTPVersion_headerFields_(
                    url, 200, "HTTP/1.1", {"Content-Type": mime, "Content-Length": str(len(data))}))
            task.didReceiveData_(NSData.dataWithBytes_length_(data, len(data)))
            task.didFinish()

        owner = web.navigationDelegate()
        self.serve(FileRequest(owner and owner.view(), str(url.absoluteString()), answer))

    def webView_stopURLSchemeTask_(self, _web, task):
        self.open.discard(task)


class _Delegate(NSObject):
    """WKNavigationDelegate and WKUIDelegate. Not declared as such: PyObjC then
    loses the description of their callback blocks and cannot call them."""

    def initWithView_(self, view):
        self = objc.super(_Delegate, self).init()
        self.view = weakref.ref(view)
        return self

    def observeValueForKeyPath_ofObject_change_context_(self, _path, _web, _change, _context):
        if (view := self.view()) is not None:
            view.sync()

    @objc.python_method
    def _loaded(self, event):
        if (view := self.view()) is not None:
            view.sync()
            view.emit("load-changed", event)

    @objc.python_method
    def _failed(self, error):
        view = self.view()
        if view is None:
            return
        cancelled = (error.domain() == NSURLErrorDomain and error.code() == NSURLErrorCancelled) or (
            error.domain() == "WebKitErrorDomain" and error.code() == 102)  # stopped by a policy
        view.emit("load-failed", LoadEvent.FINISHED, view.get_uri() or "",
                  network_error(str(error.localizedDescription()), cancelled=cancelled))
        self._loaded(LoadEvent.FINISHED)

    def webView_didStartProvisionalNavigation_(self, _web, _navigation):
        self._loaded(LoadEvent.STARTED)

    def webView_didReceiveServerRedirectForProvisionalNavigation_(self, _web, _navigation):
        self._loaded(LoadEvent.REDIRECTED)

    def webView_didCommitNavigation_(self, _web, _navigation):
        self._loaded(LoadEvent.COMMITTED)

    def webView_didFinishNavigation_(self, _web, _navigation):
        self._loaded(LoadEvent.FINISHED)

    def webView_didFailProvisionalNavigation_withError_(self, _web, _navigation, error):
        self._failed(error)

    def webView_didFailNavigation_withError_(self, _web, _navigation, error):
        self._failed(error)

    def webView_decidePolicyForNavigationAction_decisionHandler_(self, web, action, decide):
        # Without this, WebKit opens any other scheme in whatever app claims it.
        scheme = str(action.request().URL().scheme() or "").lower()
        known = scheme in _WEB_SCHEMES or web.configuration().urlSchemeHandlerForURLScheme_(scheme) is not None
        decide(WKNavigationActionPolicyAllow if known else WKNavigationActionPolicyCancel)

    def webView_decidePolicyForNavigationResponse_decisionHandler_(self, _web, response, decide):
        view = self.view()
        showable = response.canShowMIMEType()
        if response.isForMainFrame() and view is not None:
            answer = response.response()
            status = answer.statusCode() if isinstance(answer, NSHTTPURLResponse) else 200
            view.emit("decide-policy", ResponseDecision(status, showable), PolicyDecisionType.RESPONSE)
        decide(WKNavigationResponsePolicyAllow if showable else WKNavigationResponsePolicyCancel)

    def webViewWebContentProcessDidTerminate_(self, _web):
        if (view := self.view()) is not None:
            view.emit("web-process-terminated", SimpleNamespace(value_nick="crashed"))

    def webView_createWebViewWithConfiguration_forNavigationAction_windowFeatures_(
        self, _web, configuration, action, _features,
    ):
        view = self.view()
        if view is None:
            return None
        view.opening = configuration
        try:
            child = view.emit("create", action)
        finally:
            view.opening = None
        return child.web if child is not None else None

    @objc.python_method
    def _ask(self, kind, message, default=""):
        dialog = ScriptDialog(kind, str(message or ""), str(default or ""))
        if (view := self.view()) is not None:
            view.emit("script-dialog", dialog)
        return dialog.answer

    def webView_runJavaScriptAlertPanelWithMessage_initiatedByFrame_completionHandler_(
        self, _web, message, _frame, done,
    ):
        self._ask("alert", message)
        done()

    def webView_runJavaScriptConfirmPanelWithMessage_initiatedByFrame_completionHandler_(
        self, _web, message, _frame, done,
    ):
        done(bool(self._ask("confirm", message)))

    def webView_runJavaScriptTextInputPanelWithPrompt_defaultText_initiatedByFrame_completionHandler_(
        self, _web, prompt, default, _frame, done,
    ):
        done(self._ask("prompt", prompt, default))

    def webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_(
        self, web, parameters, _frame, done,
    ):
        if web.window() is None:  # an agent clicked in a page that is not shown
            done(None)
            return
        panel = NSOpenPanel.openPanel()
        panel.setAllowsMultipleSelection_(parameters.allowsMultipleSelection())
        panel.setCanChooseDirectories_(parameters.allowsDirectories())
        panel.beginSheetModalForWindow_completionHandler_(
            web.window(), lambda answer: done(panel.URLs() if answer == 1 else None))


# ── the view ─────────────────────────────────────────────────────────────

def _from_loop(done):
    """GLib's loop logs what goes wrong in ``done``. Called by macOS, that would end the app."""
    def arrived(result, error) -> None:
        GLib.idle_add(lambda: done(result, error), priority=GLib.PRIORITY_DEFAULT)

    return arrived


def _address(page) -> str:
    url = page and page.URL()
    return str(url.absoluteString()) if url else ""


class WebView(NativeWebView):
    __gtype_name__ = "HeliosMacWebView"

    def __init__(self, web_context=None, network_session=None, related_view=None) -> None:
        super().__init__()
        if related_view is not None:
            configuration = related_view.opening or related_view.web.configuration()
        else:
            configuration = WKWebViewConfiguration.alloc().init()
            configuration.preferences().setJavaScriptCanOpenWindowsAutomatically_(False)  # only for a click
            configuration.setWebsiteDataStore_(
                WKWebsiteDataStore.defaultDataStore() if network_session is not None
                else WKWebsiteDataStore.nonPersistentDataStore())
            for scheme, serve in (web_context.schemes if web_context is not None else {}).items():
                configuration.setURLSchemeHandler_forURLScheme_(
                    _Files.alloc().initWithServe_(serve), scheme)
        self.opening = None
        self._delegate = _Delegate.alloc().initWithView_(self)
        self.web = WKWebView.alloc().initWithFrame_configuration_(((0, 0), (800, 600)), configuration)
        self.web.setNavigationDelegate_(self._delegate)
        self.web.setUIDelegate_(self._delegate)
        self.web.setInspectable_(True)
        self.web.setAllowsBackForwardNavigationGestures_(True)
        for key in ("title", "URL", "loading", "estimatedProgress"):
            self.web.addObserver_forKeyPath_options_context_(self._delegate, key, 0, None)
        self._box = _Box.alloc().initWithFrame_(((0, 0), (800, 600)))
        self._box.setClipsToBounds_(True)
        self._box.addSubview_(self.web)

    def sync(self, tries: int = 50) -> None:
        url, here = _address(self.web), _address(self.web.backForwardList().currentItem())
        if tries and url != here and urldefrag(url)[0] == urldefrag(here)[0]:
            # WebKit names the new address before it has jumped there within the page.
            GLib.timeout_add(20, lambda: self.sync(tries - 1) and False)
        else:
            self._set("uri", url)
        self._set("title", str(self.web.title() or ""))
        self._set("is-loading", bool(self.web.isLoading()))
        self._set("estimated-load-progress", min(1.0, max(0.0, float(self.web.estimatedProgress()))))

    # Loading.

    def load_uri(self, uri: str) -> None:
        url = NSURL.URLWithString_(uri)
        if url is not None and url.isFileURL():
            self.web.loadFileURL_allowingReadAccessToURL_(url, url.URLByDeletingLastPathComponent())
        elif url is not None:
            self.web.loadRequest_(NSURLRequest.requestWithURL_(url))
        else:
            self.emit("load-changed", LoadEvent.STARTED)
            self.emit("load-failed", LoadEvent.STARTED, uri, network_error("This address is not valid."))

    def load_html(self, html: str, base: str | None) -> None:
        self.web.loadHTMLString_baseURL_(html, NSURL.URLWithString_(base) if base else None)

    def reload(self) -> None:
        self.web.reload()

    def stop_loading(self) -> None:
        self.web.stopLoading()

    def can_go_back(self) -> bool:
        return bool(self.web.canGoBack())

    def can_go_forward(self) -> bool:
        return bool(self.web.canGoForward())

    # goBack() would pass over a page that no click led to, and end on another one
    # than the pane asked about.
    def go_back(self) -> None:
        if item := self.web.backForwardList().backItem():
            self.web.goToBackForwardListItem_(item)

    def go_forward(self) -> None:
        if item := self.web.backForwardList().forwardItem():
            self.web.goToBackForwardListItem_(item)

    def get_back_forward_list(self):
        def entry(item):
            return item and SimpleNamespace(get_uri=lambda: _address(item))

        history = self.web.backForwardList()
        return SimpleNamespace(get_back_item=lambda: entry(history.backItem()),
                               get_forward_item=lambda: entry(history.forwardItem()))

    # Scripts and pictures.

    def add_script(self, script: UserScript) -> None:
        self.web.configuration().userContentController().addUserScript_(
            WKUserScript.alloc().initWithSource_injectionTime_forMainFrameOnly_(
                script.source, WKUserScriptInjectionTimeAtDocumentStart, True))

    def evaluate_javascript(self, script, _length, world, _source, _cancellable, callback) -> None:
        def done(value, error) -> None:
            if callback is None:
                return
            if error is not None:
                info = error.userInfo() or {}
                error = str(info.get("WKJavaScriptExceptionMessage") or error.localizedDescription())
            callback(self, (value if error else str(value), error))

        self.web.evaluateJavaScript_inFrame_inContentWorld_completionHandler_(
            script, None, WKContentWorld.worldWithName_(world) if world else WKContentWorld.pageWorld(),
            _from_loop(done))

    def get_snapshot(self, region, _options, _cancellable, callback) -> None:
        before = self.web.frame()

        def done(image, error) -> None:
            self.web.setFrame_(before)
            if image is None:
                callback(self, (b"", str(error.localizedDescription()) if error else "No picture"))
                return
            picture = NSBitmapImageRep.imageRepWithData_(image.TIFFRepresentation())
            callback(self, (bytes(picture.representationUsingType_properties_(NSBitmapImageFileTypePNG, {})), None))

        def shoot(_view=None, result=None) -> None:
            if result is not None and not result[1]:
                height = min(_TALLEST_PICTURE, max(before.size.height, float(result[0])))
                self.web.setFrameSize_((before.size.width, height))
            self.web.takeSnapshotWithConfiguration_completionHandler_(
                WKSnapshotConfiguration.alloc().init(), _from_loop(done))

        if region is SnapshotRegion.FULL_DOCUMENT:
            self.evaluate_javascript(
                "document.documentElement.scrollHeight", -1, "helios", None, None, shoot)
        else:
            shoot()

    # Where the page goes.

    def _place(self, window, shown: tuple, page: tuple) -> None:
        content = mac.handle(window).contentView()
        self._box.setFrame_((shown[:2], shown[2:]))
        self.web.setFrame_((page[:2], page[2:]))
        if self._box.superview() is not content:
            content.addSubview_(self._box)
            # Past GTK's view, which swallows the keys a page leaves to the menu bar.
            self._box.setNextResponder_(content.window())
            _shown.add(self)
            if self.has_focus():
                self._take_keys(True)

    def _hide(self) -> None:
        _shown.discard(self)
        self._take_keys(False)
        self._box.removeFromSuperview()

    def _take_keys(self, on: bool) -> None:
        window = self.web.window()
        if window is not None:
            window.makeFirstResponder_(self.web if on else window.contentView())


def _edit(selector: str):
    return lambda *_args: NSApp().sendAction_to_from_(selector, None, None)


for _action, _selector, _key in mac.EDITING:
    WebView.install_action(_action, None, _edit(_selector))
GObject.type_ensure(WebView)
