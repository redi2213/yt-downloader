"""LiteAPKs links - runs on THIS phone.

Give a liteapks.com app/game page link (or its /download/... page). The phone reads the download page and shows
the direct file links: the ORIGINAL files (apk.liteapks.dev ...) and the MOD files (their /download/<app>/<n> pages
are opened and the real download.liteapks.dev link is rebuilt with the site's own 3-hour token). Each link can be
copied, opened or sent to GitHub (Upload File workflow). 'Browse liteapks.com' opens the site in the in-app browser.
"""
import base64
import html as H
import platform
import re
import sys
import time
import traceback
from urllib.parse import quote, unquote, urlsplit, urlunsplit

UA = ("Mozilla/5.0 (Linux; Android 13; M2101K6G Build/TKQ1.221013.002) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Version/4.0 Chrome/158.0.8127.46 Mobile Safari/537.36")
REPO = "redi2213/yt-downloader"
GH_API = "https://api.github.com/repos/" + REPO
LOG_BRANCH = "config"
LOG_PATH = "diag-results/liteapk-latest.txt"
SITE = "https://liteapks.com"
BROWSE_URL = SITE + "/"
WORKER_HOSTS = ("download.liteapks.dev", "download-old.liteapks.dev")
MAX_MOD = 12
PLUGIN_VERSION = 3   # 3 = whole read done in the in-app browser when plain requests are blocked
MAX_BUTTONS = 30

ATTR_RE = re.compile(r"([\w:-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')", re.S)
A_RE = re.compile(r"<a\b([^>]*)>(.*?)</a>", re.I | re.S)
TAG_RE = re.compile(r"<[^>]+>")
HDR_RE = re.compile(r"px-5 py-3\.5[^>]*>(.*?)</div>", re.S)
DL_PATH_RE = re.compile(r"^/download/([a-z0-9-]+-\d+)(?:/(\d+))?/?$", re.I)
SIZE_RE = re.compile(r"(\d+(?:[.,]\d+)?\s*(?:KB|MB|GB))", re.I)
W = {"last": ""}
CF = {"cookie": "", "ua": "", "tries": 0}   # Cloudflare cookie + user agent made by the in-app browser


class Fail(Exception):
    pass


class Blocked(Fail):
    pass


def _hide(s):
    s = re.sub(r"(token|sig|api)=[^&\s\"';]+", r"\1=<hidden>", str(s))
    return re.sub(r"Bearer\s+\S+", "Bearer <hidden>", s)


def _http(url, referer=None):
    """(status code, text). requests inside the APK, urllib as fallback."""
    headers = {"User-Agent": CF["ua"] or UA, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
               "Accept-Language": "en-US,en;q=0.9"}
    if referer:
        headers["Referer"] = referer
    if CF["cookie"] and _host(url) == "liteapks.com":
        headers["Cookie"] = CF["cookie"]
    try:
        import requests
    except Exception:
        requests = None
    if requests is not None:
        r = requests.get(url, headers=headers, timeout=30)
        return r.status_code, r.content.decode("utf-8", "replace")
    import urllib.error
    import urllib.request
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read().decode("utf-8", "replace")
        except Exception:
            return e.code, ""


def _get(url, log, referer=None):
    code, text = _http(url, referer)
    log.append("GET %s -> %s (%d chars)" % (_hide(url), code, len(text)))
    low = text[:3000].lower()
    if code in (403, 503) or "just a moment" in low or "cf-challenge" in low:
        raise Blocked("liteapks.com blocked the plain request (HTTP %s, Cloudflare check)." % code)
    if code != 200:
        raise Fail("HTTP %s for %s" % (code, _hide(url)))
    return text


def _text(s):
    t = TAG_RE.sub(" ", s or "")
    t = H.unescape(t).replace("\xa0", " ")
    return re.sub(r"\s+", " ", t).strip()


def _attrs(s):
    return {m.group(1).lower(): H.unescape(m.group(2) if m.group(2) is not None else m.group(3))
            for m in ATTR_RE.finditer(s or "")}


