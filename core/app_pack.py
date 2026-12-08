"""App pack: the whole app's Python code, updated from GitHub without a new APK.

Like core/browser_pack.py, but for every Python file of core/, screens/, services/ and api/ (except the fixed
files below). No Kivy in here. ``activate_early`` runs at the very top of main.py, before the app's modules are
imported; ``check_update`` is the only network step (background thread).

How it works
------------
The APK holds one copy of the code ("built-in"). The workflow publish-app-pack.yml copies the same files from
``main`` to the ``config`` branch (``plugins/app/``) with a ``manifest.json`` (version + SHA-256 of every file).
The app downloads only the files that changed, keeps the pack on the phone, and at the next start puts an import
hook in front of Python's normal import: a module that is in the pack is loaded from the pack, every other one
from the APK. Updating = Settings > App tools > App online update > Check for update > Restart app.

Checks (every time a pack is loaded): manifest schema/api/native level, exactly legal paths, size, SHA-256 of
every file (syntax too, when downloaded). A version that fails is blocked and the previous good one (or the
built-in code) is used. The version being tried is "pending" until the app has run a few seconds (``confirm``):
a start that crashes before that blocks it.

NOT online (needs a new APK): main.py, this file, core/browser_pack.py, core/config.py, core/android_*.py,
api/browser_prefs.py, screens/app_pack_screen.py, screens/browser_pack_screen.py, the 9 browser-pack files
(they have their own pack), every __init__.py, Java, buildozer.spec. Bump ``APP_NATIVE_API`` when new pack code
needs a newer APK (a new Java call, a new android_*.py function ...): older apps then refuse that pack.
"""
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

APP_PACK_API = 1        # contract between pack code and the fixed parts (main.py, the two pack screens)
APP_NATIVE_API = 1      # level of this APK's fixed parts (main.py, android_*.py, Java ...)

REMOTE_FOLDER = "plugins/app"           # on the config branch
PACK_DIRS = ("core", "screens", "services", "api")
FIXED = frozenset({
    "core/app_pack.py", "core/browser_pack.py", "core/config.py", "api/browser_prefs.py",
    "screens/app_pack_screen.py", "screens/browser_pack_screen.py",
})
FIXED_PREFIXES = ("core/android_",)
MAX_FILE = 400_000
MAX_FILES = 600
KEEP_OLD = 2                            # older good versions kept on the phone (Go back)
CHECK_EVERY = 6 * 3600
THREADS = 6

_VERSION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]{0,39}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_PATH = re.compile(r"^(?:core|screens|services|api)(?:/[A-Za-z0-9_]+)+\.py$")

BASE_DIR = None                         # tests set a folder; None = next to the app's settings file
_LOCK = threading.RLock()
_ACTIVE = {"done": False, "version": "", "finder": None, "error": ""}


class PackError(Exception):
    pass


def flat(path):
    return path.replace("/", "__")


def dotted(path):
    return path[:-3].replace("/", ".")


def _browser_files():
    try:
        from core import browser_pack
        return frozenset(browser_pack.PACK_FILES)
    except Exception:
        return frozenset()


def path_ok(path, browser_files=None):
    """True when ``path`` may be part of the app pack."""
    if not isinstance(path, str) or not _PATH.match(path) or path.endswith("/__init__.py"):
        return False
    if path in FIXED or path.startswith(FIXED_PREFIXES):
        return False
    if browser_files is None:
        browser_files = _browser_files()
    return path not in browser_files


def _base():
    if BASE_DIR:
        return BASE_DIR
    from core.config import SETTINGS_STORE_FILE
    return os.path.join(os.path.dirname(SETTINGS_STORE_FILE) or ".", "app_pack")


def _pack_dir(version):
    return os.path.join(_base(), "packs", version)


# -- state kept on the phone ----------------------------------------------------------------------------------
def _default_state():
    return {"current": "", "previous": [], "blocked": [], "pending": "", "auto": True,
            "last_check": 0, "last_error": ""}


