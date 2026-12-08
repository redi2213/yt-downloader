"""Settings > App tools > App online update: update the app's Python code from GitHub without a new APK.

Check for update (only changed files are downloaded) > Restart app now. Also: Go back, Use the built-in
version, automatic check on or off.

This screen is not part of the pack (it must stay reachable when a pack misbehaves). Logic: core/app_pack.py.
"""
import threading
import time

from kivy.uix.button import Button
from kivy.uix.label import Label

from core import app_pack
from screens.common import back_button, wrapped_label


def _back(nav):
    nav.show_settings_section("tools")


def _button(text, action):
    btn = Button(text=text, size_hint_y=None, height=48)
    btn.bind(on_press=lambda i: action())
    return btn


def _ago(ts):
    if not ts:
        return ""
    minutes = int((time.time() - ts) / 60)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes} min ago"
    hours = minutes // 60
    return f"{hours} h ago" if hours < 48 else f"{hours // 24} days ago"


def build(nav, note=""):
    nav.clear()
    st = app_pack.status()
    nav.add(Label(text="App online update", size_hint_y=None, height=44))
    if st["source"] == "pack":
        nav.add(wrapped_label(f"Running: online version {st['version']}"))
    else:
        nav.add(wrapped_label("Running: built-in version"))
    if st["waiting"]:
        nav.add(wrapped_label(f"Ready: {st['current'] or 'built-in version'} (tap Restart app now)"))
    if st["last_check"]:
        nav.add(wrapped_label(f"Last check: {_ago(st['last_check'])}"))
    if st["last_error"]:
        nav.add(wrapped_label(f"Last problem: {st['last_error']}"))
    if note:
        nav.add(wrapped_label(note))

    nav.add(_button("Check for update", lambda: _check(nav)))
    if st["waiting"]:
        nav.add(_button("Restart app now", lambda: _restart(nav)))
    if st["previous"]:
        nav.add(_button("Go back to the previous version", lambda: _go_back(nav)))
    if st["source"] == "pack" or st["current"]:
        nav.add(_button("Use the built-in version", lambda: _builtin(nav)))
    nav.add(_button(f"Automatic check: {'ON' if st['auto'] else 'OFF'}", lambda: _toggle_auto(nav, st["auto"])))
    nav.add(wrapped_label(
        "Most of the app's Python code (screens, texts, download logic, settings) can be updated from GitHub "
        "without a new APK: only the changed files are downloaded, then the app restarts. A new version is "
        "checked first; if the app cannot start with it, the previous version or the built-in one is used. "
        "Changes to the native part (Java, permissions, libraries) still need a new APK."))
    nav.add(back_button(nav, to=lambda: _back(nav)))


def _check(nav):
    build(nav, note="Checking for a new version...")

    def work():
        res = app_pack.check_update(force=True)
        nav.schedule(lambda: build(nav, note=_message(res)))

    threading.Thread(target=work, daemon=True).start()


def _message(res):
    kind, version, text = res["result"], res["version"], res["message"]
    if kind == "new":
        return f"New version downloaded: {version} ({res.get('changed', 0)} files). Tap Restart app now."
    if kind == "same":
        return "Already up to date"
    if kind == "none":
        return "No online app version is published yet"
    if kind == "refused":
        return f"This version was refused: {text}"
    if kind == "blocked":
        return f"This version was blocked earlier: {version}"
    return f"Could not check: {text}"


def _restart(nav):
    if not app_pack.restart_app():
        build(nav, note="Close the app completely and open it again to use the new version.")


def _go_back(nav):
    if app_pack.go_back():
        build(nav, note="Went back. Tap Restart app now.")
    else:
        build(nav, note="There is no previous version")


def _builtin(nav):
    app_pack.use_builtin()
    build(nav, note="The built-in version will be used after the restart. Tap Restart app now.")


def _toggle_auto(nav, on):
    app_pack.set_auto(not on)
    build(nav)