def _host(url):
    m = re.match(r"https?://([^/?#:]+)", url or "", re.I)
    h = m.group(1).lower() if m else ""
    return h[4:] if h.startswith("www.") else h


def _page_title(html):
    m = re.search(r"<title[^>]*>(.*?)</title>", html or "", re.I | re.S)
    return _text(m.group(1)) if m else ""


def _file_name(url):
    p = urlsplit(url).path
    return unquote(p.rsplit("/", 1)[-1]) or "file"


def _token():
    """Same as the site's JS: btoa(btoa(now + 3 hours))."""
    ttl = str(int(time.time()) + 3 * 3600).encode()
    return base64.b64encode(base64.b64encode(ttl)).decode()


def _with_token(url):
    """download.liteapks.dev links are refused (403) without the token; the site's JS adds it, so do we."""
    sp = urlsplit(url)
    if sp.hostname not in WORKER_HOSTS:
        return url
    path = quote(unquote(sp.path), safe="/()[]@!$&'*+,;=:-._~")
    query = sp.query
    if "token=" not in query:
        query = (query + "&" if query else "") + "token=" + quote(_token(), safe="")
    return urlunsplit((sp.scheme, sp.netloc, path, query, ""))


def _b64url(v):
    v = (v or "").strip()
    for fn in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            d = fn(v + "=" * (-len(v) % 4)).decode("utf-8", "ignore").strip()
            if d.lower().startswith("http"):
                return d
        except Exception:
            pass
    return ""


def parse_download(html, base):
    """Items of a download page: [{group, label, url, kind: mod|direct, size}]."""
    heads = [(m.start(), _text(m.group(1))) for m in HDR_RE.finditer(html)]
    items, seen = [], set()
    for m in A_RE.finditer(html):
        at = _attrs(m.group(1))
        if "dl-item" not in at.get("class", ""):
            continue
        href = at.get("href", "").strip()
        if not href.startswith("http") or href in seen:
            continue
        seen.add(href)
        group = "Files"
        for pos, txt in heads:
            if pos < m.start():
                group = txt or group
        label = _text(m.group(2))
        sp = urlsplit(href)
        kind = "mod" if (_host(href) == "liteapks.com" and DL_PATH_RE.match(sp.path) and DL_PATH_RE.match(sp.path).group(2)) else "direct"
        if kind == "direct" and _host(href) == "liteapks.com":
            continue
        sm = SIZE_RE.search(label)
        items.append({"group": group, "label": label, "url": href, "kind": kind,
                      "size": sm.group(1) if sm else ""})
    return items


def _mod_from_html(html):
    """Html of a /download/<app>/<n> page -> (real download link with token, file name)."""
    tag = re.search(r"<div\b[^>]*\bid=[\"']download[\"'][^>]*>", html, re.I)
    link = _b64url(_attrs(tag.group(0)).get("data-link", "")) if tag else ""
    if not link:
        raise Fail("No data-link on the page (the site changed?)")
    name = ""
    m = re.search(r"You are downloading\s*([^<]+)<", html)
    if m:
        name = _text(m.group(1))
    return _with_token(link), name or _file_name(link)


def resolve_mod(url, referer, log):
    return _mod_from_html(_get(url, log, referer))


def _dl_link(html):
    for mm in re.finditer(r"href=[\"'](?:https?://(?:www\.)?liteapks\.com)?(/download/[a-z0-9-]+-\d+)/?[\"']", html or "", re.I):
        return SITE + mm.group(1)
    return ""


