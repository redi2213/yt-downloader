"""Lab: Video namer. Folder of videos -> oshash first (fast: size + first/last 64KB, like Stash) -> StashDB; only files
not found by oshash get the Stash-style perceptual hash (5x5 sprite, DCT phash) and a second StashDB
lookup -> list "old name -> new name" that you confirm. Optional second source: the title inside the file
metadata (shown in its own section at the end of Review, default Skip).
Optional second source (default No): ThePornDB hash lookup for files StashDB did not find (own section, tagged [ThePornDB], default Skip).
Optional last resort (default No): text search in StashDB by the cleaned file name for files still not found
(own section at the very end of Review, tagged [text search], default Skip).
Also: optional subfolders, duplicate detection (same oshash or near phash), Move not-found / Move duplicates buttons, Undo.
Confirmed files are renamed AND moved into a "rename" sub-folder of the scanned folder. After Apply, files that
are not found are moved to "not-found" automatically (errors stay, duplicates only move with their button).
Custom preset: pick up to 8 parts (studio, parent studio, date, year, title, performers, tags, quality, duration) in any order + a separator.
Quality (1080p, 4K...) and duration come from the file itself (ffmpeg); tags (max 3) and parent studio come from StashDB.
Full log (Save log to repo -> config/lab-logs/video-namer-latest.txt) for debugging. Settings screen holds all options (scan mode, name preset, speed, sources, API keys); the main screen only has folder + Scan.
All texts are English on purpose (Termux breaks Persian).
Needs an arm64 static ffmpeg at Download/ffmpeg (run via linker64 from a private copy)."""
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import traceback
import hashlib
import time
import difflib
from concurrent.futures import ThreadPoolExecutor

EXTS = (".mp4", ".mkv", ".avi", ".mov", ".webm", ".ts", ".m4v", ".wmv", ".flv", ".mpg", ".mpeg")
DEFAULT_TEMPLATE = "{performers} - {title} ({date})"
STASH_URL = "https://stashdb.org/graphql"
TPDB_URL = "https://api.theporndb.net/scenes"
TPDB_PAUSE = 0.5
DEFAULT_FOLDER = "/storage/emulated/0/Download"
OUT_DIR = "rename"
NF_DIR = "not-found"
DUP_DIR = "duplicates"
SKIP_DIRS = (OUT_DIR, DUP_DIR)  # not-found is scanned again (retry); rename/duplicates are done
DUP_DISTANCE = 2
TEXT_PAUSE = 0.7
TEXT_PER_PAGE = 8
TEXT_MIN_SCORE = 0.45
DEFAULT_WORKERS = 3
MAX_WORKERS = 6
PRESETS = [
    ("Performers - Title (Date)", "{performers} - {title} ({date})"),
    ("Studio - Performers - Title", "{studio} - {performers} - {title}"),
    ("Studio - Title (Year)", "{studio} - {title} ({year})"),
    ("Date - Studio - Title", "{date} - {studio} - {title}"),
    ("Performers - Title", "{performers} - {title}"),
    ("Title only", "{title}"),
    ("Studio - Title [Quality]", "{studio} - {title} [{quality}]"),
    ("Performers - Title (Date) [Quality]", "{performers} - {title} ({date}) [{quality}]"),
    ("Custom (parts below)", "custom"),
]
FIELDS = ("studio", "parent_studio", "date", "year", "title", "performers", "tags", "quality", "duration")
SLOT_COUNT = 8
TAGS_MAX = 3
SLOT_OPTS = [("(none)", "none"), ("Studio", "studio"), ("Parent studio", "parent_studio"), ("Date", "date"),
             ("Year", "year"), ("Title", "title"), ("Performers", "performers"), ("Tags (max %d)" % TAGS_MAX, "tags"),
             ("Quality (1080p, 4K...)", "quality"), ("Duration", "duration")]
DEFAULT_SLOTS = ["performers", "title", "date", "none", "none", "none", "none", "none"]
SEPARATORS = [("Space - Space ( - )", " - "), ("Space", " "), ("Underscore (_)", "_"), ("Dot (.)", "."),
              ("Dash (-)", "-"), ("Comma + space (, )", ", ")]
DEFAULT_SEP = " - "
MODES = [
    ("Auto: StashDB hash, then file tags (default)", "auto"),
    ("StashDB hash only (fast, safest)", "hash"),
    ("ThePornDB only (hash)", "tpdb"),
    ("StashDB + ThePornDB (hash)", "hash_tpdb"),
    ("File name search only (no hashing)", "name"),
    ("Everything (slowest)", "all"),
]
DEFAULT_MODE = "auto"
MODE_HELP = ("Auto: StashDB by hash, then the title tag inside the file.\n"
             "StashDB only: StashDB by hash, nothing else.\n"
             "ThePornDB only: ThePornDB by hash; StashDB is not asked (needs only the ThePornDB key).\n"
             "StashDB + ThePornDB: ThePornDB also gets the files StashDB missed.\n"
             "File name only: no hashing and no ffmpeg; searches StashDB by the cleaned file name (less certain).\n"
             "Everything: hash, ThePornDB, file tags, then name search.")
DEFAULT_VALUES = {"mode": DEFAULT_MODE, "preset": PRESETS[0][1], "slots": DEFAULT_SLOTS, "sep": DEFAULT_SEP,
                  "workers": DEFAULT_WORKERS, "recursive": False, "dry_run": False, "log_mask": False}
PROFILE_KEYS = ("mode", "preset", "slots", "sep", "workers", "recursive")
BUILTIN_PROFILES = {
    "Fast (hash only)": {"mode": "hash", "workers": 4},
    "Thorough (everything)": {"mode": "all", "workers": 3},
    "Names only (no hashing)": {"mode": "name"},
    "ThePornDB only": {"mode": "tpdb"},
}
LOG_MAX = 4000
LOG_BYTES = 400000
_L = []
_S = {"items": [], "dry": False, "stats": None, "rows": [], "runner": None}


def _log(msg):
    """One line in the in-memory log (kept until the next scan; Save log to repo writes it to config/lab-logs)."""
    _L.append("%s %s" % (time.strftime("%H:%M:%S"), msg))
    if len(_L) > LOG_MAX:
        del _L[:len(_L) - LOG_MAX]


def _nm(host, name):
    """File name for the log: real, or a short hash when 'Mask file names in the log' is on."""
    if not name:
        return ""
    try:
        if not host.store.get("log_mask", False):
            return name
    except Exception:
        return name
    return "#%s%s" % (hashlib.sha1(name.encode("utf-8", "ignore")).hexdigest()[:8], os.path.splitext(name)[1])


def _errtxt(host, e):
    try:
        if host.store.get("log_mask", False):
            return type(e).__name__
    except Exception:
        pass
    return str(e)[:150]


