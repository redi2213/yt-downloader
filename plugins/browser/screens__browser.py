"""The in-app browser: the address bar (Kivy) over a native WebView, and the list of files found.

While the browser screen is shown the WebView covers the area under the bar; every other screen
hides it (Navigator.clear), so it never stays on top of a menu. The round badge (top right, drawn
natively) shows how many files were found, or "YT" on a YouTube video page; tapping it opens the list.
"""
import time

from kivy.clock import Clock
from kivy.core.window import Window
from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.label import Label
from kivy.uix.modalview import ModalView
from kivy.uix.scrollview import ScrollView
from kivy.uix.textinput import TextInput
from kivy.uix.widget import Widget

from core import android_actions, android_browser, browser_media as bm
from screens.common import (BTN_H, CARD, CARD_ON, GAP, PAD, back_button, card_box, content_width,
                            fa_font_kwargs, fa_text, paint_card, wrapped_label, wrapped_label_height)
from screens import browser_pages, browser_profiles, browser_tools
from api import browser_prefs
from services import browser_service

try:                        # tools that use this browser (Lab ...) and the per-site ad rules
    from core import ad_rules, browser_tool
except Exception:           # an older app without them
    ad_rules = browser_tool = None

START_PAGE = "https://www.google.com"


def _end_tool():
    """The browser's Close button ends the session of a tool that opened this tab."""
    if browser_tool is not None:
        browser_tool.clear()


def _bar_h(rows):
    return rows * BTN_H + (rows - 1) * GAP


def _tab_manager(nav):
    """The app's TabManager (screens/tabs.py). ``nav.app`` here is the TabShell of this tab, which has no ``tabs``:
    the manager is ``shell.manager`` (the whole App has it as ``tabs``)."""
    app = getattr(nav, "app", None)
    for name in ("manager", "tabs"):
        mgr = getattr(app, name, None)
        if mgr is not None and hasattr(mgr, "open_overlay"):
            return mgr
    return None


def _app_tab_count(nav, state):
    try:
        mgr = _tab_manager(nav)
        if mgr is not None:
            return len(mgr.tabs)
    except Exception:
        pass
    return state.tabs.count()


def _open_app_tabs(nav, br, state):
    """The App tab button: the app's tabs (screens/tabs.py), not the browser's own tabs (the Browser tab button).
    The native WebView would cover the list, so it is hidden first; it comes back when the list is closed without
    switching (a switch restores it through TabManager)."""
    mgr = _tab_manager(nav)
    shell = getattr(mgr, "active", None)
    if mgr is None or shell is None:
        browser_pages.open_tabs(nav)        # an older app without app tabs
        return
    try:
        getattr(mgr, "capture", lambda s: None)(shell)     # the page's picture for its card, before the view is hidden
    except Exception:
        pass
    br.hide()
    br.visible = True                       # only the flag: TabManager restores the page when this tab is opened again
    mgr.open_overlay()
    overlay = getattr(mgr, "_overlay", None)
    if not overlay:
        br.show(True)
        return

    def closed(*_a):
        def back(_dt):
            if mgr.active is shell and shell.nav is nav and nav.browser is not None:
                nav.show_browser()          # nothing was switched: put the page back
        Clock.schedule_once(back, 0.4)

    overlay["dlg"].bind(on_dismiss=closed)


_QP_KEY = "browser_quick_profile"       # one choice for the whole browser (not per profile)


def _profile_btn_on():
    """Browser settings > the Profile button next to Go. On unless it was switched off."""
    try:
        from api.github.auth import _settings_store as st
        if st.exists(_QP_KEY):
            return st.get(_QP_KEY).get("data") != "off"
    except Exception:
        pass
    return True


def _set_profile_btn(on):
    try:
        from api.github.auth import _settings_store as st
        st.put(_QP_KEY, data="on" if on else "off")
    except Exception:
        pass


def _quick_profile_button(nav, br):
    """The small Profile button next to Go (the name of the active profile), or None when it is switched off."""
    try:
        if not _profile_btn_on() or not android_browser.profiles_supported():
            return None
        cur = browser_profiles.profiles().current()
        btn = browser_profiles._colored(cur["name"][:7], cur["color"], cur["name"], size_hint_x=0.14)
        btn.bind(on_press=lambda i: _open_profile_picker(nav, br))
        return btn
    except Exception:
        return None


def _open_profile_picker(nav, br):
    """Quick profile switch: the list of profiles. The native WebView would cover it, so it is hidden first; it
    comes back when the list is closed without a choice."""
    try:
        pf = browser_profiles.profiles()
        entries = pf.entries()
    except Exception:
        return
    br.hide()
    chosen = {"pid": None}
    dlg = ModalView(size_hint=(0.9, 0.8), background="", background_color=(0.13, 0.10, 0.09, 1))
    box = BoxLayout(orientation="vertical", padding=dp(12), spacing=GAP)
    box.add_widget(Label(text="Switch profile", size_hint_y=None, height=BTN_H))
    scroll = ScrollView()
    lst = BoxLayout(orientation="vertical", spacing=GAP, size_hint_y=None)
    lst.bind(minimum_height=lst.setter("height"))
    scroll.add_widget(lst)
    box.add_widget(scroll)

    def pick(pid):
        chosen["pid"] = pid
        dlg.dismiss()

    for e in entries:
        btn = browser_profiles._colored(browser_profiles._tag(e, e["id"] == pf.active_id), e["color"], e["name"],
                                        size_hint_y=None, height=BTN_H)
        btn.bind(on_press=lambda b, pid=e["id"]: pick(pid))
        lst.add_widget(btn)
    close_btn = Button(text="Close", size_hint_y=None, height=BTN_H)
    close_btn.bind(on_press=lambda b: dlg.dismiss())
    box.add_widget(close_btn)
    dlg.add_widget(box)

    def closed(*_a):
        def after(_dt):
            if nav.browser is not br:
                return
            pid = chosen["pid"]
            if pid is None or pid == pf.active_id:
                br.show(True)               # nothing was chosen: put the page back
                return
            if browser_profiles.activate(nav, pid):
                br.show(True)
            else:
                nav.show_browser()          # the page is built again in the other profile
        Clock.schedule_once(after, 0.3)

    dlg.bind(on_dismiss=closed)
    dlg.open()


def _is_start(u):
    """The default start page (google.com home, no query): what a tab must not end up on by mistake."""
    u = (u or "").split("#")[0].strip().lower()
    for p in ("https://", "http://"):
        if u.startswith(p):
            u = u[len(p):]
    host, _, rest = u.partition("/")
    return host in ("google.com", "www.google.com") and rest.strip("/") == ""


def _same_page(a, b):
    def norm(u):
        return (u or "").split("#")[0].strip().rstrip("/").lower()
    return norm(a) == norm(b)