def _assemble(page, base, title, items, mods):
    """mods: {mod page url: (link, name) or an error text}."""
    groups, order = {}, []
    for it in items:
        row = {"label": it["label"], "size": it["size"], "kind": it["kind"], "name": "", "url": "", "note": ""}
        if it["kind"] == "mod":
            got = mods.get(it["url"])
            if got is None:
                continue
            if isinstance(got, str):
                row["note"] = got[:140]
            else:
                row["url"], row["name"] = got
        else:
            row["url"] = _with_token(it["url"])
            row["name"] = _file_name(it["url"])
        grp = "MOD files" if (it["group"] == "Files" and it["kind"] == "mod") else it["group"]
        if grp not in groups:
            groups[grp] = []
            order.append(grp)
        groups[grp].append(row)
    out = [{"title": g, "rows": groups[g]} for g in order]
    count = sum(1 for g in out for r in g["rows"] if r["url"])
    return {"title": title or "LiteAPKs download", "page": page, "base": base, "groups": out, "count": count}


def collect(page, html, log):
    sp = urlsplit(page.strip())
    if _host(page) != "liteapks.com":
        raise Fail("This is not a liteapks.com link.")
    m = DL_PATH_RE.match(sp.path)
    if m:
        base = "%s/download/%s" % (SITE, m.group(1))
    else:
        base = _dl_link(html or "") or _dl_link(_get(SITE + sp.path, log))
        if not base:
            raise Fail("No download page link found on this page. Open an app/game page (…/name.html).")
    if html and m:
        log.append("download page taken from the in-app browser (%d chars)" % len(html))
    else:
        html = _get(base, log)
    items = parse_download(html, base)
    if not items:
        raise Fail("The download page has no file links.")
    mods, n = {}, 0
    for it in items:
        if it["kind"] != "mod" or n >= MAX_MOD:
            continue
        n += 1
        try:
            mods[it["url"]] = resolve_mod(it["url"], base, log)
        except Blocked:
            raise
        except Exception as e:
            mods[it["url"]] = str(e)
            log.append("MOD FAIL %s: %s" % (_hide(it["url"]), e))
    return _assemble(page, base, _page_title(html), items, mods)


def _report(host, page, log, result, error):
    head = ["LiteAPKs links log", time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
            "python %s | %s" % (sys.version.split()[0], platform.platform())]
    try:
        head.append("app_version=%s id=%s" % (getattr(host, "app_version", "?"), getattr(host, "id", "?")))
    except Exception:
        pass
    head.append("plugin_version=%s" % PLUGIN_VERSION)
    head.append("page: " + _hide(page))
    out = head + ["", "--- steps ---"] + [_hide(x) for x in log] + ["", "--- result ---"]
    if error:
        out.append("FAILED: " + _hide(error))
    elif result:
        out.append("OK: %d link(s) for %s" % (result["count"], result["title"]))
        for g in result["groups"]:
            out.append(" " + g["title"])
            for r in g["rows"]:
                out.append("   %s | %s | %s" % (r["label"][:50], _hide(r["url"]), r["note"] or "ok"))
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
        body = {"message": "liteapk log", "branch": LOG_BRANCH,
                "content": b.b64encode(text.encode("utf-8")).decode("ascii")}
        if sha:
            body["sha"] = sha
        host.gh.request("PUT", url, json=body)
        return "Log saved to the repo (config branch, %s)" % LOG_PATH
    except Exception as e:
        return "Log NOT saved to the repo: %s" % str(e)[:120]


# ---- screens ----

def build(host):
    host.title("LiteAPKs links (this phone)")
    host.text("Give a liteapks.com app or game page link. The phone reads the download page and shows the direct "
              "links (Original and MOD files). MOD links are valid about 3 hours. Any link can be sent to GitHub.")
    url = host.input("https://liteapks.com/graph-messenger.html")
    try:
        if host.prefill:
            url.text = str(host.prefill).strip()
    except Exception:
        pass
    host.button("Get links (this phone)", lambda: (CF.update(tries=0), host.show(run, url.text.strip())))
    host.button("Browse liteapks.com", lambda: host.show(browse_screen))
    host.status()
    host.back_button("Back")