def _fmt_secs(sec):
    sec = int(sec or 0)
    return "%dm %02ds" % (sec // 60, sec % 60)


def _fmt_len(sec):
    try:
        sec = int(round(float(sec)))
    except Exception:
        return "?"
    h, r = divmod(sec, 3600)
    m, sc = divmod(r, 60)
    return "%d:%02d:%02d" % (h, m, sc) if h else "%d:%02d" % (m, sc)


def _dur_diff(dur_file, dur_scene):
    """(file - scene) / scene, or None when a length is unknown. Negative = the file is shorter than the scene."""
    try:
        a, b = float(dur_file), float(dur_scene)
        if a > 0 and b > 0:
            return (a - b) / b
    except Exception:
        pass
    return None


def _verdict(how, score, diff):
    """Excellent / Good / Close / Weak for a found file. Hash matches are Excellent; for name matches the title score
    and the length difference decide. A very different length (clip or part) caps a name match at Close."""
    if how == "hash":
        return "Excellent"
    d = abs(diff) if diff is not None else None
    s = score or 0.0
    if s >= 0.7 and (d is None or d <= 0.1):
        v = "Excellent"
    elif s >= 0.7 or (d is not None and d <= 0.1 and s >= 0.55):
        v = "Good"
    elif s >= 0.55:
        v = "Close"
    else:
        v = "Weak"
    if d is not None and d > 0.3 and v in ("Excellent", "Good"):
        v = "Close"
    return v


def _match_info(how, score, dur_file, dur_scene):
    parts = []
    if score is not None:
        parts.append("match %d%%" % int(round(score * 100)))
    elif how == "hash":
        parts.append("hash match")
    diff = _dur_diff(dur_file, dur_scene)
    if diff is not None:
        parts.append("file %s | scene %s (%+d%%)" % (_fmt_len(dur_file), _fmt_len(dur_scene), int(round(diff * 100))))
    elif dur_scene:
        parts.append("scene %s" % _fmt_len(dur_scene))
    return " | ".join(parts)


def _all_profiles(host):
    d = dict(BUILTIN_PROFILES)
    d.update(host.store.get("profiles", {}) or {})
    return d


def _apply_values(host, vals, keys):
    for k in keys:
        host.store.set(k, vals.get(k, DEFAULT_VALUES[k]))


def _log_text(host):
    st = host.store
    ff = os.path.join(DEFAULT_FOLDER, "ffmpeg")
    head = [
        "Video namer full log",
        "saved (UTC): %s" % time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
        "python: %s | platform: %s" % (sys.version.split()[0], sys.platform),
        "ffmpeg at %s: %s" % (ff, "yes" if os.path.exists(ff) else "NO"),
        "keys: stashdb=%s thepornDB=%s" % ("set" if (st.get("stash_key", "") or "").strip() else "missing",
                                           "set" if (st.get("tpdb_key", "") or "").strip() else "missing"),
        "settings: " + json.dumps({k: st.get(k, DEFAULT_VALUES[k]) for k in DEFAULT_VALUES}, ensure_ascii=False),
        "file names masked: %s" % ("yes" if st.get("log_mask", False) else "no"),
        "---- events ----",
    ]
    text = "\n".join(head + _L) + "\n"
    return text[-LOG_BYTES:]


def _save_log(host):
    if not _L:
        host.set_status("The log is empty: run a scan first")
        return
    text = _log_text(host).encode("utf-8")
    host.set_status("Saving log...")

    def work():
        from api.github import repo_files
        name = "video-namer-%s.txt" % time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        repo_files.replace_file("config", "lab-logs/" + name, text, "video namer log: " + name)
        repo_files.replace_file("config", "lab-logs/video-namer-latest.txt", text, "video namer log (latest)")
        return name

    def done(res, err):
        if err is not None:
            host.set_status("Could not save the log: %s" % str(err)[:80])
            return
        host.set_status("Log saved: config/lab-logs/%s (and video-namer-latest.txt)" % res)

    host.background(work, done=done)


def _mode_flags(host, mode):
    """Scan mode -> which sources run."""
    def f(stash=True, hash_on=True, meta=False, tpdb=False, text=False):
        return {"stash_on": stash, "hash_on": hash_on, "use_meta": meta, "use_tpdb": tpdb, "use_text": text}
    if mode == "hash":
        return f()
    if mode == "tpdb":
        return f(stash=False, tpdb=True)
    if mode == "hash_tpdb":
        return f(tpdb=True)
    if mode == "name":
        return f(hash_on=False, text=True)
    if mode == "all":
        return f(meta=True, tpdb=True, text=True)
    return f(meta=True)


def _label(options, value, default=""):
    for text, v in options:
        if v == value:
            return text
    return default


def _template(host):
    """Name template from the saved settings, or None when Custom has no parts."""
    preset = host.store.get("preset", PRESETS[0][1])
    if preset not in [v for _, v in PRESETS]:
        preset = PRESETS[0][1]
    if preset == "custom":
        fields = _pick_fields(host.store.get("slots") or DEFAULT_SLOTS)
        if not fields:
            return None
        sep = host.store.get("sep", DEFAULT_SEP)
        if sep not in [v for _, v in SEPARATORS]:
            sep = DEFAULT_SEP
        return {"fields": fields, "sep": sep}
    return preset


def _summary(host):
    mode = host.store.get("mode", DEFAULT_MODE)
    if mode not in [v for _, v in MODES]:
        mode = DEFAULT_MODE
    preset = host.store.get("preset", PRESETS[0][1])
    s = "Mode: %s\nName: %s\nSpeed: %s | Subfolders: %s" % (
        _label(MODES, mode), _label(PRESETS, preset, PRESETS[0][0]),
        host.store.get("workers", DEFAULT_WORKERS) or DEFAULT_WORKERS,
        "yes" if host.store.get("recursive", False) else "no")
    if host.store.get("dry_run", False):
        s += "\nDRY RUN is ON (nothing will be renamed or moved)"
    return s


# ---------------------------------------------------------------- UI
def build(host):
    host.title("Video namer")
    host.text("Reads every video in a folder, finds it in StashDB (and optionally ThePornDB / file name) and shows "
              "old -> new names. Nothing is renamed until you confirm; confirmed files are moved to a '%s' "
              "sub-folder. Not found files go to '%s' after Apply." % (OUT_DIR, NF_DIR))

    folder = host.input("Folder path")
    _fill(folder, host.store.get("folder", DEFAULT_FOLDER))

    def _save_folder():
        host.store.set("folder", (folder.text or "").strip())

    def choose():
        _save_folder()
        host.show(browse, (folder.text or "").strip() or DEFAULT_FOLDER)

    host.button("Choose folder", choose)
    host.text(_summary(host))
    host.status()

    def open_settings():
        _save_folder()
        host.show(settings)

    def go():
        f = (folder.text or "").strip()
        if not os.path.isdir(f):
            host.set_status("Folder not found")
            return
        k = (host.store.get("stash_key", "") or "").strip()
        fl = _mode_flags(host, host.store.get("mode", DEFAULT_MODE))
        if not k and (fl["stash_on"] or fl["use_text"]):
            host.set_status("Set the StashDB API key in Settings")
            open_settings()
            return
        mode = host.store.get("mode", DEFAULT_MODE)
        tk = (host.store.get("tpdb_key", "") or "").strip()
        if fl["use_tpdb"] and not tk:
            host.set_status("Set the ThePornDB API key in Settings")
            open_settings()
            return
        t = _template(host)
        if t is None:
            host.set_status("Custom name: choose at least one part in Settings")
            open_settings()
            return
        _save_folder()
        n = int(host.store.get("workers", DEFAULT_WORKERS) or DEFAULT_WORKERS)
        recursive = bool(host.store.get("recursive", False))
        dry = bool(host.store.get("dry_run", False))
        del _L[:]
        _log("=== scan started ===")
        _log("folder=%s mode=%s flags=%s template=%s workers=%s recursive=%s dry_run=%s"
             % (_nm(host, f), mode, fl, t, n, recursive, dry))
        t0 = time.time()
        host.set_status("Starting...")

        def work():
            return _scan(host, f, k, t, n, recursive, fl["use_meta"], fl["use_text"],
                         tk if fl["use_tpdb"] else None, fl["hash_on"], fl["stash_on"])

        def done(result, error):
            if error:
                try:
                    tb = "".join(traceback.format_exception(type(error), error, error.__traceback__))
                except Exception:
                    tb = str(error)
                _log("scan FAILED: %s" % tb[-1500:])
                host.set_status("Failed: %s" % str(error)[:200])
                return
            _S["items"] = result
            _S["dry"] = dry
            _S["stats"] = {"seconds": time.time() - t0, "mode": _label(MODES, mode)}
            host.set_status("Done: %d video(s)" % len(result))
            host.show(review)

        host.background(work, done=done)

    host.button("Scan folder", go)
    host.row([("Settings", open_settings), ("Save log to repo", lambda: _save_log(host))])
    last = host.store.get("undo") or {}
    if last.get("moves"):
        host.button("Undo last batch (%d file(s))" % len(last["moves"]), lambda: _undo(host))
    host.back_button("Back")


def settings(host, change_key=False, change_tpdb=False):
    host.title("Settings")
    host.status()

    host.text("Profiles (saved sets of the options below):")
    profs = _all_profiles(host)
    names = list(BUILTIN_PROFILES) + sorted(n for n in profs if n not in BUILTIN_PROFILES)
    prof = host.dropdown([(n, n) for n in names], default=names[0], title="Profile")
    pname = host.input("New profile name")

    host.text("Scan mode:")
    stored_mode = host.store.get("mode", DEFAULT_MODE)
    if stored_mode not in [v for _, v in MODES]:
        stored_mode = DEFAULT_MODE
    mode = host.dropdown(MODES, default=stored_mode, title="Scan mode")
    host.text(MODE_HELP)

    host.text("Name preset:")
    stored_preset = host.store.get("preset", PRESETS[0][1])
    if stored_preset not in [v for _, v in PRESETS]:
        stored_preset = PRESETS[0][1]
    preset = host.dropdown(PRESETS, default=stored_preset, title="Name preset")
    host.text("Custom preset only: choose the parts in the order you want, then the separator. "
              "Parts left on (none) are skipped.")
    saved_slots = host.store.get("slots") or DEFAULT_SLOTS
    slots = []
    for i in range(SLOT_COUNT):
        d = saved_slots[i] if i < len(saved_slots) else "none"
        slots.append(host.dropdown(SLOT_OPTS, default=d if d in FIELDS else "none", title="Part %d" % (i + 1)))
    saved_sep = host.store.get("sep", DEFAULT_SEP)
    if saved_sep not in [v for _, v in SEPARATORS]:
        saved_sep = DEFAULT_SEP
    sep = host.dropdown(SEPARATORS, default=saved_sep, title="Separator")

    host.text("Speed (parallel videos; lower it if the phone gets hot):")
    wk = host.choice([(str(n), n) for n in range(1, MAX_WORKERS + 1)],
                     default=int(host.store.get("workers", DEFAULT_WORKERS) or DEFAULT_WORKERS))
    host.text("Include subfolders:")
    rec = host.choice([("No", False), ("Yes", True)], default=bool(host.store.get("recursive", False)))

    host.text("Options:\nDry run (Apply and Move buttons change nothing, they only report):")
    dry_opt = host.choice([("No", False), ("Yes", True)], default=bool(host.store.get("dry_run", False)))
    host.text("Mask file names in the saved log (short hash; the repo may be public):")
    mask_opt = host.choice([("No", False), ("Yes", True)], default=bool(host.store.get("log_mask", False)))

    host.text("API keys:")
    saved_key = (host.store.get("stash_key", "") or "").strip()
    key = None
    if saved_key and not change_key:
        host.text("StashDB API key: saved (****%s)" % saved_key[-4:])
        host.button("Change StashDB key", lambda: (_save_form(), host.replace(settings, True, change_tpdb)))
    else:
        key = host.input("StashDB API key")
    saved_tpdb = (host.store.get("tpdb_key", "") or "").strip()
    tkey = None
    if saved_tpdb and not change_tpdb:
        host.text("ThePornDB API key: saved (****%s)" % saved_tpdb[-4:])
        host.button("Change ThePornDB key", lambda: (_save_form(), host.replace(settings, change_key, True)))
    else:
        tkey = host.input("ThePornDB API key (for ThePornDB modes)")

    def _save_keys():
        if key is not None and (key.text or "").strip():
            host.store.set("stash_key", key.text.strip())
        if tkey is not None and (tkey.text or "").strip():
            host.store.set("tpdb_key", tkey.text.strip())

    def _save_form():
        host.store.set("mode", mode.value)
        host.store.set("preset", preset.value)
        host.store.set("slots", [s.value for s in slots])
        host.store.set("sep", sep.value)
        host.store.set("workers", wk.value)
        host.store.set("recursive", bool(rec.value))
        host.store.set("dry_run", bool(dry_opt.value))
        host.store.set("log_mask", bool(mask_opt.value))
        _save_keys()

    def load_prof():
        p = _all_profiles(host).get(prof.value)
        if not p:
            return
        _save_keys()
        vals = dict(DEFAULT_VALUES)
        vals.update({k: v for k, v in p.items() if k in PROFILE_KEYS})
        _apply_values(host, vals, PROFILE_KEYS)
        host.replace(settings, change_key, change_tpdb)

    def save_prof():
        name = (pname.text or "").strip()[:40]
        if not name:
            host.set_status("Type a profile name first")
            return
        if name in BUILTIN_PROFILES:
            host.set_status("That name is built-in, choose another")
            return
        _save_form()
        saved = dict(host.store.get("profiles", {}) or {})
        saved[name] = {k: host.store.get(k, DEFAULT_VALUES[k]) for k in PROFILE_KEYS}
        host.store.set("profiles", saved)
        host.replace(settings, change_key, change_tpdb)

    def del_prof():
        if prof.value in BUILTIN_PROFILES:
            host.set_status("Built-in profiles cannot be deleted")
            return
        saved = dict(host.store.get("profiles", {}) or {})
        saved.pop(prof.value, None)
        host.store.set("profiles", saved)
        _save_keys()
        host.replace(settings, change_key, change_tpdb)

    def reset():
        _save_keys()
        _apply_values(host, DEFAULT_VALUES, list(DEFAULT_VALUES))
        host.replace(settings, change_key, change_tpdb)

    host.row([("Load profile", load_prof), ("Delete profile", del_prof)])
    host.button("Save current settings as profile", save_prof)
    host.button("Save", lambda: (_save_form(), host.back()))
    host.button("Reset to defaults", reset)
    host.back_button("Back")


def _pick_fields(values):
    """Chosen parts in order, without (none) and without repeats."""
    out = []
    for v in values:
        if v in FIELDS and v not in out:
            out.append(v)
    return out


def browse(host, path):
    if not os.path.isdir(path):
        path = DEFAULT_FOLDER
    names, vids, err = [], 0, ""
    try:
        entries = os.listdir(path)
        names = sorted((n for n in entries if not n.startswith(".") and os.path.isdir(os.path.join(path, n))),
                       key=str.lower)
        vids = sum(1 for n in entries if n.lower().endswith(EXTS))
    except Exception as e:
        err = "\ncannot list: %s" % str(e)[:80]
    host.title("Choose folder")
    host.text("%s\n%d video(s) here%s" % (path, vids, err))

    def use():
        host.store.set("folder", path)
        host.back()

    host.button("Use this folder", use)
    parent = os.path.dirname(path.rstrip("/")) or "/"
    host.row([("Up", lambda: host.replace(browse, parent)),
              ("Internal", lambda: host.replace(browse, "/storage/emulated/0")),
              ("SD / other", lambda: host.replace(browse, "/storage"))])
    for n in names[:150]:
        host.button(n, lambda p=os.path.join(path, n): host.replace(browse, p), height=44)
    if len(names) > 150:
        host.text("... %d more folders not shown" % (len(names) - 150))
    host.back_button("Back")


def _is_meta(it):
    return bool(it.get("new")) and it.get("src") == "metadata"


def _is_text(it):
    return bool(it.get("new")) and it.get("src") == "text search"


def _is_tpdb(it):
    return bool(it.get("new")) and it.get("src") == "ThePornDB"


def _is_weak(it):
    return _is_meta(it) or _is_text(it) or _is_tpdb(it)


def review(host):
    items = _S["items"]
    stash = [i for i in items if i.get("new") and not _is_weak(i)]
    tpdbs = [i for i in items if _is_tpdb(i)]
    metas = [i for i in items if _is_meta(i)]
    texts = [i for i in items if _is_text(i)]
    rest = [i for i in items if not i.get("new")]
    dups = [i for i in items if i.get("dup_of")]
    st = _S.get("stats") or {}
    tot = len(items) or 1
    err_n = sum(1 for i in rest if i.get("error"))
    nf_n = len(rest) - err_n
    host.title("Review - %d video(s)%s" % (len(items), " - DRY RUN" if _S.get("dry") else ""))
    host.text("Mode: %s | scanned in %s\nStashDB %d (%d%%) | ThePornDB %d | metadata %d | text search %d\n"
              "Not found %d (%d%%) | errors %d | duplicates %d%s"
              % (st.get("mode", "?"), _fmt_secs(st.get("seconds", 0)), len(stash), 100 * len(stash) // tot,
                 len(tpdbs), len(metas), len(texts), nf_n, 100 * nf_n // tot, err_n, len(dups),
                 "\nDRY RUN: Apply and Move buttons only report, nothing changes." if _S.get("dry") else ""))
    host.text("Choose Skip for any you do not want. Applied files are renamed and moved to the '%s' folder; "
              "after Apply, not found files are moved to '%s' by themselves (files with an error stay). "
              "Duplicates only move when you press Move duplicates." % (OUT_DIR, NF_DIR))
    rows = []

    def show_row(it):
        rel = it.get("rel") or it["old"]
        dup = "\n[duplicate of %s]" % it["dup_of"] if it.get("dup_of") else ""
        if it.get("new"):
            tag = it.get("src") or ""
            if it.get("verdict"):
                tag += " - " + it["verdict"].upper()
            same = "  (same name, will only be moved)" if it["new"] == it["old"] else ""
            match = "\n   %s" % it["info"] if it.get("info") else ""
            host.text("[%s] %s\n-> %s%s%s%s" % (tag, rel, it["new"], match, same, dup))
            good = it.get("src") == "StashDB" or it.get("verdict") in ("Excellent", "Good")
            rows.append((it, host.choice(["Rename", "Skip"], default="Rename" if good else "Skip")))
        elif it.get("error"):
            host.text("ERROR (unchanged): %s\n%s%s" % (rel, it["error"], dup))
        else:
            host.text("NOT FOUND: %s%s%s" % (rel, ("\n   " + it["closest"]) if it.get("closest") else "", dup))

    for it in stash:
        show_row(it)
    for it in rest:
        show_row(it)
    if tpdbs:
        host.text("---- ThePornDB suggestions (not in StashDB) ----\n"
                  "Second source (file hash or name). Each shows a verdict: EXCELLENT / GOOD default Rename, "
                  "CLOSE / WEAK default Skip (check match %, and file vs scene length). "
                  "A ThePornDB file left on Skip counts as not found.")
        for it in tpdbs:
            show_row(it)
    if metas:
        host.text("---- Metadata suggestions (not in StashDB) ----\n"
                  "Names from the title tag inside the file. Default Skip: check them first. "
                  "A metadata file left on Skip counts as not found.")
        for it in metas:
            show_row(it)
    if texts:
        host.text("---- Text search suggestions (guessed from the file name) ----\n"
                  "Least certain source: check each verdict (EXCELLENT / GOOD default Rename, others Skip). "
                  "A text-search file left on Skip counts as not found.")
        for it in texts:
            show_row(it)
    _S["rows"] = rows
    host.status()

    def skipped_meta():
        return {id(it) for it, ch in rows if _is_weak(it) and ch.value != "Rename"}

    def apply_all():
        todo = [it for it, ch in rows if ch.value == "Rename" and it.get("new")]
        skip_meta = skipped_meta()
        if _S.get("dry"):
            nf_n2 = sum(1 for it in items if _auto_nf(it, skip_meta))
            for it in todo:
                _log("DRY RUN would rename: %s -> %s" % (_nm(host, it["old"]), _nm(host, it["new"])))
            _log("DRY RUN apply: would rename %d, move %d to '%s'" % (len(todo), nf_n2, NF_DIR))
            host.set_status("DRY RUN: would rename %d, move %d to '%s' (nothing changed)" % (len(todo), nf_n2, NF_DIR))
            return
        moves, errs = [], []
        for it in todo:
            try:
                src = it["path"]
                dst = _rename(it)
                moves.append([src, dst])
                it["old"] = os.path.basename(dst)
                it["rel"] = it["old"]
                it["new"] = None
            except Exception as e:
                errs.append("%s: %s" % (it["old"], str(e)[:80]))
                _log("apply error: %s: %s" % (_nm(host, it["old"]), _errtxt(host, e)))
        renamed = len(moves)
        nf = 0
        for it in items:
            if not _auto_nf(it, skip_meta):
                continue
            try:
                src = it["path"]
                dst = _move_unique(it, NF_DIR)
                moves.append([src, dst])
                nf += 1
            except Exception as e:
                errs.append("%s: %s" % (it["old"], str(e)[:80]))
                _log("apply error: %s: %s" % (_nm(host, it["old"]), _errtxt(host, e)))
        _log_batch(host, moves)
        host.set_status("Renamed %d, not-found moved %d, failed %d%s"
                        % (renamed, nf, len(errs), (" | " + errs[0]) if errs else ""))

    def move_group(pick, folder_name):
        if _S.get("dry"):
            n = sum(1 for it in items if pick(it) and not it.get("moved") and os.path.exists(it["path"])
                    and os.path.basename(os.path.dirname(it["path"])) != folder_name)
            _log("DRY RUN: would move %d to '%s'" % (n, folder_name))
            host.set_status("DRY RUN: would move %d to '%s' (nothing changed)" % (n, folder_name))
            return
        moves, errs = [], []
        for it in items:
            if not pick(it) or it.get("moved") or not os.path.exists(it["path"]):
                continue
            if os.path.basename(os.path.dirname(it["path"])) == folder_name:
                continue
            try:
                src = it["path"]
                dst = _move_unique(it, folder_name)
                moves.append([src, dst])
            except Exception as e:
                errs.append(str(e)[:80])
                _log("move error: %s" % _errtxt(host, e))
        _log_batch(host, moves)
        host.set_status("Moved %d to '%s', failed %d%s" % (len(moves), folder_name, len(errs),
                                                            (" | " + errs[0]) if errs else ""))

    def move_nf():
        skip_meta = skipped_meta()
        move_group(lambda it: not it.get("error") and (not it.get("new") or id(it) in skip_meta), NF_DIR)

    def move_dups():
        move_group(lambda it: bool(it.get("dup_of")), DUP_DIR)

    def copy_list():
        ok = stash + tpdbs + metas + texts
        host.copy("\n".join("%s -> %s" % (i["old"], i["new"]) for i in ok) or "(empty)")
        host.set_status("Copied the list")

    host.row([("Apply selected", apply_all), ("Copy list", copy_list)])
    host.row([("Move not-found", move_nf), ("Move duplicates", move_dups)])
    host.row([("Undo last batch", lambda: _undo(host)), ("Save log to repo", lambda: _save_log(host))])
    host.back_button("Back")


def _auto_nf(it, skip_meta):
    """Moved to not-found automatically after Apply: not found in StashDB, still in place, no error, not a duplicate."""
    if it.get("moved") or it.get("error") or it.get("dup_of") or not os.path.exists(it["path"]):
        return False
    if os.path.basename(os.path.dirname(it["path"])) == NF_DIR:
        return False  # already in not-found: leave it there
    return not it.get("new") or id(it) in skip_meta


def _log_batch(host, moves):
    """Remember the last batch of moves so Undo can put the files back."""
    if not moves:
        return
    for s_, d_ in moves:
        _log("move: %s -> %s/%s" % (_nm(host, os.path.basename(s_)), os.path.basename(os.path.dirname(d_)),
                                    _nm(host, os.path.basename(d_))))
    try:
        host.store.set("undo", {"moves": moves})
    except Exception:
        pass


def _undo(host):
    last = host.store.get("undo") or {}
    moves = last.get("moves") or []
    if not moves:
        host.set_status("Nothing to undo")
        return
    back, errs = 0, []
    for src, dst in reversed(moves):
        try:
            if not os.path.exists(dst):
                raise RuntimeError("moved file is gone")
            if os.path.exists(src):
                raise RuntimeError("original name is taken")
            os.makedirs(os.path.dirname(src), exist_ok=True)
            shutil.move(dst, src)
            back += 1
        except Exception as e:
            errs.append("%s: %s" % (os.path.basename(dst), str(e)[:60]))
    try:
        host.store.delete("undo")
    except Exception:
        pass
    for it in _S["items"]:
        for src, dst in moves:
            if it.get("path") == dst:
                it["path"] = src
                it["moved"] = False
    _log("undo: restored %d, failed %d" % (back, len(errs)))
    host.set_status("Restored %d, failed %d%s" % (back, len(errs), (" | " + errs[0]) if errs else ""))


def _fill(widget, value):
    try:
        widget.text = value
    except Exception:
        pass


def _say(host, msg):
    try:
        from kivy.clock import Clock
        Clock.schedule_once(lambda dt: host.set_status(msg), 0)
    except Exception:
        try:
            host.set_status(msg)
        except Exception:
            pass


# ---------------------------------------------------------------- scan
def _scan(host, folder, key, tpl, workers=DEFAULT_WORKERS, recursive=False, use_meta=True, use_text=False, tpdb_key=None, hash_on=True, stash_on=True):
    files = _list_videos(folder, recursive)
    if not files:
        raise RuntimeError("no videos in the folder")
    cache = host.store.get("phash_cache", {}) or {}
    ocache = host.store.get("oshash_cache", {}) or {}
    lock = threading.Lock()
    total = len(files)
    t_start = time.time()
    _log("scan: %d video(s) found; recursive=%s workers=%s hash=%s metadata=%s tpdb=%s text=%s"
         % (total, recursive, workers, hash_on, use_meta, bool(tpdb_key), use_text))

    def ckey(fp):
        return "%s|%d|%d" % (fp, os.path.getsize(fp), int(os.path.getmtime(fp)))

    # step 1: oshash (reads ~128KB per file) -> StashDB
    prog = [0]

    def fast(fp):
        o, ck = None, None
        try:
            ck = ckey(fp)
            with lock:
                o = ocache.get(ck)
            if not o:
                o = _oshash(fp)
                if o:
                    with lock:
                        ocache[ck] = o
        except Exception:
            o = None
        with lock:
            prog[0] += 1
            n = prog[0]
        _say(host, "Fingerprinting %d/%d" % (n, total))
        return fp, o, ck

    oshashes, cks = {}, {}
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
        for fp, o, ck in ex.map(fast, files if hash_on else []):
            if o:
                oshashes[fp] = o
            if ck:
                cks[fp] = ck
    try:
        host.store.set("oshash_cache", ocache)
    except Exception:
        pass

    _log("oshash: %d/%d hashed (%.1fs)" % (len(oshashes), total, time.time() - t_start))
    scenes = {}
    op = list(oshashes.items()) if stash_on else []
    try:
        for s in range(0, len(op), 40):
            _say(host, "Asking StashDB (oshash) %d/%d" % (min(s + 40, len(op)), len(op)))
            chunk = op[s:s + 40]
            res = _query(key, [h for _, h in chunk], "OSHASH")
            for (fp, _), found in zip(chunk, res):
                if found:
                    scenes[fp] = found[0]
    except RuntimeError as e:
        if "rejected the API key" in str(e):
            raise
        _log("oshash lookup failed: %s" % str(e)[:300])
        _say(host, "oshash lookup failed, using phash for all files")

    _log("StashDB oshash: %d/%d found (%.1fs)" % (len(scenes), len(oshashes), time.time() - t_start))
    # step 1b: quality/duration from the file, only when the name uses them (not-found files are probed in step 2)
    infos = {}
    if _uses(tpl, "quality") or _uses(tpl, "duration"):
        pf = [fp for fp in files if fp in scenes]
        if pf:
            try:
                prunner = _ffmpeg()

                def probe_one(fp):
                    try:
                        d, _m, size = _probe(prunner, fp)
                        return fp, {"quality": _quality(size), "duration": d}
                    except Exception:
                        return fp, None

                with ThreadPoolExecutor(max_workers=max(1, min(int(workers or 1), MAX_WORKERS))) as ex:
                    for n, (fp, inf) in enumerate(ex.map(probe_one, pf), 1):
                        _say(host, "Reading video info %d/%d" % (n, len(pf)))
                        if inf:
                            infos[fp] = inf
            except RuntimeError:
                _say(host, "ffmpeg not available: quality/duration skipped for found files")

    # step 2: phash only for files StashDB did not know by oshash
    todo = [fp for fp in files if fp not in scenes] if hash_on else []
    hashes, metas, errors, durs = {}, {}, {}, {}
    _log("phash needed for %d file(s)" % len(todo))
    if todo:
        runner = _ffmpeg()
        base = os.path.join(os.path.dirname(runner[-1]), "frames")
        os.makedirs(base, exist_ok=True)
        prog2 = [0]
        total2 = len(todo)

        def one(arg):
            idx, fp = arg
            h, meta, err, dur = None, {}, None, None
            tmp = os.path.join(base, "w%d" % idx)
            try:
                dur, meta, size = _probe(runner, fp)
                with lock:
                    infos[fp] = {"quality": _quality(size), "duration": dur}
                ck = cks.get(fp) or ckey(fp)
                with lock:
                    h = cache.get(ck)
                if not h:
                    os.makedirs(tmp, exist_ok=True)
                    h = _phash(runner, fp, tmp, dur)
                    with lock:
                        cache[ck] = h
            except Exception as e:
                err = str(e)[:100]
                _log("phash/probe error: %s: %s" % (_nm(host, os.path.basename(fp)), _errtxt(host, e)))
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
            with lock:
                prog2[0] += 1
                n = prog2[0]
            _say(host, "Hashing (phash) %d/%d" % (n, total2))
            return fp, h, meta, err, dur

        with ThreadPoolExecutor(max_workers=max(1, min(int(workers or 1), MAX_WORKERS))) as ex:
            for fp, h, meta, err, dur in ex.map(one, list(enumerate(todo))):
                durs[fp] = dur
                metas[fp] = (meta or {}) if use_meta else {}
                if h:
                    hashes[fp] = h
                if err:
                    errors[fp] = err
        try:
            host.store.set("phash_cache", cache)
        except Exception:
            pass

        hp = list(hashes.items()) if stash_on else []
        for s in range(0, len(hp), 40):
            _say(host, "Asking StashDB (phash) %d/%d" % (min(s + 40, len(hp)), len(hp)))
            chunk = hp[s:s + 40]
            res = _query(key, [h for _, h in chunk])
            for (fp, _), found in zip(chunk, res):
                if found:
                    scenes[fp] = found[0]

    _log("after phash: %d scene(s) found, %d hashed, %d error(s) (%.1fs)"
         % (len(scenes), len(hashes), len(errors), time.time() - t_start))
    # remaining files: ThePornDB (hash, then name) and StashDB name search. Files run in parallel; each file goes
    # through the sources in order and stops at the first hit.
    tpdb, tpdb_how, rejected, texts = {}, {}, {}, {}
    stop = {"tpdb": not tpdb_key, "stash_text": False, "stash_err": None}
    cnt = {"hash": 0, "ttext": 0, "terr": 0, "serr": 0, "done": 0}
    lk = threading.Lock()
    rest = [fp for fp in files if fp not in scenes]
    t_rest = time.time()

    def _rest_one(fp):
        out, base = {}, os.path.basename(fp)
        q = _clean_filename(base) if use_text else None
        try:
            if tpdb_key and not stop["tpdb"] and (hashes.get(fp) or oshashes.get(fp)):
                try:
                    sc = _tpdb_lookup(tpdb_key, oshashes.get(fp), hashes.get(fp))
                except RuntimeError as e:
                    sc = None
                    if "rejected the API key" in str(e):
                        stop["tpdb"] = True
                        _say(host, "ThePornDB rejected the API key, source skipped")
                    else:
                        _log("ThePornDB error: %s" % str(e)[:200])
                        with lk:
                            cnt["terr"] += 1
                            if cnt["terr"] >= 5 and not (cnt["hash"] or cnt["ttext"]):
                                stop["tpdb"] = True
                if sc:
                    out["tpdb"] = (sc, "hash", None)
                    with lk:
                        cnt["hash"] += 1
                time.sleep(TPDB_PAUSE)
            if "tpdb" not in out and tpdb_key and not stop["tpdb"] and q:
                try:
                    found, rej = _tpdb_text(tpdb_key, q, durs.get(fp))
                except RuntimeError as e:
                    found, rej = None, None
                    if "rejected the API key" in str(e):
                        stop["tpdb"] = True
                        _say(host, "ThePornDB rejected the API key, source skipped")
                    else:
                        _log("ThePornDB text error: %s" % str(e)[:200])
                        with lk:
                            cnt["terr"] += 1
                            if cnt["terr"] >= 5 and not (cnt["hash"] or cnt["ttext"]):
                                stop["tpdb"] = True
                if found:
                    out["tpdb"] = (found[0], "text", found[1])
                    with lk:
                        cnt["ttext"] += 1
                elif rej:
                    out["rej"] = rej
                time.sleep(TPDB_PAUSE)
            if ("tpdb" not in out and use_text and key and q and not stop["stash_text"]
                    and not (use_meta and _meta_name(metas.get(fp), base))):
                try:
                    found = _text_search(key, q, durs.get(fp))
                except RuntimeError as e:
                    found = None
                    if "rejected the API key" in str(e):
                        stop["stash_err"] = e
                        stop["stash_text"] = True
                    else:
                        _log("text search error: %s" % str(e)[:200])
                        with lk:
                            cnt["serr"] += 1
                            if cnt["serr"] >= 5 and not texts:
                                stop["stash_text"] = True
                if found:
                    out["text"] = found
                time.sleep(TEXT_PAUSE)
        except Exception as e:
            _log("search error: %s" % str(e)[:200])
        with lk:
            cnt["done"] += 1
            n = cnt["done"]
        _say(host, "Searching ThePornDB / StashDB %d/%d" % (n, len(rest)))
        return out

    if rest and (tpdb_key or use_text):
        with ThreadPoolExecutor(max_workers=max(1, min(4, int(workers or 1)))) as ex:
            results = list(ex.map(_rest_one, rest))
        if stop["stash_err"]:
            raise stop["stash_err"]
        for fp, out in zip(rest, results):
            if out.get("tpdb"):
                sc, how, sco = out["tpdb"]
                tpdb[fp] = sc
                tpdb_how[fp] = (how, sco)
            if out.get("rej"):
                rejected[fp] = out["rej"]
            if out.get("text"):
                texts[fp] = out["text"]
        if tpdb_key:
            _log("ThePornDB: %d by hash, %d by name, %d error(s)" % (cnt["hash"], cnt["ttext"], cnt["terr"]))
        if use_text:
            _log("text search (StashDB): %d found, %d error(s)" % (len(texts), cnt["serr"]))
        _log("parallel search done in %.1fs for %d file(s)" % (time.time() - t_rest, len(rest)))
    # phash already cached for oshash-found files helps duplicate detection (never computed just for it)
    for fp in files:
        if fp not in hashes and cks.get(fp) and cache.get(cks[fp]):
            hashes[fp] = cache[cks[fp]]

    outdir = os.path.join(folder, OUT_DIR)
    dups = _find_dups(hashes, oshashes)
    items, used = [], set()
    for fp in files:
        old = os.path.basename(fp)
        it = {"path": fp, "root": folder, "rel": os.path.relpath(fp, folder), "old": old, "new": None}
        if fp in dups:
            it["dup_of"] = os.path.relpath(dups[fp], folder)
        stem_base, src = None, None
        if fp in scenes:
            stem_base = _name(tpl, scenes[fp], infos.get(fp))
            src = "StashDB"
        if not stem_base and fp in tpdb:
            stem_base = _name(tpl, tpdb[fp], infos.get(fp))
            src = "ThePornDB"
        if not stem_base and use_meta:
            stem_base = _meta_name(metas.get(fp), old)
            src = "metadata"
        if not stem_base and fp in texts:
            stem_base = _name(tpl, texts[fp][0], infos.get(fp))
            src = "text search"
            it["score"] = texts[fp][1]
        sc_obj, how, sco = None, None, None
        if src == "StashDB":
            sc_obj, how = scenes[fp], "hash"
        elif src == "ThePornDB":
            sc_obj = tpdb[fp]
            how, sco = tpdb_how.get(fp, ("hash", None))
        elif src == "text search":
            sc_obj, how, sco = texts[fp][0], "text", texts[fp][1]
        if sc_obj is not None:
            if sco is not None:
                it["score"] = sco
            it["verdict"] = _verdict(how, sco, _dur_diff(durs.get(fp), sc_obj.get("duration")))
            it["info"] = _match_info(how, sco, durs.get(fp), sc_obj.get("duration"))
        elif fp in rejected:
            rsc, rsco = rejected[fp]
            it["closest"] = "closest on ThePornDB: '%s' (match %d%%, %s)" % (
                (rsc.get("title") or "")[:70], int(round(rsco * 100)),
                ("file %s | scene %s" % (_fmt_len(durs.get(fp)), _fmt_len(rsc.get("duration")))) if durs.get(fp)
                else "scene %s" % _fmt_len(rsc.get("duration")))
        if stem_base:
            ext = os.path.splitext(old)[1]
            new, n = stem_base + ext, 2
            while _clash(new, old, os.path.dirname(fp), outdir, used):
                new = "%s (%d)%s" % (stem_base, n, ext)
                n += 1
            used.add(new)
            it["new"], it["src"] = new, src
        elif fp in errors:
            it["error"] = errors[fp]
        items.append(it)
        _log("file: %s | oshash=%s phash=%s | %s | %s%s" % (
            _nm(host, it["rel"]), oshashes.get(fp), hashes.get(fp),
            it.get("src") or ("ERROR: " + str(it.get("error")) if it.get("error") else "not found"),
            _nm(host, it["new"]) if it.get("new") else "-",
            ((" | score %.2f" % it["score"]) if it.get("score") is not None else "")
            + ((" | " + it["verdict"] + " | " + it["info"]) if it.get("verdict") else "")
            + ((" | " + it["closest"]) if it.get("closest") else "")))
    _log("scan done in %.1fs: %d video(s), %d named, %d not named"
         % (time.time() - t_start, len(items), sum(1 for i in items if i.get("new")),
            sum(1 for i in items if not i.get("new"))))
    return items


def _list_videos(folder, recursive):
    out = []
    if not recursive:
        for n in os.listdir(folder):
            p = os.path.join(folder, n)
            if n.lower().endswith(EXTS) and os.path.isfile(p):
                out.append(p)
        return sorted(out)
    for dp, dns, fns in os.walk(folder):
        if os.path.abspath(dp) == os.path.abspath(folder):
            dns[:] = [d for d in dns if d not in SKIP_DIRS]
        dns[:] = [d for d in dns if not d.startswith(".")]
        for n in fns:
            if n.lower().endswith(EXTS):
                out.append(os.path.join(dp, n))
    return sorted(out)


def _find_dups(hashes, oshashes=None):
    """{duplicate path: path to keep}. Same video = same oshash (identical file) or phash within DUP_DISTANCE bits
    (phash exists only for files that needed it or were cached); the biggest file is kept."""
    oshashes = oshashes or {}

    def size(p):
        try:
            return os.path.getsize(p)
        except OSError:
            return 0
    order = sorted(set(hashes) | set(oshashes), key=lambda p: (-size(p), p))
    keep, res = [], {}
    for fp in order:
        o = oshashes.get(fp)
        v = None
        if fp in hashes:
            try:
                v = int(hashes[fp], 16)
            except ValueError:
                v = None
        if not o and v is None:
            continue
        for kfp, ko, kv in keep:
            if (o and o == ko) or (v is not None and kv is not None and bin(v ^ kv).count("1") <= DUP_DISTANCE):
                res[fp] = kfp
                break
        else:
            keep.append((fp, o, v))
    return res


def _clash(new, old, dirpath, outdir, used):
    if new in used or os.path.exists(os.path.join(outdir, new)):
        return True
    return new != old and os.path.exists(os.path.join(dirpath, new))


def _rename(it):
    outdir = os.path.join(it.get("root") or os.path.dirname(it["path"]), OUT_DIR)
    os.makedirs(outdir, exist_ok=True)
    dst = os.path.join(outdir, it["new"])
    if os.path.exists(dst):
        raise RuntimeError("target exists")
    shutil.move(it["path"], dst)
    it["path"] = dst
    it["moved"] = True
    return dst


def _move_unique(it, folder_name):
    """Move a file into <root>/<folder_name>, adding (2), (3)... when the name is taken."""
    outdir = os.path.join(it.get("root") or os.path.dirname(it["path"]), folder_name)
    if os.path.abspath(os.path.dirname(it["path"])) == os.path.abspath(outdir):
        return it["path"]  # already there
    os.makedirs(outdir, exist_ok=True)
    name = os.path.basename(it["path"])
    stem, ext = os.path.splitext(name)
    dst, n = os.path.join(outdir, name), 2
    while os.path.exists(dst):
        dst = os.path.join(outdir, "%s (%d)%s" % (stem, n, ext))
        n += 1
    shutil.move(it["path"], dst)
    it["path"] = dst
    it["moved"] = True
    return dst


# ---------------------------------------------------------------- name
def _safe(out):
    out = re.sub(r"\(\s*\)|\[\s*\]", "", out)
    out = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", out)
    out = re.sub(r"\s{2,}", " ", out).strip(" -_,.")
    return out[:180].strip() or None


def _uses(tpl, field):
    """True when the template (string or Custom dict) contains this field."""
    if isinstance(tpl, dict):
        return field in (tpl.get("fields") or [])
    return ("{%s}" % field) in str(tpl)


def _fmt_dur(sec):
    try:
        sec = int(round(float(sec or 0)))
    except Exception:
        return ""
    if sec <= 0:
        return ""
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    if h:
        return "%dh%02dm%02ds" % (h, m, s)
    return "%dm%02ds" % (m, s) if m else "%ds" % s


def _quality(size):
    """(width, height) -> 1080p / 720p / 4K ... Uses the short side (works for vertical videos); the long side
    only helps letterboxed videos (1920x800 -> 1080p)."""
    if not size:
        return ""
    w, h = size
    short, long_ = min(w, h), max(w, h)
    if short >= 4000 or long_ >= 7000:
        return "8K"
    if short >= 2000 or long_ >= 3600:
        return "4K"
    if short >= 1300:
        return "1440p"
    if short >= 1000 or long_ >= 1800:
        return "1080p"
    if short >= 700 or long_ >= 1200:
        return "720p"
    if short >= 460 or long_ >= 800:
        return "480p"
    if short >= 340 or long_ >= 600:
        return "360p"
    return "%dp" % short


def _name(tpl, s, fi=None):
    """tpl = template string with {placeholders}, or {"fields": [...], "sep": "..."} (Custom preset: empty parts are skipped).
    fi = file info {"quality", "duration"} from ffmpeg (optional); duration falls back to the StashDB scene."""
    fi = fi or {}
    perf = ", ".join(p["performer"]["name"] for p in (s.get("performers") or []) if p.get("performer"))
    date = s.get("release_date") or s.get("date") or ""
    studio = s.get("studio") or {}
    tags = ", ".join(t["name"] for t in (s.get("tags") or [])[:TAGS_MAX] if t.get("name"))
    vals = {"performers": perf, "title": s.get("title") or "", "studio": studio.get("name") or "",
            "parent_studio": (studio.get("parent") or {}).get("name") or "",
            "date": date, "year": date[:4], "tags": tags, "quality": fi.get("quality") or "",
            "duration": _fmt_dur(fi.get("duration") or s.get("duration"))}
    if isinstance(tpl, dict):
        parts = [vals[f] for f in tpl.get("fields", []) if vals.get(f)]
        return _safe(str(tpl.get("sep", DEFAULT_SEP)).join(parts))
    try:
        out = tpl.format(**vals)
    except Exception:
        out = DEFAULT_TEMPLATE.format(**vals)
    return _safe(out)


_GENERIC = re.compile(r"^(untitled|video|movie|clip|title|unknown|track\s*\d*|vid[ _-]?\d*|\d+|new video)$", re.I)


def _meta_name(meta, old):
    """A usable name from file metadata (title, plus artist when it is not already in the title)."""
    if not meta:
        return None
    title = (meta.get("title") or "").strip()
    if not title or len(title) < 3 or _GENERIC.match(title) or re.search(r"https?://|www\.", title, re.I):
        return None
    artist = (meta.get("artist") or meta.get("album_artist") or "").strip()
    name = title
    if artist and artist.lower() not in title.lower() and not re.search(r"https?://|www\.", artist, re.I):
        name = "%s - %s" % (artist, title)
    name = _safe(name)
    if not name or name.lower() == os.path.splitext(old)[0].lower():
        return None
    return name


# ---------------------------------------------------------------- text search
_JUNK = re.compile(
    r"(?<![a-z0-9])(?:\d{3,4}[pi]|[248]k|uhd|fhd|hd|sd|x26[45]|h\.?26[45]|hevc|avc|aac\d?|ac3|dts|mp[34]|"
    r"web[ -]?dl|web[ -]?rip|webrip|blu[ -]?ray|brrip|bdrip|dvdrip|hdtv|hdrip|xxx|mkv|avi|wmv|mov|"
    r"\d{2,3}fps|\d+(?:\.\d+)?\s?(?:mb|gb)|repack|proper|extended|uncut|rq|hq|"
    r"(?:www\.)?[a-z0-9-]+\.(?:com|net|org|xxx|tv|cc|to|me))(?![a-z0-9])", re.I)
_SITE = re.compile(r"(?<![a-z0-9])(?:www\.)?[a-z0-9-]+\.(?:com|net|org|xxx|tv|cc|to|me)(?![a-z0-9])", re.I)
_CAMERA = re.compile(r"^(img|dsc|dscn|mov|vid|pxl|mvi|clip|video|screen[ _-]?recording)[ _-]?\d*[ _-]?\d*$", re.I)
_DATE = re.compile(r"(?<!\d)(?:(?:19|20)\d{2}[-_. ]\d{1,2}[-_. ]\d{1,2}|\d{2}[-_. ]\d{2}[-_. ]\d{2})(?!\d)")


def _clean_filename(name):
    """File name -> plain search words: no extension, quality/scan tags, dates or separators. None if nothing usable."""
    t = os.path.splitext(name)[0]
    t = _SITE.sub(" ", t)
    t = _DATE.sub(" ", t)
    t = re.sub(r"[\[\(\{][^\]\)\}]*[\]\)\}]", lambda m: " " if _JUNK.search(m.group(0)) else " " + m.group(0)[1:-1] + " ", t)
    t = re.sub(r"[_.\-+~]+", " ", t)
    t = _JUNK.sub(" ", t)
    t = re.sub(r"[^\w\s']", " ", t, flags=re.U)
    t = re.sub(r"\s{2,}", " ", t).strip()
    if len(t) < 3 or _GENERIC.match(t) or _CAMERA.match(t) or not re.search(r"[^\W\d_]{2,}", t, re.U):
        return None
    return t[:120]


def _norm_words(x):
    return " ".join(re.findall(r"[^\W_]+", (x or "").lower(), re.U))


def _title_score(query, scene, dur=None):
    """0..1 similarity of the cleaned file name to the scene title (also tried with performers); duration adjusts it."""
    q = _norm_words(query)
    if not q:
        return 0.0
    title = _norm_words(scene.get("title"))
    perf = " ".join(_norm_words(p["performer"]["name"]) for p in (scene.get("performers") or []) if p.get("performer"))
    best = 0.0
    for cand in (title, (perf + " " + title).strip(), (title + " " + perf).strip()):
        if not cand:
            continue
        r = difflib.SequenceMatcher(None, q, cand).ratio()
        qs, cs = set(q.split()), set(cand.split())
        if title:
            ts = set(title.split())
            r = max(r, 0.9 * len(qs & ts) / max(1, len(ts)) * min(1.0, len(qs & ts) / max(1, len(qs)) + 0.35))
        best = max(best, r)
    sd = scene.get("duration")
    if dur and sd:
        diff = abs(float(sd) - float(dur)) / max(float(sd), float(dur))
        if diff <= 0.03 and best >= 0.15:
            best += 0.35  # same length: strong sign (needs some title overlap)
        elif diff <= 0.10 and best >= 0.15:
            best += 0.2
        elif diff > 0.3:
            best -= 0.25
    return max(0.0, min(1.0, best))


def _text_search(key, query, dur=None):
    """StashDB text search (queryScenes, input.text). Returns (scene, score) of the best title match, or None."""
    scenes, last = None, None
    for date_field in ("release_date", "date"):
        for extra in (" duration", ""):
            q = ("query($i:SceneQueryInput!){queryScenes(input:$i){scenes{id title %s%s studio{name parent{name}} tags{name} "
                 "performers{performer{name}}}}}" % (date_field, extra))
            body = {"query": q, "variables": {"i": {"text": query, "page": 1, "per_page": TEXT_PER_PAGE}}}
            data = None
            for attempt in range(3):
                try:
                    data = _post(key, body)
                    break
                except RuntimeError:
                    raise
                except Exception as e:
                    last = str(e)[:100]
                    time.sleep(2 * (attempt + 1))
            if data is None:
                raise RuntimeError("StashDB text search: %s" % last)
            if data.get("errors"):
                last = str(data["errors"][0].get("message"))[:150]
                continue
            scenes = ((data.get("data") or {}).get("queryScenes") or {}).get("scenes") or []
            break
        if scenes is not None:
            break
    if scenes is None:
        raise RuntimeError("StashDB text search: %s" % last)
    best, best_s = None, 0.0
    for sc in scenes:
        sc_score = _title_score(query, sc, dur)
        if sc_score > best_s:
            best, best_s = sc, sc_score
    if best is None or best_s < TEXT_MIN_SCORE:
        return None
    return best, best_s


# ---------------------------------------------------------------- StashDB
def _query(key, hashes, algo="PHASH"):
    last = None
    for field in ("release_date", "date"):
        q = ("query($fp:[[FingerprintQueryInput!]!]!){findScenesBySceneFingerprints(fingerprints:$fp)"
             "{id title %s duration studio{name parent{name}} tags{name} performers{performer{name}}}}" % field)
        body = {"query": q, "variables": {"fp": [[{"hash": h, "algorithm": algo}] for h in hashes]}}
        data = _post(key, body)
        if data.get("errors"):
            last = str(data["errors"][0].get("message"))[:150]
            continue
        return data["data"]["findScenesBySceneFingerprints"]
    raise RuntimeError("StashDB: %s" % last)


def _post(key, body):
    raw = json.dumps(body).encode()
    hdr = {"Content-Type": "application/json", "ApiKey": key, "User-Agent": "yt-bridge-lab/1.0"}
    try:
        import requests
        r = requests.post(STASH_URL, data=raw, headers=hdr, timeout=60)
        if r.status_code in (401, 403):
            raise RuntimeError("StashDB rejected the API key (HTTP %d)" % r.status_code)
        return r.json()
    except ImportError:
        import urllib.request
        req = urllib.request.Request(STASH_URL, data=raw, headers=hdr)
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode())


