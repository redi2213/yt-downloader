"""In-app browser > Export cookies > Full page export > Past exports: the exports already uploaded to the private
repository (api/export_prefs.REPO), grouped by site, newest first. Open one to see its files, save it on the phone
as a zip (Download/Yt-bridge/Browser), copy its path, or delete it; several can be selected and deleted in one
commit (services/page_export_service: start_list, start_download, start_delete).

English texts, translated by core/i18n. No Build needed. File contents (cookies, tokens) are never shown.
"""
import datetime

from kivy.clock import Clock
from kivy.uix.button import Button
from kivy.uix.textinput import TextInput

from screens.browser_tools import _status, _title
from screens.common import BTN_H, wrapped_label

_PER_PAGE = 20
_V = {}         # the screen's state: exports, domain, page, selecting, selected, back
_SORTS = (("date_desc", "Date: newest first"), ("date_asc", "Date: oldest first"),
          ("name_asc", "Site: A to Z"), ("name_desc", "Site: Z to A"),
          ("size_desc", "Size: largest first"), ("size_asc", "Size: smallest first"),
          ("files_desc", "Files: most first"))
_SORT = {"key": "date_desc"}     # kept while the app is open


def _ui(fn, *args):
    Clock.schedule_once(lambda dt: fn(*args))


def _button(nav, text, action):
    btn = Button(text=text, size_hint_y=None, height=BTN_H)
    btn.bind(on_press=lambda i: action(btn))
    nav.add(btn)
    return btn


def _wide(nav, text, action):
    from screens.browser_cookies import _wide_button
    return _wide_button(nav, text, action)


def _size(n):
    n = float(n or 0)
    if n < 1024:
        return f"{int(n)} B"
    n /= 1024
    return f"{n:.1f} KB" if n < 1024 else f"{n / 1024:.1f} MB"


def _back(nav):
    back = _V.get("back")
    if back:
        _button(nav, "Back to Full page export", lambda b, f=back: f())
    _button(nav, "Back to browser", lambda b: nav.show_browser())


# -- loading ---------------------------------------------------------------------------------------------------------
def open_exports(nav, back=None):
    from services import page_export_service as svc
    nav.remember(lambda: open_exports(nav, back))
    _V.clear()
    _V.update(back=back, exports=[], domain=None, query="", page=0, selecting=False, selected=set())
    nav.clear()
    _title(nav, "Past exports")
    status = _status()
    status.text = "Loading the exports..."
    nav.add(status)
    _back(nav)
    svc.start_list(lambda res: _ui(_loaded, nav, res))


def _loaded(nav, res):
    if not res.get("ok"):
        nav.clear()
        _title(nav, "Past exports")
        nav.add(wrapped_label(res.get("error") or "Could not read the exports"))
        _button(nav, "Try again", lambda b: open_exports(nav, _V.get("back")))
        _back(nav)
        return
    _V["exports"] = res.get("exports") or []
    _V["truncated"] = res.get("truncated")
    build_sites(nav)


# -- sites -----------------------------------------------------------------------------------------------------------
def build_sites(nav, note=""):
    from api import export_prefs
    exports = _V["exports"]
    nav.clear()
    _title(nav, "Past exports")
    status = _status()
    status.text = note
    nav.add(status)
    total = sum(e["size"] for e in exports)
    nav.add(wrapped_label(f"{len(exports)} export(s) in {export_prefs.REPO}, {_size(total)}"))
    if _V.get("truncated"):
        nav.add(wrapped_label("The repository is very large: GitHub returned only part of the list."))
    if not exports:
        nav.add(wrapped_label("No exports yet."))
    else:
        _search_box(nav, lambda: (_V.update(domain=None), build_exports(nav)))
        _button(nav, f"All sites ({len(exports)})", lambda b: _open_site(nav, None))
        counts = {}
        for e in exports:
            counts[e["domain"]] = counts.get(e["domain"], 0) + 1
        for domain in sorted(counts):
            _button(nav, f"{domain} ({counts[domain]})", lambda b, d=domain: _open_site(nav, d))
    _button(nav, "Refresh", lambda b: open_exports(nav, _V.get("back")))
    _back(nav)