def load_state():
    st = _default_state()
    try:
        with open(os.path.join(_base(), "state.json"), encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            for key in ("current", "pending", "last_error"):
                if isinstance(raw.get(key), str):
                    st[key] = raw[key]
            for key in ("previous", "blocked"):
                if isinstance(raw.get(key), list):
                    st[key] = [v for v in raw[key] if isinstance(v, str) and _VERSION.match(v)]
            if isinstance(raw.get("auto"), bool):
                st["auto"] = raw["auto"]
            if isinstance(raw.get("last_check"), (int, float)):
                st["last_check"] = raw["last_check"]
    except Exception:
        pass
    if not _VERSION.match(st["current"] or "a"):
        st["current"] = ""
    return st


def save_state(st):
    try:
        os.makedirs(_base(), exist_ok=True)
        path = os.path.join(_base(), "state.json")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f)
        os.replace(tmp, path)
    except Exception:
        pass


def _block(st, version, why=""):
    if version and version not in st["blocked"]:
        st["blocked"].append(version)
        st["blocked"] = st["blocked"][-20:]
    if why:
        st["last_error"] = f"{version}: {why}"[:300]


def _prune(st):
    keep = {v for v in [st["current"]] + st["previous"] if v}
    root = os.path.join(_base(), "packs")
    try:
        for name in os.listdir(root):
            if name not in keep:
                shutil.rmtree(os.path.join(root, name), ignore_errors=True)
    except OSError:
        pass


# -- checking a pack ------------------------------------------------------------------------------------------
def check_manifest(m):
    """"" when the manifest is acceptable, else the reason."""
    if not isinstance(m, dict) or m.get("schema") != 1 or m.get("kind") != "app":
        return "Not an app pack manifest"
    version = m.get("version")
    if not isinstance(version, str) or not _VERSION.match(version):
        return "Bad version name"
    api = m.get("api")
    if not isinstance(api, int) or isinstance(api, bool) or api != APP_PACK_API:
        return f"Made for another app version (pack API {api}, this app {APP_PACK_API})"
    native = m.get("native_api", 1)
    if not isinstance(native, int) or isinstance(native, bool) or native > APP_NATIVE_API:
        return f"Needs a newer APK (native level {native}, this app {APP_NATIVE_API})"
    files = m.get("files")
    if not isinstance(files, dict) or not files or len(files) > MAX_FILES:
        return "The file list is empty or too long"
    browser = _browser_files()
    for path, meta in files.items():
        if not path_ok(path, browser):
            return f"Path not allowed: {str(path)[:80]}"
        if not isinstance(meta, dict) or not _HEX64.match(str(meta.get("sha256") or "")):
            return f"No checksum for {path}"
        size = meta.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0 or size > MAX_FILE:
            return f"Bad size for {path}"
    return ""


def _check_text(path, data, meta, parse):
    if len(data) > MAX_FILE or b"\x00" in data:
        return f"{path}: bad file"
    if len(data) != meta["size"] or hashlib.sha256(data).hexdigest() != meta["sha256"]:
        return f"{path}: checksum does not match"
    if parse:
        import ast
        try:
            ast.parse(data.decode("utf-8"), filename=path)
        except SyntaxError as e:
            return f"{path}: syntax error, line {e.lineno}"
        except (ValueError, UnicodeDecodeError):
            return f"{path}: not readable as Python"
    return ""


def validate(manifest, texts, parse_paths=None):
    """Static checks of downloaded files (no code runs): "" when fine, else the reason.
    ``parse_paths``: which files are also parsed (default: all)."""
    err = check_manifest(manifest)
    if err:
        return err
    for path, meta in manifest["files"].items():
        text = texts.get(path)
        if not isinstance(text, str):
            return f"{path} is missing"
        err = _check_text(path, text.encode("utf-8"), meta, parse_paths is None or path in parse_paths)
        if err:
            return err
    return ""