_KIND = {"video": "Video file", "audio": "Audio file", "hls": "HLS stream", "dash": "DASH stream",
         "archive": "Archive file", "apk": "APK file", "pkg": "Package file", "doc": "Document",
         "custom": "Custom file", "other": "Unknown file"}
_CAT_LABEL = {"video": "Videos", "audio": "Audio", "archive": "Archives", "apk": "APK files",
              "pkg": "Packages", "doc": "Documents", "custom": "Custom", "other": "Other"}
_PROFBTN_TEXT = {True: "Profile button next to Go: ON", False: "Profile button next to Go: OFF"}
_CUSTOM_ERRORS = {"invalid": "Not a valid extension (letters and digits only, up to 8)",
                  "builtin": "This type is already built in", "duplicate": "Already in the list"}


def build(nav, url=None):
    nav.clear()
    try:
        nav.app.show_topbar(False)      # the page has its own bar; Home is in the browser Menu
    except Exception:
        pass
    if not android_browser.supported():
        nav.add(wrapped_label("The browser works only on the phone (Android)."))
        nav.add(back_button(nav))
        return
    if nav.browser is None:
        nav.browser = android_browser.Browser()
    br = nav.browser
    browser_profiles.prepare(nav, br)       # which profile the WebView is made with; its data are read next
    state = browser_service.state()         # tabs, history and bookmarks (they stay after the app is closed)
    tab = state.tabs.current()
    tab_id = tab["id"]
    sess = state.tabs.session_for(tab_id)   # the files found in this tab only
    nav.browser_session = sess
    sess.set_rules(browser_service.load_rules())        # the file types chosen in Browser settings
    state.flush()

    tool = browser_tool.for_tab(tab_id) if browser_tool is not None else None     # a tool opened this tab
    rows = 3 if tool is not None else 2
    bar = BoxLayout(orientation="vertical", size_hint_y=None, height=_bar_h(rows), spacing=GAP)
    row1 = BoxLayout(orientation="horizontal", size_hint_y=None, height=BTN_H, spacing=GAP)
    quick_profile = _quick_profile_button(nav, br)      # None when switched off in Browser settings
    q = quick_profile is not None
    url_box = TextInput(text=sess.page or tab.get("url") or "", hint_text="Search or type a link", multiline=False, size_hint_x=0.30 if q else 0.40)
    copy_btn = Button(text="Copy", size_hint_x=0.12 if q else 0.14)
    go_btn = Button(text="Go", size_hint_x=0.12 if q else 0.16)
    apptab_btn = Button(text=f"App tab ({_app_tab_count(nav, state)})", size_hint_x=0.32 if q else 0.30)
    row1.add_widget(url_box)
    row1.add_widget(copy_btn)
    row1.add_widget(go_btn)
    if q:
        row1.add_widget(quick_profile)
    row1.add_widget(apptab_btn)
    row2 = BoxLayout(orientation="horizontal", size_hint_y=None, height=BTN_H, spacing=GAP)
    buttons = {}
    for key, text, width in (("back", "<", 0.07), ("forward", ">", 0.07), ("reload", "Reload", 0.17),
                             ("btabs", f"Browser tab ({state.tabs.count()})", 0.30),
                             ("menu", "Menu", 0.20), ("close", "Close", 0.19)):
        buttons[key] = Button(text=text, size_hint_x=width)
        row2.add_widget(buttons[key])
    buttons["btabs"].font_size = "13sp"
    buttons["tabs"] = apptab_btn            # the app's tabs (named "App tab": the browser has its own tabs in Menu)
    bar.add_widget(row1)
    bar.add_widget(row2)
    tool_ctx = None
    if tool is not None:
        tool_row = BoxLayout(orientation="horizontal", size_hint_y=None, height=BTN_H, spacing=GAP)
        note = Label(text=tool.tool, size_hint_x=0.22, font_size="12sp", halign="center", valign="middle")
        note.bind(size=lambda w, s: setattr(w, "text_size", (s[0], None)))
        tool_row.add_widget(note)
        tool_ctx = browser_tool.Ctx(tool, br, sess, state, lambda text: setattr(note, "text", text[:70]))
        picks = list(tool.buttons) + [(tool.back_text, tool.return_to)]
        share = 0.78 / len(picks)

        def run_tool_button(fn, last):
            try:
                if last:                # back to the tool: the session ends
                    tool_ctx.finish(fn)
                else:
                    fn(tool_ctx)
            except Exception as e:
                tool_ctx.say("Error: %s" % e)
        for n, (text, fn) in enumerate(picks):
            tb = Button(text=text, size_hint_x=share, font_size="12sp", halign="center", valign="middle")
            tb.bind(size=lambda w, s: setattr(w, "text_size", (s[0] - dp(6), None)))
            tb.bind(on_press=lambda i, fn=fn, last=(n == len(picks) - 1): run_tool_button(fn, last))
            tool_row.add_widget(tb)
        bar.add_widget(tool_row)
    nav.add(bar)

    def open_typed(*_args):
        target = bm.normalize_input(url_box.text)
        if target:
            url_box.focus = False
            br.load(target)

    def copy_page_link(*_args):
        # copies the address of the page being viewed (not a half-typed text)
        link = sess.page or url_box.text or ""
        if not link:
            return
        _copy(link)
        copy_btn.text = "Copied"
        Clock.schedule_once(lambda dt: setattr(copy_btn, "text", "Copy"), 1.2)

    copy_btn.bind(on_press=copy_page_link)
    go_btn.bind(on_press=open_typed)
    url_box.bind(on_text_validate=open_typed)
    buttons["back"].bind(on_press=lambda i: br.back())
    buttons["forward"].bind(on_press=lambda i: br.forward())
    buttons["reload"].bind(on_press=lambda i: br.reload())
    buttons["tabs"].bind(on_press=lambda i: _open_app_tabs(nav, br, state))
    buttons["btabs"].bind(on_press=lambda i: browser_pages.open_tabs(nav))     # the browser's own tabs
    buttons["menu"].bind(on_press=lambda i: browser_pages.open_menu(nav))
    buttons["close"].bind(on_press=lambda i: (_end_tool(), state.flush(), nav.show_home()))

    def place(_dt=None):
        # the WebView starts right under the bar; skip when another screen replaced this one meanwhile
        if bar.parent is None:
            return
        try:
            top = int(max(0, Window.height - bar.to_window(bar.x, bar.y)[1] + GAP / 2))
        except Exception:
            top = int(PAD + bar.height + GAP)
        br.ensure(top)
        br.set_extensions(sess.rules.csv())         # the helper reports the file types switched on
        br.set_top(top)
        br.show(True)

    place()
    Clock.schedule_once(place, 0.2)
    Clock.schedule_once(place, 0.8)

    def check_profile(_dt=None):
        if bar.parent is not None and not br.profile_ok():
            browser_profiles.fall_back(nav)     # the WebView could not use the profile: never mix its data with another

    Clock.schedule_once(check_profile, 1.0)
    browser_tools.apply_saved(br, state, tab_id)    # dark mode, blocking and this tab's desktop view reach the helper first
    if ad_rules is not None:
        try:
            ad_rules.apply(br)                      # extra ad hosts / boxes of single sites
        except Exception:
            pass

    def relayout(on):
        # the Find row makes the bar one row taller; the WebView moves down with it
        if on and find.row.parent is None:
            bar.add_widget(find.row)
            bar.height = _bar_h(rows + 1)
        elif not on and find.row.parent is bar:
            bar.remove_widget(find.row)
            bar.height = _bar_h(rows)
        Clock.schedule_once(place, 0.1)
        Clock.schedule_once(place, 0.5)

    find = browser_tools.FindBar(nav, br, relayout)
    wanted = getattr(nav, "browser_find", None) or {}
    if wanted.get("on"):
        find.show(wanted.get("q", ""))      # from the menu's "Find in page", or back from another screen
    expect = {"url": "", "until": 0.0}      # the address this tab must show right after a switch
    if br.tab_id != tab_id or not br.started:
        # another tab (or the first start): the helper keeps the page of the tab we leave and shows this one
        want = url or tab.get("url") or ""
        br.switch_tab(br.tab_id, tab_id, want or START_PAGE)
        if want and not _is_start(want):
            expect["url"], expect["until"] = want, time.monotonic() + 6.0
    elif url:
        br.load(url)
    if sess.needs_rescan and br.started and sess.page:
        sess.needs_rescan = False           # a file type was switched on: look at the page again
        Clock.schedule_once(lambda dt: br.rescan(sess.page), 0.5)

    def on_back():
        if br.can_back():
            br.back()
            return True
        return False

    nav.back_hook = on_back

    def tick():
        if bar.parent is None:
            return
        state.save_if_due()
        data = br.poll()
        if not data:
            return
        new_tab = data.get("new_tab")
        if new_tab:
            # the page asked for a new window (a link the user tapped): a new tab; this page stays as it is
            if state.tabs.new(new_tab) is not None:
                state.flush()
                nav.show_browser()
                return
            br.load(new_tab)                # the tab limit is reached: open it here
        sess.merge(data)
        if tool_ctx is not None and tool.on_tick is not None and not tool.done:
            try:
                tool.on_tick(tool_ctx)          # a tool that waits for something (a Cloudflare check ...)
            except Exception as e:
                tool_ctx.say("Error: %s" % e)
            if tool.done:
                return                          # the tool took the screen back
        menu = data.get("link_menu")
        if menu:
            # a link was pressed and held: its menu (background tab, copy, share ...)
            try:
                import json
                info = json.loads(menu)
            except Exception:
                info = None
            if isinstance(info, dict) and info.get("url"):
                browser_pages.open_link_menu(nav, str(info["url"]), str(info.get("text") or ""))
                return
        find.update(data)
        if expect["url"]:
            # right after a tab switch the view fell back to the Google start page instead of the tab's page
            if time.monotonic() > expect["until"] or (sess.page and _same_page(sess.page, expect["url"])):
                expect["url"] = ""
            elif sess.page and _is_start(sess.page):
                target, expect["url"] = expect["url"], ""
                br.load(target)
                return
        state.page_seen(tab_id, sess.page, sess.title)
        if sess.notice and not data.get("tapped"):
            if browser_prefs.get_flag("click_editor"):
                # the setting asks for the download editor of a clicked direct file link
                newest = max(sess.items.values(), key=lambda i: i["seq"], default=None)
                sess.take_notice()
                if newest is not None:
                    open_actions(nav, [newest["key"]])
                    return
            nav.show_browser_list()         # a download started on the page: its file is in the list now
            return
        page = sess.page
        if page and not url_box.focus and url_box.text != page:
            url_box.text = page
        if bm.is_ytdlp_page(page):
            br.set_badge("YT")
        else:
            br.set_badge(str(sess.count()) if sess.count() else "")
        if data.get("tapped"):
            nav.show_browser_list()

    nav.start_progress_timer(tick, interval=0.5)