def _open_site(nav, domain):
    _V.update(domain=domain, query="", page=0, selecting=False, selected=set())
    build_exports(nav)


def _sorted(items):
    key = _SORT["key"]
    items = sorted(items, key=lambda e: (e["stamp"], e["domain"]), reverse=True)    # newest first; sorts below are stable
    if key == "date_asc":
        return items[::-1]
    if key in ("name_asc", "name_desc"):
        return sorted(items, key=lambda e: e["domain"].lower(), reverse=key == "name_desc")
    if key in ("size_asc", "size_desc"):
        return sorted(items, key=lambda e: e["size"], reverse=key == "size_desc")
    if key == "files_desc":
        return sorted(items, key=lambda e: len(e["files"]), reverse=True)
    return items


def _items():
    domain, query = _V.get("domain"), (_V.get("query") or "").strip().lower()
    return _sorted([e for e in _V["exports"]
                    if (domain is None or e["domain"] == domain)
                    and (not query or query in e["domain"].lower() or query in e["stamp"])])


def _search_box(nav, after):
    box = TextInput(text=_V.get("query") or "", hint_text="Search a site or date (for example 2026-12)",
                    multiline=False, size_hint_y=None, height=BTN_H)
    nav.add(box)

    def go(_b):
        _V.update(query=box.text.strip(), page=0, selecting=False, selected=set())
        after()
    _button(nav, "Search", go)


def _int(text):
    try:
        value = int(str(text).strip())
    except ValueError:
        return None
    return value if value >= 0 else None


def _age_days(e):
    try:
        then = datetime.datetime.strptime(e["stamp"], "%Y-%m-%d_%H-%M-%S")
    except ValueError:
        return None
    return (datetime.datetime.now() - then).total_seconds() / 86400.0


def _sort_label():
    return dict(_SORTS).get(_SORT["key"], "Date: newest first")


def build_sort(nav):
    nav.clear()
    _title(nav, "Sort by")
    for key, label in _SORTS:
        def pick(_b, key=key):
            _SORT["key"] = key
            _V["page"] = 0
            build_exports(nav)
        _button(nav, ("(*) " if key == _SORT["key"] else "") + label, pick)
    _button(nav, "Cancel", lambda b: build_exports(nav))


def _card_text(e):
    mark = ""
    if _V.get("selecting"):
        mark = "[x] " if e["folder"] in _V["selected"] else "[ ] "
    return f"{mark}{e['domain']}\n{e['stamp']}  -  {len(e['files'])} files, {_size(e['size'])}"