def run(host, page, html=""):
    host.title("Getting the links")
    host.status()
    host.set_status("Reading the download page... (about 5-20 seconds)")
    log = []

    def work():
        result, error, blocked = None, "", False
        try:
            result = collect(page, html, log)
        except Blocked as e:
            error, blocked = str(e), True
        except Exception as e:
            error = str(e) if isinstance(e, Fail) else "%s: %s" % (type(e).__name__, e)
            if not isinstance(e, Fail):
                log.append(traceback.format_exc())
        report = _report(host, page, log, result, error)
        return {"result": result, "error": error, "report": report, "saved": _save(host, report), "blocked": blocked}

    def done(data, err):
        if err or not data:
            host.replace(show_error, "Plugin crashed: %s" % err, "\n".join(log), "not saved", page)
        elif data.get("blocked") and _bt() is not None:
            host.replace(browser_collect, page, html)
        elif data["error"]:
            host.replace(show_error, data["error"], data["report"], data["saved"], page)
        else:
            host.replace(show_results, data["result"], data["report"], data["saved"])

    host.background(work, done=done)
    host.back_button("Back")


def _upload(host, row, base):
    """Send the direct link to the 'Upload File' workflow (file -> GitHub Release)."""
    host.set_status("Starting the upload workflow...")

    def work():
        inp = {"file_url": row["url"], "run_title": (row["name"] or "apk")[:60], "referer": base}
        return host.gh.dispatch("upload-file.yml", inp, ref="main")

    def done(rid, err):
        host.set_status(("Failed: %s" % err) if err else
                        "Started (run %s). The file appears in Release History when it finishes." % rid)
    host.background(work, done=done)


def show_error(host, msg, report, saved, page=""):
    host.title("Failed")
    host.text(msg)
    host.text(saved)
    host.status()
    if page:
        host.button("Open in the in-app browser", lambda: host.replace(browse_screen, page))
    host.button("Copy log", lambda: (host.copy(report), host.set_status("Log copied")))
    host.text("Last lines of the log:\n" + "\n".join(report.splitlines()[-10:]))
    host.back_button("Back")


def show_results(host, res, report, saved):
    host.title("%s (%d link)" % (res["title"][:70], res["count"]))
    host.text(saved)
    rows = [r for g in res["groups"] for r in g["rows"] if r["url"]]
    host.status()
    if rows:
        host.button("Copy all links", lambda: (host.copy("\n".join(r["url"] for r in rows)),
                                               host.set_status("Copied %d links" % len(rows))))
        host.button("Share links", lambda: host.share_text("\n".join("%s | %s" % (r["name"], r["url"]) for r in rows)))
    host.button("Open the page in the in-app browser", lambda: host.show(browse_screen, res["page"]))
    host.button("Copy log", lambda: (host.copy(report), host.set_status("Log copied")))
    shown = 0
    for g in res["groups"]:
        host.text(g["title"])
        for r in g["rows"]:
            if shown >= MAX_BUTTONS:
                break
            shown += 1
            host.text("%s\n%s" % (r["name"] or r["label"], r["size"] or r["label"][:60]))
            if r["note"]:
                host.text("Problem: " + r["note"])
                continue
            host.row([("Copy", lambda u=r["url"]: (host.copy(u), host.set_status("Copied"))),
                      ("Open", lambda u=r["url"]: host.open_url(u)),
                      ("Upload to GitHub", lambda r=r: _upload(host, r, res["base"]))])
    host.back_button("Back")


def _bt():
    """core/browser_tool (the in-app browser used by tools); None on an app that has none or off the phone."""
    try:
        from core import browser_tool
        return browser_tool if browser_tool.supported() else None
    except Exception:
        return None


def finish_screen(host, page, log, result, error):
    host.title("Saving the log")
    host.status()
    host.set_status("Done. Saving the log...")

    def work():
        report = _report(host, page, log, result, error)
        return {"report": report, "saved": _save(host, report)}

    def done(data, err):
        if err or not data:
            host.replace(show_error, "Plugin crashed: %s" % err, "\n".join(log), "not saved", "")
        elif error:
            host.replace(show_error, error, data["report"], data["saved"], "")
        else:
            host.replace(show_results, result, data["report"], data["saved"])
    host.background(work, done=done)


