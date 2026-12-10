"""Lab: Diagnostics. Test buttons whose result is saved in the repo (no build needed).

Every button runs a check on this phone, shows the result here (with Copy) and
saves it to the config branch: diag-results/latest.txt (plus a timestamped copy,
last 20 kept). Claude reads that file, so nothing has to be pasted.

To add a check: write step_xxx(host) -> str and add it to STEPS (end of file).
Tokens, cookies and Authorization headers are hidden before saving.
"""
import base64
import html as _html
import inspect
import json
import os
import platform
import re
import sys
import time
import urllib.parse as _up

REPO = "redi2213/yt-downloader"
API = "https://api.github.com/repos/" + REPO
RESULT_BRANCH = "config"
RESULT_DIR = "diag-results"
KEEP = 20
MAX_STEP = 6000
MAX_TOTAL = 24000

_LAST = {"report": "", "saved": ""}
_PROBE = {"page": "", "media": [], "cookies": ""}
JOB_PATH = "diag-jobs/next.json"
VERSION = "2026-12-10a"
AUTO_ENV = "YTB_DIAG_AUTO"   # process-wide token of the running auto loop (survives plugin reload)
POLL_S = 15                  # seconds between checks of diag-jobs/next.json

_HIDE = [
    (re.compile(r"(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"), "<token>"),
    (re.compile(r"(?i)\b(authorization|cookie|set-cookie|x-api-key)\b\s*[:=]\s*[^\n]+"), r"\1: <hidden>"),
    (re.compile(r"(?i)([?&;][\w-]*(?:token|key|secret|passw|sig|session|auth)[\w-]*)=[^&\s\"']+"), r"\1=<hidden>"),
]


def _hide(text):
    text = str(text)
    for rx, rep in _HIDE:
        text = rx.sub(rep, text)
    return text


