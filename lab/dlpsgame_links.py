"""DLPSGame links - runs on THIS phone.

Give a dlpsgame.com game page link. The phone reads the page, opens the middle pages (shrinkearn wrapper is
decoded, downloadgameps3.net is read with the Cloudflare cookie from your newest Browser export) and shows the
real file-host links (AkiraBox, Rootz, VikingFile, DataNodes ...) with the archive password.
Cloudflare cookie: from your newest Browser export (private repo yt-exports) of downloadgameps3.net.
"""
import base64
import html as H
import json
import platform
import re
import sys
import threading
import time
import traceback
from urllib.parse import urlparse, parse_qs, quote_plus

try:
    from jnius import PythonJavaClass, java_method
except Exception:  # not running on Android
    PythonJavaClass = None

UA = ("Mozilla/5.0 (Linux; Android 13; M2101K6G Build/TKQ1.221013.002) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Version/4.0 Chrome/158.0.8127.46 Mobile Safari/537.36")
REPO = "redi2213/yt-downloader"
GH_API = "https://api.github.com/repos/" + REPO
LOG_BRANCH = "config"
LOG_PATH = "diag-results/dlpsgame-latest.txt"
MAX_BUTTONS = 40

INTERMEDIATE = ("downloadgameps3.net",)
FILE_HOSTS = (("akirabox", "AkiraBox"), ("rootz.so", "Rootz"), ("vikingfile", "VikingFile"),
              ("datanodes", "DataNodes"), ("1fichier", "1Fichier"), ("gofile", "GoFile"),
              ("mega.nz", "Mega"), ("mega.co.nz", "Mega"), ("mediafire", "MediaFire"),
              ("drive.google", "Drive"), ("docs.google", "Drive"), ("ranoz", "Ranoz"),
              ("1cloudfile", "1CloudFile"), ("filecrypt", "Filecrypt"), ("pixeldrain", "Pixeldrain"),
              ("buzzheavier", "BuzzHeavier"), ("pasted.co", "Pasted"), ("anotepad", "Anotepad"),
              ("controlc", "ControlC"))
SKIP_HOSTS = ("dlpsgame.com", "downloadgameps3.com", "downloadgamepsp.org", "dlxbgame.com", "nswgame.com",
              "gamepciso.com", "youtube.com", "youtu.be", "google.com", "googleusercontent.com",
              "googlesyndication.com", "facebook.com", "gmpg.org", "w.org", "schema.org",
              "rapidadexchange.com", "twitter.com", "t.me")
ATTR_RE = re.compile(r"([\w:-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')", re.S)
A_RE = re.compile(r"<a\b([^>]*)>(.*?)</a>", re.I | re.S)
TAG_RE = re.compile(r"<[^>]+>")


W = {"web": None, "keep": [], "watch": None, "err": None, "title": "", "ua": "", "gen": 0}
WV = {}               # host -> {"cookie", "ua"}: Cloudflare cookie made by this phone's WebView
TL = threading.local()   # per-thread: Cloudflare block seen by the game this thread is reading
BATCH_WORKERS = 6
STORE_LOCK = threading.Lock()
REFRESH = {"on": False, "done": set()}   # "Refresh all links" run (survives the Cloudflare resume)
CF = {"need": None}   # (host, url) when a middle page was blocked by Cloudflare
WHD = {}              # middle page url -> last HTML read from the browser view (debug copy, even without links)
WH = {}               # middle page url -> its HTML, read from the phone's browser view (a plain GET gets HTTP 403)
PAGE_JS = r"""JSON.stringify({html:document.documentElement.outerHTML,url:location.href,title:document.title})"""

if PythonJavaClass is not None:
    class _Run(PythonJavaClass):
        __javainterfaces__ = ["java/lang/Runnable"]
        __javacontext__ = "app"

        def __init__(self, fn):
            super().__init__()
            self.fn = fn

        @java_method("()V")
        def run(self):
            try:
                self.fn()
            except Exception:
                W["err"] = traceback.format_exc()

    class _Value(PythonJavaClass):
        __javainterfaces__ = ["android/webkit/ValueCallback"]
        __javacontext__ = "app"

        def __init__(self, fn):
            super().__init__()
            self.fn = fn

        @java_method("(Ljava/lang/Object;)V")
        def onReceiveValue(self, value):
            try:
                self.fn(value)
            except Exception:
                W["err"] = traceback.format_exc()


class Fail(Exception):
    pass


def _hide(s):
    s = re.sub(r"(cf_clearance|token|sig|api)=[^&\s\"';]+", r"\1=<hidden>", str(s))
    return re.sub(r"Bearer\s+\S+", "Bearer <hidden>", s)