# -- the list ---------------------------------------------------------------------------------------------------
def _set(widget, text):
    if getattr(widget, "_ytb_src", widget.text) != text:
        widget.text = text


def _sub(e):
    if e["kind"] == "ytdlp":
        bits = [e.get("quality"), e.get("size_label"), e.get("codec"), "via GitHub"]
    else:
        bits = [_KIND.get(e["kind"], "Unknown file"), e.get("quality")]
        if e["kind"] in bm.FILE_KINDS:
            bits.append(bm.fmt_size(e.get("size")) or ("size ?" if e.get("probed") else "..."))
        else:
            bits.append("via GitHub")
    return "  |  ".join(b for b in bits if b)


def _text(e, width):
    return f"{fa_text(e.get('name') or '', width)}\n{_sub(e)}"


def _group_text(u, width, opened):
    """A video in several qualities: its name, how many qualities and which (tap = open / close)."""
    quals = [m.get("quality") for m in u["members"] if m.get("quality")]
    line2 = f"{len(u['members'])} qualities"
    if quals:
        line2 += "  |  " + ", ".join(quals[:5]) + ("..." if len(quals) > 5 else "")
    return f"{'- ' if opened else '+ '}{fa_text(u['name'] or '', width)}\n{line2}"


PAGE = 30           # rows drawn at a time; "Show more" adds the next ones (a long list stays smooth)
CHK_W = dp(52)      # the select box at the start of a row
INDENT = dp(18)     # the qualities of an open group are drawn a little inside
CARD_PART = [0.13, 0.28, 0.20, 1]       # some (not all) qualities of a group are selected
_MARKS = {0: "[   ]", 1: "[ - ]", 2: "[ x ]"}
_SORT_NAMES = {"newest": "Newest", "oldest": "Oldest", "size": "Size", "quality": "Quality",
               "name": "Name", "type": "Type"}
_EMPTY = "No files found yet. Play a video or open a file link on the page, then tap the badge again."


def _sort_text(mode):
    return "Sort: " + _SORT_NAMES.get(mode, "Newest")


def _filter_text(cat):
    return "Type: " + ("All" if cat == "all" else _CAT_LABEL.get(cat, "Other"))


def _info_text(entries, selected):
    count, total, unknown = bm.selection_summary(entries, selected)
    text = f"Selected: {count} of {len(entries)}"
    if total:
        text += f"  |  Total {bm.fmt_size(total)}" + ("+" if unknown else "")
    return text


def _row(widgets, height=BTN_H):
    row = BoxLayout(orientation="horizontal", size_hint_y=None, height=height, spacing=GAP)
    for w in widgets:
        row.add_widget(w)
    return row