# ---------------------------------------------------------------- ThePornDB
def _tpdb_get(key, h, algo):
    """GET /scenes?hash=<hash>&hashType=OSHASH|PHASH with Bearer key. {} when nothing is found."""
    import urllib.parse
    url = "%s?hash=%s&hashType=%s" % (TPDB_URL, urllib.parse.quote(str(h)), algo)
    return _tpdb_fetch(key, url, "hash %s %s" % (algo, str(h)[:16]))


def _tpdb_fetch(key, url, what=""):
    """GET url with the Bearer key (3 tries). {} when nothing is found. Logs HTTP status and item count."""
    import urllib.request
    import urllib.error
    hdr = {"Authorization": "Bearer " + key, "Accept": "application/json", "User-Agent": "yt-bridge-lab/1.0"}
    for attempt in range(3):
        try:
            try:
                import requests
            except ImportError:
                requests = None
            if requests is not None:
                rr = requests.get(url, headers=hdr, timeout=40)
                if rr.status_code >= 400:
                    raise urllib.error.HTTPError(url, rr.status_code, "", rr.headers, None)
                js = rr.json() or {}
                _tpdb_trace(what, rr.status_code, js)
                return js
            with urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=40) as resp:
                js = json.loads(resp.read().decode()) or {}
                _tpdb_trace(what, resp.status, js)
                return js
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise RuntimeError("ThePornDB rejected the API key (HTTP %d)" % e.code)
            if e.code == 404:
                _log("ThePornDB %s -> HTTP 404" % what)
                return {}
            if attempt == 2:
                _log("ThePornDB %s -> HTTP %d" % (what, e.code))
                raise RuntimeError("ThePornDB: HTTP %d" % e.code)
            if e.code == 429:
                try:
                    wait = int(e.headers.get("Retry-After") or 5)
                except Exception:
                    wait = 5
                time.sleep(min(max(wait, 1), 30))
            else:
                time.sleep(2 * (attempt + 1))
        except Exception as e:
            if attempt == 2:
                raise RuntimeError("ThePornDB: %s" % str(e)[:100])
            time.sleep(2 * (attempt + 1))
    raise RuntimeError("ThePornDB: no answer")


