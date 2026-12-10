"""bg_fetch scheduler with a fake backend (no Kivy, no phone)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from core.bg_fetch import Fetcher  # noqa: E402


class Fake:
    def __init__(self, pages, check=()):
        self.pages, self.check, self.open_now, self.max_open, self.log = pages, set(check), set(), 0, []

    def open(self, pid, url):
        self.open_now.add(pid)
        self.max_open = max(self.max_open, len(self.open_now))
        self.log.append((pid, url))
        return True

    def url(self, pid):
        return dict(self.log)[pid]

    def info(self, pid):
        return {"title": "Just a moment..." if self.url(pid) in self.check else "ok"}

    def read(self, pid):
        return True

    def html(self, pid):
        return "<html>" + self.pages.get(self.url(pid), "") + "x" * 600 + "</html>"

    def close(self, pid):
        self.open_now.discard(pid)

    def close_all(self):
        self.open_now.clear()


def run(fake, urls, **kw):
    t = [0.0]
    out = []
    f = Fetcher(urls, lambda u, h, el: "LINK" in h, fake, finished=out.append, now=lambda: t[0], **kw)
    for _ in range(400):
        t[0] += 1.0
        if f.tick() is False:
            break
    return f, out


def test_parallel_limit_and_results():
    urls = ["u%d" % i for i in range(10)]
    fake = Fake({u: "LINK" for u in urls})
    f, out = run(fake, urls, parallel=6)
    assert fake.max_open == 6
    assert len(out[0]["html"]) == 10 and not out[0]["failed"]


def test_challenge_stops_and_lists_left():
    urls = ["a", "b", "c"]
    fake = Fake({u: "LINK" for u in urls}, check=["a"])
    f, out = run(fake, urls, parallel=2, stuck=5)
    assert out[0]["challenge"] == "a"
    assert out[0]["left"] == ["a"] and set(out[0]["html"]) == {"b", "c"}
    assert not fake.open_now


def test_timeout_fails_page():
    fake = Fake({"a": "nothing"})
    f, out = run(fake, ["a"], timeout=10)
    assert out[0]["failed"] == {"a": "timeout"}


if __name__ == "__main__":
    test_parallel_limit_and_results()
    test_challenge_stops_and_lists_left()
    test_timeout_fails_page()
    print("ok")