def build_list(nav):
    nav.clear()
    sess = nav.browser_session
    token = object()
    nav.browser_list_token = token
    nav.add(Label(text="Found files", size_hint_y=None, height=BTN_H))
    caught = sess.take_notice()
    if caught:
        nav.add(wrapped_label(f"{len(caught)} download(s) caught from the page - find them below"))

    if bm.is_ytdlp_page(sess.page) and sess.ytdlp_for != sess.page:
        sess.ytdlp_for = sess.page
        nav.add(wrapped_label("Reading the qualities on this phone..."))

        def done(res):
            def apply():
                if res.get("ok"):
                    sess.set_ytdlp(res["formats"])
                else:
                    sess.ytdlp_error = res["error"]
                if nav.browser_list_token is token:
                    nav.show_browser_list()
            nav.schedule(apply)

        browser_service.start_ytdlp(sess.page, done)
        nav.add(button_row(nav, "Back to browser", nav.show_browser))
        return

    if sess.ytdlp_error:
        nav.add(wrapped_label(f"The phone could not read the qualities ({sess.ytdlp_error})."))

    # state of this screen: sort mode (saved as the default), rows drawn, what the last draw showed
    state = {"mode": browser_service.default_sort(), "shown": PAGE, "version": None, "keys": None,
             "entries": [], "scan": 0}
    marks, labels = {}, {}          # row key -> (card colour, select box, entry keys) / its text button
    inner = content_width() - 2 * dp(8)
    base_w = inner - dp(16) - CHK_W - dp(4)

    sort_btn = Button(text=_sort_text(state["mode"]), size_hint_x=0.42)
    refresh_btn = Button(text="Refresh", size_hint_x=0.29)
    clear_btn = Button(text="Clear", size_hint_x=0.29)
    nav.add(_row([sort_btn, refresh_btn, clear_btn]))
    filter_btn = Button(text=_filter_text(sess.type_filter), size_hint_x=0.5)
    settings_btn = Button(text="Browser settings", size_hint_x=0.5)
    nav.add(_row([filter_btn, settings_btn]))
    all_btn = Button(text="Select all")
    none_btn = Button(text="Deselect all")
    nav.add(_row([all_btn, none_btn]))
    info = Label(text="", size_hint_y=None, height=BTN_H, color=(1, 0.75, 0.4, 1), halign="center")
    info.text_size = (content_width(), None)
    nav.add(info)
    dl_btn = Button(text="Download selected")
    act_btn = Button(text="Actions for selected")
    nav.add(_row([dl_btn, act_btn]))

    rows_box = BoxLayout(orientation="vertical", size_hint_y=None, spacing=dp(4))
    rows_box.bind(minimum_height=rows_box.setter("height"))
    nav.add(rows_box)
    more_box = BoxLayout(orientation="vertical", size_hint_y=None)
    more_box.bind(minimum_height=more_box.setter("height"))
    nav.add(more_box)
    nav.add(button_row(nav, "Try this page on GitHub (Any site)", lambda: nav.browser_send_page(sess.page)))
    nav.add(button_row(nav, "Back to browser", nav.show_browser))

    def update_info():
        entries = state["entries"]
        if state["scan"] > 0 and not entries:
            text = "Scanning the page again..."
        else:
            text = _info_text(entries, sess.selected)
        info.text = text
        info.height = max(BTN_H, wrapped_label_height(text, width=content_width()))

    def mark_of(keys):
        n = sum(1 for k in keys if k in sess.selected)
        return 2 if n and n == len(keys) else (1 if n else 0)

    def refresh_marks():
        for color, chk, keys in marks.values():
            m = mark_of(keys)
            color.rgba = (CARD, CARD_PART, CARD_ON)[m]
            if chk.text != _MARKS[m]:
                chk.text = _MARKS[m]

    def toggle(keys):
        if all(k in sess.selected for k in keys):
            sess.selected -= set(keys)
        else:
            sess.selected |= set(keys)
        refresh_marks()
        update_info()

    def select_all(on):
        if on:
            sess.selected |= {e["key"] for e in state["entries"]}
        else:
            sess.selected -= {e["key"] for e in state["entries"]}
        refresh_marks()
        update_info()

    def toggle_open(gkey):
        sess.open_groups ^= {gkey}
        render(force=True)

    def make_card(key, keys, text, name, on_body, member=False):
        """One row: a select box (selects) and the text (opens the actions menu / opens the group)."""
        width = base_w - (INDENT if member else 0)
        height = max(BTN_H, wrapped_label_height(text, extra_padding=dp(14), width=width))
        card = card_box([height])
        color = paint_card(card, CARD)
        line = BoxLayout(orientation="horizontal", size_hint_y=None, height=height, spacing=dp(4))
        chk = Button(text=_MARKS[0], size_hint=(None, None), size=(CHK_W, height),
                     background_normal="", background_color=(0, 0, 0, 0))
        chk.bind(on_press=lambda i: toggle(keys))
        body = Button(text=text, size_hint_y=None, height=height, halign="left", valign="middle",
                      background_normal="", background_color=(0, 0, 0, 0), **fa_font_kwargs(name))
        body.text_size = (width, None)
        body.bind(on_press=lambda i: on_body())
        line.add_widget(chk)
        line.add_widget(body)
        card.add_widget(line)
        marks[key] = (color, chk, keys)
        labels[key] = body
        refresh_marks_one(key)
        if not member:
            return card
        wrap = BoxLayout(orientation="horizontal", size_hint_y=None, height=height + 2 * dp(8))
        wrap.add_widget(Widget(size_hint_x=None, width=INDENT))
        wrap.add_widget(card)
        return wrap

    def refresh_marks_one(key):
        color, chk, keys = marks[key]
        m = mark_of(keys)
        color.rgba = (CARD, CARD_PART, CARD_ON)[m]
        chk.text = _MARKS[m]

    def make_row(e, member=False):
        key = e["key"]
        text = _sub(e) if member else _text(e, base_w)
        return make_card(key, [key], text, e.get("name"), lambda k=key: open_actions(nav, [k]), member)

    def make_group(u):
        gkey = u["key"]
        text = _group_text(u, base_w, gkey in sess.open_groups)
        return make_card(gkey, [m["key"] for m in u["members"]], text, u["name"], lambda k=gkey: toggle_open(k))

    def show_more(_i=None):
        state["shown"] += PAGE
        render(force=True)

    def render(force=False):
        every = sess.all_entries()
        sess.selected &= {e["key"] for e in every}          # a row that is gone cannot stay selected
        if sess.type_filter != "all" and not any(bm.category_of(e) == sess.type_filter for e in every):
            sess.type_filter = "all"                        # nothing of that type is left
        entries = bm.filter_entries(every, sess.type_filter)
        state["entries"] = entries
        filter_btn.text = _filter_text(sess.type_filter)
        units = bm.sort_units(bm.group_units(entries), state["mode"])
        shown = units[:state["shown"]]
        layout = tuple((u["key"], u["key"] in sess.open_groups,
                        tuple(m["key"] for m in u["members"]) if u["members"] else ()) for u in shown)
        if force or layout != state["keys"]:
            state["keys"] = layout
            rows_box.clear_widgets()
            more_box.clear_widgets()
            marks.clear()
            labels.clear()
            if not entries:
                rows_box.add_widget(wrapped_label(_EMPTY))
            for u in shown:
                if u["members"] is None:
                    rows_box.add_widget(make_row(u["entry"]))
                    continue
                rows_box.add_widget(make_group(u))
                if u["key"] in sess.open_groups:
                    for m in u["members"]:
                        rows_box.add_widget(make_row(m, member=True))
            if len(units) > len(shown):
                more = Button(text="Show more", size_hint_y=None, height=BTN_H)
                more.bind(on_press=show_more)
                more_box.add_widget(more)
        else:
            for u in shown:         # same rows: only the sizes / qualities that arrived are redrawn
                if u["members"] is None:
                    if u["key"] in labels:
                        _set(labels[u["key"]], _text(u["entry"], base_w))
                    continue
                opened = u["key"] in sess.open_groups
                if u["key"] in labels:
                    _set(labels[u["key"]], _group_text(u, base_w, opened))
                if opened:
                    for m in u["members"]:
                        if m["key"] in labels:
                            _set(labels[m["key"]], _sub(m))
        update_info()

    def cycle_sort(_i):
        modes = bm.SORT_MODES
        state["mode"] = modes[(modes.index(state["mode"]) + 1) % len(modes)]
        sort_btn.text = _sort_text(state["mode"])
        browser_service.save_default_sort(state["mode"])
        state["shown"] = PAGE
        render(force=True)

    def cycle_filter(_i):
        have = bm.count_by_category(sess.all_entries())
        modes = ["all"] + [c for c in bm.CATEGORIES + ("other",) if have.get(c)]
        cur = sess.type_filter if sess.type_filter in modes else "all"
        sess.type_filter = modes[(modes.index(cur) + 1) % len(modes)]
        state["shown"] = PAGE
        render(force=True)

    def do_clear(_i):
        sess.clear()
        state["shown"] = PAGE
        state["scan"] = 0
        render(force=True)

    def do_refresh(_i):
        sess.restart_scan()
        if nav.browser is not None:
            nav.browser.rescan(sess.page)
        state["shown"] = PAGE
        if bm.is_ytdlp_page(sess.page):
            nav.show_browser_list()         # reads the qualities of the page again
            return
        state["scan"] = 8
        render(force=True)

    def chosen_keys():
        return [e["key"] for e in state["entries"] if e["key"] in sess.selected]

    def go(_i):
        keys = set(chosen_keys())
        if not keys:
            info.text = "Tap the files you want first"
            return
        start_action(nav, "download", [e for e in state["entries"] if e["key"] in keys],
                     status=lambda text: _set(info, text))

    def actions(_i):
        keys = chosen_keys()
        if not keys:
            info.text = "Tap the files you want first"
            return
        open_actions(nav, keys)

    sort_btn.bind(on_press=cycle_sort)
    filter_btn.bind(on_press=cycle_filter)
    settings_btn.bind(on_press=lambda i: open_settings(nav, nav.show_browser_list, "Back to the list"))
    refresh_btn.bind(on_press=do_refresh)
    clear_btn.bind(on_press=do_clear)
    all_btn.bind(on_press=lambda i: select_all(True))
    none_btn.bind(on_press=lambda i: select_all(False))
    dl_btn.bind(on_press=go)
    act_btn.bind(on_press=actions)

    def tick():
        if nav.browser_list_token is not token:
            return
        if nav.browser is not None:
            data = nav.browser.poll()       # files that arrive while the list is open (Refresh) join the list
            if data:
                sess.merge(data)
        browser_service.start_probe(sess)
        if state["scan"] > 0:
            state["scan"] -= 1
        if sess.version != state["version"]:
            state["version"] = sess.version
            render()
        elif state["scan"] >= 0:
            update_info()

    nav.start_progress_timer(tick, interval=1.0)