def _tpdb_trace(what, status, js):
    d = (js or {}).get("data")
    n = 1 if isinstance(d, dict) else (len(d) if isinstance(d, list) else -1)
    _log("ThePornDB %s -> HTTP %s, %s item(s)%s" % (what, status, n, "" if n >= 0 else " (unexpected shape: keys=%s)" % list((js or {}).keys())[:6]))


def _tpdb_scene(resp):
    """First usable scene of a ThePornDB answer, mapped to the StashDB-like dict that _name expects."""
    r = _tpdb_scenes(resp)
    return r[0] if r else None


def _tpdb_text(key, query, dur=None):
    """ThePornDB text search (GET /scenes?parse=...). Tries the full cleaned name, then shorter variants.
    Returns (found, rejected): each is (scene, score) or None. Logs the best rejected candidate."""
    import urllib.parse
    words = query.split()
    variants = [query]
    if len(words) > 5:
        variants.append(" ".join(words[:5]))
    if len(words) > 6:
        variants.append(" ".join(words[-4:]))
    seen, best, best_s, rej, rej_s = set(), None, 0.0, None, 0.0
    for vi, q in enumerate(variants):
        if q in seen:
            continue
        seen.add(q)
        if vi:
            time.sleep(TPDB_PAUSE)
        url = "%s?parse=%s&limit=10" % (TPDB_URL, urllib.parse.quote(q))
        for sc in _tpdb_scenes(_tpdb_fetch(key, url, "text%s '%s'" % ("" if not vi else " (short)", q[:50]))):
            v = _title_score(query, sc, dur)
            if v > best_s:
                best, best_s = sc, v
        if best is not None and best_s >= TEXT_MIN_SCORE:
            return (best, best_s), None
    if best is not None:
        _log("ThePornDB text rejected: best score %.2f (min %.2f) title='%s' dur_file=%s dur_scene=%s"
             % (best_s, TEXT_MIN_SCORE, best["title"][:60], dur, best.get("duration")))
        return None, (best, best_s)
    return None, None


