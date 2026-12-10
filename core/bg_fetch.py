"""Reads several web pages at the same time in hidden WebViews (pure Python scheduler; no Kivy import at load).

``Fetcher(urls, ready, backend, ...)``: up to ``parallel`` pages load at once. A page is accepted when
``ready(url, html, seconds)`` says so. A Cloudflare check that does not go away on its own stops everything:
``finished(result)`` then lists what is left so the tool can pass the check once in the visible browser and call again.

result = {"html": {url: html}, "failed": {url: reason}, "challenge": url or "", "left": [urls not done]}
"""
import re
import time
from collections import deque

_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


def html_title(html):
    m = _TITLE.search(html or "")
    return " ".join(m.group(1).split()).lower() if m else ""


def is_check(title):
    t = (title or "").lower()
    return "just a moment" in t or "attention required" in t or "checking your browser" in t


class Fetcher:
    def __init__(self, urls, ready, backend, parallel=6, timeout=60.0, stuck=20.0, progress=None, finished=None,
                 now=time.monotonic):
        self.queue = deque(dict.fromkeys(urls))
        self.total = len(self.queue)
        self.ready, self.b = ready, backend
        self.parallel = max(1, int(parallel))
        self.timeout, self.stuck = float(timeout), float(stuck)
        self.progress, self.finished = progress, finished
        self.now = now
        self.slots = {}
        self.res = {"html": {}, "failed": {}, "challenge": "", "left": []}
        self.n = 0
        self.over = False
        self._ev = None

    # -- control
    def start(self):
        """Starts the polling (main thread: it uses the Kivy clock)."""
        from kivy.clock import Clock
        self._ev = Clock.schedule_interval(self.tick, 0.5)
        self.tick(0)

    def stop(self):
        self._end(False)

    # -- one step
    def _done_count(self):
        return len(self.res["html"]) + len(self.res["failed"])

    def tick(self, _dt=0):
        if self.over:
            return False
        now = self.now()
        while self.queue and len(self.slots) < self.parallel:
            url = self.queue.popleft()
            self.n += 1
            pid = "bg%d" % self.n
            if self.b.open(pid, url):
                self.slots[pid] = {"url": url, "t0": now, "last": now, "reading": False, "rt": 0.0, "chal": 0.0}
            else:
                self.res["failed"][url] = "hidden page could not be opened"
        for pid in list(self.slots):
            if self.over:
                return False
            self._step(pid, now)
        if self.progress:
            try:
                self.progress(self._done_count(), self.total)
            except Exception:
                pass
        if not self.queue and not self.slots:
            self._end(True)
            return False
        return True

    def _step(self, pid, now):
        s = self.slots[pid]
        el = now - s["t0"]
        if s["reading"]:
            html = self.b.html(pid)
            if html is None:
                if now - s["rt"] > 8.0:
                    s["reading"] = False
                return
            s["reading"] = False
            s["last"] = now
            self._judge(pid, s, html, el)
            return
        if el >= 2.0 and now - s["last"] >= 2.0:
            s["last"] = now
            if self.b.read(pid):
                s["reading"] = True
                s["rt"] = now
            elif el > self.timeout:
                self._fail(pid, s, "page could not be read")

    def _judge(self, pid, s, html, el):
        info = self.b.info(pid) or {}
        title = (info.get("title") or "").lower() or html_title(html)
        url = s["url"]
        if is_check(title):
            s["chal"] = s["chal"] or el
            if el - s["chal"] >= self.stuck:
                self.res["challenge"] = url
                self._end(True)
            return
        s["chal"] = 0.0
        ok = False
        try:
            ok = bool(len(html or "") > 500 and self.ready(url, html, el))
        except Exception:
            ok = False
        if ok:
            self.res["html"][url] = html
            self._close(pid)
        elif el > self.timeout:
            self._fail(pid, s, "timeout")

    def _fail(self, pid, s, why):
        self.res["failed"][s["url"]] = why
        self._close(pid)

    def _close(self, pid):
        self.slots.pop(pid, None)
        self.b.close(pid)

    def _end(self, report):
        if self.over:
            return
        self.over = True
        if self._ev is not None:
            try:
                self._ev.cancel()
            except Exception:
                pass
        self.res["left"] = [s["url"] for s in self.slots.values()] + list(self.queue)
        for pid in list(self.slots):
            self.b.close(pid)
        self.slots.clear()
        self.queue.clear()
        if report and self.finished:
            try:
                self.finished(self.res)
            except Exception:
                pass