def browser_collect(host, page, html=""):
    """Plain requests are blocked (Cloudflare): read the download page and every MOD page INSIDE the in-app browser
    (its cookies, TLS and user agent), one after another, then show the same result screen."""
    bt = _bt()
    log = ["plain requests were blocked: reading in the in-app browser"]
    if bt is None:
        return host.replace(finish_screen, page, log, None, "liteapks.com blocks plain requests and this app has no "
                                                             "in-app browser tool.")
    host.title("Reading in the in-app browser")
    host.status()
    host.set_status("Opening liteapks.com... If a checkbox shows, tap it. (up to 90 s per page)")
    st = {"cur": "", "ready": None, "nxt": None, "t0": 0.0, "poll": 0.0, "busy": False, "done": False,
          "base": "", "title": "", "items": [], "mods": {}, "queue": [], "curmod": ""}
    m = DL_PATH_RE.match(urlsplit(page).path)
    if m:
        st["base"] = "%s/download/%s" % (SITE, m.group(1))
    elif html:
        st["base"] = _dl_link(html)

    def end(ctx, result, error):
        if st["done"]:
            return
        st["done"] = True
        ctx.finish(lambda: host.replace(finish_screen, page, log, result, error))

    def visit(ctx, url, ready, nxt, what):
        st.update(cur=url, ready=ready, nxt=nxt, t0=time.time(), poll=0.0)
        log.append("OPEN %s" % _hide(url))
        ctx.say("Opening %s..." % what)
        ctx.load(url)

    def on_app(ctx, h):
        base = _dl_link(h)
        if not base:
            return end(ctx, None, "No download page link found on this page. Open an app/game page (…/name.html).")
        st["base"] = base
        visit(ctx, base, lambda x: "dl-item" in x, on_base, "the download page")

    def on_base(ctx, h):
        st["title"] = _page_title(h)
        items = parse_download(h, st["base"])
        if not items:
            return end(ctx, None, "The download page has no file links.")
        st["items"] = items
        st["queue"] = [it["url"] for it in items if it["kind"] == "mod"][:MAX_MOD]
        log.append("download page: %d item(s), %d MOD page(s) to open" % (len(items), len(st["queue"])))
        next_mod(ctx)

    def next_mod(ctx):
        if not st["queue"]:
            return end(ctx, _assemble(page, st["base"], st["title"], st["items"], st["mods"]), "")
        st["curmod"] = st["queue"].pop(0)
        visit(ctx, st["curmod"], lambda x: "data-link=" in x and "download" in x, on_mod, "a MOD page")

    def on_mod(ctx, h):
        try:
            st["mods"][st["curmod"]] = _mod_from_html(h)
        except Exception as e:
            st["mods"][st["curmod"]] = str(e)
            log.append("MOD FAIL %s: %s" % (_hide(st["curmod"]), e))
        next_mod(ctx)

    def tick(ctx):
        if st["done"] or st["busy"]:
            return
        now = time.time()
        if not st["cur"]:
            if st["base"]:
                return visit(ctx, st["base"], lambda x: "dl-item" in x, on_base, "the download page")
            return visit(ctx, page, lambda x: bool(_dl_link(x)), on_app, "the app page")
        if now - st["poll"] < 1.5:
            return
        st["poll"] = now
        el = now - st["t0"]
        if el > 90:
            return end(ctx, None, "Timed out (90 s) on %s" % _hide(st["cur"]))
        want = urlsplit(st["cur"]).path.rstrip("/")
        at = urlsplit(ctx.url or "").path.rstrip("/")
        if at != want or "just a moment" in (ctx.title or "").lower():
            ctx.say("Waiting for the page... %d s. Tap the checkbox if it shows." % el)
            return
        st["busy"] = True

        def got(h):
            st["busy"] = False
            h = h or ""
            if st["done"] or "just a moment" in _bt_title(h) or not st["ready"](h):
                return
            st["nxt"](ctx, h)
        ctx.read_html(got)

    host.back_button("Back", to=host.back)
    host.after(0.3, lambda: bt.start(host.nav, page if not st["base"] else st["base"], "LiteAPKs", [], host.back,
                                     on_tick=tick, back_text="Cancel", close_on_finish=True) or
               host.replace(finish_screen, page, log, None, "Could not open the in-app browser."))