def _tpdb_scenes(resp):
    """All usable scenes of a ThePornDB answer, mapped to the StashDB-like dict that _name expects."""
    out = []
    data = (resp or {}).get("data")
    items = [data] if isinstance(data, dict) else (data if isinstance(data, list) else [])
    for x in items:
        if not isinstance(x, dict) or not (x.get("title") or "").strip():
            continue
        site = x.get("site") if isinstance(x.get("site"), dict) else {}
        par = site.get("parent") or site.get("network") or {}
        perfs = []
        for p in (x.get("performers") or []):
            nm = (p.get("name") if isinstance(p, dict) else str(p or "")) or ""
            if nm.strip():
                perfs.append({"performer": {"name": nm.strip()}})
        tags = [{"name": t["name"]} for t in (x.get("tags") or []) if isinstance(t, dict) and t.get("name")]
        out.append({"title": x["title"].strip(), "release_date": str(x.get("date") or "")[:10],
                    "duration": x.get("duration"), "performers": perfs, "tags": tags,
                    "studio": {"name": site.get("name") or "",
                               "parent": {"name": (par.get("name") if isinstance(par, dict) else "") or ""}}})
    return out


def _tpdb_lookup(key, oshash, phash):
    for algo, h in (("OSHASH", oshash), ("PHASH", phash)):
        if h:
            sc = _tpdb_scene(_tpdb_get(key, h, algo))
            if sc:
                return sc
    return None