# -- start mode: in the background (queue) or now --------------------------------------------------------------
RUN_MODES = ("ask", "background", "now")
_RUN_TEXT = {"ask": "Run mode: Ask every time", "background": "Run mode: Always in the background",
             "now": "Run mode: Always now"}
_QUEUED = "Added to the queue - it runs in the background"
_NEWTAB_TEXT = {True: "New tab: open the Speed dial", False: "New tab: open the start page (default)"}
_CLICK_TEXT = {True: "Direct file link click: open the download editor",
               False: "Direct file link click: add to the list (default)"}


def run_mode():
    """The saved start mode of a download / upload: ask (default), background or now."""
    try:
        value = browser_prefs.get_data("run_mode")
    except Exception:
        value = None
    return value if value in RUN_MODES else "ask"


def set_run_mode(mode):
    try:
        browser_prefs.set_data("run_mode", mode if mode in RUN_MODES else "ask")
    except Exception:
        pass


def _quiet_done(nav):
    """Finish callback of a background job: the notification and the auto actions, but no screen change."""
    def done(job):
        for name in ("_auto_after_finish", "_notify_job_finished"):
            try:
                getattr(nav, name)(job)
            except Exception:
                pass
    return done


def run_background(nav, kind, entries):
    """Starts the files and stays on this screen (nothing opens): the download manager's queue / GitHub
    works on. ``kind`` is "download" or "upload". Returns how many files were started."""
    from core.async_utils import run_in_background
    if kind == "download":
        for e in [e for e in entries if e["kind"] in bm.DIRECT_KINDS]:
            run_in_background(nav._browser_phone_download, e)
        nav._browser_youtube([e for e in entries if e["kind"] == "ytdlp"])
        streams = [e["url"] for e in entries if e["kind"] == "dash"]
        if streams:
            nav._browser_github(streams)
        return len(entries)
    from services import upload_service
    direct = [e for e in entries if e["kind"] in bm.FILE_KINDS]
    streams = [e["url"] for e in entries if e["kind"] in ("hls", "dash")]
    nav._browser_youtube([e for e in entries if e["kind"] == "ytdlp"])
    if streams:
        nav._browser_github(streams)
    if direct:
        referer = next(((e.get("headers") or {}).get("Referer", "") for e in direct
                        if (e.get("headers") or {}).get("Referer")), "")
        urls = "\n".join(dict.fromkeys(e["url"] for e in direct))
        job = upload_service.create_upload_job(nav.job_manager, urls)
        upload_service.run_upload_job(nav.job_manager, job, False, "", on_status=lambda text: None,
                                      on_complete=_quiet_done(nav), referer=referer)
    return len(entries)


def run_now(nav, kind, entries):
    """The normal way: the Downloads / jobs page opens."""
    if kind == "download":
        nav.browser_download(entries)
    else:
        nav.browser_upload(entries)


def start_action(nav, kind, entries, status=None):
    """The chosen action of a download / upload. The saved start mode wins; with "ask" a choice page opens.
    ``status`` (optional) is called with a short text when the files were queued."""
    mode = run_mode()
    if mode == "background":
        run_background(nav, kind, entries)
        if status:
            status(_QUEUED)
    elif mode == "now":
        run_now(nav, kind, entries)
    else:
        open_run_choice(nav, kind, entries)