def _bt_title(html):
    m = re.search(r"<title[^>]*>(.*?)</title>", html or "", re.I | re.S)
    return H.unescape(m.group(1)).strip().lower() if m else ""


def cf_screen(host, page):
    """Passes the Cloudflare check in the IN-APP BROWSER, keeps its cookie + user agent, then runs the search again
    with the page HTML the browser read."""
    bt = _bt()
    fail = lambda m: host.replace(show_error, m, "", "not saved", "")
    if bt is None:
        return fail("liteapks.com shows a Cloudflare check and this app has no in-app browser tool.")
    CF["tries"] += 1
    host.title("Cloudflare check")
    host.status()
    host.set_status("Opening liteapks.com in the in-app browser... (up to 90 s). If a checkbox shows, tap it.")
    st = {"t0": 0.0, "busy": False, "done": False, "force": False}

    def force(ctx):
        st["force"] = True
        ctx.say("Reading the page now...")

    def tick(ctx):
        if st["done"] or st["busy"]:
            return
        now = time.time()
        if not st["t0"]:
            st["t0"] = now
        el = now - st["t0"]
        title = (ctx.title or "").lower()
        if el > 90:
            st["done"] = True
            ctx.finish(lambda: fail("The Cloudflare check was not passed in 90 seconds. Try again."))
            return
        if not st["force"] and (el < 3 or not title or "just a moment" in title):
            ctx.say("Waiting for the check... %d s. Tap the checkbox if it shows." % el)
            return
        st["busy"] = True

        def got(html):
            st["busy"] = False
            if st["done"]:
                return
            html = html or ""
            if len(html) < 500 or "just a moment" in _bt_title(html):
                return
            st["done"] = True
            ck, ua = ctx.cookie(SITE + "/")
            CF["cookie"], CF["ua"] = ck or "", ua or ""
            ctx.finish(lambda: host.replace(run, page, html))
        ctx.read_html(got)

    host.back_button("Back", to=host.back)
    host.after(0.3, lambda: bt.start(host.nav, page, "Cloudflare", [("Read page now", force)], host.back,
                                     on_tick=tick, back_text="Cancel", close_on_finish=True) or
               fail("Could not open the in-app browser."))


def browse_screen(host, start_url=None):
    """liteapks.com in the IN-APP BROWSER: open an app, then 'Get links of this page' in the tool row. 'Back to tool'
    returns here. The page HTML is read from the browser view, so it works even if a plain request is blocked."""
    bt = _bt()
    host.title("Browse LiteAPKs")
    host.status()
    if bt is None:
        host.set_status("This app has no in-app browser tool. Opening the site in another app.")
        host.open_url(start_url or BROWSE_URL)
        host.back_button("Back")
        return
    host.set_status("Opening the in-app browser...")

    def get_links(ctx):
        url = ctx.url
        if _host(url) != "liteapks.com" or urlsplit(url).path.strip("/") == "":
            ctx.say("This is not an app page. Open an app or game first.")
            return
        W["last"] = url
        ctx.say("Reading the page...")
        ck, ua = ctx.cookie(SITE + "/")
        CF["cookie"], CF["ua"] = ck or "", ua or ""
        CF["tries"] = 0

        def got(html):
            ctx.finish(lambda: host.show(run, url, html or ""))
        ctx.read_html(got)

    host.back_button("Back", to=host.back)
    start = start_url or W.get("last") or BROWSE_URL
    host.after(0.3, lambda: bt.start(host.nav, start, "LiteAPKs", [("Get links of this page", get_links)],
                                     host.back) or host.open_url(start))