# ---------------------------------------------------------------- ffmpeg + phash
def _run(cmd, timeout=60):
    p = subprocess.run(cmd, capture_output=True, timeout=timeout)
    return p.returncode, p.stdout, p.stderr


def _ffmpeg():
    if _S["runner"]:
        return _S["runner"]
    src = None
    for b in ("/storage/emulated/0/Download", "/storage/emulated/0/Download/Yt-bridge", "/sdcard/Download"):
        for n in ("ffmpeg", "ffmpeg-arm64", "ffmpeg.bin"):
            if os.path.isfile(b + "/" + n):
                src = b + "/" + n
                break
        if src:
            break
    if not src:
        raise RuntimeError("ffmpeg not found: put an arm64 static ffmpeg at Download/ffmpeg")
    priv = ""
    try:
        from kivy.app import App
        priv = App.get_running_app().user_data_dir
    except Exception:
        pass
    priv = priv or os.environ.get("ANDROID_PRIVATE") or os.getcwd()
    d = os.path.join(priv, "video_namer")
    os.makedirs(d, exist_ok=True)
    dst = os.path.join(d, "ffmpeg")
    if not os.path.isfile(dst) or os.path.getsize(dst) != os.path.getsize(src):
        shutil.copyfile(src, dst)
    os.chmod(dst, 0o755)
    for cmd in (["/system/bin/linker64", dst], [dst]):
        try:
            if _run(cmd + ["-version"], 30)[0] == 0:
                _S["runner"] = cmd
                return cmd
        except Exception:
            pass
    raise RuntimeError("ffmpeg does not run from the app folder")


