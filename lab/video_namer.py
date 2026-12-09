"""Lab: Video namer. Folder of videos -> Stash-style perceptual hash (5x5 sprite, DCT phash) -> StashDB
lookup -> list "old name -> new name" that you confirm. Not found = unchanged. All texts are English on purpose
(Termux breaks Persian). Needs an arm64 static ffmpeg at Download/ffmpeg (run via linker64 from a private copy)."""
import json
import os
import re
import shutil
import subprocess
import time
import math

EXTS = (".mp4", ".mkv", ".avi", ".mov", ".webm", ".ts", ".m4v", ".wmv", ".flv", ".mpg", ".mpeg")
DEFAULT_TEMPLATE = "{performers} - {title} ({date})"
STASH_URL = "https://stashdb.org/graphql"
DEFAULT_FOLDER = "/storage/emulated/0/Download"
_S = {"items": [], "rows": [], "runner": None}


# ---------------------------------------------------------------- UI
def build(host):
    host.title("Video namer")
    host.text("Reads every video in a folder, makes a Stash-style phash, asks StashDB and shows old -> new names. "
              "Nothing is renamed until you confirm. Placeholders: {performers} {title} {studio} {date} {year}")
    folder = host.input("Folder path")
    key = host.input("StashDB API key")
    tpl = host.input("Name template")
    _fill(folder, host.store.get("folder", DEFAULT_FOLDER))
    _fill(key, host.store.get("stash_key", ""))
    _fill(tpl, host.store.get("template", DEFAULT_TEMPLATE))
    host.status()

    def go():
        f = (folder.text or "").strip()
        k = (key.text or "").strip()
        t = (tpl.text or "").strip() or DEFAULT_TEMPLATE
        if not os.path.isdir(f):
            host.set_status("Folder not found")
            return
        if not k:
            host.set_status("Enter the StashDB API key")
            return
        host.store.set("folder", f)
        host.store.set("stash_key", k)
        host.store.set("template", t)
        host.set_status("Starting...")

        def work():
            return _scan(host, f, k, t)

        def done(result, error):
            if error:
                host.set_status("Failed: %s" % str(error)[:200])
                return
            _S["items"] = result
            host.set_status("Done: %d video(s)" % len(result))
            host.show(review)

        host.background(work, done=done)

    host.button("Scan folder", go)
    host.back_button("Back")


def review(host):
    items = _S["items"]
    ok = [i for i in items if i.get("new")]
    host.title("Review (%d found, %d not found)" % (len(ok), len(items) - len(ok)))
    host.text("Choose Skip for any you do not want. Not found files are left unchanged.")
    rows = []
    for it in items:
        if it.get("new"):
            host.text("%s\n-> %s" % (it["old"], it["new"]))
            rows.append((it, host.choice(["Rename", "Skip"], default="Rename")))
        elif it.get("error"):
            host.text("ERROR (unchanged): %s\n%s" % (it["old"], it["error"]))
        else:
            host.text("NOT FOUND (unchanged): %s" % it["old"])
    _S["rows"] = rows
    host.status()

    def apply_all():
        todo = [it for it, ch in rows if ch.value == "Rename"]
        done_n, errs = 0, []
        for it in todo:
            try:
                dst = _rename(it)
                it["old"] = os.path.basename(dst)
                it["new"] = None
                done_n += 1
            except Exception as e:
                errs.append("%s: %s" % (it["old"], str(e)[:80]))
        host.set_status("Renamed %d, failed %d%s" % (done_n, len(errs), (" | " + errs[0]) if errs else ""))

    def copy_list():
        host.copy("\n".join("%s -> %s" % (i["old"], i["new"]) for i in ok) or "(empty)")
        host.set_status("Copied the list")

    host.row([("Apply selected", apply_all), ("Copy list", copy_list)])
    host.back_button("Back")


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
def _scan(host, folder, key, tpl):
    runner = _ffmpeg()
    files = sorted(os.path.join(folder, n) for n in os.listdir(folder) if n.lower().endswith(EXTS))
    if not files:
        raise RuntimeError("no videos in the folder")
    cache = host.store.get("phash_cache", {}) or {}
    tmp = os.path.join(os.path.dirname(runner[-1]), "frames")
    os.makedirs(tmp, exist_ok=True)
    hashes = {}
    errors = {}
    for i, fp in enumerate(files, 1):
        _say(host, "Hashing %d/%d" % (i, len(files)))
        try:
            ck = "%s|%d|%d" % (fp, os.path.getsize(fp), int(os.path.getmtime(fp)))
            h = cache.get(ck)
            if not h:
                h = _phash(runner, fp, tmp)
                cache[ck] = h
            hashes[fp] = h
        except Exception as e:
            errors[fp] = str(e)[:100]
    try:
        host.store.set("phash_cache", cache)
    except Exception:
        pass
    scenes = {}
    hp = list(hashes.items())
    for s in range(0, len(hp), 40):
        _say(host, "Asking StashDB %d/%d" % (min(s + 40, len(hp)), len(hp)))
        chunk = hp[s:s + 40]
        res = _query(key, [h for _, h in chunk])
        for (fp, _), found in zip(chunk, res):
            if found:
                scenes[fp] = found[0]
    items = []
    used = set()
    for fp in files:
        old = os.path.basename(fp)
        it = {"path": fp, "old": old, "new": None}
        if fp in errors:
            it["error"] = errors[fp]
        elif fp in scenes:
            base = _name(tpl, scenes[fp])
            if base:
                ext = os.path.splitext(old)[1]
                new = base + ext
                n = 2
                while (os.path.exists(os.path.join(folder, new)) and new != old) or new in used:
                    new = "%s (%d)%s" % (base, n, ext)
                    n += 1
                used.add(new)
                if new != old:
                    it["new"] = new
        items.append(it)
    return items