def _verify_dir(version):
    """Manifest of a pack kept on the phone, every file checked again (size + SHA-256; raises PackError)."""
    folder = _pack_dir(version)
    try:
        with open(os.path.join(folder, "manifest.json"), encoding="utf-8") as f:
            manifest = json.load(f)
    except (OSError, ValueError) as e:
        raise PackError(f"The saved copy cannot be read: {e}") from e
    if not isinstance(manifest, dict) or manifest.get("version") != version:
        raise PackError("The saved copy is of another version")
    err = check_manifest(manifest)
    if err:
        raise PackError(err)
    for path, meta in manifest["files"].items():
        try:
            with open(os.path.join(folder, flat(path)), "rb") as f:
                data = f.read()
        except OSError as e:
            raise PackError(f"{path}: {e}") from e
        err = _check_text(path, data, meta, False)
        if err:
            raise PackError(err)
    return manifest


# -- the import hook ------------------------------------------------------------------------------------------
class _Loader(importlib.machinery.SourceFileLoader):
    """Loads a pack file (compiled code is cached next to it). ``__file__`` stays the APK path of the module."""

    def __init__(self, fullname, path, shown):
        super().__init__(fullname, path)
        self._shown = shown

    def exec_module(self, module):
        if self._shown:
            module.__file__ = self._shown
        super().exec_module(module)


class _Finder:
    def __init__(self, folder, paths):
        self.folder = folder
        self.files = {dotted(p): os.path.join(folder, flat(p)) for p in paths}

    def find_spec(self, fullname, path=None, target=None):
        file = self.files.get(fullname)
        if not file:
            return None
        shown = None
        try:
            parent = sys.modules.get(fullname.rpartition(".")[0])
            built_in = importlib.machinery.PathFinder.find_spec(fullname, getattr(parent, "__path__", None))
            shown = built_in.origin if built_in is not None else None
        except Exception:
            shown = None
        return importlib.util.spec_from_file_location(fullname, file, loader=_Loader(fullname, file, shown))


def _install(version, manifest):
    finder = _Finder(_pack_dir(version), list(manifest["files"]))
    sys.meta_path.insert(0, finder)
    _ACTIVE["finder"] = finder
    _ACTIVE["version"] = version


def _uninstall():
    """Takes the hook out and forgets every module that came from the pack (they are loaded again, from the APK)."""
    finder = _ACTIVE["finder"]
    if finder is not None:
        try:
            sys.meta_path.remove(finder)
        except ValueError:
            pass
    for name, mod in list(sys.modules.items()):
        spec = getattr(mod, "__spec__", None)
        if isinstance(getattr(spec, "loader", None), _Loader):
            sys.modules.pop(name, None)
            parent, _, leaf = name.rpartition(".")
            pkg = sys.modules.get(parent)
            if pkg is not None and getattr(pkg, leaf, None) is mod:
                try:
                    delattr(pkg, leaf)      # "from core import x" must not return the dropped module
                except AttributeError:
                    pass
    importlib.invalidate_caches()
    _ACTIVE["finder"] = None
    _ACTIVE["version"] = ""


# -- start-up -------------------------------------------------------------------------------------------------
def activate_early():
    """First lines of main.py, before any app module is imported. Never raises. Returns ``status()``."""
    with _LOCK:
        if _ACTIVE["done"]:
            return status()
        try:
            _activate()
        except BaseException as e:      # whatever happens the app must still start (built-in code)
            try:
                _uninstall()
            except BaseException:
                pass
            _ACTIVE["error"] = f"{e.__class__.__name__}: {e}"[:300]
        _ACTIVE["done"] = True
        return status()


def _activate():
    st = load_state()
    _ACTIVE["error"] = ""
    if st["pending"]:
        # the last start tried this version and never got to confirm()
        _block(st, st["pending"], "the app did not start with it")
        if st["current"] == st["pending"]:
            st["current"] = ""
        st["previous"] = [v for v in st["previous"] if v != st["pending"]]
        st["pending"] = ""
    candidates = [v for v in [st["current"]] + st["previous"] if v and v not in st["blocked"]]
    chosen = ""
    for version in candidates:
        try:
            manifest = _verify_dir(version)
            _install(version, manifest)
            chosen = version
            break
        except BaseException as e:
            _block(st, version, str(e) or e.__class__.__name__)
    if chosen:
        st["previous"] = [v for v in candidates if v != chosen and v not in st["blocked"]][:KEEP_OLD]
        st["current"] = chosen
        st["pending"] = chosen
    else:
        st["current"] = ""
        st["previous"] = []
    save_state(st)
    _prune(st)