def _parse_meta(text):
    """ffmetadata output -> {key(lower): value} of the file-level tags only."""
    meta = {}
    for ln in text.splitlines()[1:]:
        if ln.startswith("["):
            break
        if "=" not in ln or ln.startswith((";", "#")):
            continue
        k, v = ln.split("=", 1)
        meta[k.strip().lower()] = re.sub(r"\\(.)", r"\1", v).strip()
    return meta


def _video_size(err_text):
    """(width, height) of the first real video stream from ffmpeg's banner text, or None (cover art is skipped)."""
    for ln in err_text.splitlines():
        if "Video:" not in ln or "Stream #" not in ln or "attached pic" in ln:
            continue
        m = re.search(r"(?<![0-9A-Za-z])(\d{2,5})x(\d{2,5})(?![0-9A-Za-z])", ln.split("Video:", 1)[1])
        if m:
            return int(m.group(1)), int(m.group(2))
    return None


def _probe(runner, fp):
    """One ffmpeg call: (duration seconds, file metadata dict, (width, height) or None)."""
    _, out, err = _run(runner + ["-hide_banner", "-i", fp, "-f", "ffmetadata", "-"], 60)
    etxt = err.decode("utf-8", "replace")
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", etxt)
    dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else 0.0
    return dur, _parse_meta(out.decode("utf-8", "replace")), _video_size(etxt)