def open_run_choice(nav, kind, entries):
    nav.remember(lambda: open_run_choice(nav, kind, entries))
    build_run_choice(nav, kind, entries)


def build_run_choice(nav, kind, entries):
    nav.clear()
    nav.add(Label(text="Run it in the background or now?", size_hint_y=None, height=BTN_H))
    nav.add(wrapped_label("Background: the files join the queue and you stay here. "
                          "Now: the Downloads page opens and you watch the progress."))
    status = Label(text="", size_hint_y=None, height=BTN_H, color=(1, 0.75, 0.4, 1), halign="center")
    status.text_size = (content_width(), None)
    remember = {"on": False}
    bg_btn = Button(text="Add to the queue (background)", size_hint_y=None, height=BTN_H)
    now_btn = Button(text="Now (watch it)", size_hint_y=None, height=BTN_H)
    again_btn = Button(text="Don't ask again: OFF", size_hint_y=None, height=BTN_H)

    def flip_again(_i):
        remember["on"] = not remember["on"]
        again_btn.text = "Don't ask again: ON" if remember["on"] else "Don't ask again: OFF"

    def pick(mode):
        if remember["on"]:
            set_run_mode(mode)
        if mode == "background":
            run_background(nav, kind, entries)
            status.text = _QUEUED
            for b in (bg_btn, now_btn, again_btn):
                b.disabled = True
        else:
            run_now(nav, kind, entries)

    again_btn.bind(on_press=flip_again)
    bg_btn.bind(on_press=lambda i: pick("background"))
    now_btn.bind(on_press=lambda i: pick("now"))
    nav.add(bg_btn)
    nav.add(now_btn)
    nav.add(again_btn)
    nav.add(status)
    nav.add(wrapped_label("You can change this later in Browser settings."))
    nav.add(button_row(nav, "Back to the list", nav.show_browser_list))


# -- the actions menu of a file (or of the selected files) --------------------------------------------------------
def open_actions(nav, keys):
    nav.remember(lambda: open_actions(nav, keys))
    build_actions(nav, keys)


def open_details(nav, key):
    nav.remember(lambda: open_details(nav, key))
    build_details(nav, key)


def _copy(text):
    try:
        from kivy.core.clipboard import Clipboard
        Clipboard.copy(text)
    except Exception:
        pass


def _add_waiting(entries, status, scheduled):
    """Puts the files in the Downloads list WITHOUT starting them (Adding tab), or in the Scheduler tab.
    Only files the phone downloads itself can wait; YouTube qualities and DASH streams go through GitHub."""
    try:
        from core import download_manager as dm
        add = dm.add_pending
    except Exception:
        _set(status, "Update the app to use this")
        return
    added = 0
    for e in entries:
        if e["kind"] in bm.DIRECT_KINDS:
            add(e["url"], name=e.get("name"), headers=e.get("headers") or None, category="Browser",
                hls=True if e["kind"] == "hls" else None, scheduled=scheduled)
            added += 1
    if not added:
        _set(status, "These files need GitHub - use Download in the app")
    else:
        _set(status, f"{added} file(s) added to the scheduler" if scheduled else f"{added} file(s) added to the list")


def _remember_quality(quality):
    """Hands the picked quality to Link Lab through its saved values (Link Lab reads it once, within 15 minutes)."""
    try:
        import time
        from screens.plugin_host import Store
        store = Store("link_lab")
        if quality:
            store.set("browser_quality", "%s|%d" % (quality, int(time.time())))
        else:
            store.delete("browser_quality")
    except Exception:
        pass


_SEND_WF = "lab-browser-send.yml"      # the real file is on the lab branch (main only holds a registration stub)
_SEND_REF = "lab"


def _send_from_browser(nav, entries, page, quality, status):
    """Dedicated workflow for the in-app browser: the page link + the quality picked here (+ the direct link when it
    is not tied to an IP) go to lab-browser-send.yml; GitHub saves that quality in a release. Self-contained (no
    Build): it starts the lab-branch workflow itself and shows the run in the jobs page."""
    from core.async_utils import run_in_background
    from services import generic_action_service as gas
    if len({bm.workflow_url(e) for e in entries}) != 1:
        _set(status, "Pick the files of one page only")
        return
    direct, title = "", ""
    if len(entries) == 1:
        e = entries[0]
        title = (e.get("name") or "")[:200]
        link = e.get("url") or ""
        if e["kind"] in bm.DIRECT_KINDS and link != page and not bm.is_ip_bound(link) and len(link) < 60000:
            direct = link
    inputs = {"url": page, "quality": quality or "best"}
    if direct:
        inputs["direct_link"] = direct
        inputs["direct_title"] = title
    action = {"id": "browser_send", "title": "Browser", "workflow": _SEND_WF, "ref": _SEND_REF,
              "fields": [{"key": "url", "type": "text"}], "workflow_inputs": inputs}
    job = gas.create_action_job(nav.job_manager, action, {"url": page})

    def work():
        from api.github import workflows
        from core.exceptions import AuthenticationError
        jm = nav.job_manager
        try:
            run_id = workflows.dispatch_and_find_run(_SEND_WF, inputs, ref=_SEND_REF)
            job.run_id = run_id
            if run_id is None:
                jm.complete(job, ok=False, error="Could not detect the workflow run. It may still be running on GitHub Actions.")
                return
            concl = workflows.wait_for_run(run_id, on_status=lambda s: setattr(job, "status", s))
            if job.is_done:
                return
            if concl != "success":
                jm.complete(job, ok=False, error="Action failed (%s)" % concl)
                return
            gas._finish_action(jm, run_id, job, None)
        except AuthenticationError:
            jm.complete(job, ok=False, error="GitHub token invalid or expired. Update it and retry.")
        except Exception as ex:
            jm.complete(job, ok=False, error="Error: %s" % str(ex)[:60])

    run_in_background(work)
    nav.show_running_jobs()


