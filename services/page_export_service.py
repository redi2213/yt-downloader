"""Full page export: uploads the files to the private repository (api/export_prefs.REPO) with the GitHub Contents API
(PUT /repos/<repo>/contents/<path>). Uses the export token only (never the app's main token). Blocking work runs in
a background thread; no Kivy here. The token never goes into an error text.
"""
import base64
from urllib.parse import quote

from api import export_prefs
from api.github import client
from core.async_utils import run_in_background
from core.exceptions import AuthenticationError

_API = "https://api.github.com"


def _headers(token):
    return {"Authorization": f"token {token}", "Accept": "application/vnd.github+json"}


def start_upload(folder, files, on_progress, on_complete):
    """on_progress(text) while uploading; on_complete({'ok': True, 'path': folder, 'files': [...]}) or
    {'ok': False, 'error': str}."""
    run_in_background(_upload_thread, folder, files, on_progress, on_complete)


def _error_text(e, done):
    status = getattr(getattr(e, "response", None), "status_code", None)
    if isinstance(e, AuthenticationError) or status in (401, 403):
        return "Exports token is invalid, expired or has no write access to " + export_prefs.REPO + "."
    if status == 404:
        return export_prefs.REPO + " was not found, or the exports token has no access to it."
    if status == 422:
        return "This export already exists in the repository."
    return f"Error after {len(done)} file(s): " + str(e)[:80]


def _upload_thread(folder, files, on_progress, on_complete):
    token = export_prefs.get_token()
    if not token:
        on_complete({"ok": False, "error": "No exports token: add it in Settings > Account and sign-in."})
        return
    done = []
    try:
        total = len(files)
        for number, (name, content) in enumerate(files.items(), 1):
            on_progress(f"Uploading {number}/{total}: {name}")
            body = {"message": f"export {folder}",
                    "content": base64.b64encode(str(content).encode("utf-8")).decode("ascii"),
                    "branch": export_prefs.BRANCH}
            url = f"{_API}/repos/{export_prefs.REPO}/contents/{quote(folder + '/' + name)}"
            client.request("PUT", url, json=body, headers=_headers(token))
            done.append(name)
        on_complete({"ok": True, "path": folder, "files": done})
    except Exception as e:
        on_complete({"ok": False, "error": _error_text(e, done)})


# -- Past exports: list, download (zip), delete ----------------------------------------------------------------------
def _url(path):
    return f"{_API}/repos/{export_prefs.REPO}/{path}"


def _fail(e):
    status = getattr(getattr(e, "response", None), "status_code", None)
    if isinstance(e, AuthenticationError) or status in (401, 403):
        return "Exports token is invalid, expired or has no access to " + export_prefs.REPO + "."
    if status == 404:
        return export_prefs.REPO + " was not found, or the exports token has no access to it."
    return "Error: " + str(e)[:80]


def _token_or_fail(on_complete):
    token = export_prefs.get_token()
    if not token:
        on_complete({"ok": False, "error": "No exports token: add it in Settings > Account and sign-in."})
    return token


def group_exports(tree):
    """The files of the repository tree grouped by export folder (<domain>/<date_time>), newest first."""
    groups = {}
    for item in tree or []:
        if item.get("type") != "blob":
            continue
        parts = str(item.get("path") or "").split("/")
        if len(parts) < 3:
            continue
        folder = parts[0] + "/" + parts[1]
        group = groups.setdefault(folder, {"folder": folder, "domain": parts[0], "stamp": parts[1],
                                           "files": [], "size": 0})
        size = int(item.get("size") or 0)
        group["files"].append({"name": "/".join(parts[2:]), "path": item["path"], "sha": item.get("sha"),
                               "size": size})
        group["size"] += size
    return sorted(groups.values(), key=lambda g: (g["stamp"], g["domain"]), reverse=True)


def start_list(on_complete):
    """on_complete({'ok': True, 'exports': [...], 'truncated': bool}) or {'ok': False, 'error': str}."""
    run_in_background(_list_thread, on_complete)


def _list_thread(on_complete):
    token = _token_or_fail(on_complete)
    if not token:
        return
    try:
        r = client.get_allow_missing(_url(f"git/trees/{export_prefs.BRANCH}?recursive=1"), headers=_headers(token))
        if r.status_code == 409:            # an empty repository
            on_complete({"ok": True, "exports": [], "truncated": False})
            return
        r.raise_for_status()
        data = r.json()
        on_complete({"ok": True, "exports": group_exports(data.get("tree")),
                     "truncated": bool(data.get("truncated"))})
    except Exception as e:
        on_complete({"ok": False, "error": _fail(e)})


def start_download(export, on_progress, on_complete):
    """Saves every file of one export in one zip (Download/Yt-bridge/Browser).
    on_complete({'ok': True, 'saved': text}) or {'ok': False, 'error': str}."""
    run_in_background(_download_thread, export, on_progress, on_complete)


def _download_thread(export, on_progress, on_complete):
    import os
    import tempfile
    import zipfile
    from core import android_downloads
    token = _token_or_fail(on_complete)
    if not token:
        return
    fd, tmp = tempfile.mkstemp(suffix=".zip")
    os.close(fd)
    try:
        files = export.get("files") or []
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
            for number, item in enumerate(files, 1):
                on_progress(f"Downloading {number}/{len(files)}: {item['name']}")
                r = client.request("GET", _url(f"git/blobs/{item['sha']}"), headers=_headers(token))
                data = base64.b64decode(r.json().get("content") or "")
                zf.writestr(f"{export['domain']}/{export['stamp']}/{item['name']}", data)
        on_progress("Saving the zip...")
        name = f"export_{export['domain']}_{export['stamp']}.zip"
        saved = android_downloads.save_local_file(tmp, name, category="Browser")
        on_complete({"ok": True, "saved": str(saved)})
    except Exception as e:
        on_complete({"ok": False, "error": _fail(e)})
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def start_delete(exports, on_progress, on_complete):
    """Deletes the files of the given exports in ONE commit (Git Data API).
    on_complete({'ok': True, 'folders': [...]}) or {'ok': False, 'error': str}."""
    run_in_background(_delete_thread, exports, on_progress, on_complete)


def _delete_thread(exports, on_progress, on_complete):
    token = _token_or_fail(on_complete)
    if not token:
        return
    head = _headers(token)
    try:
        on_progress("Reading the repository...")
        ref = client.request("GET", _url(f"git/ref/heads/{export_prefs.BRANCH}"), headers=head).json()
        parent = ref["object"]["sha"]
        base_tree = client.request("GET", _url(f"git/commits/{parent}"), headers=head).json()["tree"]["sha"]
        entries = [{"path": f["path"], "mode": "100644", "type": "blob", "sha": None}
                   for e in exports for f in (e.get("files") or [])]
        folders = [e["folder"] for e in exports]
        on_progress(f"Deleting {len(folders)} export(s), {len(entries)} file(s)...")
        tree = client.request("POST", _url("git/trees"), headers=head,
                              json={"base_tree": base_tree, "tree": entries}).json()["sha"]
        message = "delete " + (folders[0] if len(folders) == 1 else f"{len(folders)} exports")
        commit = client.request("POST", _url("git/commits"), headers=head,
                                json={"message": message, "tree": tree, "parents": [parent]}).json()["sha"]
        client.request("PATCH", _url(f"git/refs/heads/{export_prefs.BRANCH}"), headers=head, json={"sha": commit})
        on_complete({"ok": True, "folders": folders})
    except Exception as e:
        on_complete({"ok": False, "error": _fail(e)})