# ---------------------------------------------------------------- steps
def step_env(host):
    out = ["time_utc: " + time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
           "python: " + sys.version.split()[0],
           "platform: %s / %s" % (sys.platform, platform.machine())]
    try:
        import kivy
        out.append("kivy: " + str(kivy.__version__))
    except Exception as e:
        out.append("kivy: n/a (%s)" % str(e)[:60])
    try:
        st = os.statvfs(os.getcwd())
        out.append("free_space_mb: %d" % (st.f_bavail * st.f_frsize // 1048576))
    except Exception as e:
        out.append("free_space_mb: n/a (%s)" % str(e)[:60])
    return "\n".join(out)


def step_ytdlp(host):
    try:
        from yt_dlp.version import __version__
        return "yt_dlp: " + str(__version__)
    except Exception as e:
        return "yt_dlp: not available (%s)" % str(e)[:100]


_NET = [("github_api", "https://api.github.com/zen"),
        ("youtube", "https://www.youtube.com/generate_204"),
        ("google", "https://www.google.com/generate_204")]


def step_net(host):
    out = []
    for name, url in _NET:
        t = time.time()
        try:
            r = host.get(url)
            out.append("%s: HTTP %s in %d ms" % (name, getattr(r, "status_code", "?"), (time.time() - t) * 1000))
        except Exception as e:
            out.append("%s: FAILED %s: %s" % (name, type(e).__name__, str(e)[:100]))
    return "\n".join(out)


def step_github(host):
    out = []
    r = host.gh.request("GET", API).json()
    out.append("repo: %s private=%s default_branch=%s" % (r.get("full_name"), r.get("private"), r.get("default_branch")))
    out.append("permissions: %s" % (r.get("permissions"),))
    try:
        core = host.gh.request("GET", "https://api.github.com/rate_limit").json()["resources"]["core"]
        out.append("rate_limit: %s of %s left" % (core.get("remaining"), core.get("limit")))
    except Exception as e:
        out.append("rate_limit: FAILED %s" % str(e)[:80])
    try:
        names = [b.get("name") for b in host.gh.request("GET", API + "/branches?per_page=30").json()]
        out.append("branches: " + ", ".join(names))
    except Exception as e:
        out.append("branches: FAILED %s" % str(e)[:80])
    return "\n".join(out)


def step_runs(host):
    runs = host.gh.request("GET", API + "/actions/runs?per_page=8").json().get("workflow_runs", [])
    out = []
    for w in runs:
        out.append("%s | %s/%s | %s | %s | %s" % (w.get("name"), w.get("status"), w.get("conclusion"),
                                                  w.get("head_branch"), w.get("created_at"), w.get("html_url")))
    return "\n".join(out) or "no runs"


def step_lablogs(host):
    items = host.gh.request("GET", API + "/contents/lab-logs?ref=" + RESULT_BRANCH).json()
    names = sorted(i.get("name", "") for i in items)
    return "count: %d\nlast 5 by name:\n%s" % (len(names), "\n".join(names[-5:]))


_UA = {"User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Mobile Safari/537.36"}
_MEDIA = re.compile(r"""https?://[^\s"'<>\\]+?\.(?:m3u8|mp4|webm|mpd|mkv)(?:\?[^\s"'<>\\]*)?""", re.I)


def _fetch(host, url):
    try:
        return host.get(url, headers=_UA)
    except TypeError:
        return host.get(url)


def _cookie_header(r):
    try:
        return "; ".join("%s=%s" % (k, v) for k, v in r.cookies.items())
    except Exception:
        return ""


def _uniq(items, n=15):
    seen = []
    for i in items:
        i = i.replace("&amp;", "&").strip()
        if i and i not in seen:
            seen.append(i)
    return seen[:n]


def step_probe(host, url):
    if not url.startswith("http"):
        return "No valid URL (must start with http)"
    r = _fetch(host, url)
    body = getattr(r, "text", "") or ""
    try:
        ctype = r.headers.get("content-type", "?")
    except Exception:
        ctype = "?"
    out = ["url: " + url, "HTTP %s, %d chars, content-type: %s" % (getattr(r, "status_code", "?"), len(body), ctype)]
    m = re.search(r"(?is)<title[^>]*>(.*?)</title>", body)
    out.append("title: " + (_html.unescape(m.group(1)).strip()[:120] if m else "-"))
    txt = body.replace("\\/", "/")
    sections = [
        ("meta og:video / twitter:player", re.findall(r"(?i)<meta[^>]+(?:og:video[\w:]*|twitter:player[\w:]*)[^>]*content=[\"']([^\"']+)", txt)),
        ("video/source src", re.findall(r"(?i)<(?:video|source)[^>]+src=[\"']([^\"']+)", txt)),
        ("iframe src", re.findall(r"(?i)<iframe[^>]+src=[\"']([^\"']+)", txt)),
        ("media urls in page", _MEDIA.findall(txt)),
        ("JSON/JS video keys", re.findall(r"(?i)[\"']?(?:contentUrl|embedUrl|video_url|videoUrl|stream_url|hls|file)[\"']?\s*[:=]\s*[\"']([^\"']+)", txt)),
        ("external scripts", re.findall(r"(?i)<script[^>]+src=[\"']([^\"']+)", txt)),
    ]
    _PROBE["page"] = url
    _PROBE["body"] = body
    _PROBE["cookies"] = _cookie_header(r)
    out.append("cookies from page: %s" % (", ".join(c.split("=")[0] for c in _PROBE["cookies"].split("; ")) if _PROBE["cookies"] else "none"))
    try:
        sc = r.headers.get("set-cookie", "")
    except Exception:
        sc = ""
    out.append("set-cookie names: %s" % (", ".join(re.findall(r"(?:^|,\s*)([\w.-]+)=", sc)) or "none"))
    _PROBE["media"] = _uniq(_MEDIA.findall(txt))
    found = False
    for name, items in sections:
        items = _uniq(items)
        if items and not name.startswith("external"):
            found = True
        out.append("%s (%d):" % (name, len(items)))
        out.extend("  " + i[:200] for i in items)
    out.append("inline scripts: %d" % len(re.findall(r"(?i)<script(?![^>]*\bsrc=)", body)))
    if not found:
        out.append("NOTE: no video clue in the static HTML; it is probably loaded by JavaScript (needs Page Sniffer / network log).")
    return "\n".join(out)


def _call(fn, host, args):
    try:
        params = inspect.signature(fn).parameters
    except Exception:
        params = {}
    return fn(host, **dict((k, v) for k, v in args.items() if k in params))


def step_media_test(host, url="", referer="", count=3):
    """Fetches only the first 1 KB of each media link (stream) and shows what the server answers."""
    urls = [url] if url and url != "auto" else list(_PROBE["media"])
    if not urls:
        return "no media URL (run probe first in the same job, or give url)"
    ref = referer or _PROBE["page"]
    cookie = _PROBE.get("cookies", "")
    out = ["referer: %s" % (ref or "-"), "cookie sent: %s" % ("yes" if cookie else "no")]
    for n, u in enumerate(urls[:int(count)]):
        variants = [("rnd+ref+range", ref, cookie, True)]
        if n == 0:
            variants += [("rnd+ref+kt_tcookie", ref, (cookie + "; " if cookie else "") + "kt_tcookie=1", True), ("no rnd, ref+range", ref, cookie, True), ("bare, no ref/cookie", "", "", True)]
        for name, rf, ck, rng in variants:
            h = dict(_UA)
            if rng:
                h["Range"] = "bytes=0-1023"
            if rf:
                h["Referer"] = rf
            if ck:
                h["Cookie"] = ck
            if name.startswith("video"):
                h.update({"Accept": "*/*", "Sec-Fetch-Dest": "video", "Sec-Fetch-Mode": "no-cors", "Sec-Fetch-Site": "same-origin"})
            uu = u
            if name.startswith("rnd"):
                uu = u + ("&" if "?" in u else "?") + "rnd=%d" % int(time.time() * 1000)
            label = "%s [%s]" % (uu[:170], name)
            try:
                r = host.get(uu, headers=h, stream=True)
            except TypeError:
                out.append("%s -> skipped: host.get has no headers/stream support (would download the whole file)" % label)
                break
            except Exception as e:
                out.append("%s -> FAILED %s: %s" % (label, type(e).__name__, str(e)[:100]))
                continue
            head = b""
            try:
                head = next(r.iter_content(1024))
            except Exception:
                pass
            try:
                hd = r.headers
                info = " ".join("%s=%s" % (k, str(hd.get(k))[:80]) for k in
                                ("content-type", "content-length", "content-range", "server", "location", "content-disposition") if hd.get(k))
            except Exception:
                info = "headers n/a"
            try:
                r.close()
            except Exception:
                pass
            is_mp4 = head[4:8] == b"ftyp"
            body = "" if is_mp4 else " body=%r" % head[:120]
            out.append("%s -> HTTP %s %s first_bytes=%d ftyp=%s%s" % (label, getattr(r, "status_code", "?"), info, len(head), is_mp4, body))
    return "\n".join(out)


def step_context(host, pattern="get_stream", url="", width=250, limit=3):
    """Shows the text around matches of a regex, in the probed page or in another file (relative path ok)."""
    if url:
        target = _up.urljoin(_PROBE["page"] or url, url)
        r = _fetch(host, target)
        body = getattr(r, "text", "") or ""
        head = "%s: HTTP %s, %d chars" % (target, getattr(r, "status_code", "?"), len(body))
    else:
        body = _PROBE.get("body", "")
        head = "page (from probe), %d chars" % len(body)
    if not body:
        return head + "\nno content (run probe first)"
    out = [head]
    last_end = -1
    seen = 0
    for m in re.finditer(pattern, body, re.I):
        if m.start() < last_end:
            continue
        a = max(0, m.start() - int(width))
        b = min(len(body), m.end() + int(width))
        out.append("--- match at %d ---\n%s" % (m.start(), body[a:b].replace("\n", " ")))
        last_end = b
        seen += 1
        if seen >= int(limit):
            break
    if not seen:
        out.append("no match for: " + pattern)
    return "\n".join(out)


def _show_hdrs(hd):
    try:
        return " ".join("%s=%s" % (k, str(hd.get(k))[:100]) for k in
                        ("content-type", "content-length", "content-range", "server", "location", "content-disposition") if hd.get(k))
    except Exception:
        return "headers n/a"


def _hops(url, headers, limit):
    """Follows redirects by hand with `requests` (redirects off): every hop = status, Location, key headers."""
    import requests
    out, cur = [], url
    for i in range(int(limit)):
        try:
            r = requests.get(cur, headers=headers, allow_redirects=False, stream=True, timeout=20)
        except Exception as e:
            out.append("   hop %d -> FAILED %s: %s" % (i, type(e).__name__, str(e)[:120]))
            break
        head = b""
        if r.status_code < 300:
            try:
                head = next(r.iter_content(16))
            except Exception:
                pass
        loc = r.headers.get("Location")
        out.append("   hop %d %s -> HTTP %s %s%s" % (i, cur[:80], r.status_code, _show_hdrs(r.headers),
                                                  "" if loc else " first=%r" % head[:8]))
        r.close()
        if r.status_code in (301, 302, 303, 307, 308) and loc:
            cur = _up.urljoin(cur, loc)
            continue
        break
    else:
        out.append("   (stopped after %d hops)" % int(limit))
    return out


def _followed(url, headers):
    """Same request with automatic redirects: where it ends (requests) and what yt-dlp's urlopen reports."""
    out = []
    try:
        import requests
        r = requests.get(url, headers=headers, stream=True, timeout=20)
        out.append("   requests+redirects -> HTTP %s final=%s via=%s %s" % (
            r.status_code, r.url[:150], [h.status_code for h in r.history], _show_hdrs(r.headers)))
        r.close()
    except Exception as e:
        out.append("   requests+redirects -> FAILED %s: %s" % (type(e).__name__, str(e)[:120]))
    try:
        import yt_dlp
        from yt_dlp.networking import Request
        ydl = yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "socket_timeout": 20})
        with ydl.urlopen(Request(url, headers=headers)) as r:
            fin = getattr(r, "url", None) or (r.geturl() if hasattr(r, "geturl") else "")
            out.append("   yt-dlp urlopen -> status=%s final=%s same_as_input=%s %s" % (
                getattr(r, "status", "?"), str(fin)[:150], str(fin) == url, _show_hdrs(r.headers)))
    except Exception as e:
        out.append("   yt-dlp urlopen -> FAILED %s: %s" % (type(e).__name__, str(e)[:120]))
    return out


_CHROME = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")


def step_redirects(host, url="", referer="", count=2, hops=8):
    """Follows the redirects of get_stream links hop by hop (requests, redirects off), then with automatic
    redirects (requests and yt-dlp urlopen = what Link Lab uses), for several header variants. Put it after probe."""
    urls = [url] if url and url != "auto" else list(_PROBE["media"])
    if not urls:
        return "no media URL (run probe first in the same job, or give url)"
    ref = referer or _PROBE["page"]
    ck = _PROBE.get("cookies", "")
    variants = [("short UA + Range + Referer (as _phone_final_url)", {"User-Agent": "Mozilla/5.0", "Range": "bytes=0-0", "Referer": ref}),
                ("Chrome UA + Range + Referer", {"User-Agent": _CHROME, "Range": "bytes=0-0", "Referer": ref}),
                ("Chrome UA + Referer, no Range", {"User-Agent": _CHROME, "Referer": ref})]
    if ck:
        variants.append(("Chrome UA + Range + Referer + page cookie", {"User-Agent": _CHROME, "Range": "bytes=0-0", "Referer": ref, "Cookie": ck}))
    out = ["referer: %s | page cookie: %s" % (ref or "-", "yes" if ck else "no")]
    for u in urls[:int(count)]:
        out.append("== %s" % u[:120])
        for name, h in variants:
            out.append("  [%s]" % name)
            out.extend(_hops(u, h, hops))
            out.extend(_followed(u, h))
    return "\n".join(out)