def build_actions(nav, keys):
    sess = nav.browser_session
    wanted = set(keys)
    all_rows = sess.all_entries()
    entries = [e for e in all_rows if e["key"] in wanted]
    nav.clear()
    if not entries:
        nav.show_browser_list()
        return
    many = len(entries) > 1
    nav.add(Label(text="What to do with it", size_hint_y=None, height=BTN_H))
    title = wrapped_label(_info_text(all_rows, wanted) if many else _text(entries[0], content_width()))
    if not many:
        kw = fa_font_kwargs(entries[0].get("name"))
        if kw:
            title.font_name = kw["font_name"]
    nav.add(title)
    status = Label(text="", size_hint_y=None, height=BTN_H, color=(1, 0.75, 0.4, 1), halign="center")
    status.text_size = (content_width(), None)
    nav.add(status)

    urls = list(dict.fromkeys(e["url"] for e in entries))
    wf_urls = list(dict.fromkeys(bm.workflow_url(e) for e in entries))      # an IP-bound CDN link -> its page
    wf_text = "\n".join(wf_urls)
    _qs = set()
    for e in entries:
        for tok in (e.get("quality") or "").split():
            if tok.lower().endswith("p") and tok[:-1].isdigit():
                _qs.add(tok[:-1])
    wf_quality = next(iter(_qs)) if len(_qs) == 1 else ""

    def send_to_workflows():
        _remember_quality(wf_quality)       # the quality picked here: Link Lab starts with it
        nav.show_share_chooser(wf_text)
    plural = len(urls) > 1
    page_only = all(e["kind"] == "ytdlp" for e in entries)      # a YouTube quality has the page link only

    def copy_links():
        _copy("\n".join(urls))
        status.text = f"{len(urls)} links copied" if plural else "Link copied"

    def share_apps():
        if not android_actions.share_text("\n".join(urls)):
            status.text = "Share is not available - copied to the clipboard"

    copy_text = ("Copy page links" if plural else "Copy page link") if page_only else \
        ("Copy direct links" if plural else "Copy direct link")
    items = [
        ("Download in the app", lambda: start_action(nav, "download", entries, status=lambda t: _set(status, t))),
        ("Add to the queue (download in background)",
         lambda: (run_background(nav, "download", entries), _set(status, _QUEUED))),
        ("Add to the list (don't start)", lambda: _add_waiting(entries, status, False)),
        ("Add to the scheduler", lambda: _add_waiting(entries, status, True)),
        (copy_text, copy_links),
        ("Upload to GitHub with these links" if plural else "Upload to GitHub with this link",
         lambda: start_action(nav, "upload", entries, status=lambda t: _set(status, t))),
        ("Send page + quality to GitHub (download there)",
         lambda: _send_from_browser(nav, entries, wf_urls[0], wf_quality, status)),
        ("Send to workflows", send_to_workflows),
        ("Share with other apps", share_apps),
    ]
    if not many:
        items.append(("File details", lambda: open_details(nav, entries[0]["key"])))
    for text, fn in items:
        nav.add(button_row(nav, text, fn))
    nav.add(button_row(nav, "Back to the list", nav.show_browser_list))


def build_details(nav, key):
    sess = nav.browser_session
    e = next((x for x in sess.all_entries() if x["key"] == key), None)
    nav.clear()
    if e is None:
        nav.show_browser_list()
        return
    nav.add(Label(text="File details", size_hint_y=None, height=BTN_H))
    if e["kind"] == "ytdlp":
        kind = "Video page (via GitHub)"
        size = e.get("size_label") or "Not known"
    else:
        kind = _KIND.get(e["kind"], "File")
        size = bm.fmt_size(e.get("size")) or "Not known"
    rows = [("File name", e.get("name") or ""), ("File type", kind), ("Video quality", e.get("quality") or ""),
            ("File size", size), ("Codec", e.get("codec") or ""),
            ("Page link" if e["kind"] == "ytdlp" else "Direct link", e.get("url") or ""),
            ("Found on page", e.get("found_on") or ""),
            ("Sent with the request", ", ".join(e.get("headers") or {}))]      # the names only, never the values
    kw = fa_font_kwargs(e.get("name"))
    for caption, value in rows:
        if not value:
            continue
        cap = Label(text=caption, size_hint_y=None, height=dp(26), halign="left", color=(0.7, 0.7, 0.75, 1))
        cap.text_size = (content_width(), None)
        nav.add(cap)
        val = wrapped_label(value)
        if caption == "File name" and kw:
            val.font_name = kw["font_name"]
        nav.add(val)

    def copy_link():
        _copy(e.get("url") or "")

    nav.add(button_row(nav, "Copy page link" if e["kind"] == "ytdlp" else "Copy direct link", copy_link))
    nav.add(button_row(nav, "Back to the actions", lambda: open_actions(nav, [key])))


# -- Browser settings: which file types the browser looks for ---------------------------------------------------
def open_settings(nav, back, back_text, note=""):
    nav.remember(lambda: open_settings(nav, back, back_text))
    build_settings(nav, back, back_text, note)


def _use_rules(nav, rules):
    """New rules take effect now and stay after the app is closed."""
    nav.browser_session.set_rules(rules)
    browser_service.save_rules(rules)


# -- About the browser: running version, version available online, one-tap update ---------------------------------
def _peek_remote():
    """(kind, version, text) of the published browser pack, without downloading it. Background thread."""
    import json
    from core import browser_pack
    try:
        manifest = json.loads(browser_pack._fetch("manifest.json"))
    except Exception as e:
        if browser_pack._is_missing(e):
            return "none", "", ""
        return "error", "", (str(e).strip().splitlines() or [e.__class__.__name__])[0][:80]
    version = manifest.get("version") if isinstance(manifest, dict) else ""
    err = browser_pack.check_manifest(manifest)
    if err:
        return "refused", version if isinstance(version, str) else "", err
    return "ok", version, ""


def _avail_text(peek):
    from core import browser_pack
    kind, version, text = peek
    if kind == "none":
        return "Available version: none published yet"
    if kind == "error":
        return f"Available version: could not check ({text})"
    if kind == "refused":
        return f"Available version: {version or '?'} (needs a newer app build)" if "newer app" in text \
            else f"Available version: {version or '?'} (refused)"
    st = browser_pack.status()
    if version == st["current"]:
        if st["waiting"]:
            return f"Available version: {version} - downloaded, tap Update to use it"
        return f"Available version: {version} - you are up to date"
    if version in st["blocked"]:
        return f"Available version: {version} (blocked earlier; Update tries it again)"
    return f"NEW version available: {version} - tap Update"


