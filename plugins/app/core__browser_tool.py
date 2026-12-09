"""Any tool (Lab, Download Anything ...) can use the in-app browser (pure Python, no Build).

The browser is already set up the way the user likes it: ad and pop-up blocking, tabs, cookies, profile.
A tool calls ``start(nav, url, title, buttons, return_to, on_tick=None)``. The page opens in a new browser
tab and a tool row shows under the browser bar of that tab: the tool's buttons and a button that goes back
to the tool. A button (or on_tick) gets a ``Ctx``:

    ctx.url / ctx.title      the page shown now
    ctx.say(text)            a short note in the tool row
    ctx.load(url)            opens a page in this tab
    ctx.read_html(cb)        cb(html): the whole HTML of the shown page ("" when it can not be read)
    ctx.cookie(url)          (cookie header, user agent) the browser would send to url (HttpOnly cookies too)
    ctx.finish(then=None)    ends the session and calls ``then`` (default: return_to): the tool builds its screen again

``buttons`` = [(text, fn(ctx)), ...]. ``on_tick(ctx)`` is called twice a second while the tab is shown (for a
tool that waits for something, like a Cloudflare check). The session belongs to one tab; the browser's
Close button ends it.
"""
import time

_S = {"session": None}


class Session:
    def __init__(self, tool, tab_id, buttons, return_to, on_tick, back_text):
        self.tool = str(tool or "Tool")
        self.tab_id = tab_id
        self.buttons = list(buttons or [])
        self.return_to = return_to
        self.on_tick = on_tick
        self.back_text = str(back_text or "Back to tool")
        self.done = False


def supported():
    try:
        from core import android_browser
        return bool(android_browser.supported())
    except Exception:
        return False


def start(nav, url, title, buttons, return_to, on_tick=None, back_text="Back to tool"):
    """Opens ``url`` in a new browser tab with the tool row. False when the browser can not be used (the tool
    then keeps its own way)."""
    if not supported():
        return False
    try:
        from services import browser_service
        st = browser_service.state()
        tab = st.tabs.new(url)
        fresh = tab is not None
        if tab is None:                     # the tab limit is reached: the page opens in the tab that is open
            tab = st.tabs.current()
        _S["session"] = Session(title, tab["id"], buttons, return_to, on_tick, back_text)
        st.flush()
        if fresh:
            nav.show_browser()
        else:
            nav.show_browser(url)
        return True
    except Exception:
        _S["session"] = None
        return False


def for_tab(tab_id):
    s = _S["session"]
    return s if s is not None and not s.done and s.tab_id == tab_id else None


def clear():
    s = _S["session"]
    if s is not None:
        s.done = True
    _S["session"] = None


class Ctx:
    def __init__(self, session, br, sess, state, say):
        self.session = session
        self.br = br
        self._sess = sess
        self._state = state
        self._say = say
        self._reading = False

    @property
    def url(self):
        return str(getattr(self._sess, "page", "") or "")

    @property
    def title(self):
        return str(getattr(self._sess, "title", "") or "")

    def say(self, text):
        try:
            self._say(str(text))
        except Exception:
            pass

    def load(self, url):
        self.br.load(url)

    def read_html(self, cb, timeout=8.0):
        """cb(html) on the main thread. One read at a time (the helper keeps one answer)."""
        if self._reading:
            return
        from kivy.clock import Clock
        self._reading = True
        if not self.br.inspect("html"):
            self._reading = False
            cb("")
            return
        t0 = time.monotonic()

        def poll(_dt):
            out = self.br.inspect_result()
            if out is None and time.monotonic() - t0 < timeout:
                return True
            self._reading = False
            if not self.session.done:
                cb(out or "")
            return False
        Clock.schedule_interval(poll, 0.15)

    def cookie(self, url):
        """(cookie header, user agent) for ``url``; ("", "") when the browser can not tell."""
        data = self.br.export_cookies([str(url)])
        if not data:
            return "", ""
        rows = data.get("queries") or []
        ck = str(rows[0].get("cookie") or "") if rows else ""
        return ck, str(data.get("ua") or "")

    def finish(self, then=None):
        s = self.session
        s.done = True
        if _S["session"] is s:
            _S["session"] = None
        try:
            self._state.flush()
        except Exception:
            pass
        fn = then or s.return_to
        if fn is not None:
            fn()