def _http(method, url, headers, payload=None):
    """(status code, text). requests inside the APK, urllib as fallback."""
    try:
        import requests
    except Exception:
        requests = None
    if requests is not None:
        r = requests.request(method, url, headers=headers, data=payload, timeout=30)
        return r.status_code, r.content.decode("utf-8", "replace")
    import urllib.error
    import urllib.request
    req = urllib.request.Request(url, data=payload, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read().decode("utf-8", "replace")
        except Exception:
            return e.code, ""


def _text(s):
    t = TAG_RE.sub(" ", s or "")
    t = H.unescape(t).replace("\xa0", " ")
    return re.sub(r"\s+", " ", t).strip()


def _host(url):
    m = re.match(r"https?://([^/?#:]+)", url or "", re.I)
    h = m.group(1).lower() if m else ""
    return h[4:] if h.startswith("www.") else h


def _in(host, names):
    return any(host == n or host.endswith("." + n) for n in names)


def _file_name(url):
    h = _host(url)
    for key, name in FILE_HOSTS:
        if key in h:
            return name
    return ""


def _is_intermediate(url):
    return _in(_host(url), INTERMEDIATE)


def _attrs(s):
    return {m.group(1).lower(): H.unescape(m.group(2) if m.group(2) is not None else m.group(3))
            for m in ATTR_RE.finditer(s or "")}


def _b64(v):
    v = (v or "").strip()
    if not v:
        return ""
    for fn in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            d = fn(v + "=" * (-len(v) % 4)).decode("utf-8", "ignore").strip()
            if d.lower().startswith("http"):
                return d
        except Exception:
            pass
    return ""


def unwrap(url):
    """Shortener wrapper (shrinkearn ...): the real address is the url= parameter (base64 or plain)."""
    url = H.unescape(url or "").strip()
    for _ in range(3):
        h = _host(url)
        if not h or _file_name(url) or _is_intermediate(url):
            break
        q = parse_qs(urlparse(url).query)
        v = ""
        for k in ("url", "u", "link", "r"):
            if q.get(k):
                v = q[k][0]
                break
        if not v:
            break
        nxt = v if v.lower().startswith("http") else _b64(v)
        if not nxt:
            break
        url = nxt
    return url


def anchor_href(attr):
    """Link address of an <a>, including the site's own 4 'secure link' styles built by JS on click."""
    g = lambda k: attr.get(k, "")
    if g("data-d1"):
        cls = g("class")
        if "secure-core" in cls:
            return g("data-d1") + g("data-d2") + g("data-d3") + g("data-path")
        return g("data-d1") + g("data-d2") + g("data-path")
    if g("data-domain"):
        return g("data-domain") + g("data-path")
    oc = g("onclick")
    if "this.href" in oc:
        m = re.search(r"this\.href\s*=\s*([^;]+)", oc)
        if m:
            lits = re.findall(r"'([^']*)'|\"([^\"]*)\"", m.group(1))
            joined = "".join(a or b for a, b in lits)
            if joined:
                return joined
    return g("href")


PAYLOAD_RE = re.compile(r"<div\b[^>]*\bdata-payload=\"([^\"]+)\"[^>]*>.*?</div>", re.S | re.I)


def expand(html):
    """The site hides link blocks as base64 HTML in data-payload and decodes them with JS: decode them here."""
    def rep(m):
        v = m.group(1).strip()
        for fn in (base64.b64decode, base64.urlsafe_b64decode):
            try:
                return fn(v + "=" * (-len(v) % 4)).decode("utf-8", "ignore")
            except Exception:
                pass
        return m.group(0)
    return PAYLOAD_RE.sub(rep, html or "")



def page_title(html):
    m = re.search(r"<title>(.*?)</title>", html or "", re.I | re.S)
    t = _text(m.group(1)) if m else ""
    return (t.split(" - ")[0].strip() or t) or "DLPSGame"


def parse_game(html):
    """Game page -> [{"title", "items": [(label, url, kind)]}], kind = direct | middle."""
    start = re.search(r"<h2[^>]*>\s*Download", html or "", re.I)
    body = html[start.start():start.start() + 30000] if start else (html or "")
    groups, pos, cur = [], 0, None
    for m in A_RE.finditer(body):
        attr = _attrs(m.group(1))
        raw = anchor_href(attr)
        if not raw.lower().startswith("http"):
            continue
        url = unwrap(raw)
        if _is_intermediate(url):
            kind = "middle"
        elif _file_name(url):
            kind = "direct"
        else:
            continue
        between = _text(body[max(pos, m.start() - 400):m.start()])
        pos = m.end()
        clean = re.sub(r"[\s:â\-â|]+", "", between)
        if cur is None or len(clean) > 3:
            title = between[-110:].strip(" :â-â|")
            title = re.sub(r"^.*?(?=CUSA|PPSA|BLUS|BLES|NPUB|NPEB)", "", title) or title
            cur = {"title": title or "Download", "items": []}
            groups.append(cur)
        label = _text(m.group(2)) or "File"
        if all(url != x[1] for x in cur["items"]):
            cur["items"].append((label, url, kind))
    return groups


def parse_middle(html):
    """Middle page -> (rows [(label, host name, url)], password)."""
    html = html or ""
    a = html.find("post-content")
    z = html.find("</main>")
    body = html[a:z] if a >= 0 and z > a else html
    rows = []
    for m in A_RE.finditer(body):
        url = unwrap(anchor_href(_attrs(m.group(1))))
        if not url.lower().startswith("http") or _in(_host(url), SKIP_HOSTS) or _is_intermediate(url):
            continue
        label = _text(m.group(2)) or "File"
        if all(url != r[2] for r in rows):
            rows.append((label, _file_name(url) or _host(url), url))
    pw = re.search(r"Password\s*:?\s*([^<\n]{1,80})", _text(body.replace("<br>", "\n")), re.I)
    password = ""
    if pw:
        password = pw.group(1).strip()
        password = re.split(r"\s{2,}|_{3,}|\bby\b", password)[0].strip()
    return rows, password


def middle_subpages(html, base):
    """Newer middle pages only list one sub page per host (downloadgameps3.net/archives/<id>): [(label, url)]."""
    a = (html or "").find("post-content")
    z = (html or "").find("</main>")
    body = html[a:z] if a >= 0 and z > a else (html or "")
    out = []
    for m in A_RE.finditer(body):
        url = unwrap(anchor_href(_attrs(m.group(1))))
        if not url.lower().startswith("http") or not _is_intermediate(url):
            continue
        if not re.search(r"/archives/\d+", url) or url.rstrip("/") == (base or "").rstrip("/"):
            continue
        if all(url != x[1] for x in out):
            out.append((_text(m.group(2)) or "File", url))
    return out[:12]


def cf_error(text):
    """Cloudflare's own error page (for example error 1015 = rate limited because several pages were asked at once).
    It has links too (cloudflare.com), so it must never be read as a middle page."""
    t = (text or "")[:30000].lower()
    return ("error 1015" in t or "error-1015" in t or "you are being rate limited" in t
            or "cf-error-details" in t or "error 1020" in t or "error 1010" in t)


def is_challenge(code, text):
    t = (text or "")[:6000]
    return "Just a moment" in t or "challenge-platform" in t or (code in (403, 503) and "cloudflare" in t.lower())


# ---- Cloudflare cookie from the newest Browser export (private repo yt-exports) ----

def _cookie_lines(txt, host):
    out, now = [], time.time()
    expired = False
    for ln in (txt or "").splitlines():
        if ln.startswith("#HttpOnly_"):
            ln = ln[len("#HttpOnly_"):]
        elif ln.startswith("#") or not ln.strip():
            continue
        p = ln.split("\t")
        if len(p) < 7:
            continue
        d = p[0].lstrip(".").lower()
        if not (host == d or host.endswith("." + d)):
            continue
        try:
            if int(p[4]) and int(p[4]) < now:
                expired = True
                continue
        except ValueError:
            pass
        out.append("%s=%s" % (p[5], p[6].strip()))
    return "; ".join(out), expired


def _export_cookie(domain, log):
    try:
        from api import export_prefs
    except Exception as e:
        raise Fail("Cannot read the exports settings (%s)" % e)
    tok = export_prefs.get_token()
    if not tok:
        raise Fail("No exports token: add it in Settings > Account and sign-in")
    base = "https://api.github.com/repos/%s/contents/" % export_prefs.REPO
    hdr = {"Authorization": "token " + tok, "Accept": "application/vnd.github+json", "User-Agent": "ytbridge"}
    raw = dict(hdr, Accept="application/vnd.github.raw+json")
    code, text = _http("GET", base + domain + "?ref=" + export_prefs.BRANCH, hdr)
    if code != 200:
        log.append("  no export folder for %s (HTTP %s)" % (domain, code))
        return {}
    names = sorted((i["name"] for i in json.loads(text) if i.get("type") == "dir"), reverse=True)
    for name in names[:2]:
        c1, ck = _http("GET", base + "%s/%s/cookies.txt?ref=%s" % (domain, name, export_prefs.BRANCH), raw)
        if c1 != 200:
            log.append("  export %s cookies.txt: HTTP %s" % (name, c1))
            continue
        cookie, expired = _cookie_lines(ck, domain)
        ua = ""
        c2, mt = _http("GET", base + "%s/%s/meta.json?ref=%s" % (domain, name, export_prefs.BRANCH), raw)
        if c2 == 200:
            try:
                ua = str(json.loads(mt).get("user_agent") or "")
            except ValueError:
                ua = ""
        log.append("  cookie from export %s: %s%s, user agent %s" % (
            name, "found" if cookie else "none", " (some expired)" if expired else "", "from export" if ua else "default"))
        if cookie:
            return {"cookie": cookie, "ua": ua, "folder": name}
    return {}


def _fetch(url, log, cache):
    """GET a page. A Cloudflare challenge is retried once with the cookie from your newest export."""
    host = _host(url)
    if WH.get(url) and cf_error(WH[url]):
        WH.pop(url, None)               # an old Cloudflare error page kept by mistake
    if WH.get(url):
        log.append("  page read from the phone's browser view (%d bytes)" % len(WH[url]))
        return WH[url]
    hdr = {"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8", "Accept-Language": "en-US,en;q=0.9"}
    use_cookie = _is_intermediate(url)
    for attempt in (1, 2):
        h = dict(hdr)
        if use_cookie:
            ex = WV.get(host)
            if ex:
                log.append("  using the cookie made by the phone's browser view")
            else:
                if host not in cache:
                    cache[host] = _export_cookie(host, log)
                ex = cache[host]
            if ex.get("cookie"):
                h["Cookie"] = ex["cookie"]
                if ex.get("ua"):
                    h["User-Agent"] = ex["ua"]
        code, text = _http("GET", url, h)
        log.append("GET %s -> HTTP %s, %d bytes%s" % (_hide(url)[:110], code, len(text), " (cookie)" if "Cookie" in h else ""))
        if cf_error(text) and "just a moment" not in text[:6000].lower():
            raise Fail("Cloudflare is rate limiting this phone (error 1015): wait 1-2 minutes, then try again")
        if not is_challenge(code, text):
            if code >= 400:
                raise Fail("%s: HTTP %s" % (host, code))
            return text
        if use_cookie:
            WV.pop(host, None)
            CF["need"] = (host, url)
            TL.need = (host, url)
            raise Fail("Cloudflare check on %s again: the cookie is old or tied to another IP/browser. "
                       "Use \"Refresh Cloudflare cookie + get links\" (browser view), or Export cookies > Full page export"
                       % host)
        use_cookie = True
        log.append("  Cloudflare check on %s: retrying with the export cookie" % host)
    raise Fail("Cannot read " + url)


def collect(page, log):
    page = (page or "").strip()
    if not re.match(r"https?://(www\.)?dlpsgame\.com/", page, re.I):
        raise Fail("Give a dlpsgame.com game page link")
    cache = {}
    html = _fetch(page, log, cache)
    title = page_title(html)
    html = expand(html)
    groups = parse_game(html)
    if not groups:
        raise Fail("No download link found on the game page (layout changed?)")
    log.append("game page: %s, %d group(s)" % (title, len(groups)))
    middle, problems, out = {}, [], []
    for g in groups:
        rows, password, note = [], "", ""
        for label, url, kind in g["items"]:
            if kind == "direct":
                rows.append((label, _file_name(url) or _host(url), url))
                continue
            if url not in middle:
                try:
                    raw = expand(_fetch(url, log, cache))
                    r, pw = parse_middle(raw)
                    if not r:
                        for slabel, surl in middle_subpages(raw, url):
                            try:
                                sr, spw = parse_middle(expand(_fetch(surl, log, cache)))
                            except Fail as e2:
                                problems.append(str(e2))
                                continue
                            log.append("  sub page %s: %d link(s)" % (slabel, len(sr)))
                            for _l, hn, u in sr:
                                if all(u != x[2] for x in r):
                                    r.append((slabel, hn, u))
                            pw = pw or spw
                    middle[url] = (r, pw, "")
                    log.append("  middle page %s: %d link(s)%s" % (_host(url), len(r), ", password found" if pw else ""))
                    if not r:
                        WHD[url] = "<!-- middle page without links: %s -->\n%s" % (url, raw)
                        middle[url] = (r, pw, "no links found on the middle page")
                except Fail as e:
                    middle[url] = ([], "", str(e))
                    problems.append(str(e))
            r, pw, err = middle[url]
            rows.extend(x for x in r if all(x[2] != y[2] for y in rows))
            password = password or pw
            note = note or err
        out.append({"title": g["title"], "rows": rows, "password": password, "note": note})
    try:
        group_sizes(out, log)
    except Exception as e:
        log.append("sizes failed: %s: %s" % (type(e).__name__, e))
    return {"title": title, "groups": out, "problems": problems, "page": page, "meta": parse_meta(html),
            "count": sum(len(g["rows"]) for g in out), "size_text": size_text(out)}


# ---- size from the host pages ----
SIZE_PREF = ("akirabox", "rootz", "datanodes", "vikingfile")
_UNIT = {"KB": 1024, "MB": 1024 ** 2, "GB": 1024 ** 3, "TB": 1024 ** 4}


def _to_bytes(num, unit):
    try:
        return int(float(num.replace(",", "")) * _UNIT[unit.upper()])
    except Exception:
        return 0


def fmt_size(n):
    if n >= 1024 ** 3:
        return "%.2f GB" % (n / 1024 ** 3)
    if n >= 1024 ** 2:
        return "%.0f MB" % (n / 1024 ** 2)
    return "%.0f KB" % (n / 1024)


def host_size(url):
    """File size in bytes read from a file-host page with one plain GET (0 = unknown)."""
    hn = _host(url)
    hdr = {"User-Agent": UA, "Accept-Language": "en"}
    if "rootz" in hn:
        m = re.search(r"/d/([\w-]+)", url)
        if m:
            code, txt = _http("GET", "https://www.rootz.so/api/files/download-by-short?shortId=" + m.group(1), hdr)
            m2 = re.search(r'"size"\s*:\s*(\d{4,})', txt) if code == 200 else None
            if m2:
                return int(m2.group(1))
    code, txt = _http("GET", url, hdr)
    if code != 200:
        return 0
    m = re.search(r'data-scan-size="([\d.,]+)\s*(KB|MB|GB|TB)"', txt, re.I)
    if not m:
        m = re.search(r'(?:property="og:description"|name="description")\s+content="[^"]*?([\d.,]+)\s*(KB|MB|GB|TB)\b',
                      txt, re.I)
    if m:
        return _to_bytes(m.group(1), m.group(2))
    m = re.search(r'\\?"size\\?":(\d{5,})', txt)
    return int(m.group(1)) if m else 0


def group_sizes(groups, log):
    """Each group gets g["size"] (bytes) from the first host whose every link gives a size."""
    for g in groups:
        g["size"] = 0
        for key in SIZE_PREF:
            sel = [r for r in g["rows"] if key in _host(r[2])]
            if not sel:
                continue
            tot = 0
            for r in sel:
                try:
                    n = host_size(r[2])
                except Exception as e:
                    n = 0
                    log.append("  size %s: %s: %s" % (key, type(e).__name__, e))
                if not n:
                    tot = 0
                    break
                tot += n
            if tot:
                g["size"] = tot
                log.append("  size from %s: %s (%s)" % (key, fmt_size(tot), g["title"][:40]))
                break


def size_text(groups):
    by = {}
    for g in groups:
        if g.get("size"):
            k = kind_of(g["title"])
            by[k] = by.get(k, 0) + g["size"]
    if not by:
        return ""
    if list(by) == ["Game"]:
        return fmt_size(by["Game"])
    return " + ".join("%s %s" % (k, fmt_size(by[k])) for k in ("Game", "Update", "DLC") if k in by)


# ---- log ----

def _report(host, page, log, result, error):
    head = ["DLPSGame links log", time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
            "python %s | %s" % (sys.version.split()[0], platform.platform())]
    try:
        head.append("app_version=%s id=%s" % (getattr(host, "app_version", "?"), getattr(host, "id", "?")))
    except Exception:
        pass
    head.append("page: " + _hide(page))
    out = head + ["", "--- steps ---"] + [_hide(x) for x in log] + ["", "--- result ---"]
    if error:
        out.append("FAILED: " + _hide(error))
    elif result:
        out.append("OK: %d link(s) for %s" % (result["count"], result["title"]))
        for g in result["groups"]:
            out.append(" %s | password: %s | %s" % (g["title"], g["password"] or "-", g["note"] or "ok"))
            for label, hn, u in g["rows"]:
                out.append("   %s | %s | %s" % (label, hn, u))
    return "\n".join(out)


def _save(host, text):
    import base64 as b
    try:
        url = GH_API + "/contents/" + LOG_PATH
        sha = None
        try:
            sha = host.gh.request("GET", url + "?ref=" + LOG_BRANCH).json().get("sha")
        except Exception:
            sha = None
        body = {"message": "dlpsgame log", "branch": LOG_BRANCH,
                "content": b.b64encode(text.encode("utf-8")).decode("ascii")}
        if sha:
            body["sha"] = sha
        host.gh.request("PUT", url, json=body)
        return "Log saved to the repo (config branch, %s)" % LOG_PATH
    except Exception as e:
        return "Log NOT saved to the repo: %s" % str(e)[:120]


def _save_path(host, path, text):
    import base64 as b
    try:
        url = GH_API + "/contents/" + path
        sha = None
        try:
            sha = host.gh.request("GET", url + "?ref=" + LOG_BRANCH).json().get("sha")
        except Exception:
            sha = None
        body = {"message": "dlpsgame debug page", "branch": LOG_BRANCH,
                "content": b.b64encode(text.encode("utf-8")).decode("ascii")}
        if sha:
            body["sha"] = sha
        host.gh.request("PUT", url, json=body)
        return "Page HTML saved (config branch, %s)" % path
    except Exception as e:
        return "Page HTML NOT saved: %s" % str(e)[:100]


# ---- screens ----

def _cf_cookie_done(host):
    """Cloudflare cookie refreshed with no game link typed: nothing to search, so just say it is ready."""
    host.title("Cloudflare cookie refreshed")
    host.text("The cookie is saved in memory. Now run 'Refresh all links' (Saved games) or 'Get links' with a game link.")
    host.status()
    host.button("Saved games (%d)" % len(_saved(host)), lambda: host.replace(saved_screen))
    host.back_button("Back")


def build(host):
    _close_web()
    host.title("DLPSGame links (this phone)")
    host.text("Give a dlpsgame.com game page link. The phone opens the middle pages by itself and shows the real "
              "file-host links and the password. If downloadgameps3.net shows a Cloudflare check, pass it once in the "
              "Browser and make a Full page export.")
    url = host.input("https://dlpsgame.com/nine-parchments-ps4-pkg/")
    try:
        if host.prefill:
            url.text = str(host.prefill).strip()
    except Exception:
        pass
    host.button("Get links (this phone)", lambda: host.show(run, url.text.strip()))
    host.button("Refresh Cloudflare cookie + get links",
                lambda: (CF.update(tries=0), host.show(cf_screen, url.text.strip(), "downloadgameps3.net", "https://downloadgameps3.net/",
                                                       None if url.text.strip() else _cf_cookie_done)))
    host.button("Browse dlpsgame.com", lambda: host.show(browse_screen))
    host.button("Saved games (%d)" % len(_saved(host)), lambda: host.show(saved_screen))
    host.status()
    host.back_button("Back")


def run(host, page, retried=False):
    _close_web()
    if not retried:
        CF["tries"] = 0
    host.title("Getting the links")
    host.status()
    host.set_status("Reading the game page and the middle pages... (about 10-30 seconds)")
    log = []

    def work():
        result, error = None, ""
        CF["need"] = None
        try:
            result = collect(page, log)
        except Exception as e:
            error = str(e) if isinstance(e, Fail) else "%s: %s" % (type(e).__name__, e)
            if not isinstance(e, Fail):
                log.append(traceback.format_exc())
        report = _report(host, page, log, result, error)
        saved = _save(host, report)
        if result is not None and not result["count"] and (WHD or WH):      # no host link found: keep the page for debugging
            saved += " | " + _save_path(host, "diag-results/dlpsgame-middle.html", list((WHD or WH).values())[-1])
        return {"result": result, "error": error, "report": report, "saved": saved,
                "cf": CF["need"]}

    def done(data, err):
        if err or not data:
            host.replace(show_error, "Plugin crashed: %s" % err, "\n".join(log), "not saved")
        elif data.get("cf") and PythonJavaClass is not None and CF.get("tries", 0) < 3:
            host.replace(cf_screen, page, data["cf"][0], data["cf"][1])
        elif data["error"]:
            host.replace(show_error, data["error"], data["report"], data["saved"])
        else:
            _store_res(host, page, data["result"])
            host.replace(show_results, data["result"], data["report"], data["saved"])

    host.background(work, done=done)
    host.back_button("Back")


def _keep(obj):
    W["keep"].append(obj)          # Java calls these later: keep them alive
    del W["keep"][:-30]


def _ui(fn):
    from jnius import autoclass
    activity = autoclass("org.kivy.android.PythonActivity").mActivity
    runner = _Run(fn)
    _keep(runner)
    activity.runOnUiThread(runner)


def _top_px(anchor):
    from kivy.core.window import Window
    try:
        _x, y = anchor.to_window(anchor.x, anchor.y)
        top = int(Window.height - y) + 4
        if 80 < top < Window.height * 0.7:
            return top
    except Exception:
        pass
    return int(Window.height * 0.30)


def _close_web():
    W["gen"] += 1
    wv, W["web"] = W["web"], None
    if wv is None:
        return

    def kill():
        try:
            from jnius import cast
            parent = wv.getParent()
            if parent is not None:
                cast("android.view.ViewGroup", parent).removeView(wv)
        except Exception:
            pass
        try:
            wv.destroy()
        except Exception:
            pass
    try:
        _ui(kill)
    except Exception:
        pass


def _show_web(on):
    """Hide/show the page view without destroying it (so the page stays as it was)."""
    wv = W["web"]
    if wv is None:
        return
    W["shown"] = bool(on)
    try:
        _ui(lambda: wv.setVisibility(0 if on else 8))
    except Exception:
        pass


def _watch(host):
    from kivy.clock import Clock
    if W["watch"] is not None:
        try:
            W["watch"].cancel()
        except Exception:
            pass
    epoch = host._epoch

    def check(dt):
        if host._epoch != epoch:
            _close_web()
            W["watch"] = None
            return False
        try:   # another app tab is on screen: hide the page view (it is a native view over the whole app)
            vis = bool(getattr(host.nav, "tab_visible", True))
        except Exception:
            vis = True
        if W["web"] is not None and vis != W.get("shown", True):
            _show_web(vis)
    W["watch"] = Clock.schedule_interval(check, 0.1)


def _open_web(host, anchor, url, cf_host, drop=True):
    from kivy.core.window import Window
    a = host.android()
    _close_web()
    gen = W["gen"]
    W["shown"] = True
    top = _top_px(anchor)
    height = max(200, int(Window.height) - top)
    WebView = a.autoclass("android.webkit.WebView")
    WebViewClient = a.autoclass("android.webkit.WebViewClient")
    CookieManager = a.autoclass("android.webkit.CookieManager")
    LP = a.autoclass("android.widget.FrameLayout$LayoutParams")
    activity = a.activity

    def make():
        if W["gen"] != gen:      # closed before the view was made
            return
        wv = WebView(activity)
        st = wv.getSettings()
        st.setJavaScriptEnabled(True)
        st.setDomStorageEnabled(True)
        agent = str(st.getUserAgentString() or "").replace("; wv", "").replace("Version/4.0 ", "")
        st.setUserAgentString(agent)
        W["ua"] = agent
        cm = CookieManager.getInstance()
        cm.setAcceptCookie(True)
        try:
            cm.setAcceptThirdPartyCookies(wv, True)
        except Exception:
            pass
        try:   # drop an old Cloudflare cookie so a fresh check is made
            if drop:
                cm.setCookie("https://" + cf_host + "/", "cf_clearance=; Max-Age=0; Path=/")
            cm.flush()
        except Exception:
            pass
        wv.setWebViewClient(WebViewClient())
        params = LP(-1, height, 48)
        params.topMargin = top
        activity.addContentView(wv, params)
        wv.loadUrl(url)
        W["web"] = wv
        try:
            if not getattr(host.nav, "tab_visible", True):
                W["shown"] = False
                wv.setVisibility(8)
        except Exception:
            pass

    _ui(make)


def _eval_title():
    wv = W["web"]
    if wv is None:
        return

    def got(raw):
        W["title"] = str(raw or "").strip('"').lower()
    cb = _Value(got)
    _keep(cb)
    _ui(lambda: wv.evaluateJavascript("document.title", cb))


def _cf_screen_legacy(host, page, cf_host, cf_url):
    """Opens the Cloudflare page in a real browser view of the app, waits until the check is
    passed, keeps the cookie and runs the link search again."""
    if PythonJavaClass is None or host.android() is None:
        host.title("Not available")
        host.text("The browser view needs the Android WebView, so it only works on the phone.")
        host.back_button("Back")
        return
    W["title"] = ""
    st = {"t0": time.time(), "done": False, "grab": 0.0, "poll": 0.0, "reload": 0}
    CF["tries"] = CF.get("tries", 0) + 1
    host.title("Cloudflare check")
    host.status()
    host.set_status("Passing the check in a browser view... (up to 90 s). If a checkbox shows, tap it.")

    def cancel():
        st["done"] = True
        _close_web()
        host.back()
    host.button("Close window", cancel)
    anchor = host.back_button("Back (cancel)", to=cancel)
    _watch(host)
    host.after(0.4, lambda: _open_web(host, anchor, cf_url, cf_host))

    def tick():
        if W["err"]:
            host.set_status("Browser error: " + W["err"].strip().splitlines()[-1][:110])
            W["err"] = None
        if st["done"] or W["web"] is None:
            return
        el = time.time() - st["t0"]
        try:
            cm = host.android().autoclass("android.webkit.CookieManager").getInstance()
            ck = str(cm.getCookie("https://" + cf_host + "/") or "")
        except Exception:
            ck = ""
        _eval_title()
        title = W["title"]
        if st["grab"]:
            pg = W.get("page")
            waited = time.time() - st["grab"]
            html = str(pg.get("html") or "") if pg else ""
            ok = len(html) > 500 and "just a moment" not in str(pg.get("title") or "").lower()
            rows = parse_middle(expand(html))[0] if ok else []
            at = urlparse(str(pg.get("url") or "")).path.rstrip("/") if pg else ""
            want = urlparse(cf_url).path.rstrip("/")
            if ok and not rows and want and at != want and st["reload"] < 2 and waited >= 6:
                st["reload"] += 1      # after the check the site may send the browser to its home page: ask for the page again
                st["grab"] = st["poll"] = time.time()
                W["page"] = None
                wv = W["web"]
                _ui(lambda: wv.loadUrl(cf_url))
                host.set_status("The site opened %s instead of %s. Opening the page again (%d)..." % (at or "/", want, st["reload"]))
                return
            if not rows and waited < 25:      # the page builds its link block with JS: wait for the host links
                if time.time() - st["poll"] >= 2.0:
                    st["poll"] = time.time()
                    W["page"] = None
                    _eval_js(PAGE_JS, "page")
                host.set_status("Check passed. Waiting for the host links on the page... %d s" % waited)
                return
            st["done"] = True
            if ok:
                WHD[cf_url] = "<!-- loaded url: %s | wanted: %s | links: %d -->\n%s" % (
                    str(pg.get("url") or "")[:200], cf_url[:200], len(rows), html)
                if rows:        # a page without host links is never reused as the middle page
                    WH[cf_url] = html
            WV[cf_host] = {"cookie": ck, "ua": W["ua"]}
            _close_web()
            host.set_status("Page read. Getting the links...")
            host.after(0.3, lambda: host.replace(run, page, True))
        elif el > 3 and "cf_clearance=" in ck and title and "just a moment" not in title:
            st["grab"] = st["poll"] = time.time()
            W["page"] = None
            _eval_js(PAGE_JS, "page")
            host.set_status("Check passed. Reading the page...")
        elif el > 90:
            st["done"] = True
            _close_web()
            host.replace(cf_failed, page, cf_host, cf_url)
        else:
            host.set_status("Waiting for the check... %d s. Tap the checkbox if it shows." % el)
    host.every(2.0, tick)


def cf_failed(host, page, cf_host, cf_url, then=None):
    _close_web()
    host.title("Cloudflare check not passed")
    host.text("The check did not finish in 90 seconds. Try again (a VPN on/off change can help), "
              "or make a Full page export in the Browser.")
    host.button("Try again", lambda: host.replace(cf_screen, page, cf_host, cf_url, then))
    host.back_button("Back")


def _bt():
    """core/browser_tool (the in-app browser used by tools); None on an app that has none or off the phone."""
    try:
        from core import browser_tool
        return browser_tool if browser_tool.supported() else None
    except Exception:
        return None


def _bt_title(html):
    m = re.search(r"<title[^>]*>(.*?)</title>", html or "", re.I | re.S)
    return H.unescape(m.group(1)).strip().lower() if m else ""


def cf_screen(host, page, cf_host, cf_url, then=None):
    """Passes the Cloudflare check in the IN-APP BROWSER (its cookies, ad and pop-up blocking, user agent), keeps the
    cookie and runs the link search again. An app without core/browser_tool uses the old separate view."""
    bt = _bt()
    if bt is None:
        return _cf_screen_legacy(host, page, cf_host, cf_url)    # legacy view always ends in a single-game run
    CF["tries"] = CF.get("tries", 0) + 1
    host.title("Cloudflare check")
    host.status()
    host.set_status("Opening the page in the in-app browser... (up to 90 s). If a checkbox shows, tap it.")
    st = {"t0": 0.0, "grab": 0.0, "poll": 0.0, "reload": 0, "busy": False, "done": False, "skip": False}

    def skip(ctx):
        """The user sees no check on the page: stop waiting for it and read the page now."""
        st["skip"] = True
        if not st["grab"]:
            st["grab"] = st["poll"] = time.time()
        ctx.say("Skipped the wait. Reading the page...")

    def tick(ctx):
        if st["done"] or st["busy"]:
            return
        now = time.time()
        if not st["t0"]:
            st["t0"] = now
        el = now - st["t0"]
        title = ctx.title.lower()
        if not st["grab"]:
            ck, _ua = ctx.cookie(cf_url)
            if el > 3 and title and "just a moment" not in title and ("cf_clearance=" in ck or el > 8):
                st["grab"] = st["poll"] = now
                ctx.say("Check passed. Reading the page...")
            elif el > 90:
                st["done"] = True
                ctx.finish(lambda: host.replace(cf_failed, page, cf_host, cf_url, then))
            else:
                ctx.say("Waiting for the check... %d s. Tap the checkbox if it shows." % el)
            return
        if now - st["poll"] < 2.0:
            return
        st["poll"] = now
        st["busy"] = True

        def got(html):
            st["busy"] = False
            if st["done"]:
                return
            html = html or ""
            now2 = time.time()
            waited = now2 - st["grab"]
            ttl = ctx.title.lower() or _bt_title(html)
            ok = len(html) > 500 and "just a moment" not in ttl
            rows = (parse_middle(expand(html))[0] if _is_intermediate(cf_url) else parse_game(expand(html))) if ok else []
            at = urlparse(ctx.url).path.rstrip("/")
            want = urlparse(cf_url).path.rstrip("/")
            if ok and not rows and want and at != want and st["reload"] < 2 and waited >= 6:
                st["reload"] += 1       # after the check the site may send the browser to its home page: ask again
                st["grab"] = st["poll"] = now2
                ctx.load(cf_url)
                ctx.say("The site opened %s. Opening the page again (%d)..." % (at or "/", st["reload"]))
                return
            if not rows and waited < 25 and not st["skip"]:        # the page builds its link block with JS: wait for the host links
                ctx.say("Check passed. Waiting for the host links... %d s" % waited)
                return
            st["done"] = True
            if ok:
                WHD[cf_url] = "<!-- loaded url: %s | wanted: %s | links: %d -->\n%s" % (
                    ctx.url[:200], cf_url[:200], len(rows), html)
                if rows:        # a page without host links is never reused as the middle page
                    WH[cf_url] = html
            ck2, ua2 = ctx.cookie(cf_url)
            WV[cf_host] = {"cookie": ck2, "ua": ua2 or UA}
            ctx.finish(lambda: host.replace(then) if then else host.replace(run, page, True))
        ctx.read_html(got)

    host.back_button("Back", to=host.back)
    host.after(0.3, lambda: bt.start(host.nav, cf_url, "Cloudflare", [("Skip wait", skip)], host.back, on_tick=tick, back_text="Cancel",
                                  close_on_finish=True) or
               host.replace(_cf_screen_legacy, page, cf_host, cf_url))


def open_page_screen(host, url):
    """'Open page' of a saved game: ask where to open it - the in-app browser (with the tool row) or another app."""
    host.title("Open page")
    host.text(url)
    host.button("In-app browser", lambda: host.replace(browse_screen, url))
    host.button("Other app on this phone", lambda: _open_with_apps(host, url))
    host.back_button("Back")


def _open_with_apps(host, url):
    """Android 'Open with' list of the apps that support the link; plain open_url when that is not possible."""
    try:
        from jnius import autoclass, cast
        act = autoclass("org.kivy.android.PythonActivity").mActivity
        Intent = autoclass("android.content.Intent")
        Uri = autoclass("android.net.Uri")
        jstr = autoclass("java.lang.String")
        view = Intent(Intent.ACTION_VIEW, Uri.parse(url))
        act.startActivity(Intent.createChooser(view, cast("java.lang.CharSequence", jstr("Open with"))))
    except Exception:
        host.open_url(url)


def browse_screen(host, start_url=None):
    """dlpsgame.com in the IN-APP BROWSER: open a game, then 'Get links of this page' / 'Add to saved list' in the tool
    row under the browser bar. 'Back to tool' returns here. start_url opens that page first (saved list 'Open page')."""
    bt = _bt()
    if bt is None:
        return _browse_screen_legacy(host)
    host.title("Browse DLPSGame")
    host.status()
    host.set_status("Opening the in-app browser...")

    def game_url(ctx):
        url = ctx.url
        p = urlparse(url)
        if not p.netloc.lower().endswith("dlpsgame.com") or not p.path.strip("/"):
            ctx.say("This is not a game page. Open a game first.")
            return ""
        return url

    def get_links(ctx):
        url = game_url(ctx)
        if url:
            W["last"] = url
            ctx.finish(lambda: host.show(run, url))

    def add_saved(ctx):
        url = game_url(ctx)
        if not url:
            return
        ctx.say("Reading the page...")

        def put(html):
            items = _saved(host)
            if any(_skey(it.get("url")) == _skey(url) for it in items):
                ctx.say("Already in the saved list.")
                return
            meta = parse_meta(html)
            meta.update({"url": url, "title": page_title(html) if html else (ctx.title or "Game"),
                         "added": int(time.time()), "state": "added"})
            items.append(meta)
            host.store.set(SAVED_KEY, items)
            ctx.say("Added to the saved list (%d). %s" % (len(items), meta.get("id", "")))
        ctx.read_html(put)

    host.back_button("Back", to=host.back)
    start = start_url or W.get("last") or BROWSE_URL
    host.after(0.3, lambda: bt.start(host.nav, start, "DLPSGame",
                                     [("Get links of this page", get_links), ("Add to saved list", add_saved)],
                                     host.back) or host.replace(_browse_screen_legacy))


# ---- Browse dlpsgame.com in a browser view, then get the links of the opened game page ----

BROWSE_URL = "https://dlpsgame.com/"
URL_JS = r"""JSON.stringify({url:location.href,title:document.title})"""


def _browse_screen_legacy(host):
    """Opens dlpsgame.com in a real browser view. Open a game, then tap 'Get links of this page'."""
    if PythonJavaClass is None or host.android() is None:
        host.title("Not available")
        host.text("The browser view needs the Android WebView, so it only works on the phone.")
        host.back_button("Back")
        return
    W["cur"] = None
    host.title("Browse DLPSGame")
    host.status()
    host.set_status("Open a game page, then tap \"Get links of this page\".")

    def go():
        cur = W.get("cur")
        url = str(cur.get("url") or "") if cur else ""
        p = urlparse(url)
        if not p.netloc.lower().endswith("dlpsgame.com") or not p.path.strip("/"):
            host.set_status("This is not a game page. Open a game first.")
            return
        W["last"] = url
        host.show(run, url)

    def get_links():
        W["cur"] = None
        _eval_js(URL_JS, "cur")
        host.after(0.8, go)

    def put():
        page = W.get("page") or {}
        url = str(page.get("url") or "")
        p = urlparse(url)
        if not p.netloc.lower().endswith("dlpsgame.com") or not p.path.strip("/"):
            host.set_status("This is not a game page. Open a game first.")
            return
        items = _saved(host)
        if any(_skey(it.get("url")) == _skey(url) for it in items):
            host.set_status("Already in the saved list.")
            return
        html = str(page.get("html") or "")
        meta = parse_meta(html)
        meta.update({"url": url, "title": page_title(html) if html else str(page.get("title") or "Game"),
                     "added": int(time.time()), "state": "added"})
        items.append(meta)
        host.store.set(SAVED_KEY, items)
        host.set_status("Added to the saved list (%d). %s" % (len(items), meta["id"]))

    def add_saved():
        W["page"] = None
        _eval_js(PAGE_JS, "page")
        host.after(1.2, put)

    def page_back():
        wv = W["web"]
        if wv is not None:
            _ui(lambda: wv.goBack() if wv.canGoBack() else None)

    def close():
        _close_web()
        host.back()
    host.button("Get links of this page", get_links)
    host.button("Add to saved list", add_saved)
    host.button("Page back", page_back)
    anchor = host.back_button("Back", to=close)
    _watch(host)
    start = W.get("last") or BROWSE_URL
    host.after(0.4, lambda: _open_web(host, anchor, start, "dlpsgame.com", drop=False))


# ---- Saved games list (host.store): add from the browser, get links later ----

SAVED_KEY = "saved_games"
SAVED_RANK = {"added": 0, "links": 1, "downloaded": 2}
SAVED_NAME = {"added": "Added", "links": "Links taken", "downloaded": "Downloaded"}
ID_RE = re.compile(r"\b((?:CUSA|PPSA|BLUS|BLES|NPUB|NPEB|NPUA|NPEA|PCSE|PCSB|PCSA|PCSF)\d{4,6})\b")
OG_RE = (re.compile(r"<meta[^>]+property=[\"']og:image[\"'][^>]*content=[\"']([^\"']+)", re.I),
         re.compile(r"<meta[^>]+content=[\"']([^\"']+)[\"'][^>]*property=[\"']og:image[\"']", re.I))


def _saved(host):
    v = host.store.get(SAVED_KEY, [])
    return v if isinstance(v, list) else []


def _skey(url):
    return str(url or "").split("#")[0].rstrip("/").lower()


def parse_meta(html):
    """Game page HTML -> {"id", "poster", "size", "version"} (best effort, empty when not found)."""
    html = html or ""
    ids = []
    for m in ID_RE.finditer(html):
        if m.group(1) not in ids:
            ids.append(m.group(1))
    poster = ""
    for rx in OG_RE:
        m = rx.search(html)
        if m:
            poster = H.unescape(m.group(1)).strip()
            break
    txt = _text(html[:300000])
    size = re.search(r"(?:File\s*)?Size\s*:?\s*([\d.,]+\s*(?:GB|MB))", txt, re.I)
    ver = re.search(r"\bVersion\s*:?\s*(v?\d+(?:\.\d+)+)", txt, re.I)
    return {"id": ", ".join(ids[:3]), "poster": poster,
            "size": size.group(1).strip() if size else "", "version": ver.group(1) if ver else ""}


def _mark_saved(host, url, state):
    try:
        items, k, changed = _saved(host), _skey(url), False
        for it in items:
            if _skey(it.get("url")) == k and SAVED_RANK.get(state, 0) > SAVED_RANK.get(it.get("state"), 0):
                it["state"] = state
                changed = True
        if changed:
            host.store.set(SAVED_KEY, items)
    except Exception:
        pass


def saved_screen(host, query=""):
    _close_web()
    items = _saved(host)
    host.title("Saved games (%d)" % len(items))
    q = host.input("Search name or ID", text=query)
    host.button("Search", lambda: host.replace(saved_screen, q.text.strip()))
    todo = sum(1 for it in items if not it.get("res"))
    got = [it for it in items if it.get("res")]
    if todo:
        host.button("Get links for all (%d games)" % todo, lambda: host.show(batch_screen))
    if got:
        host.button("Refresh all links (%d games)" % len(got), lambda: host.show(batch_screen, False, True))
        host.button("Copy all saved links (%d games)" % len(got), lambda: _copy_saved(host))
    host.status()
    needle = (query or "").lower()
    shown = [it for it in items if not needle or needle in (str(it.get("title")) + " " + str(it.get("id"))).lower()]
    if not items:
        host.text("The list is empty. Open a game in \"Browse dlpsgame.com\" and tap \"Add to saved list\".")
    elif not shown:
        host.text("Nothing matches.")
    for it in shown[:25]:
        meta = " | ".join(x for x in (it.get("id"), it.get("version"),
                                       (it.get("res") or {}).get("size_text") or it.get("size"),
                                       SAVED_NAME.get(it.get("state"), "Added")) if x)
        host.text("%s\n%s" % (it.get("title") or "Game", meta))
        u = it.get("url")
        if it.get("res"):
            host.row([("Show links", lambda it=it: host.show(show_results, it["res"], "",
                                                           "Saved copy of the links. Expired? Use Refresh.")),
                      ("Refresh", lambda u=u: host.show(run, u)),
                      ("Open page", lambda u=u: host.show(open_page_screen, u))])
        else:
            host.row([("Get links", lambda u=u: host.show(run, u)),
                      ("Open page", lambda u=u: host.show(open_page_screen, u))])
        host.row([("Gameplay video", lambda it=it: host.show(video_screen, it.get("title") or "")),
                  ("Next status", lambda u=u: _cycle_saved(host, u, query)),
                  ("Remove", lambda u=u: _remove_saved(host, u, query))])
    if len(shown) > 25:
        host.text("Showing 25 of %d. Use the search to narrow it." % len(shown))
    host.back_button("Back")


def _store_res(host, url, res):
    """Keep the links of a game that is in the saved list (and mark it 'Links taken')."""
    try:
        items, k, changed = _saved(host), _skey(url), False
        for it in items:
            if _skey(it.get("url")) == k:
                it["res"] = res
                if SAVED_RANK.get(it.get("state"), 0) < SAVED_RANK["links"]:
                    it["state"] = "links"
                changed = True
        if changed:
            host.store.set(SAVED_KEY, items)
    except Exception:
        pass


def _copy_saved(host):
    out = []
    for it in _saved(host):
        res = it.get("res")
        if not res:
            continue
        out.append("## %s %s" % (it.get("title") or "Game", it.get("id") or ""))
        for g in res["groups"]:
            if g["password"]:
                out.append("# %s | password: %s" % (g["title"][:60], g["password"]))
            out.extend(r[2] for r in g["rows"])
        out.append("")
    host.copy("\n".join(out))
    host.set_status("Copied the links of %d game(s)" % sum(1 for it in _saved(host) if it.get("res")))


def _bg_mid_ready(url, html, el):
    t = _bt_title(html)
    if "just a moment" in t:
        return False
    if cf_error(html):
        return True             # finished: the caller sees the error page and retries slower
    raw = expand(html)
    if parse_middle(raw)[0] or middle_subpages(raw, url):
        return True
    return el >= 25         # the page builds its link block with JS: wait a while


def _bg_run(urls, status, par=None):
    """Reads pages in hidden views (core/bg_fetch + BgPages, not browser tabs), BATCH_WORKERS at once.
    None = this app has no hidden pages (the old one-by-one way is used)."""
    try:
        from core import android_bg, bg_fetch
        from kivy.clock import Clock
        if not android_bg.supported():
            return None
    except Exception:
        return None
    par = max(1, min(BATCH_WORKERS, int(par or BATCH_WORKERS)))
    ev, box = threading.Event(), {}
    fe = bg_fetch.Fetcher(urls, _bg_mid_ready, android_bg.Backend(), parallel=par, timeout=70.0, stuck=20.0,
                          progress=lambda d, n: status("Reading the middle pages (%d at a time): %d/%d" % (par, d, n)),
                          finished=lambda r: (box.update(r), ev.set()))
    Clock.schedule_once(lambda _dt: fe.start(), 0)
    if not ev.wait(60 + 80 * ((len(urls) + par - 1) // par)):
        Clock.schedule_once(lambda _dt: fe.stop(), 0)
    return box or {"html": {}, "failed": {}, "challenge": "", "left": list(urls)}


def _bg_prefetch(host, todo, st):
    """All middle pages of the games in `todo` are read at the same time in hidden views and kept in WH, so the
    per-game search below finds them there. Returns (cf_host, cf_url) when a Cloudflare check has to be passed in
    the visible browser first, else None (also None when this app cannot do it: the old way runs)."""
    from concurrent.futures import ThreadPoolExecutor

    def mids(u):
        try:
            return [x[1] for g in parse_game(expand(_fetch(u, [], {}))) for x in g["items"]
                    if x[2] != "direct" and _is_intermediate(x[1])]
        except Exception:
            return []
    host.set_status("Looking for the middle pages of %d game(s)..." % len(todo))
    with ThreadPoolExecutor(max_workers=BATCH_WORKERS) as ex:
        want = [u for lst in ex.map(mids, todo) for u in lst]
    for _round in range(3):             # round 2/3: sub pages (one per host) found on a middle page
        want = list(dict.fromkeys(u for u in want if u not in WH))
        if not want or st["stop"]:
            return None
        par = BATCH_WORKERS if _round == 0 else 2      # the sub pages all sit on one host: ask fewer at once
        nxt, challenge, todo_now = [], "", want
        for attempt in range(3):
            r = _bg_run(todo_now, host.set_status, par)
            if r is None:
                return None
            challenge = challenge or r["challenge"]
            bad = []
            for url, html in r["html"].items():
                if cf_error(html):
                    bad.append(url)         # Cloudflare error 1015 page: not a real page, never kept
                    continue
                WH[url] = html
                raw = expand(html)
                if not parse_middle(raw)[0]:
                    nxt.extend(s[1] for s in middle_subpages(raw, url))
            if not bad or challenge or st["stop"]:
                break
            host.set_status("Cloudflare is rate limiting (error 1015): waiting 15 s, then %d page(s) again, one at a time" % len(bad))
            time.sleep(15)
            todo_now, par = bad, 1
        if challenge:
            return _host(challenge), challenge
        want = nxt
    return None


def batch_screen(host, resumed=False, refresh=False):
    """Several games at once (BATCH_WORKERS): read the page + middle pages and keep the links in the saved list."""
    _close_web()
    if not resumed:
        REFRESH["on"], REFRESH["done"] = bool(refresh), set()
        WH.clear()
    refresh = REFRESH["on"]
    if refresh:
        todo = [it["url"] for it in _saved(host) if it.get("res") and _skey(it["url"]) not in REFRESH["done"]]
    else:
        todo = [it["url"] for it in _saved(host) if not it.get("res")]
    host.title("Refreshing all links" if refresh else "Links for the whole list")
    host.status()
    if not todo:
        host.text("All games are refreshed." if refresh else "Every game in the list already has its links.")
        host.back_button("Back")
        return
    st = {"stop": False}
    if not resumed:
        CF["tries"] = 0
    host.set_status("Starting: %d game(s)..." % len(todo))

    def work():
        import queue
        from concurrent.futures import ThreadPoolExecutor
        try:
            cfn = _bg_prefetch(host, todo, st)
        except Exception:
            cfn = None
        if cfn:
            st["cur"] = todo[0]
            return 0, [], len(todo), cfn
        q = queue.Queue()
        for u in todo:
            q.put(u)
        out = {"ok": 0, "bad": [], "cf": None, "n": 0}

        def one():
            while not st["stop"] and out["cf"] is None:
                try:
                    u = q.get_nowait()
                except queue.Empty:
                    return
                name = u.rstrip("/").split("/")[-1][:45]
                TL.need = None
                res, msg = None, ""
                try:
                    res = collect(u, [])
                except Exception as e:
                    msg = str(e) if isinstance(e, Fail) else "%s: %s" % (type(e).__name__, e)
                if res and res["count"]:
                    with STORE_LOCK:
                        _store_res(host, u, res)
                        REFRESH["done"].add(_skey(u))
                        out["ok"] += 1
                        out["n"] += 1
                        CF["tries"] = 0
                elif TL.need:
                    # Cloudflare blocked this game: all workers stop, the check is passed once in the browser, then the rest continues
                    out["cf"] = out["cf"] or TL.need
                    st["cur"] = u
                    return
                else:
                    with STORE_LOCK:
                        out["n"] += 1
                        out["bad"].append("%s: %s" % (name, (msg or "no host links found")[:110]))
                host.set_status("%d/%d done (%d at a time)" % (out["n"], len(todo), BATCH_WORKERS))
                time.sleep(0.4)

        with ThreadPoolExecutor(max_workers=BATCH_WORKERS) as ex:
            for _ in range(BATCH_WORKERS):
                ex.submit(one)
        return out["ok"], out["bad"], len(todo), out["cf"]

    def done(data, err):
        if (data and not err and data[3] and PythonJavaClass is not None and CF.get("tries", 0) < 3
                and not st["stop"]):
            host.replace(cf_screen, st.get("cur") or todo[0], data[3][0], data[3][1], _batch_resume)
            return
        host.replace(batch_done, data, err)
    host.background(work, done=done)
    host.button("Stop", lambda: (st.update(stop=True), host.set_status("Stopping after this game...")))
    host.back_button("Back", to=lambda: (st.update(stop=True), host.back()))


def _batch_resume(host):
    batch_screen(host, True)


def batch_done(host, data, err):
    host.title("Refreshing all links" if REFRESH["on"] else "Links for the whole list")
    if err or not data:
        host.text("Failed: %s" % err)
    else:
        ok, bad, total = data[:3]
        if data[3]:
            bad = bad + ["Stopped: the Cloudflare check did not pass. Open \"Refresh Cloudflare cookie + get links\" "
                         "(or a VPN on/off change) and run this again; finished games keep their links."]
        host.text(("Done: %d of %d game(s) refreshed (a failed game keeps its old links).%s" if REFRESH["on"] else
                   "Done: %d of %d game(s) have their links now.%s") % (ok, total, ("\n\nProblems:\n" + "\n".join(bad)) if bad else ""))
    host.status()
    host.button("Open the saved list", lambda: host.replace(saved_screen))
    host.back_button("Back")


# ---- Links by type (Game / Update / DLC) ----

def kind_of(text):
    t = (text or "").lower()
    if re.search(r"\bdlcs?\b|add-?ons?\b|season pass|expansion", t):
        return "DLC"
    if re.search(r"\bupdates?\b|\bpatch|\bhotfix|backport", t):
        return "Update"
    return "Game"


def show_typed(host, res, report, saved):
    _close_web()
    host.title("%s - by type" % res["title"])
    counts = []
    for kind in ("Game", "Update", "DLC"):
        n = sum(len(g["rows"]) for g in res["groups"] if kind_of(g["title"]) == kind)
        counts.append("%s %d" % (kind, n))
    host.text(" | ".join(counts) + "\n* = this host has a Direct link button")
    host.status()
    host.button("Back to the normal list", lambda: host.replace(show_results, res, report, saved))
    shown = 0
    for kind in ("Game", "Update", "DLC"):
        gs = [g for g in res["groups"] if kind_of(g["title"]) == kind]
        if not gs:
            continue
        host.text("== %s ==" % kind)
        for g in gs:
            host.text(g["title"] + (("\nPassword: " + g["password"]) if g["password"] else ""))
            if g["note"]:
                host.text("Problem: " + g["note"])
            if g["password"]:
                host.button("Copy password", lambda p=g["password"]: (host.copy(p), host.set_status("Password copied")))
            for label, hn, u in g["rows"]:
                if shown >= MAX_BUTTONS:
                    break
                shown += 1
                ad = _adapter(u) is not None
                btns = [("Copy %s (%s)%s" % (hn, label, " *" if ad else ""),
                         lambda u=u: (host.copy(u), host.set_status("Copied"))),
                        ("Open", lambda u=u: host.open_url(u))]
                if ad:
                    btns.append(("Direct link", lambda u=u, hn=hn: host.show(direct_screen, hn, u)))
                host.row(btns)
    host.button("Add game (saved list)", lambda: _add_game(host, res))
    host.back_button("Back")


# ---- Gameplay video from YouTube (lowest quality) ----

VIDEO_QUALITY = "144p"      # download.yml takes the nearest + smallest format of this size
YT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
         "Chrome/124.0.0.0 Safari/537.36")


def _game_query(title):
    t = re.sub(r"[\[\(].*?[\]\)]", " ", title or "")
    t = re.sub(r"\b(ps[345]|ps vita|psp|pkg|download|free|iso|nsp|xci|rpcs3|(?:CUSA|PPSA|BLUS|BLES|NP\w{2})\d{4,6})\b",
               " ", t, flags=re.I)
    return re.sub(r"\s+", " ", t).strip()


def yt_find(q):
    hdr = {"User-Agent": YT_UA, "Accept-Language": "en-US,en;q=0.9", "Cookie": "CONSENT=YES+1; SOCS=CAI"}
    code, text = _http("GET", "https://www.youtube.com/results?hl=en&search_query=" + quote_plus(q + " gameplay"), hdr)
    if code >= 400:
        raise Fail("YouTube search: HTTP %s" % code)
    out = []
    for m in re.finditer(r'"videoRenderer":\{"videoId":"([\w-]{11})"', text):
        vid = m.group(1)
        if any(o["id"] == vid for o in out):
            continue
        t = re.search(r'"title":\{"runs":\[\{"text":"((?:[^"\\]|\\.)*)"', text[m.end():m.end() + 1500])
        name = vid
        if t:
            try:
                name = json.loads('"' + t.group(1) + '"')
            except Exception:
                name = t.group(1)
        out.append({"id": vid, "title": name})
        if len(out) >= 3:
            break
    if not out:
        raise Fail("No video found for: %s" % q)
    return out


def video_screen(host, title):
    _close_web()
    q = _game_query(title) or str(title)
    host.title("Gameplay video")
    host.text("Searching YouTube: %s gameplay" % q)
    host.status()

    def done(data, err):
        host.replace(video_result, q, data, str(err or "") if err or not data else "")
    host.background(yt_find, q, done=done)
    host.back_button("Back")


def video_result(host, q, found, err):
    host.title("Gameplay video")
    if not found:
        host.text("No video: %s" % err)
        host.back_button("Back")
        return
    host.text("Results for: %s gameplay\nDownload quality: %s (smallest)" % (q, VIDEO_QUALITY))
    host.status()
    for v in found:
        url = "https://www.youtube.com/watch?v=" + v["id"]
        host.text(v["title"])
        host.row([("Download %s" % VIDEO_QUALITY, lambda url=url, v=v: _start_video(host, url, v["title"])),
                  ("Open", lambda url=url: host.open_url(url)),
                  ("Copy link", lambda url=url: (host.copy(url), host.set_status("Copied")))])
    host.back_button("Back")


def _start_video(host, url, name):
    host.set_status("Starting the download workflow...")

    def work():
        return host.gh.dispatch("download.yml", {"video_url": url, "format_id": VIDEO_QUALITY,
                                                  "run_title": (name or "gameplay")[:60]}, ref="main")

    def done(rid, err):
        host.set_status(("Failed: %s" % err) if err else
                        "Started (run %s). The file appears in Release History when it finishes." % rid)
    host.background(work, done=done)


def _cycle_saved(host, url, query):
    items, k = _saved(host), _skey(url)
    order = ("added", "links", "downloaded")
    for it in items:
        if _skey(it.get("url")) == k:
            it["state"] = order[(order.index(it.get("state")) + 1) % 3] if it.get("state") in order else "links"
    host.store.set(SAVED_KEY, items)
    host.replace(saved_screen, query)


def _remove_saved(host, url, query):
    k = _skey(url)
    host.store.set(SAVED_KEY, [it for it in _saved(host) if _skey(it.get("url")) != k])
    host.replace(saved_screen, query)


# ---- Export all hosts (WebView) -> private repo yt-exports (group=dlpsgame in meta.json) ----

EXPORT_GROUP = "dlpsgame"
EXPORT_WAIT = 7        # seconds the page may run after it is loaded (its scripts call their APIs)
EXPORT_MAX = 90        # seconds for one host (a Cloudflare check included)

HOOK_JS = r"""(function(){if(window.__ytb){return "have";}var L=window.__ytb=[];function add(o){if(/255md\.com|plausible\.io|getclicky|doubleclick/i.test(String(o.url||""))){return;}if(L.length<200){L.push(o);}}
var of=window.fetch;
if(of){window.fetch=function(a,b){var u=(a&&a.url)?a.url:String(a);var m=(b&&b.method)?b.method:((a&&a.method)?a.method:"GET");var bd=(b&&b.body)?String(b.body).slice(0,5000):"";var p=of.apply(this,arguments);
p.then(function(r){var c=r.clone();c.text().then(function(t){add({type:"fetch",method:m,url:u,status:r.status,body:bd,resp:t.slice(0,20000)});}).catch(function(){add({type:"fetch",method:m,url:u,status:r.status,body:bd});});}).catch(function(){});return p;};}
var X=XMLHttpRequest.prototype,oo=X.open,os=X.send;
X.open=function(m,u){this.__m=m;this.__u=u;return oo.apply(this,arguments);};
X.send=function(b){var x=this;x.addEventListener("loadend",function(){var t="";try{if(x.responseType===""||x.responseType==="text"){t=String(x.responseText).slice(0,20000);}}catch(e){}add({type:"xhr",method:x.__m,url:String(x.__u),status:x.status,body:b?String(b).slice(0,5000):"",resp:t});});return os.apply(this,arguments);};
return "ok";})()"""

PROBE_JS = r"""JSON.stringify({rs:document.readyState,t:document.title,u:location.href,h:!!window.__ytb})"""

DUMP_JS = r"""(function(){var s={local:{},session:{}};
try{for(var i=0;i<localStorage.length;i++){var k=localStorage.key(i);s.local[k]=String(localStorage.getItem(k)).slice(0,5000);}}catch(e){}
try{for(var j=0;j<sessionStorage.length;j++){var q=sessionStorage.key(j);s.session[q]=String(sessionStorage.getItem(q)).slice(0,5000);}}catch(e){}
var res=[];try{res=performance.getEntriesByType("resource").slice(0,300).map(function(e){return {type:"resource",url:e.name,kind:e.initiatorType};});}catch(e){}
var h="";try{h=document.documentElement.outerHTML.slice(0,600000);}catch(e){}
return JSON.stringify({storage:s,hooked:window.__ytb||[],resources:res,url:location.href,title:document.title,html:h});})()"""


def _unq(raw):
    s = str(raw if raw is not None else "")
    if s in ("", "null"):
        return None
    try:
        v = json.loads(s)
        if isinstance(v, str):
            v = json.loads(v)
        return v
    except Exception:
        return None


def _eval_js(js, key):
    wv = W["web"]
    if wv is None:
        return

    def got(raw):
        if key:
            W[key] = _unq(raw)
    cb = _Value(got)
    _keep(cb)
    _ui(lambda: wv.evaluateJavascript(js, cb))


def _export_targets(res):
    """One link per file-host domain: [(host name, domain, url)]."""
    seen, out = set(), []
    for g in res["groups"]:
        for _label, hn, u in g["rows"]:
            d = _host(u)
            if d and d not in seen:
                seen.add(d)
                out.append((hn, d, u))
    return out


def _cookies_txt(url, ck):
    d = _host(url)
    lines = ["# Netscape HTTP Cookie File"]
    for part in (ck or "").split(";"):
        if "=" not in part:
            continue
        n, v = part.strip().split("=", 1)
        lines.append(".%s\tTRUE\t/\tFALSE\t0\t%s\t%s" % (d, n, v))
    return "\n".join(lines) + "\n"


def _export_pack(host, res, target, dump, state):
    """(folder, files) of one export, built with core/page_export.build_files; meta.json gets group=dlpsgame."""
    from core import page_export
    hn, _dom, url = target
    final = str(dump.get("url") or url)
    try:
        cm = host.android().autoclass("android.webkit.CookieManager").getInstance()
        ck = str(cm.getCookie(final) or "")
    except Exception:
        ck = ""
    net = list(dump.get("hooked") or []) + list(dump.get("resources") or [])
    storage = json.dumps(dump.get("storage") or {}, ensure_ascii=False)
    where, files = page_export.build_files(url, W["ua"], _cookies_txt(final, ck), net, [], storage,
                                           str(dump.get("html") or ""))
    try:
        meta = json.loads(files["meta.json"])
    except ValueError:
        meta = {}
    meta.update({"group": EXPORT_GROUP, "tool": "dlpsgame_links", "host_name": hn, "game": res["title"],
                 "final_url": final, "page_title": str(dump.get("title") or ""), "state": state,
                 "cookie_count": len([p for p in ck.split(";") if "=" in p]),
                 "hooked_calls": len(dump.get("hooked") or [])})
    files["meta.json"] = json.dumps(meta, ensure_ascii=False, indent=2)
    return where, files


EXPORT_DONE_KEY = "export_done"   # {domain: epoch of the last successful export}


def _exported(host):
    try:
        v = host.store.get(EXPORT_DONE_KEY, {})
    except Exception:
        v = {}
    return v if isinstance(v, dict) else {}


def _mark_exported(host, domain):
    try:
        v = _exported(host)
        v[domain] = int(time.time())
        host.store.set(EXPORT_DONE_KEY, v)
    except Exception:
        pass


def export_pick(host, res, sel=None):
    """Choose which hosts to export. Hosts exported before start unticked (shown with their date)."""
    targets = _export_targets(res)
    done = _exported(host)
    if sel is None:
        sel = [d for _hn, d, _u in targets if d not in done]
    chosen = set(sel)
    host.title("Export hosts: choose (%d of %d)" % (len(chosen), len(targets)))
    host.status()

    def toggle(d):
        n = set(chosen)
        n.symmetric_difference_update({d})
        host.replace(export_pick, res, sorted(n))

    def go():
        if not chosen:
            host.set_status("Choose at least one host")
            return
        host.show(export_screen, res, sorted(chosen))
    host.button("Start export (%d)" % len(chosen), go)
    host.button("Select all", lambda: host.replace(export_pick, res, [d for _h, d, _u in targets]))
    host.button("Select none", lambda: host.replace(export_pick, res, []))
    for hn, d, _u in targets:
        when = ""
        if d in done:
            try:
                when = "  (exported " + time.strftime("%m-%d", time.localtime(done[d])) + ")"
            except Exception:
                when = "  (exported before)"
        host.button("%s %s [%s]%s" % ("[x]" if d in chosen else "[ ]", hn, d, when), lambda d=d: toggle(d))
    host.back_button("Back")


def export_screen(host, res, only=None):
    """Opens one link of every file host in a real browser view of the app, waits until it is loaded
    (Cloudflare check included), reads cookies, storage, page HTML and the page's own API calls, and uploads
    them to the private repo yt-exports (group=dlpsgame in meta.json)."""
    targets = _export_targets(res)
    if only is not None:
        targets = [t for t in targets if t[1] in set(only)]
    if PythonJavaClass is None or host.android() is None or not targets:
        host.title("Not available")
        host.text("The browser view needs the Android WebView, so it only works on the phone.")
        host.back_button("Back")
        return
    st = {"i": 0, "stage": "load", "t0": time.time(), "t1": 0.0, "ready": None, "stop": False, "skip": False,
          "up": None, "msg": "", "log": [], "state": "", "where": ""}
    W["probe"] = None
    W["dump"] = None
    host.title("Export all hosts (%d)" % len(targets))
    host.status()
    host.set_status("Starting the browser view...")

    def cancel():
        st["stop"] = True
        _close_web()
        host.back()
    host.button("Skip this host", lambda: st.__setitem__("skip", True))
    host.button("Close window", cancel)
    anchor = host.back_button("Back (cancel)", to=cancel)
    _watch(host)

    def start(i):
        st.update(i=i, stage="load", t0=time.time(), ready=None, skip=False, up=None)
        W["probe"] = None
        W["dump"] = None
        _open_web(host, anchor, targets[i][2], targets[i][1], False)

    def nxt(note):
        st["log"].append("%s: %s" % (targets[st["i"]][1], note))
        if "->" in note:
            _mark_exported(host, targets[st["i"]][1])
        if st["i"] + 1 < len(targets):
            start(st["i"] + 1)
        else:
            st["stop"] = True
            _close_web()
            host.replace(export_done, st["log"])

    def tick():
        if st["stop"]:
            return
        if W["err"]:
            host.set_status("Browser error: " + W["err"].strip().splitlines()[-1][:110])
            W["err"] = None
        if st["skip"]:
            st["skip"] = False
            nxt("skipped")
            return
        now = time.time()
        tag = "%d/%d %s" % (st["i"] + 1, len(targets), targets[st["i"]][0])
        if st["stage"] == "load":
            if W["web"] is None:
                if now - st["t0"] > 8:
                    nxt("the browser view was not created")
                return
            el = now - st["t0"]
            pr = W["probe"] or {}
            title = str(pr.get("t") or "").lower()
            checking = "just a moment" in title or "attention required" in title
            rs = pr.get("rs")
            if rs in ("interactive", "complete") and not pr.get("h"):
                _eval_js(HOOK_JS, None)
            if rs == "complete" and not checking:
                if st["ready"] is None:
                    st["ready"] = now
            else:
                st["ready"] = None
            _eval_js(PROBE_JS, "probe")
            if (st["ready"] and now - st["ready"] >= EXPORT_WAIT) or el > EXPORT_MAX:
                st["state"] = "ok" if st["ready"] else "timeout: page not fully loaded or a check was not passed"
                st["stage"] = "collect"
                st["t1"] = now
                W["dump"] = None
                _eval_js(DUMP_JS, "dump")
            elif checking:
                host.set_status("%s: Cloudflare check... %d s. Tap the checkbox if it shows." % (tag, el))
            else:
                host.set_status("%s: loading and letting the page run... %d s" % (tag, el))
        elif st["stage"] == "collect":
            d = W["dump"]
            if d is None:
                if now - st["t1"] > 20:
                    nxt("could not read the page (no JavaScript answer)")
                else:
                    host.set_status("%s: reading the page..." % tag)
                return
            try:
                where, files = _export_pack(host, res, targets[st["i"]], d, st["state"])
            except Exception as e:
                nxt("pack failed: %s" % str(e)[:100])
                return
            st["where"] = where
            st["stage"] = "upload"
            st["t1"] = now
            st["up"] = None
            st["msg"] = "Uploading..."
            try:
                from services import page_export_service
                page_export_service.start_upload(where, files, lambda t: st.__setitem__("msg", t),
                                                 lambda r: st.__setitem__("up", r))
            except Exception as e:
                nxt("upload not started: %s" % str(e)[:100])
        elif st["stage"] == "upload":
            r = st["up"]
            if r is None:
                host.set_status("%s: %s" % (tag, st["msg"]))
                if now - st["t1"] > 120:
                    nxt("upload timed out")
                return
            if r.get("ok"):
                nxt("%s -> %s" % (st["state"], r.get("path")))
            else:
                nxt("upload failed: %s" % str(r.get("error"))[:120])
    host.every(1.0, tick)
    host.after(0.4, lambda: start(0))


LITE_JS = r"""JSON.stringify({hooked:(window.__ytb||[]).slice(-40),url:location.href,title:document.title})"""
HTML_JS = r"""JSON.stringify({hooked:(window.__ytb||[]).slice(-40),url:location.href,title:document.title,html:(document.documentElement.outerHTML||"").slice(0,300000)})"""


def _adapter(url):
    try:
        from labx import registry
        return registry.find(url)
    except Exception:
        return None


def _save_failed_dump(host, ad, d):
    """Failed direct-link run: keep the last page the adapter saw (tokens hidden) so the adapter can be fixed from it."""
    import threading
    try:
        keep = {"url": d.get("url"), "title": d.get("title"), "hooked": d.get("hooked") or [],
                "html": str(d.get("html") or "")[:200000]}
        text = _hide(json.dumps(keep, ensure_ascii=False, indent=1))
        text = re.sub(r'("(?:captcha|cf-turnstile-response)"\s*:\s*")[^"]+', r"\1<hidden>", text)
    except Exception:
        return
    path = "diag-results/dlpsgame-host-%s.json" % (re.sub(r"\W+", "", str(getattr(ad, "NAME", "host")).lower()) or "host")
    threading.Thread(target=lambda: _save_path(host, path, text), daemon=True).start()


def direct_screen(host, hn, url):
    """Opens the host page in the browser view and lets the host adapter (lab/hosts/<host>.py) read the direct link
    from what the page itself asks for (hooked fetch/XHR answers)."""
    ad = _adapter(url)
    if PythonJavaClass is None or host.android() is None or ad is None:
        host.title("Not available")
        host.text("This needs the Android WebView and a host adapter for this site.")
        host.back_button("Back")
        return
    st = {"t0": time.time(), "clicked": False, "stop": False, "last": 0.0, "ck": 0.0, "dump": None}
    limit = int(getattr(ad, "WAIT", 40))
    W["probe"] = None
    W["dump"] = None
    host.title("%s: direct link" % hn)
    host.status()
    host.set_status("Opening the page in the browser view...")

    def cancel():
        st["stop"] = True
        _close_web()
        if st.get("dump"):          # cancelled by hand: still keep the last page seen
            _save_failed_dump(host, ad, st["dump"])
        host.back()
    def reload_page():
        # page stuck / check box never showed: load the same page again and give it a fresh time window
        wv = W.get("web")
        if wv is None or st["stop"]:
            return
        st.update({"t0": time.time(), "clicked": False, "last": 0.0, "ck": 0.0, "dump": None})
        W["probe"] = None
        W["dump"] = None
        _ui(lambda: wv.loadUrl(url))
        host.set_status("%s: reloading the page..." % hn)
    host.button("Reload page", reload_page)
    host.button("Close window", cancel)
    anchor = host.back_button("Back (cancel)", to=cancel)
    _watch(host)

    def finish(found, err):
        st["stop"] = True
        _close_web()
        if not found and st.get("dump"):
            _save_failed_dump(host, ad, st["dump"])
        host.replace(direct_result, hn, found, err, url)

    def tick():
        if st["stop"]:
            return
        if W["err"]:
            host.set_status("Browser error: " + W["err"].strip().splitlines()[-1][:110])
            W["err"] = None
        now = time.time()
        el = now - st["t0"]
        if W["web"] is None:
            if el > 8:
                finish(None, "the browser view was not created")
            return
        pr = W["probe"] or {}
        rs = pr.get("rs")
        if rs in ("interactive", "complete") and not pr.get("h"):
            _eval_js(HOOK_JS, None)
        js = str(getattr(ad, "CLICK_JS", "") or "")
        if rs == "complete" and js:
            if getattr(ad, "CLICK_EACH", False):
                if now - st["ck"] >= 4.0:      # the button may appear late or on the next page: click again
                    st["ck"] = now
                    _eval_js(js, None)
            elif not st["clicked"]:
                st["clicked"] = True
                _eval_js(js, None)
        d, W["dump"] = W["dump"], None
        if d is not None:
            st["dump"] = d
            try:
                found = ad.extract(d)
            except Exception as e:
                found = None
                host.set_status("Adapter error: %s" % str(e)[:100])
            if found:
                finish(found, "")
                return
        _eval_js(PROBE_JS, "probe")
        if rs in ("interactive", "complete") and now - st["last"] >= 2.0:
            st["last"] = now
            _eval_js(HTML_JS if getattr(ad, "NEEDS_HTML", False) else LITE_JS, "dump")
        if el > limit:
            finish(None, "no direct link seen in %d s (the page may need a tap on a check box, or it changed)" % limit)
        else:
            host.set_status("%s: waiting for the link... %d s. Tap the check box if one shows." % (hn, el))
    host.every(1.0, tick)
    host.after(0.4, lambda: _open_web(host, anchor, url, _host(url), False))


def _upload_direct(host, direct, name, page_url):
    """Send the direct link to the 'Upload File' workflow (file -> GitHub Release)."""
    host.set_status("Starting the upload workflow...")

    def work():
        inp = {"file_url": direct, "run_title": (name or "game")[:60]}
        if page_url:
            inp["referer"] = page_url
        return host.gh.dispatch("upload-file.yml", inp, ref="main")

    def done(rid, err):
        host.set_status(("Failed: %s" % err) if err else
                        "Started (run %s). The file appears in Release History when it finishes." % rid)
    host.background(work, done=done)


def direct_result(host, hn, found, err, page_url=""):
    _close_web()
    host.title("%s: direct link" % hn)
    if not found:
        host.text("No direct link: %s" % err)
        host.back_button("Back")
        return
    direct = found["direct"]
    host.text("%s\n%s\n%s" % (found.get("name") or "file", direct[:90] + ("..." if len(direct) > 90 else ""),
                              found.get("note") or ""))
    host.status()
    host.button("Copy direct link", lambda: (host.copy(direct), host.set_status("Copied")))
    host.button("Share direct link", lambda: host.share_text(direct))
    host.button("Open", lambda: host.open_url(direct))
    host.button("Upload to GitHub", lambda: _upload_direct(host, direct, found.get("name") or hn, page_url))
    host.back_button("Back")


def export_done(host, log):
    _close_web()
    bad = [x for x in log if "->" not in x]
    host.title("Export done: %d ok, %d problem(s)" % (len(log) - len(bad), len(bad)))
    host.text("Saved in the private repo yt-exports, group=%s in meta.json.\n\n%s" % (EXPORT_GROUP, "\n".join(log)))
    host.status()
    host.button("Copy summary", lambda: (host.copy("\n".join(log)), host.set_status("Copied")))
    host.back_button("Back")


def show_error(host, msg, report, saved):
    _close_web()
    host.title("Failed")
    host.text(msg)
    host.text(saved)
    host.status()
    host.button("Copy log", lambda: (host.copy(report), host.set_status("Log copied")))
    host.text("Last lines of the log:\n" + "\n".join(report.splitlines()[-12:]))
    host.back_button("Back")


def _add_game(host, res):
    """'Add game' button: put this game (with the links already taken) into the Saved games list."""
    url = str(res.get("page") or "")
    if not url:
        host.set_status("This result has no page link. Run 'Get links' again, then add it.")
        return
    items = _saved(host)
    if any(_skey(it.get("url")) == _skey(url) for it in items):
        host.set_status("Already in the saved list.")
        return
    meta = dict(res.get("meta") or {})
    meta.update({"url": url, "title": res.get("title") or "Game", "added": int(time.time()),
                 "state": "links", "res": res})
    items.append(meta)
    host.store.set(SAVED_KEY, items)
    host.set_status("Game added to the saved list (%d)." % len(items))


def show_results(host, res, report, saved):
    _close_web()
    host.title("%s (%d link)" % (res["title"], res["count"]))
    host.text(saved)
    if res.get("size_text"):
        host.text("Size: " + res["size_text"])
    allrows = [r for g in res["groups"] for r in g["rows"]]
    full = "\n".join("%s | %s | %s" % tuple(r[:3]) for r in allrows)
    urls = "\n".join(r[2] for r in allrows)
    host.status()
    if allrows:
        host.button("Copy all links", lambda: (host.copy(urls), host.set_status("Copied %d links" % len(allrows))))
        host.button("Share links", lambda: host.share_text(full))
    host.button("By type (Game / Update / DLC)", lambda: host.replace(show_typed, res, report, saved))
    host.button("Gameplay video (lowest quality)", lambda: host.show(video_screen, res["title"]))
    host.button("Copy log", lambda: (host.copy(report), host.set_status("Log copied")))
    targets = _export_targets(res)
    if targets and PythonJavaClass is not None:
        host.button("Export all hosts (%d) to yt-exports" % len(targets), lambda: host.show(export_pick, res))
    shown = 0
    for g in res["groups"]:
        host.text(g["title"] + ("\nPassword: " + g["password"] if g["password"] else ""))
        if g["note"]:
            host.text("Problem: " + g["note"])
        if g["password"]:
            host.button("Copy password", lambda p=g["password"]: (host.copy(p), host.set_status("Password copied")))
        for label, hn, u in g["rows"]:
            if shown >= MAX_BUTTONS:
                break
            shown += 1
            btns = [("Copy %s (%s)" % (hn, label), lambda u=u: (host.copy(u), host.set_status("Copied"))),
                    ("Open", lambda u=u: host.open_url(u))]
            if _adapter(u) is not None:
                btns.append(("Direct link", lambda u=u, hn=hn: host.show(direct_screen, hn, u)))
            host.row(btns)
    host.button("Add game (saved list)", lambda: _add_game(host, res))
    host.back_button("Back")
