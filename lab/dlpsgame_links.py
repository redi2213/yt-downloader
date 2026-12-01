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
import time
import traceback
from urllib.parse import urlparse, parse_qs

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
        clean = re.sub(r"[\s:–\-—|]+", "", between)
        if cur is None or len(clean) > 3:
            title = between[-110:].strip(" :–-—|")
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
    hdr = {"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8", "Accept-Language": "en-US,en;q=0.9"}
    use_cookie = _is_intermediate(url)
    for attempt in (1, 2):
        h = dict(hdr)
        if use_cookie:
            if host not in cache:
                cache[host] = _export_cookie(host, log)
            ex = cache[host]
            if ex.get("cookie"):
                h["Cookie"] = ex["cookie"]
                if ex.get("ua"):
                    h["User-Agent"] = ex["ua"]
        code, text = _http("GET", url, h)
        log.append("GET %s -> HTTP %s, %d bytes%s" % (_hide(url)[:110], code, len(text), " (cookie)" if "Cookie" in h else ""))
        if not is_challenge(code, text):
            if code >= 400:
                raise Fail("%s: HTTP %s" % (host, code))
            return text
        if use_cookie:
            raise Fail("Cloudflare check on %s again: open https://%s/ in the Browser, pass the check, wait for the page, "
                       "then Export cookies > Full page export, and run again (cookie is tied to this phone's IP and browser)"
                       % (host, host))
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
                    r, pw = parse_middle(expand(_fetch(url, log, cache)))
                    middle[url] = (r, pw, "")
                    log.append("  middle page %s: %d link(s)%s" % (_host(url), len(r), ", password found" if pw else ""))
                    if not r:
                        middle[url] = (r, pw, "no links found on the middle page")
                except Fail as e:
                    middle[url] = ([], "", str(e))
                    problems.append(str(e))
            r, pw, err = middle[url]
            rows.extend(x for x in r if all(x[2] != y[2] for y in rows))
            password = password or pw
            note = note or err
        out.append({"title": g["title"], "rows": rows, "password": password, "note": note})
    return {"title": title, "groups": out, "problems": problems,
            "count": sum(len(g["rows"]) for g in out)}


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


# ---- screens ----

def build(host):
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
    host.status()
    host.back_button("Back")


def run(host, page):
    host.title("Getting the links")
    host.status()
    host.set_status("Reading the game page and the middle pages... (about 10-30 seconds)")
    log = []

    def work():
        result, error = None, ""
        try:
            result = collect(page, log)
        except Exception as e:
            error = str(e) if isinstance(e, Fail) else "%s: %s" % (type(e).__name__, e)
            if not isinstance(e, Fail):
                log.append(traceback.format_exc())
        report = _report(host, page, log, result, error)
        return {"result": result, "error": error, "report": report, "saved": _save(host, report)}

    def done(data, err):
        if err or not data:
            host.replace(show_error, "Plugin crashed: %s" % err, "\n".join(log), "not saved")
        elif data["error"]:
            host.replace(show_error, data["error"], data["report"], data["saved"])
        else:
            host.replace(show_results, data["result"], data["report"], data["saved"])

    host.background(work, done=done)
    host.back_button("Back")


def show_error(host, msg, report, saved):
    host.title("Failed")
    host.text(msg)
    host.text(saved)
    host.status()
    host.button("Copy log", lambda: (host.copy(report), host.set_status("Log copied")))
    host.text("Last lines of the log:\n" + "\n".join(report.splitlines()[-12:]))
    host.back_button("Back")


def show_results(host, res, report, saved):
    host.title("%s (%d link)" % (res["title"], res["count"]))
    host.text(saved)
    allrows = [r for g in res["groups"] for r in g["rows"]]
    full = "\n".join("%s | %s | %s" % r for r in allrows)
    urls = "\n".join(r[2] for r in allrows)
    host.status()
    if allrows:
        host.button("Copy all links", lambda: (host.copy(urls), host.set_status("Copied %d links" % len(allrows))))
        host.button("Share links", lambda: host.share_text(full))
    host.button("Copy log", lambda: (host.copy(report), host.set_status("Log copied")))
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
            host.row([("Copy %s (%s)" % (hn, label), lambda u=u: (host.copy(u), host.set_status("Copied"))),
                      ("Open", lambda u=u: host.open_url(u))])
    host.back_button("Back")