def _cnames(c):
    return sorted(set(x.split("=")[0].strip() for x in (c or "").split(";") if "=" in x))


def _resp_line(tag, r):
    try:
        hist = [h.status_code for h in r.history]
        return "   %s -> HTTP %s final=%s via=%s cookies_sent=%s %s" % (
            tag, r.status_code, r.url[:110], hist, _cnames(r.request.headers.get("Cookie")), _show_hdrs(r.headers))
    except Exception as e:
        return "   %s -> %s: %s" % (tag, type(e).__name__, str(e)[:100])


def step_session_test(host, url="", count=2):
    """Does get_stream need the cookies the page itself sets? Three ways to read the page and then the fresh
    get_stream links: host.get (the app's long-lived session), a brand-new requests.Session, one yt-dlp
    YoutubeDL (like Link Lab). Each prints status, final address after redirects, cookie names sent."""
    page = url or _PROBE["page"]
    if not page:
        return "no url (give url of the video page)"
    n = int(count)
    out = ["page: " + page]

    def links(text):
        return _uniq(_MEDIA.findall((text or "").replace("\\/", "/")))[:n]

    # A) host.get: the app's session (keeps cookies between calls)
    out.append("[A host.get session]")
    try:
        r = host.get(page, headers=_UA)
        ls = links(getattr(r, "text", ""))
        out.append("   page HTTP %s, links=%d, cookies_sent=%s, set-cookie names=%s" % (
            getattr(r, "status_code", "?"), len(ls), _cnames(r.request.headers.get("Cookie")),
            re.findall(r"(?:^|,\s*)([\w.-]+)=", r.headers.get("set-cookie", "")) or "none"))
        for u in ls:
            h = dict(_UA, Range="bytes=0-0", Referer=page)
            rr = host.get(u, headers=h, stream=True)
            out.append(_resp_line(u.split("/get_stream/")[-1][:14], rr))
            rr.close()
    except Exception as e:
        out.append("   FAILED %s: %s" % (type(e).__name__, str(e)[:120]))

    # B) a brand-new requests session
    out.append("[B new requests.Session: page, then links]")
    try:
        import requests
        s = requests.Session()
        r = s.get(page, headers=_UA, timeout=20)
        ls = links(r.text)
        out.append("   page HTTP %s, links=%d, session cookies=%s" % (r.status_code, len(ls), sorted(s.cookies.keys())))
        for u in ls:
            rr = s.get(u, headers=dict(_UA, Range="bytes=0-0", Referer=page), stream=True, timeout=20)
            out.append(_resp_line(u.split("/get_stream/")[-1][:14], rr))
            rr.close()
    except Exception as e:
        out.append("   FAILED %s: %s" % (type(e).__name__, str(e)[:120]))

    # C) one yt-dlp YoutubeDL object: page, then links (what Link Lab does)
    out.append("[C one yt-dlp YoutubeDL: page, then links]")
    try:
        import yt_dlp
        from yt_dlp.networking import Request
        ydl = yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "socket_timeout": 20})
        with ydl.urlopen(Request(page, headers={"User-Agent": _CHROME})) as r:
            text = r.read(2000000).decode("utf-8", "replace")
        ls = links(text)
        out.append("   page links=%d, jar cookies=%s" % (len(ls), sorted(set(c.name for c in ydl.cookiejar))))
        for u in ls:
            with ydl.urlopen(Request(u, headers={"User-Agent": "Mozilla/5.0", "Range": "bytes=0-0", "Referer": page})) as r:
                fin = getattr(r, "url", "") or ""
                out.append("   %s -> status=%s final=%s same=%s %s" % (u.split("/get_stream/")[-1][:14], getattr(r, "status", "?"),
                                                                    str(fin)[:110], str(fin) == u, _show_hdrs(r.headers)))
    except Exception as e:
        out.append("   FAILED %s: %s" % (type(e).__name__, str(e)[:120]))
    return "\n".join(out)


def step_net_identity(host, site="www.thepornbang.com"):
    """Which network the phone is on right now: country and provider (no IP address is printed, the repo is
    public), IPv4/IPv6, proxy settings in the environment, and the address family the site resolves to."""
    out = []
    try:
        j = host.get("https://ipinfo.io/json", headers=_UA).json()
        ip = str(j.get("ip", ""))
        out.append("ipinfo: country=%s org=%s family=%s" % (j.get("country"), j.get("org"), "IPv6" if ":" in ip else "IPv4"))
    except Exception as e:
        out.append("ipinfo FAILED %s: %s" % (type(e).__name__, str(e)[:100]))
    try:
        t = host.get("https://www.cloudflare.com/cdn-cgi/trace", headers=_UA).text
        kv = dict(l.split("=", 1) for l in t.splitlines() if "=" in l)
        out.append("cloudflare trace: loc=%s colo=%s warp=%s http=%s" % (kv.get("loc"), kv.get("colo"), kv.get("warp"), kv.get("http")))
    except Exception as e:
        out.append("cloudflare trace FAILED %s: %s" % (type(e).__name__, str(e)[:100]))
    env = [k for k in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "no_proxy", "NO_PROXY") if os.environ.get(k)]
    out.append("proxy env vars set: %s" % (", ".join(env) or "none"))
    try:
        import requests
        px = requests.utils.get_environ_proxies("https://" + site)
        out.append("requests proxies for site: %s" % ({k: _up.urlsplit(v).scheme + "://<host>" for k, v in px.items()} or "none"))
    except Exception as e:
        out.append("requests proxies check FAILED: %s" % str(e)[:80])
    try:
        import socket
        fam = {}
        for a in socket.getaddrinfo(site, 443, proto=socket.IPPROTO_TCP):
            fam.setdefault("IPv6" if a[0] == socket.AF_INET6 else "IPv4", []).append(a[4][0])
        out.append("%s resolves to: %s" % (site, {k: v[:2] for k, v in fam.items()}))
    except Exception as e:
        out.append("resolve FAILED: %s" % str(e)[:80])
    return "\n".join(out)


def step_phone_rows(host, url=""):
    """Shows what yt-dlp returns for the page and what Link Lab's _phone_kvs builds (height, size, link), to see
    where an 'unknown height' row with a get_stream link comes from."""
    url = url or _PROBE["page"]
    if not url:
        return "no url (run probe first in the same job, or give url)"
    out = ["page: " + url]
    try:
        import yt_dlp
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True}) as ydl:
            info = ydl.extract_info(url, download=False) or {}
        out.append("yt-dlp: extractor=%s entries=%s" % (info.get("extractor"), len(info.get("entries") or [])))
        fm = list(info.get("formats") or ([info] if info.get("url") else []))
        for f in fm:
            out.append("  fmt id=%s height=%s ext=%s proto=%s url=%s" % (
                f.get("format_id"), f.get("height"), f.get("ext"), f.get("protocol"), str(f.get("url"))[:150]))
        if not fm:
            out.append("  (no formats)")
    except Exception as e:
        out.append("yt-dlp FAILED: %s: %s" % (type(e).__name__, str(e).strip().splitlines()[-1][:160]))
    mod = None
    try:
        for m in list(sys.modules.values()):
            if getattr(m, "_phone_kvs", None) and getattr(m, "_phone_final_url", None):
                mod = m
                break
    except Exception:
        mod = None
    if mod is None:
        out.append("Link Lab module not found in memory (open Lab > Link Lab once, then run this job again)")
        return "\n".join(out)
    try:
        res = mod._phone_kvs(url)
        out.append("_phone_kvs: %s" % ("None" if not res else "note=" + str(res.get("note"))[:200]))
        for r in (res or {}).get("rows", []):
            out.append("  row h=%s size=%r kvs=%s hdr=%s url=%s" % (
                r.get("h"), r.get("size"), r.get("_kvs"), sorted((r.get("_hdr") or {}).keys()), str(r.get("url"))[:170]))
    except Exception as e:
        out.append("_phone_kvs FAILED: %s: %s" % (type(e).__name__, str(e)[:160]))
    return "\n".join(out)