def _rename(it):
    dst = os.path.join(os.path.dirname(it["path"]), it["new"])
    if os.path.exists(dst):
        raise RuntimeError("target exists")
    os.rename(it["path"], dst)
    return dst


# ---------------------------------------------------------------- name
def _name(tpl, s):
    perf = ", ".join(p["performer"]["name"] for p in (s.get("performers") or []) if p.get("performer"))
    date = s.get("release_date") or s.get("date") or ""
    vals = {"performers": perf, "title": s.get("title") or "", "studio": (s.get("studio") or {}).get("name") or "",
            "date": date, "year": date[:4]}
    try:
        out = tpl.format(**vals)
    except Exception:
        out = DEFAULT_TEMPLATE.format(**vals)
    out = re.sub(r"\(\s*\)|\[\s*\]", "", out)
    out = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", out)
    out = re.sub(r"\s{2,}", " ", out).strip(" -_,.")
    return out[:180].strip() or None


# ---------------------------------------------------------------- StashDB
def _query(key, hashes):
    last = None
    for field in ("release_date", "date"):
        q = ("query($fp:[[FingerprintQueryInput!]!]!){findScenesBySceneFingerprints(fingerprints:$fp)"
             "{id title %s studio{name} performers{performer{name}}}}" % field)
        body = {"query": q, "variables": {"fp": [[{"hash": h, "algorithm": "PHASH"}] for h in hashes]}}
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


def _duration(runner, fp):
    _, _, err = _run(runner + ["-hide_banner", "-i", fp], 40)
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", err.decode("utf-8", "replace"))
    if not m:
        return 0.0
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def _phash(runner, fp, tmp, n=25):
    dur = _duration(runner, fp)
    if dur <= 0:
        raise RuntimeError("no duration")
    for f in os.listdir(tmp):
        if f.startswith("f"):
            os.remove(os.path.join(tmp, f))
    offset, step = 0.05 * dur, 0.9 * dur / n
    got = 0
    for i in range(n):
        out = os.path.join(tmp, "f%02d.png" % i)
        _run(runner + ["-v", "error", "-ss", "%.3f" % (offset + i * step), "-i", fp, "-frames:v", "1",
                       "-vf", "scale=160:-2", "-y", out], 60)
        got += os.path.exists(out)
    if got < n:
        raise RuntimeError("only %d/%d frames" % (got, n))
    rc, raw, err = _run(runner + ["-v", "error", "-start_number", "0", "-i", os.path.join(tmp, "f%02d.png"),
                                  "-vf", "tile=5x5,scale=64:64:flags=bilinear,format=gray", "-frames:v", "1",
                                  "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1"], 60)
    for f in os.listdir(tmp):
        if f.startswith("f"):
            os.remove(os.path.join(tmp, f))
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