def fall_back_early(reason=""):
    """Importing the app with the pack failed (main.py calls this): block that version, drop the pack's modules
    and use the previous good version (or the built-in code). False when the built-in code was already running."""
    with _LOCK:
        version = _ACTIVE["version"]
        if not version:
            return False
        st = load_state()
        _block(st, version, (reason or "the app failed to start")[:200])
        if st["current"] == version:
            st["current"] = ""
        st["previous"] = [v for v in st["previous"] if v != version]
        st["pending"] = ""
        save_state(st)
        _uninstall()
        _ACTIVE["done"] = False
    activate_early()
    return True


def confirm():
    """The app ran fine for a few seconds with this code: clears the pending mark."""
    with _LOCK:
        st = load_state()
        if st["pending"]:
            st["pending"] = ""
            save_state(st)


# -- choices of the user --------------------------------------------------------------------------------------
def set_auto(on):
    with _LOCK:
        st = load_state()
        st["auto"] = bool(on)
        save_state(st)


def go_back():
    """The previous good version becomes the current one (used at the next start). False when there is none."""
    with _LOCK:
        st = load_state()
        older = [v for v in st["previous"] if v not in st["blocked"]]
        if not older:
            return False
        _block(st, st["current"])
        st["current"] = older[0]
        st["previous"] = older[1:]
        st["pending"] = ""
        save_state(st)
        return True


def use_builtin():
    """Back to the code inside the APK (at the next start). The online version in use is blocked so the
    automatic check does not bring it back (Check for update does, on purpose)."""
    with _LOCK:
        st = load_state()
        _block(st, st["current"])
        st["current"] = ""
        st["previous"] = []
        st["pending"] = ""
        save_state(st)


def status():
    st = load_state()
    return {"source": "pack" if _ACTIVE["version"] else "builtin", "version": _ACTIVE["version"],
            "current": st["current"], "previous": list(st["previous"]), "blocked": list(st["blocked"]),
            "auto": st["auto"], "last_check": st["last_check"],
            "last_error": st["last_error"] or _ACTIVE["error"],
            "waiting": st["current"] != _ACTIVE["version"]}


# -- downloading ----------------------------------------------------------------------------------------------
def _fetch(rel):
    from api.github.remote_config import CONFIG_BRANCH
    from core import plugin_loader
    return plugin_loader._fetch_remote(f"{REMOTE_FOLDER}/{rel}", CONFIG_BRANCH)


def _is_missing(e):
    return getattr(getattr(e, "response", None), "status_code", None) == 404


def _read_old(cur):
    """{path: (sha256, file)} of the pack in use, so unchanged files are not downloaded again."""
    out = {}
    try:
        folder = _pack_dir(cur)
        with open(os.path.join(folder, "manifest.json"), encoding="utf-8") as f:
            old = json.load(f)
        for path, meta in old["files"].items():
            out[path] = (meta["sha256"], os.path.join(folder, flat(path)))
    except Exception:
        return {}
    return out


