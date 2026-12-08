"""Builds the app pack: copies the app's Python files and writes manifest.json (version + SHA-256).

Run by .github/workflows/publish-app-pack.yml (main -> config branch, folder plugins/app/).
Which files are in the pack, APP_PACK_API and APP_NATIVE_API come from core/app_pack.py (path_ok).

  python3 scripts/publish_app_pack.py --repo . --out cfg/plugins/app [--force]

Prints "changed=1" / "changed=0" lines (for $GITHUB_OUTPUT). Standard library only.
"""
import argparse
import hashlib
import importlib.util
import json
import os
import py_compile
import shutil
import sys
import tempfile
import time


def load_app_pack(repo):
    sys.path.insert(0, os.path.abspath(repo))
    spec = importlib.util.spec_from_file_location("app_pack_for_publish", os.path.join(repo, "core", "app_pack.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def collect(repo, ap):
    paths = []
    for top in ap.PACK_DIRS:
        for root, dirs, names in os.walk(os.path.join(repo, top)):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for name in names:
                if name.endswith(".py"):
                    rel = os.path.relpath(os.path.join(root, name), repo).replace(os.sep, "/")
                    if ap.path_ok(rel):
                        paths.append(rel)
    return sorted(paths)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", default=".")
    parser.add_argument("--out", required=True)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    ap = load_app_pack(args.repo)
    files = {}
    for path in collect(args.repo, ap):
        with open(os.path.join(args.repo, path), "rb") as f:
            data = f.read()
        if b"\r" in data:
            data = data.replace(b"\r\n", b"\n")
        if not data.strip():
            continue                    # an empty module needs no update
        if len(data) > ap.MAX_FILE:
            sys.exit(f"{path}: {len(data)} bytes, more than MAX_FILE ({ap.MAX_FILE})")
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "x.py")
            with open(src, "wb") as f:
                f.write(data)
            try:
                py_compile.compile(src, doraise=True)
            except py_compile.PyCompileError as e:
                sys.exit(f"{path}: {e.msg}")
        files[path] = data
    if not files or len(files) > ap.MAX_FILES:
        sys.exit(f"Bad number of files: {len(files)}")

    hashes = {p: {"sha256": hashlib.sha256(d).hexdigest(), "size": len(d)} for p, d in files.items()}
    manifest_path = os.path.join(args.out, "manifest.json")
    old = {}
    if os.path.isfile(manifest_path):
        try:
            with open(manifest_path, encoding="utf-8") as f:
                old = json.load(f)
        except ValueError:
            old = {}
    same = (old.get("files") == hashes and old.get("api") == ap.APP_PACK_API
            and old.get("native_api") == ap.APP_NATIVE_API)
    if same and not args.force:
        print("No change in the app files: nothing to publish.")
        print("changed=0")
        return

    sha = (os.environ.get("GITHUB_SHA") or "")[:7]
    version = time.strftime("%Y%m%d.%H%M%S", time.gmtime()) + (f"-{sha}" if sha else "")
    version_txt = os.path.join(args.repo, "version.txt")
    app_version = open(version_txt, encoding="utf-8").read().strip() if os.path.isfile(version_txt) else ""

    if os.path.isdir(args.out):
        shutil.rmtree(args.out)
    os.makedirs(args.out)
    for path, data in files.items():
        with open(os.path.join(args.out, path.replace("/", "__")), "wb") as f:
            f.write(data)
    changed = sorted(p for p in hashes if old.get("files", {}).get(p) != hashes[p])
    manifest = {"schema": 1, "kind": "app", "version": version, "api": ap.APP_PACK_API,
                "native_api": ap.APP_NATIVE_API, "app_version": app_version,
                "commit": os.environ.get("GITHUB_SHA", ""),
                "built": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "files": hashes}
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=1, sort_keys=True)
        f.write("\n")
    print(f"App pack {version}: {len(files)} files ({len(changed)} changed), native level {ap.APP_NATIVE_API}.")
    for p in changed[:40]:
        print(f"  changed: {p}")
    print("changed=1")


if __name__ == "__main__":
    main()