def _oshash(fp):
    """Stash/OpenSubtitles hash: file size + 64-bit little-endian word sum of the first and last 64KB (mod 2^64)."""
    size = os.path.getsize(fp)
    chunk = 65536
    if size < chunk * 2:
        return None
    with open(fp, "rb") as f:
        head = f.read(chunk)
        f.seek(-chunk, 2)
        tail = f.read(chunk)
    if len(head) != chunk or len(tail) != chunk:
        return None
    h = size
    for buf in (head, tail):
        h += sum(struct.unpack("<8192Q", buf))
    return "%016x" % (h & 0xFFFFFFFFFFFFFFFF)


def _phash(runner, fp, tmp, dur, n=25):
    if dur <= 0:
        raise RuntimeError("no duration")
    offset, step = 0.05 * dur, 0.9 * dur / n
    got = 0
    last_err = ""
    # decoder variants: default first; AV1 files often fail with the default threaded/native decoder
    variants = [[], ["-threads", "1"], ["-c:v", "libdav1d"], ["-c:v", "libaom-av1"], ["-c:v", "libdav1d", "-threads", "1"]]
    opts = None
    for i in range(n):
        out = os.path.join(tmp, "f%02d.png" % i)
        tries = [opts] if opts is not None else variants
        for v in tries:
            _rc, _o, _er = _run(runner + ["-v", "error"] + v + ["-ss", "%.3f" % (offset + i * step), "-i", fp, "-frames:v", "1",
                                          "-vf", "scale=160:-2", "-y", out], 60)
            if os.path.exists(out):
                if opts is None:
                    opts = v
                    if v:
                        _log("phash: decoder option %s works for %s" % (" ".join(v), os.path.basename(fp)))
                break
            if _er:
                _et = _er.decode("utf-8", "replace").replace(fp, "<file>").strip()
                last_err = ("[%s] " % (" ".join(v) or "default")) + _et[-200:]
                if i == 0:
                    _log("phash frame0 [%s]: %s" % (" ".join(v) or "default", " / ".join(_et.splitlines()[-3:])[:300]))
        got += os.path.exists(out)
        if i == 0 and got == 0:
            break
    if got == 0:
        try:
            _r, _o, _e = _run(runner + ["-hide_banner", "-decoders"], 30)
            _log("ffmpeg av1 decoders: " + " | ".join(x.strip() for x in _o.decode("utf-8", "replace").splitlines() if "av1" in x.lower()))
        except Exception as _ex:
            _log("decoder list failed: %s" % _ex)
    if got < n:
        raise RuntimeError("only %d/%d frames%s" % (got, n, (" | ffmpeg: " + last_err.replace("\n", " ")) if last_err else ""))
    rc, raw, err = _run(runner + ["-v", "error", "-start_number", "0", "-i", os.path.join(tmp, "f%02d.png"),
                                  "-vf", "tile=5x5,scale=64:64:flags=bilinear,format=gray", "-frames:v", "1",
                                  "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1"], 60)
    if len(raw) != 4096:
        raise RuntimeError("sprite failed")
    return _dct_hash(raw)


_COS = [[math.cos((j + 0.5) * u * math.pi / 64) for j in range(64)] for u in range(8)]


def _dct_hash(raw):
    """goimagehash PerceptionHash: unnormalised 2D DCT of 64x64 gray, top-left 8x8, bit = value > median."""
    rows = []
    for y in range(64):
        px = raw[y * 64:(y + 1) * 64]
        rows.append([sum(px[j] * _COS[u][j] for j in range(64)) for u in range(8)])
    vals = []
    for v in range(8):
        for u in range(8):
            vals.append(sum(rows[y][u] * _COS[v][y] for y in range(64)))
    s = sorted(vals)
    med = (s[31] + s[32]) / 2.0
    h = 0
    for idx, p in enumerate(vals):
        if p > med:
            h |= 1 << (63 - idx)
    return "%016x" % h