# -- exports of a site -----------------------------------------------------------------------------------------------
def build_exports(nav, note=""):
    items = _items()
    if not items and _V.get("domain") is not None and not _V.get("query"):
        build_sites(nav, note)
        return
    pages = max(1, (len(items) + _PER_PAGE - 1) // _PER_PAGE)
    _V["page"] = min(_V.get("page", 0), pages - 1)
    shown = items[_V["page"] * _PER_PAGE:(_V["page"] + 1) * _PER_PAGE]
    nav.clear()
    _title(nav, _V.get("domain") or "All sites")
    status = _status()
    status.text = note
    nav.add(status)
    selecting, selected = _V["selecting"], _V["selected"]
    delete_btn = {}
    _button(nav, "Sort: " + _sort_label(), lambda b: build_sort(nav))
    _search_box(nav, lambda: build_exports(nav))
    if _V.get("query"):
        _button(nav, "Clear search", lambda b: (_V.update(query="", page=0), build_exports(nav)))
        if not items:
            nav.add(wrapped_label("No exports match."))

    def refresh_delete():
        btn = delete_btn.get("b")
        if btn is not None:
            btn.text = f"Delete selected ({len(selected)})"

    if not selecting:
        _button(nav, "Select", lambda b: (_V.update(selecting=True), build_exports(nav)))
    else:
        def save_chosen(_b):
            chosen = [e for e in _V["exports"] if e["folder"] in selected]
            if not chosen:
                status.text = "Select at least one export"
                return
            from services import page_export_service as svc
            _b.disabled = True
            status.text = "Downloading..."

            def done(res):
                _b.disabled = False
                status.text = (res.get("saved") + "\nThe zip holds cookies: delete it when you are done."
                               if res.get("ok") else res.get("error") or "Could not download")
            svc.start_download(chosen, lambda text: _ui(setattr, status, "text", text), lambda res: _ui(done, res))

        def select_all(_b):
            selected.update(e["folder"] for e in shown)
            build_exports(nav)

        def delete_chosen(_b):
            chosen = [e for e in _V["exports"] if e["folder"] in selected]
            if not chosen:
                status.text = "Select at least one export"
                return
            build_confirm(nav, chosen)
        _button(nav, "Select all on this page", select_all)
        _button(nav, "Done selecting", lambda b: (_V.update(selecting=False), selected.clear(), build_exports(nav)))
        _button(nav, "Save selected as one zip", save_chosen)
        delete_btn["b"] = _button(nav, f"Delete selected ({len(selected)})", delete_chosen)

    for e in shown:
        def tap(btn, e=e):
            if _V["selecting"]:
                selected.symmetric_difference_update({e["folder"]})
                btn.text = _card_text(e)
                refresh_delete()
            else:
                build_detail(nav, e)
        _wide(nav, _card_text(e), tap)

    if pages > 1:
        nav.add(wrapped_label(f"Page {_V['page'] + 1} of {pages}"))
        if _V["page"] > 0:
            _button(nav, "Previous", lambda b: (_V.update(page=_V["page"] - 1), build_exports(nav)))
        if _V["page"] < pages - 1:
            _button(nav, "Next", lambda b: (_V.update(page=_V["page"] + 1), build_exports(nav)))
    if not selecting:
        _button(nav, "Clean up (old exports)", lambda b: build_cleanup(nav))
    if _V.get("domain") is not None and not selecting:
        _button(nav, f"Delete all exports of this site ({len(items)})", lambda b: build_confirm(nav, list(items)))
    _button(nav, "Back to sites", lambda b: build_sites(nav))
    _back(nav)


# -- one export ------------------------------------------------------------------------------------------------------
def build_detail(nav, e, note=""):
    from screens.browser import _copy
    from services import page_export_service as svc
    nav.clear()
    _title(nav, "Export")
    nav.add(wrapped_label(f"Site: {e['domain']}\nTime: {e['stamp']}\nPath: {e['folder']}\n"
                          f"{len(e['files'])} files, {_size(e['size'])}"))
    nav.add(wrapped_label("\n".join(f"- {f['name']}  ({_size(f['size'])})" for f in e["files"])))
    meta_box = _status()
    meta_box.text = "Reading the details..."
    nav.add(meta_box)

    def show_meta(res):
        meta = res.get("meta") if res.get("ok") else None
        meta_box.text = (f"Page: {meta.get('url')}\nTime: {meta.get('time')}\n"
                         f"Network requests: {meta.get('requests')}, media found: {meta.get('media_found')}"
                         if meta else "")
    svc.start_meta(e, lambda res: _ui(show_meta, res))
    status = _status()
    status.text = note
    nav.add(status)

    def save_html(btn):
        btn.disabled = True
        status.text = "Saving page.html..."

        def done(res):
            btn.disabled = False
            status.text = res.get("saved") if res.get("ok") else res.get("error") or "Could not save"
        svc.start_save_file(e, "page.html", lambda res: _ui(done, res))

    def download(btn):
        btn.disabled = True
        status.text = "Downloading..."

        def done(res):
            btn.disabled = False
            status.text = (res.get("saved") + "\nThe zip holds the cookies of the site: delete it when you are done."
                           if res.get("ok") else res.get("error") or "Could not download")
        svc.start_download(e, lambda text: _ui(setattr, status, "text", text), lambda res: _ui(done, res))

    def copy_path(_b):
        _copy(e["folder"])
        status.text = "Path copied"

    _button(nav, "Save on the phone (zip)", download)
    _button(nav, "Save page.html on the phone", save_html)
    _button(nav, "Copy path", copy_path)
    _button(nav, "Delete this export", lambda b: build_confirm(nav, [e], lambda: build_detail(nav, e)))
    _button(nav, "Back to the list", lambda b: build_exports(nav))
    _back(nav)


# -- clean up: delete old exports ------------------------------------------------------------------------------------
def build_cleanup(nav, note=""):
    domain = _V.get("domain")
    scope = [e for e in _V["exports"] if domain is None or e["domain"] == domain]
    nav.clear()
    _title(nav, "Clean up")
    nav.add(wrapped_label(f"Scope: {domain or 'All sites'} ({len(scope)} exports). Nothing is deleted before "
                          "you confirm."))
    status = _status()
    status.text = note
    nav.add(status)
    days = TextInput(text="30", hint_text="Days", multiline=False, input_filter="int",
                     size_hint_y=None, height=BTN_H)
    nav.add(days)

    def older(_b):
        n = _int(days.text)
        if n is None:
            status.text = "Type a number of days"
            return
        chosen = [e for e in scope if _age_days(e) is not None and _age_days(e) >= n]
        _confirm_or_say(nav, chosen, status)
    _button(nav, "Delete exports older than these days", older)
    keep = TextInput(text="3", hint_text="How many to keep", multiline=False, input_filter="int",
                     size_hint_y=None, height=BTN_H)
    nav.add(keep)

    def newest(_b):
        n = _int(keep.text)
        if not n:
            status.text = "Type how many to keep (1 or more)"
            return
        by_site = {}
        for e in sorted(scope, key=lambda x: x["stamp"], reverse=True):
            by_site.setdefault(e["domain"], []).append(e)
        _confirm_or_say(nav, [e for lst in by_site.values() for e in lst[n:]], status)
    _button(nav, "Keep only the newest N of each site", newest)
    _button(nav, "Back to the list", lambda b: build_exports(nav))


def _confirm_or_say(nav, chosen, status):
    if not chosen:
        status.text = "Nothing to delete"
        return
    build_confirm(nav, chosen, lambda: build_cleanup(nav))


# -- deleting (always asks first) ------------------------------------------------------------------------------------
def build_confirm(nav, exports, cancel=None):
    from api import export_prefs
    from services import page_export_service as svc
    cancel = cancel or (lambda: build_exports(nav))
    files = sum(len(e["files"]) for e in exports)
    nav.clear()
    _title(nav, "Delete exports")
    nav.add(wrapped_label(f"Delete {len(exports)} export(s) ({files} files) from {export_prefs.REPO}?\n"
                          + "\n".join(e["folder"] for e in exports[:15])
                          + (f"\n... and {len(exports) - 15} more" if len(exports) > 15 else "")))
    nav.add(wrapped_label("They are deleted in one commit; the old files stay only in the repository history."))
    status = _status()
    nav.add(status)
    yes = Button(text="Yes, delete", size_hint_y=None, height=BTN_H)

    def done(res):
        if not res.get("ok"):
            yes.disabled = False
            status.text = res.get("error") or "Could not delete"
            return
        gone = set(res.get("folders") or [])
        _V["exports"] = [e for e in _V["exports"] if e["folder"] not in gone]
        _V["selected"].difference_update(gone)
        _V["selecting"] = False
        build_exports(nav, f"Deleted {len(gone)} export(s)")

    def run(_b):
        yes.disabled = True
        svc.start_delete(exports, lambda text: _ui(setattr, status, "text", text), lambda res: _ui(done, res))
    yes.bind(on_press=run)
    nav.add(yes)
    _button(nav, "Cancel", lambda b: cancel())
