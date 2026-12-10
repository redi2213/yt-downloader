"""Python side of the hidden pages (java/org/redi2213/ytbridge/BgPages.java): several pages loading at once, none of
them a browser tab. Everything returns quietly when the APK has no BgPages (``supported()`` is False)."""
import json

_CLASS = "org.redi2213.ytbridge.BgPages"
_supported = None
_cls = None


def _c():
    global _cls
    if _cls is None:
        from jnius import autoclass
        _cls = autoclass(_CLASS)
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
