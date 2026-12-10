"""Python side of the hidden pages (java/org/redi2213/ytbridge/BgPages.java): several pages loading at once, none of
them a browser tab. Everything returns quietly when the APK has no BgPages (``supported()`` is False)."""
import json

_CLASS = "org.redi2213.ytbridge.BgPages"
_supported = None
_cls = None


def _load():
    from jnius import autoclass
    return autoclass(_CLASS)


def _c():
    """The BgPages class. In a worker thread the JVM looks the class up with the system class loader and says
    ClassNotFoundException (BrowserHelper only works because the main thread already loaded it), so on failure the
    class is loaded once on the Kivy main thread and kept."""
    global _cls
    if _cls is None:
        try:
            _cls = _load()
        except Exception as first:
            import threading
            if threading.current_thread() is threading.main_thread():
                raise
            from kivy.clock import Clock
            ev = threading.Event()
            box = {}

            def run(_dt):
                try:
                    box["c"] = _load()
                except Exception as e:
                    box["e"] = e
                ev.set()

            Clock.schedule_once(run, 0)
            if not ev.wait(8) or "c" not in box:
                raise box.get("e") or first
            _cls = box["c"]
    return _cls


def supported():
    global _supported
    if _supported is None:
        try:
            _supported = bool(_c().ready())
        except Exception:
            _supported = False
    return _supported


def _act():
    from jnius import autoclass
    return autoclass("org.kivy.android.PythonActivity").mActivity


class Backend:
    """The calls bg_fetch needs (a test replaces this class with a fake)."""

    def open(self, pid, url):
        try:
            _c().open(_act(), str(pid), str(url))
            return True
        except Exception:
            return False

    def info(self, pid):
        try:
            raw = str(_c().info(str(pid)) or "")
            return json.loads(raw) if raw else {}
        except Exception:
            return {}

    def read(self, pid):
        try:
            _c().read(str(pid))
            return True
        except Exception:
            return False

    def html(self, pid):
        """None = still reading."""
        try:
            out = _c().html(str(pid))
            return None if out is None else str(out)
        except Exception:
            return ""

    def close(self, pid):
        try:
            _c().close(str(pid))
        except Exception:
            pass

    def close_all(self):
        try:
            _c().closeAll()
        except Exception:
            pass