def check_update(force=False):
    """Network step (background thread). Downloads the files that changed, checks the pack and saves it as the
    current one (it is used from the next start). Returns {"result": "none" | "same" | "blocked" | "refused" |
    "new" | "error", "version": str, "message": str, "changed": int}."""
    def done(result, version="", message="", changed=0):
        with _LOCK:
            st = load_state()
            st["last_check"] = time.time()
            if result in ("refused", "error"):
                st["last_error"] = (f"{version}: " if version else "") + message[:250]
            elif result in ("new", "same"):
                st["last_error"] = ""
            save_state(st)
        return {"result": result, "version": version, "message": message, "changed": changed}

    try:
        try:
            manifest = json.loads(_fetch("manifest.json"))
        except Exception as e:
            if _is_missing(e):
                return done("none", message="No online app version is published yet")
            raise
        err = check_manifest(manifest)
        version = manifest.get("version") if isinstance(manifest, dict) else ""
        if err:
            return done("refused", version if isinstance(version, str) else "", err)
        with _LOCK:
            st = load_state()
        if version == st["current"]:
            return done("same", version, "Already up to date")
        if version in st["blocked"] and not force:
            return done("blocked", version, "This version was blocked earlier")

        old = _read_old(st["current"]) if st["current"] else {}
        texts, need = {}, []
        for path, meta in manifest["files"].items():
            got = old.get(path)
            if got and got[0] == meta["sha256"]:
                try:
                    with open(got[1], encoding="utf-8", newline="") as f:
                        texts[path] = f.read()
                    continue
                except OSError:
                    pass
            need.append(path)
        if need:
            with ThreadPoolExecutor(max_workers=THREADS) as pool:
                for path, text in zip(need, pool.map(lambda p: _fetch(flat(p)), need)):
                    texts[path] = text
        err = validate(manifest, texts, parse_paths=set(need))
        if err:
            return done("refused", version, err)

        folder = _pack_dir(version)
        tmp = folder + ".tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp, exist_ok=True)
        for path, text in texts.items():
            with open(os.path.join(tmp, flat(path)), "w", encoding="utf-8", newline="") as f:
                f.write(text)
        with open(os.path.join(tmp, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f)
        shutil.rmtree(folder, ignore_errors=True)
        os.replace(tmp, folder)
        with _LOCK:
            st = load_state()
            if st["current"] and st["current"] != version:
                st["previous"] = [st["current"]] + [v for v in st["previous"] if v != st["current"]]
            st["previous"] = [v for v in st["previous"] if v != version][:KEEP_OLD]
            st["blocked"] = [v for v in st["blocked"] if v != version]
            st["current"] = version
            st["pending"] = ""
            save_state(st)
            _prune(st)
        return done("new", version, "New version downloaded", len(need))
    except Exception as e:
        text = str(e).strip().splitlines()[0][:120] if str(e).strip() else e.__class__.__name__
        return done("error", message=text)


def start_background_check():
    """The silent check after the app has started (at most every CHECK_EVERY seconds, only when switched on)."""
    st = load_state()
    if not st["auto"] or time.time() - st["last_check"] < CHECK_EVERY:
        return False

    def run():
        try:
            check_update()
        except Exception:
            traceback.print_exc()

    threading.Thread(target=run, daemon=True).start()
    return True


# -- restart --------------------------------------------------------------------------------------------------
def restart_app():
    """Android: closes the app and asks the system to open it again. False when that is not possible here
    (the user closes and opens it by hand)."""
    try:
        mod = sys.modules.get("services.browser_service")
        if mod is not None:
            mod.state().flush()         # tabs, history and bookmarks are written before the process ends
    except Exception:
        pass
    try:
        from core import app_restart        # a pack module: tuned without a new APK
        if app_restart.restart():
            return True
    except Exception:
        pass
    try:
        from jnius import autoclass
        activity = autoclass("org.kivy.android.PythonActivity").mActivity
        intent_cls = autoclass("android.content.Intent")
        pending_cls = autoclass("android.app.PendingIntent")
        intent = activity.getPackageManager().getLaunchIntentForPackage(activity.getPackageName())
        intent.addFlags(intent_cls.FLAG_ACTIVITY_NEW_TASK | intent_cls.FLAG_ACTIVITY_CLEAR_TASK)
        pending = pending_cls.getActivity(activity, 0, intent,
                                          pending_cls.FLAG_IMMUTABLE | pending_cls.FLAG_CANCEL_CURRENT)
        alarm = activity.getSystemService(autoclass("android.content.Context").ALARM_SERVICE)
        alarm.set(0, autoclass("java.lang.System").currentTimeMillis() + 500, pending)
        process = autoclass("android.os.Process")
        process.killProcess(process.myPid())
        return True
    except Exception:
        return False