def step_hls_ip_test(host, url="", referer=""):
    """Is the HLS link (e.g. Rubika vod, iranlms.ir) usable from THIS phone (Iran IP)? GitHub's IP gets 403.
    url empty = newest .m3u8 caught by the in-app browser (open the video there first). Uses only a few KB:
    country, playlist text (first 4 KB), 1 KB of the first segment, status of the AES key. Tokens are hidden."""
    import gc
    cands = []
    if url and url.startswith("http"):
        cands = [url]
    else:
        try:
            for o in gc.get_objects():
                if type(o).__name__ == "Session" and hasattr(o, "all_entries"):
                    try:
                        for e in o.all_entries():
                            u = str((e.get("url") if isinstance(e, dict) else getattr(e, "url", "")) or "")
                            if ".m3u8" in u and u not in cands:
                                cands.append(u)
                    except Exception:
                        pass
        except Exception:
            pass
        cands = [u for u in cands if "iranlms" in u][-2:] or cands[-2:]
    if not cands:
        return "no m3u8 URL (open the video in the in-app browser first, then run again)"
    out = []
    try:
        j = host.get("https://ipinfo.io/json", headers=_UA).json()
        out.append("phone network: country=%s org=%s" % (j.get("country"), j.get("org")))
    except Exception as e:
        out.append("ipinfo FAILED %s" % type(e).__name__)

    def get(u, h, n):
        r = host.get(u, headers=h, stream=True)
        try:
            data = next(r.iter_content(n))
        except Exception:
            data = b""
        try:
            r.close()
        except Exception:
            pass
        return r, data

    for u in cands:
        out.append("== %s" % _up.urlsplit(u).netloc + _up.urlsplit(u).path[-40:])
        text = ""
        for name, ref in (("no referer", ""), ("referer", referer or "https://rubika.ir/")):
            h = dict(_UA)
            if ref:
                h["Referer"] = ref
            try:
                r, data = get(u, h, 4096)
            except Exception as e:
                out.append("  [%s] FAILED %s: %s" % (name, type(e).__name__, str(e)[:100]))
                continue
            body = data.decode("utf-8", "replace")
            out.append("  [%s] HTTP %s bytes=%d extm3u=%s" % (name, getattr(r, "status_code", "?"), len(data), body.startswith("#EXTM3U")))
            if body.startswith("#EXTM3U") and not text:
                text = body
        if not text:
            continue
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        out.append("  playlist lines=%d, has_key=%s, master=%s" % (len(lines), any("EXT-X-KEY" in l for l in lines), any("STREAM-INF" in l for l in lines)))
        km = re.search(r'EXT-X-KEY[^\n]*URI="([^"]+)"', text)
        if km:
            try:
                r, data = get(_up.urljoin(u, km.group(1)), dict(_UA), 64)
                out.append("  key: HTTP %s bytes=%d" % (getattr(r, "status_code", "?"), len(data)))
            except Exception as e:
                out.append("  key FAILED %s" % type(e).__name__)
        segs = [l for l in lines if not l.startswith("#")]
        if segs:
            su = _up.urljoin(u, segs[0])
            try:
                h = dict(_UA, Range="bytes=0-1023")
                r, data = get(su, h, 1024)
                out.append("  first %s: HTTP %s bytes=%d host=%s" % ("variant" if any("STREAM-INF" in l for l in lines) else "segment",
                                                                  getattr(r, "status_code", "?"), len(data), _up.urlsplit(su).netloc))
            except Exception as e:
                out.append("  first entry FAILED %s: %s" % (type(e).__name__, str(e)[:100]))
    return "\n".join(out)


def step_rubika_api_test(host, url="", auth=""):
    """Rubika VOD API from THIS phone (Iran IP): getMedia -> getSeasonEpisodes -> getPlayInfo -> master playlist.
    auth empty = random 32-letter guest auth (tests whether the server accepts it). Tokens are not printed."""
    import random
    import string
    import requests
    m = re.search(r"/media/(\d+)", str(url or ""))
    mid = m.group(1) if m else (str(url) if str(url).isdigit() else "291423")
    au = auth or "".join(random.choice(string.ascii_lowercase) for _ in range(32))
    out = ["media_id: %s, auth: %s" % (mid, "given" if auth else "random guest")]
    ua = "Mozilla/5.0 (Linux; Android 13; M2101K6G Build/TKQ1.221013.002) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/158.0.8127.46 Mobile Safari/537.36"
    hdr = {"Content-Type": "application/json", "Accept": "application/json, text/plain, */*", "User-Agent": ua,
           "Origin": "https://vod.rubika.ir", "Referer": "https://vod.rubika.ir/"}
    track = "{'svc': 'vod_backend', 'l': 'Page_home', 's': '%s'}" % "".join(random.choice("0123456789abcdef") for _ in range(24))

    def call(method, data):
        d = dict(data)
        d["track_id"] = track
        body = {"auth": au, "api_version": "1", "client": {"app_name": "Main", "app_version": "0.1.0", "package": "vod.rubika.ir",
                "platform": "VODWeb", "lang_code": "fa"}, "data": d, "method": method}
        try:
            r = requests.post("https://rbvod30.iranlms.ir/", json=body, headers=hdr, timeout=30)
        except Exception as e:
            out.append("%s: FAILED %s %s" % (method, type(e).__name__, str(e)[:100]))
            return None
        try:
            j = r.json()
        except Exception:
            out.append("%s: HTTP %s, not JSON: %s" % (method, r.status_code, r.text[:150]))
            return None
        out.append("%s: HTTP %s status=%s det=%s" % (method, r.status_code, j.get("status"), j.get("status_det")))
        return j.get("data") if j.get("status") == "OK" else None

    d = call("getMedia", {"media_id": mid})
    if not d:
        return "\n".join(out)
    media = d.get("media") or {}
    out.append("title=%s type=%s seasons=%s" % (media.get("title"), media.get("media_type"),
               [(s.get("season_number"), s.get("season_id")) for s in (media.get("seasons") or [])]))
    eid = mid
    if media.get("media_type") == "Series" and media.get("seasons"):
        e = call("getSeasonEpisodes", {"series_id": mid, "season_id": media["seasons"][0].get("season_id"), "section_type": "MediaInfo"})
        eps = (e or {}).get("episodes") or []
        out.append("episodes in season 1: %d, first: %s" % (len(eps), eps[0].get("title") if eps else "-"))
        if not eps:
            return "\n".join(out)
        eid = eps[0].get("media_id")
    p = call("getPlayInfo", {"media_id": eid, "type": "Main", "version": 1})
    if not p:
        return "\n".join(out)
    pu = ((p.get("play_data") or {}).get("play_url") or "")
    out.append("has_access=%s play_url=%s" % (p.get("has_access"), (_up.urlsplit(pu).netloc + _up.urlsplit(pu).path) if pu else "MISSING"))
    if pu:
        try:
            r = requests.get(pu, headers={"User-Agent": ua, "Referer": "https://vod.rubika.ir/", "Origin": "https://vod.rubika.ir"}, timeout=30)
            lines = r.text.splitlines()
            names = re.findall(r"out_([0-9a-z]+)\.m3u8", r.text)
            out.append("master playlist: HTTP %s extm3u=%s variants=%s" % (r.status_code, r.text.startswith("#EXTM3U"), names))
        except Exception as e:
            out.append("master playlist FAILED %s %s" % (type(e).__name__, str(e)[:100]))
    return "\n".join(out)