def _about_block(nav, back, back_text, note=""):
    import threading
    from core import browser_pack
    st = browser_pack.status()
    nav.add(wrapped_label("About the browser"))
    nav.add(wrapped_label("Running version: " + (f"online {st['version']}" if st["source"] == "pack" else "built-in")))
    avail = Label(text="Available version: checking...", size_hint_y=None, height=BTN_H, halign="center",
                  color=(1, 0.75, 0.4, 1))
    avail.text_size = (content_width(), None)
    nav.add(avail)
    if note:
        nav.add(wrapped_label(note))
    btn = Button(text="Update browser now", size_hint_y=None, height=BTN_H)
    nav.add(btn)
    nav.add(wrapped_label("Downloads the newest browser code and uses it right away. No checks or apply steps "
                          "needed. Automatic check, Go back and Use built-in: Settings > App tools > "
                          "Browser online update."))
    busy = {"on": False}

    def peeked(peek):
        avail.text = _avail_text(peek)

    threading.Thread(target=lambda: _schedule_peek(nav, peeked), daemon=True).start()

    def finish(res):
        busy["on"] = False
        kind, version, text = res["result"], res["version"], res["message"]
        if kind not in ("new", "same"):
            btn.text = "Update browser now"
            word = {"none": "No online browser version is published yet",
                    "refused": f"This version was refused: {text}",
                    "blocked": f"This version was blocked earlier: {version}"}.get(kind, f"Could not update: {text}")
            avail.text = word
            return
        done = f"Up to date: {version}" if kind == "same" else f"Updated to {version}"
        if browser_pack.status()["waiting"]:
            browser_pack.activate(force=True)       # the new code takes the place of the old one now
        try:
            from screens import browser as fresh
            fresh.open_settings(nav, back, back_text, done)
        except Exception as e:
            browser_pack.fall_back(f"{e.__class__.__name__}: {e}")
            from screens import browser as fresh
            fresh.open_settings(nav, back, back_text, "The new version failed; the previous one is used")
        browser_pack.confirm()

    def update(_i):
        if busy["on"]:
            return
        busy["on"] = True
        btn.text = "Updating..."

        def work():
            res = browser_pack.check_update(force=True)
            nav.schedule(lambda: finish(res))

        threading.Thread(target=work, daemon=True).start()

    btn.bind(on_press=update)


def _schedule_peek(nav, callback):
    peek = _peek_remote()
    nav.schedule(lambda: callback(peek))


def build_settings(nav, back, back_text, note=""):
    sess = nav.browser_session
    nav.clear()
    nav.add(Label(text="Browser settings", size_hint_y=None, height=BTN_H))
    try:
        nav.add(browser_profiles.entry_button(nav, back, back_text))        # the only place profiles are switched
    except Exception:
        pass
    pbtn = Button(text=_PROFBTN_TEXT[_profile_btn_on()], size_hint_y=None, height=BTN_H)

    def flip_pbtn(_i):
        on = not _profile_btn_on()
        _set_profile_btn(on)
        pbtn.text = _PROFBTN_TEXT[on]

    pbtn.bind(on_press=flip_pbtn)
    nav.add(pbtn)
    nav.add(wrapped_label("The Profile button next to Go opens the list of profiles for a quick switch. "
                          "The bar changes the next time the browser page opens."))
    _about_block(nav, back, back_text, note)
    nav.add(wrapped_label("Start mode (download / upload)"))
    mode_btn = Button(text=_RUN_TEXT[run_mode()], size_hint_y=None, height=BTN_H)

    def cycle_mode(_i):
        nxt = RUN_MODES[(RUN_MODES.index(run_mode()) + 1) % len(RUN_MODES)]
        set_run_mode(nxt)
        mode_btn.text = _RUN_TEXT[nxt]

    mode_btn.bind(on_press=cycle_mode)
    nav.add(mode_btn)
    nav.add(wrapped_label("Ask every time shows the choice each time. The other two start at once "
                          "without asking - this setting wins."))
    click_btn = Button(text=_CLICK_TEXT[browser_prefs.get_flag("click_editor")], size_hint_y=None, height=BTN_H)

    def flip_click(_i):
        on = not browser_prefs.get_flag("click_editor")
        browser_prefs.set_flag("click_editor", on)
        click_btn.text = _CLICK_TEXT[on]

    click_btn.bind(on_press=flip_click)
    nav.add(click_btn)
    newtab_btn = Button(text=_NEWTAB_TEXT[browser_prefs.get_flag("newtab_speed")], size_hint_y=None, height=BTN_H)

    def flip_newtab(_i):
        on = not browser_prefs.get_flag("newtab_speed")
        browser_prefs.set_flag("newtab_speed", on)
        newtab_btn.text = _NEWTAB_TEXT[on]

    newtab_btn.bind(on_press=flip_newtab)
    nav.add(newtab_btn)
    nav.add(wrapped_label("Pressing and holding a link in a page opens its menu: background tab, download "
                          "editor, copy, share."))
    nav.add(wrapped_label("File types the browser looks for. Turn a type off to hide it from the results."))
    status = Label(text="", size_hint_y=None, height=BTN_H, color=(1, 0.75, 0.4, 1), halign="center")
    status.text_size = (content_width(), None)
    toggles = {}

    def refresh():
        for cat, btn in toggles.items():
            btn.text = f"{_CAT_LABEL[cat]}: " + ("ON" if cat in sess.rules.enabled else "OFF")

    def flip(cat):
        _use_rules(nav, sess.rules.with_enabled(set(sess.rules.enabled) ^ {cat}))
        refresh()

    for cat in bm.CATEGORIES:
        btn = Button(text="", size_hint_y=None, height=BTN_H)
        btn.bind(on_press=lambda i, c=cat: flip(c))
        toggles[cat] = btn
        nav.add(btn)
        if cat != "custom":
            nav.add(wrapped_label(", ".join(x.lstrip(".") for x in sorted(bm.CATEGORY_EXT[cat]))))
    refresh()

    nav.add(wrapped_label("Custom extensions"))
    box = TextInput(hint_text="Extension, e.g. torrent", multiline=False, size_hint_x=0.7)
    add_btn = Button(text="Add", size_hint_x=0.3)
    nav.add(_row([box, add_btn]))
    nav.add(status)
    custom_box = BoxLayout(orientation="vertical", size_hint_y=None, spacing=dp(4))
    custom_box.bind(minimum_height=custom_box.setter("height"))
    nav.add(custom_box)

    def draw_custom():
        custom_box.clear_widgets()
        if not sess.rules.custom:
            custom_box.add_widget(wrapped_label("No custom extensions yet."))
        for ext in sess.rules.custom:
            btn = Button(text=f"Remove: {ext.lstrip('.')}", size_hint_y=None, height=BTN_H)
            btn.bind(on_press=lambda i, x=ext: drop(x))
            custom_box.add_widget(btn)

    def add(_i=None):
        ext, err = bm.check_custom(box.text)
        if not err and ext in sess.rules.custom:
            err = "duplicate"
        if err:
            status.text = _CUSTOM_ERRORS[err]
            return
        rules = sess.rules.with_custom(list(sess.rules.custom) + [ext])
        _use_rules(nav, rules.with_enabled(set(rules.enabled) | {"custom"}))
        box.text = ""
        status.text = f"Added: {ext.lstrip('.')}"
        refresh()
        draw_custom()

    def drop(ext):
        _use_rules(nav, sess.rules.with_custom([x for x in sess.rules.custom if x != ext]))
        status.text = f"Removed: {ext.lstrip('.')}"
        draw_custom()

    add_btn.bind(on_press=add)
    box.bind(on_text_validate=add)
    draw_custom()
    nav.add(wrapped_label("A type you turn on is looked for when you go back (the page loads again). "
                          "These choices stay after the app is closed."))
    nav.add(button_row(nav, back_text, back))


def button_row(nav, text, action):
    btn = Button(text=text, size_hint_y=None, height=BTN_H)
    btn.bind(on_press=lambda i: action())
    return btn