def step_js_scan(host, url="https://vod.rubika.ir/media/291423", pattern="", width=160, limit=14):
    """Fetches the page, then every /_next JS chunk from THIS phone, and greps them (regex pattern).
    Shows file name + text around each match. For finding how a web app registers / signs its API calls."""
    import requests
    rx = re.compile(pattern or r"registerDevice|register_device|getAuth|public_key|publicKey|NOT_REGISTERED|tmp_session|importKey|RSA-OAEP|JSEncrypt", re.I)
    ua = {"User-Agent": "Mozilla/5.0 (Linux; Android 13; M2101K6G) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Mobile Safari/537.36"}
    out = []
    try:
        pg = requests.get(url, headers=ua, timeout=30).text
    except Exception as e:
        return "page FAILED %s %s" % (type(e).__name__, str(e)[:100])
    base = _up.urlsplit(url)
    srcs = []
    for s in re.findall(r'(?:src|href)="([^"]+\.js[^"]*)"', pg):
        s = _html.unescape(s)
        if s.startswith("/"):
            s = base.scheme + "://" + base.netloc + s
        if s.startswith("http") and "/_next/" in s and s not in srcs:
            srcs.append(s)
    out.append("page bytes=%d, js chunks=%d" % (len(pg), len(srcs)))
    shown = 0
    for s in srcs:
        try:
            t = requests.get(s, headers=ua, timeout=30).text
        except Exception as e:
            out.append("%s FAILED %s" % (s[-30:], type(e).__name__))
            continue
        ms = list(rx.finditer(t))
        if not ms:
            continue
        out.append("== %s (%d bytes, %d matches)" % (s.split("/")[-1], len(t), len(ms)))
        last = -10**9
        for m in ms:
            if m.start() - last < int(width):
                continue
            last = m.start()
            a = max(0, m.start() - int(width) // 2)
            out.append("  ..." + t[a:a + int(width)].replace("\n", " ") + "...")
            shown += 1
            if shown >= int(limit):
                return "\n".join(out)
    return "\n".join(out)


def step_js_save(host, url="https://vod.rubika.ir/media/291423", find="", before=0, length=20000, name="js_slice.js"):
    """Finds the first page JS chunk that contains the literal text `find` and saves a slice of it
    (before chars earlier, `length` chars long) to config/diag-results/<name>, so Claude can read the code."""
    import requests
    ua = {"User-Agent": "Mozilla/5.0 (Linux; Android 13; M2101K6G) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Mobile Safari/537.36"}
    try:
        pg = requests.get(url, headers=ua, timeout=30).text
    except Exception as e:
        return "page FAILED %s %s" % (type(e).__name__, str(e)[:100])
    base = _up.urlsplit(url)
    srcs = []
    for s in re.findall(r'(?:src|href)="([^"]+\.js[^"]*)"', pg):
        s = _html.unescape(s)
        if s.startswith("/"):
            s = base.scheme + "://" + base.netloc + s
        if s.startswith("http") and "/_next/" in s and s not in srcs:
            srcs.append(s)
    for s in srcs:
        try:
            t = requests.get(s, headers=ua, timeout=30).text
        except Exception:
            continue
        i = t.find(find)
        if i < 0:
            continue
        a = max(0, i - int(before))
        part = t[a:a + int(length)]
        try:
            _put(host, RESULT_DIR + "/" + str(name), "// %s offset %d, %d chars\n%s" % (s.split("/")[-1], a, len(part), part), "diag: js slice")
        except Exception as e:
            return "found in %s but NOT saved: %s" % (s.split("/")[-1], str(e)[:100])
        return "saved %s: %d chars from %s at %d" % (name, len(part), s.split("/")[-1], a)
    return "text not found in %d chunks" % len(srcs)


def _shape(o, d=0):
    if isinstance(o, dict):
        if d >= 4:
            return "{...%d keys}" % len(o)
        return {k: _shape(v, d + 1) for k, v in list(o.items())[:40]}
    if isinstance(o, list):
        return [_shape(o[0], d + 1), "...%d items" % len(o)] if o else []
    if isinstance(o, str):
        return o[:60]
    return o


def step_rubika_media_info(host, url="", auth=""):
    """Rubika getMedia answer for any media id (episode or series) from THIS phone: prints its shape
    (keys and values cut to 60 chars, first list item only). To see how an episode points to its series."""
    import random
    import string
    import requests
    m = re.search(r"/media/(\d+)", str(url or ""))
    mid = m.group(1) if m else (str(url) if str(url).isdigit() else "")
    if not mid:
        return "give url=https://vod.rubika.ir/media/<id>"
    au, note = auth, "given"
    if not au:
        try:
            from api import export_prefs
            tok = export_prefs.get_token()
            base = "https://api.github.com/repos/%s/contents/" % export_prefs.REPO
            gh = {"Authorization": "token " + tok, "Accept": "application/vnd.github+json", "User-Agent": "ytbridge"}
            rw = dict(gh, Accept="application/vnd.github.raw+json")
            names = sorted((i["name"] for i in requests.get(base + "vod.rubika.ir?ref=" + export_prefs.BRANCH, headers=gh, timeout=30).json()
                            if i.get("type") == "dir"), reverse=True)
            for nm in names[:3]:
                rr = requests.get(base + "vod.rubika.ir/%s/requests.json?ref=%s" % (nm, export_prefs.BRANCH), headers=rw, timeout=30)
                data = rr.json()
                for q in (data.get("requests") if isinstance(data, dict) else data) or []:
                    if "rbvod" in str(q.get("url", "")) and q.get("body"):
                        try:
                            au = str(json.loads(q["body"]).get("auth") or "")
                        except Exception:
                            au = ""
                        if au:
                            break
                if au:
                    note = "from export " + nm
                    break
        except Exception as ex:
            note = "export read failed: %s" % str(ex)[:80]
        if not au:
            au = "".join(random.choice(string.ascii_lowercase) for _ in range(32))
            note += " -> random guest"
    ua = "Mozilla/5.0 (Linux; Android 13; M2101K6G Build/TKQ1.221013.002) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/158.0.8127.46 Mobile Safari/537.36"
    hdr = {"Content-Type": "application/json", "Accept": "application/json, text/plain, */*", "User-Agent": ua,
           "Origin": "https://vod.rubika.ir", "Referer": "https://vod.rubika.ir/"}
    body = {"auth": au, "api_version": "1", "client": {"app_name": "Main", "app_version": "0.1.0", "package": "vod.rubika.ir",
            "platform": "VODWeb", "lang_code": "fa"}, "data": {"media_id": mid}, "method": "getMedia"}
    r = requests.post("https://rbvod30.iranlms.ir/", json=body, headers=hdr, timeout=30)
    try:
        j = r.json()
    except Exception:
        return "HTTP %s not JSON: %s" % (r.status_code, r.text[:200])
    out = "media_id %s | auth %s | HTTP %s status=%s det=%s\n" % (mid, note, r.status_code, j.get("status"), j.get("status_det"))
    return out + json.dumps(_shape(j.get("data")), ensure_ascii=False, indent=1)[:5500]


# Steps that need arguments: used only by Claude's job (diag-jobs/next.json).
# ---------------------------------------------------------------- host adapters (offline test)
def _exp_get(path, listing=False):
    """(status, text) of one path in the private exports repo (token from Settings > Account and sign-in)."""
    import requests
    from api import export_prefs
    tok = export_prefs.get_token()
    if not tok:
        raise RuntimeError("No exports token (Settings > Account and sign-in)")
    accept = "application/vnd.github+json" if listing else "application/vnd.github.raw+json"
    r = requests.get("https://api.github.com/repos/%s/contents/%s?ref=%s" % (export_prefs.REPO, path, export_prefs.BRANCH),
                     headers={"Authorization": "token " + tok, "Accept": accept, "User-Agent": "ytbridge"}, timeout=30)
    return r.status_code, r.text


def _load_adapter(host, name):
    """The committed lab/hosts/<name>.py from the lab branch, loaded as a throw-away module."""
    import types
    r = host.gh.request("GET", API + "/contents/lab/hosts/%s.py?ref=lab" % name).json()
    mod = types.ModuleType("hostadapter_" + name)
    exec(compile(base64.b64decode(r["content"]).decode("utf-8"), name + ".py", "exec"), mod.__dict__)
    return mod


def step_host_adapter(host, adapter="datanodes", folder=""):
    """Runs lab/hosts/<adapter>.py extract() on the newest yt-exports folder of its domains (no WebView, no game link)."""
    mod = _load_adapter(host, adapter)
    out = ["adapter: %s (%s) WAIT=%s CLICK_EACH=%s NEEDS_HTML=%s" % (
        adapter, getattr(mod, "NAME", "?"), getattr(mod, "WAIT", "?"),
        getattr(mod, "CLICK_EACH", False), getattr(mod, "NEEDS_HTML", False))]
    js = str(getattr(mod, "CLICK_JS", "") or "")
    out.append("CLICK_JS: " + (re.sub(r"\s+", " ", js)[:100] if js else "(none)"))
    path = ""
    if folder:
        path = folder.strip("/")
    else:
        best = ""
        for dom in getattr(mod, "DOMAINS", ()):
            for d in (dom, "www." + dom):
                code, text = _exp_get(d, True)
                if code != 200:
                    continue
                names = sorted(i["name"] for i in json.loads(text) if i.get("type") == "dir")
                if names and (not best or names[-1] > best.split("/")[1]):
                    best = d + "/" + names[-1]
        path = best
    if not path:
        return "\n".join(out + ["no export folder found for domains %s: make a Full page export first" % (getattr(mod, "DOMAINS", ()),)])
    out.append("export: " + path)
    code, mt = _exp_get(path + "/meta.json")
    meta = json.loads(mt) if code == 200 else {}
    code, rq = _exp_get(path + "/requests.json")
    reqs = (json.loads(rq).get("requests") or []) if code == 200 else []
    code, html = _exp_get(path + "/page.html")
    hooked = [i for i in reqs if i.get("type") in ("fetch", "xhr")]
    dump = {"hooked": hooked, "url": meta.get("final_url") or meta.get("url"), "title": meta.get("page_title"),
            "html": html if code == 200 else ""}
    out.append("page url: %s | hooked: %d | html: %d chars | state: %s" % (
        _up.urlparse(str(meta.get("url") or "")).netloc, len(hooked), len(dump["html"]), meta.get("state")))
    out.append("matches(meta url): %s" % bool(mod.matches(str(meta.get("url") or ""))))
    found = mod.extract(dump)
    if found:
        d = str(found.get("direct") or "")
        u = _up.urlparse(d)
        out.append("EXTRACT OK: name=%s | host=%s | link length=%d | note=%s" % (found.get("name"), u.netloc, len(d), found.get("note")))
    else:
        out.append("extract: None (nothing found in this export)")
        for i in hooked[:12]:
            u = _up.urlparse(str(i.get("url") or ""))
            keys = ""
            try:
                j = json.loads(i.get("resp") or "")
                keys = " keys=" + ",".join(list(j.keys())[:8]) if isinstance(j, dict) else ""
            except ValueError:
                pass
            out.append("  %s %s %s%s%s" % (i.get("method"), i.get("status"), u.netloc, u.path[:60], keys))
    return "\n".join(out)


def step_ffmpeg_test(host, path="", video="", ss=5):
    """Can this phone run a static ffmpeg the user copied to a folder? Looks for the file (or `path`), checks it is an
    arm64 ELF, copies it into the app's private folder, runs -version there (direct, then via linker64), lists the
    decoders/filters we need and, if `video` is a phone path, grabs one frame from it."""
    import shutil
    import subprocess
    out = ["machine: %s | python: %s" % (platform.machine(), sys.version.split()[0])]
    try:
        from jnius import autoclass
        abis = list(autoclass("android.os.Build").SUPPORTED_ABIS)
        out.append("android_api: %s | abis: %s" % (autoclass("android.os.Build$VERSION").SDK_INT, ",".join(abis)))
    except Exception as e:
        out.append("android_api: n/a (%s)" % str(e)[:60])
    cands = [path] if path else []
    for b in ("/storage/emulated/0/Download", "/storage/emulated/0/Download/Yt-bridge", "/storage/emulated/0", "/sdcard/Download"):
        for n in ("ffmpeg", "ffmpeg-arm64", "ffmpeg.bin"):
            cands.append(b + "/" + n)
    w = shutil.which("ffmpeg")
    if w:
        cands.append(w)
    seen, found = set(), []
    for c in cands:
        if c in seen:
            continue
        seen.add(c)
        try:
            if os.path.isfile(c):
                found.append(c)
        except Exception:
            pass
    try:
        names = os.listdir("/storage/emulated/0/Download")
        out.append("Download folder readable: %d entries, ffmpeg-like: %s" % (
            len(names), [n for n in names if "ffmpeg" in n.lower()][:5]))
    except Exception as e:
        out.append("Download folder NOT readable: %s: %s" % (type(e).__name__, str(e)[:80]))
    if not found:
        return "\n".join(out + ["ffmpeg file not found. Copy an arm64 STATIC ffmpeg to /storage/emulated/0/Download/ffmpeg "
                               "(or pass path in the job)."])
    src = found[0]
    out.append("file: %s (%d bytes; other candidates: %d)" % (src, os.path.getsize(src), len(found) - 1))
    try:
        with open(src, "rb") as f:
            head = f.read(2048)
        elf = head[:4] == b"\x7fELF"
        mach = int.from_bytes(head[18:20], "little") if elf else None
        dyn = any(x in head for x in (b"ld-linux", b"/lib/ld", b"linker64", b"/system/bin/linker"))
        out.append("ELF: %s | class: %s | machine: %s (183=arm64, 40=arm32, 62=x86_64) | dynamic loader: %s" % (
            elf, {1: "32", 2: "64"}.get(head[4]) if elf else "-", mach, dyn))
    except Exception as e:
        return "\n".join(out + ["cannot read file: %s: %s" % (type(e).__name__, str(e)[:100])])
    priv = ""
    try:
        from kivy.app import App
        priv = App.get_running_app().user_data_dir
    except Exception:
        pass
    priv = priv or os.environ.get("ANDROID_PRIVATE") or os.getcwd()
    d = os.path.join(priv, "ffmpeg_test")
    os.makedirs(d, exist_ok=True)
    dst = os.path.join(d, "ffmpeg")
    try:
        shutil.copyfile(src, dst)
        os.chmod(dst, 0o755)
        out.append("copied to private folder: OK (%s)" % os.path.basename(priv.rstrip("/")))
    except Exception as e:
        return "\n".join(out + ["copy FAILED: %s: %s" % (type(e).__name__, str(e)[:100])])

    def run(cmd, timeout=40):
        t = time.time()
        try:
            p = subprocess.run(cmd, capture_output=True, timeout=timeout)
            return p.returncode, (p.stdout + p.stderr).decode("utf-8", "replace"), time.time() - t
        except Exception as e:
            return None, "%s: %s" % (type(e).__name__, str(e)[:140]), time.time() - t

    runner = None
    for tag, cmd in (("direct", [dst, "-version"]), ("via linker64", ["/system/bin/linker64", dst, "-version"]),
                     ("from original path", [src, "-version"])):
        rc, o, dt = run(cmd)
        first = (o.strip().splitlines() or [""])[0][:110]
        out.append("-version %s: rc=%s %.1fs | %s" % (tag, rc, dt, first))
        if rc == 0 and runner is None and tag != "from original path":
            runner = cmd[:-1]
    if runner is None:
        return "\n".join(out + ["RESULT: ffmpeg does NOT run from the app folder (Android blocks it or the binary is not "
                               "static arm64) -> needs to be bundled in the APK (Build)."])
    out.append("RESULT: ffmpeg RUNS (%s)" % ("direct" if len(runner) == 1 else "via linker64"))
    for what, opt, wants in (("decoders", "-decoders", ("h264", "hevc", "vp9", "av1", "mpeg4")),
                             ("filters", "-filters", ("scale", "tile", "fps", "select"))):
        rc, o, dt = run(runner + ["-hide_banner", opt])
        words = set()
        for ln in o.splitlines():
            parts = ln.split()
            if len(parts) > 1:
                words.add(parts[1])
        out.append("%s: %s" % (what, ", ".join("%s=%s" % (x, "yes" if x in words else "NO") for x in wants)))
    if video:
        exts = (".mp4", ".mkv", ".avi", ".mov", ".webm", ".ts", ".m4v", ".wmv", ".flv", ".mpg", ".mpeg")
        if os.path.isdir(video):
            files = sorted(os.path.join(video, n) for n in os.listdir(video) if n.lower().endswith(exts))
        else:
            files = [video]
        out.append("frame grab at %ss from %d file(s) (names hidden: repo is public)" % (ss, len(files)))
        jpg = os.path.join(d, "frame.jpg")
        total = 0.0
        for i, fp in enumerate(files[:20], 1):
            try:
                if os.path.exists(jpg):
                    os.remove(jpg)
            except Exception:
                pass
            mb = os.path.getsize(fp) / 1048576.0 if os.path.exists(fp) else -1
            rc, o, dt = run(runner + ["-v", "error", "-ss", str(ss), "-i", fp, "-frames:v", "1", "-vf", "scale=160:-2",
                                      "-y", jpg], 60)
            total += dt
            size = os.path.getsize(jpg) if os.path.exists(jpg) else 0
            out.append("  #%d %.0f MB: rc=%s %.1fs jpg=%d bytes %s" % (
                i, mb, rc, dt, size, o.strip().replace(fp, "<file>")[:100]))
        out.append("total grab time: %.1fs" % total)
    else:
        out.append("frame grab: skipped (add video=<phone path of a video or folder> to the job)")
    return "\n".join(out)


def step_bg_test(host, urls="", count=6):
    """Hidden pages (BgPages): do several pages really load at the same time? urls = page addresses separated by
    spaces or commas (for example the middle pages of 6 games); without urls: `count` copies of example.com."""
    import threading
    try:
        from core import android_bg, bg_fetch
        from kivy.clock import Clock
    except Exception as e:
        return "bg_fetch is not available in this app: %r" % (e,)
    if not android_bg.supported():
        info = ["BgPages is not usable in this APK.", ""]
        try:
            from jnius import autoclass
            act = autoclass("org.kivy.android.PythonActivity").mActivity
            pi = act.getPackageManager().getPackageInfo(act.getPackageName(), 0)
            info.append("app version: %s  installed/updated: %s" % (
                pi.versionName, time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(pi.lastUpdateTime / 1000.0))))
        except Exception as e:
            info.append("app info failed: %r" % (e,))
        for cls in ("org.redi2213.ytbridge.BrowserHelper", "org.redi2213.ytbridge.BgPages"):
            try:
                from jnius import autoclass
                c = android_bg._c() if cls.endswith("BgPages") else autoclass(cls)
                info.append("%s: found" % cls)
                if cls.endswith("BgPages"):
                    info.append("ready() = %s" % c.ready())
            except Exception as e:
                info.append("%s: %s: %s" % (cls, type(e).__name__, str(e)[:300]))
        info.append("")
        info.append("(Last build with BgPages: 2026-12-10 04:08 UTC; if 'installed/updated' is older than that, the new APK is not installed yet.)")
        return "\n".join(info)
    lst = [u for u in re.split(r"[\s,]+", str(urls or "")) if u.lower().startswith("http")]
    n = max(1, min(12, int(count or 6)))
    if not lst:
        lst = ["https://example.com/?n=%d" % i for i in range(n)]
    par = min(6, len(lst))
    st = {"open": 0, "max": 0}

    class B(android_bg.Backend):
        def open(self, pid, url):
            ok = android_bg.Backend.open(self, pid, url)
            if ok:
                st["open"] += 1
                st["max"] = max(st["max"], st["open"])
            return ok

        def close(self, pid):
            st["open"] = max(0, st["open"] - 1)
            android_bg.Backend.close(self, pid)

    rec = {}

    def ready(u, h, el):
        rec[u] = (round(el, 1), len(h), bg_fetch.html_title(h)[:50], h.lower().count("<a "))
        return True

    ev, box = threading.Event(), {}
    fe = bg_fetch.Fetcher(lst, ready, B(), parallel=par, timeout=90.0, stuck=20.0,
                          finished=lambda r: (box.update(r), ev.set()))
    t0 = time.time()
    Clock.schedule_once(lambda _dt: fe.start(), 0)
    if not ev.wait(60 + 100 * ((len(lst) + par - 1) // par)):
        Clock.schedule_once(lambda _dt: fe.stop(), 0)
    took = time.time() - t0
    out = ["pages: %d, parallel limit: %d" % (len(lst), par),
           "most pages open at the same time: %d  (par = real parallel)" % st["max"],
           "total time: %.1f s" % took, ""]
    for u in lst:
        if u in rec:
            sec, size, title, links = rec[u]
            out.append("OK  %5.1fs  %6d bytes  %3d links  [%s]  %s" % (sec, size, links, title, u[:90]))
        else:
            out.append("--  %s  %s" % ((box.get("failed") or {}).get(u, "not done"), u[:90]))
    if box.get("challenge"):
        out.append("")
        out.append("Cloudflare check did not pass by itself: %s (open the Cloudflare button once, then run again)"
                   % box["challenge"][:90])
    return "\n".join(out)


def _adapter_step(name):
    return lambda host: step_host_adapter(host, name)


# one button per adapter (no arguments); jobs can use "host_adapter" with adapter and folder
ADAPTER_BUTTONS = [
    ("adapter_datanodes", "Adapter test: DataNodes (from export)", _adapter_step("datanodes")),
    ("adapter_akirabox", "Adapter test: AkiraBox (from export)", _adapter_step("akirabox")),
    ("adapter_rootz", "Adapter test: Rootz (from export)", _adapter_step("rootz")),
    ("adapter_vikingfile", "Adapter test: VikingFile (from export)", _adapter_step("vikingfile")),
]


ARG_STEPS = [
    ("probe", "Page probe", step_probe),
    ("media_test", "Media link test", step_media_test),
    ("context", "Context grep", step_context),
    ("redirects", "Redirect trace (hop by hop)", step_redirects),
    ("session_test", "Session test (page, then get_stream)", step_session_test),
    ("net_identity", "Network identity (country, provider, proxy)", step_net_identity),
    ("phone_rows", "Link Lab rows (yt-dlp vs player settings)", step_phone_rows),
    ("hls_ip_test", "HLS link test from this phone (Iran IP)", step_hls_ip_test),
    ("rubika_api_test", "Rubika VOD API from this phone (guest auth)", step_rubika_api_test),
    ("rubika_media_info", "Rubika getMedia shape for any media id", step_rubika_media_info),
    ("js_scan", "Scan a page's JS chunks for a pattern", step_js_scan),
    ("js_save", "Save a slice of a page JS chunk to the repo", step_js_save),
    ("bg_test", "Hidden pages test (several pages at the same time)", step_bg_test),
    ("host_adapter", "Host adapter test on a yt-exports folder", step_host_adapter),
] + ADAPTER_BUTTONS


# (id, button title, function). Add new checks here.
STEPS = [
    ("env", "Environment (phone, python, space)", step_env),
    ("ytdlp", "yt-dlp version", step_ytdlp),
    ("net", "Network reach (GitHub, YouTube, Google)", step_net),
    ("github", "GitHub access (token, repo, branches)", step_github),
    ("runs", "Last workflow runs", step_runs),
    ("lablogs", "Lab failed-link logs (list)", step_lablogs),
    ("ffmpeg_test", "ffmpeg test (can this phone run it?)", step_ffmpeg_test),
]


# ---------------------------------------------------------------- saving
def _put(host, path, text, msg):
    url = API + "/contents/" + path
    sha = None
    try:
        sha = host.gh.request("GET", url + "?ref=" + RESULT_BRANCH).json().get("sha")
    except Exception:
        sha = None
    body = {"message": msg, "branch": RESULT_BRANCH,
            "content": base64.b64encode(text.encode("utf-8")).decode("ascii")}
    if sha:
        body["sha"] = sha
    host.gh.request("PUT", url, json=body)


def _prune(host):
    try:
        items = host.gh.request("GET", API + "/contents/" + RESULT_DIR + "?ref=" + RESULT_BRANCH).json()
        old = sorted((i for i in items if i.get("name", "").endswith(".txt") and i.get("name") != "latest.txt"),
                     key=lambda i: i["name"])
        for i in old[:-KEEP]:
            host.gh.request("DELETE", API + "/contents/" + i["path"],
                            json={"message": "diag: prune", "sha": i["sha"], "branch": RESULT_BRANCH})
    except Exception:
        pass


def _save(host, report, tag):
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    try:
        _put(host, RESULT_DIR + "/latest.txt", report, "diag: " + tag)
        _put(host, "%s/%s-%s.txt" % (RESULT_DIR, stamp, tag), report, "diag: " + tag)
    except Exception as e:
        return "NOT saved to repo: %s" % str(e)[:120]
    _prune(host)
    return "Saved: %s branch, %s/latest.txt" % (RESULT_BRANCH, RESULT_DIR)


# ---------------------------------------------------------------- screens
def build(host):
    host.title("Diagnostics")
    host.text("Each button runs a check, saves the result to the repo "
              "(config branch, diag-results/latest.txt) and shows it here with Copy. "
              "Then just tell Claude it is done. While Auto-run is ON and the app is open, "
              "new jobs written by Claude run by themselves.")
    host.status()
    if not host.store.get("auto_off", False):
        _auto_start(host)
    host.button("Auto-run Claude's jobs: %s (tap to switch)" % ("ON" if _auto_on() else "OFF"),
                lambda: _toggle_auto(host))
    host.button("Run Claude's job (ready-made task)", lambda: _run_job(host))
    host.button("Run all", lambda: _run(host, STEPS, "all"))
    for s in STEPS:
        host.button(s[1], lambda s=s: _run(host, [s], s[0]))
    for s in ADAPTER_BUTTONS:
        host.button(s[1], lambda s=s: _run(host, [s], s[0]))
    _bg = ("bg_test", "Hidden pages test (6 pages at once)", step_bg_test)
    host.button(_bg[1], lambda: _run(host, [_bg], _bg[0]))
    host.button("Page probe (enter a URL)", lambda: host.show(probe_screen))
    host.button("Show last result", lambda: host.show(result_screen))
    host.back_button("Back")


def probe_screen(host):
    host.title("Page probe")
    host.text("Enter a page URL. The phone fetches the page and lists the video clues it finds "
              "(iframes, sources, m3u8/mp4 links). The result is saved to the repo.")
    field = host.input("Page URL")
    try:
        saved = host.store.get("probe_url", "")
        if saved:
            field.text = saved
    except Exception:
        pass
    host.status()

    def go():
        url = (field.text or "").strip()
        try:
            host.store.set("probe_url", url)
        except Exception:
            pass
        _run(host, [("probe", "Page probe", lambda h: step_probe(h, url))], "probe")

    host.button("Probe this page", go)
    host.back_button()


def result_screen(host):
    host.title("Result")
    host.status()
    host.set_status(_LAST["saved"] or "Nothing run yet")
    rep = _LAST["report"]
    if rep:
        shown = rep[:2500]
        if len(rep) > 2500:
            shown += "\n... (cut here; Copy gives everything)"
    else:
        shown = "Nothing run yet."
    host.text(shown)
    host.button("Copy all", lambda: host.copy(_LAST["report"] or "(empty)"))
    host.back_button()


def _report(host, selected, tag, head=""):
    parts = ["# Diagnostics (%s) %s UTC, diag.py v%s" % (tag, time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()), VERSION)]
    if head:
        parts.append(_hide(head))
    for sid, title, fn in selected:
        try:
            txt = fn(host)
        except Exception as e:
            txt = "ERROR %s: %s" % (type(e).__name__, str(e)[:200])
        parts.append("## %s (%s)\n%s" % (title, sid, _hide(txt)[:MAX_STEP]))
    return "\n\n".join(parts)[:MAX_TOTAL]


def _finish(host):
    def done(result, error):
        if error:
            host.set_status("Failed: %s" % str(error)[:120])
            return
        _LAST["report"], _LAST["saved"] = result
        host.set_status(result[1])
        host.show(result_screen)
    return done


def _run(host, selected, tag):
    host.set_status("Running %d check(s)..." % len(selected))

    def work():
        report = _report(host, selected, tag)
        return report, _save(host, report, tag)

    host.background(work, done=_finish(host))


def _read_job(host):
    r = host.gh.request("GET", API + "/contents/" + JOB_PATH + "?ref=" + RESULT_BRANCH).json()
    return json.loads(base64.b64decode(r["content"]).decode("utf-8"))


def _job_fail(host):
    import traceback
    report = "# Diagnostics (job) FAILED\n" + _hide(traceback.format_exc())[-3000:]
    return report, _save(host, report, "job-error")


def _job_report(host, job):
    """Runs every step of one job, saves the report, returns (report, saved)."""
    try:
        known = dict((s[0], s) for s in STEPS + ARG_STEPS)
        selected = []
        for item in job.get("steps", []):
            sid = str(item.get("step"))
            args = dict((k, v) for k, v in item.items() if k != "step")
            if sid in known:
                _, title, fn = known[sid]
                title = str(item.get("label") or title)
                selected.append((sid, title, lambda h, fn=fn, args=args: _call(fn, h, args)))
            else:
                selected.append((sid, "Unknown step", lambda h, sid=sid: "unknown step: " + sid))
        head = "job: %s\ntitle: %s" % (job.get("id"), job.get("title"))
        report = _report(host, selected, "job", head)
        return report, _save(host, report, "job")
    except Exception:
        return _job_fail(host)


def _run_job(host):
    host.set_status("Reading Claude's job...")

    def work():
        try:
            job = _read_job(host)
        except Exception:
            return _job_fail(host)
        return _job_report(host, job)

    host.background(work, done=_finish(host))


# ---------------------------------------------------------------- auto-run
# While the app is open, a background loop watches diag-jobs/next.json on the
# config branch and runs every NEW job by itself (no button). The result goes to
# diag-results/latest.txt like a manual run. Started when Lab > Diagnostics is
# opened (unless switched off with the button there).
def _auto_on():
    return bool(os.environ.get(AUTO_ENV))


def _last_done_id(host):
    try:
        txt = host.gh.read_file(RESULT_DIR + "/latest.txt", ref=RESULT_BRANCH)
        m = re.search(r"(?m)^job: (.+)$", txt)
        return m.group(1).strip() if m else ""
    except Exception:
        return ""


def _auto_loop(host, token):
    last = _last_done_id(host)
    fails = 0
    while os.environ.get(AUTO_ENV) == token:
        wait = POLL_S
        try:
            job = _read_job(host)
            fails = 0
            jid = str(job.get("id") or "")
            if jid and jid != last:
                last = jid
                try:
                    host.set_status("Auto: running job %s ..." % jid)
                except Exception:
                    pass
                report, saved = _job_report(host, job)
                _LAST["report"], _LAST["saved"] = report, saved
                try:
                    host.set_status("Auto: job %s done. %s" % (jid, saved))
                    host.nav.schedule(lambda: host.notify("Diagnostics", "Job %s done" % jid))
                except Exception:
                    pass
        except Exception:
            fails += 1
            wait = min(120, POLL_S * (1 + fails))
        end = time.time() + wait
        while time.time() < end and os.environ.get(AUTO_ENV) == token:
            time.sleep(1)


def _auto_start(host):
    if _auto_on():
        return
    import threading
    token = str(int(time.time() * 1000))
    os.environ[AUTO_ENV] = token
    threading.Thread(target=_auto_loop, args=(host, token), daemon=True).start()


def _auto_stop():
    os.environ.pop(AUTO_ENV, None)


def _toggle_auto(host):
    if _auto_on():
        _auto_stop()
        host.store.set("auto_off", True)
    else:
        host.store.set("auto_off", False)
        _auto_start(host)
    host.replace(build)
