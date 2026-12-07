#!/usr/bin/env python3
"""
Arvan Cloud tool for YT Bridge (independent of every other workflow).

Subcommands
  upload-release  upload release assets (given by asset id) to Arvan
  from-link       download direct link(s) and upload to Arvan
  list            list the whole bucket -> JSON
  delete          delete keys
  rename          rename one key (copy + delete)

Secrets: the main bucket is ARVAN_ACCESS_KEY / ARVAN_SECRET_KEY / ARVAN_BUCKET / ARVAN_ENDPOINT,
extra buckets are ARVAN_<n>_* (all read from ALL_SECRETS, like scripts/storage_core.py).
--slot (or env SLOT) picks the bucket: main, 2, 3 ...; `list` also accepts "all" (every bucket).
Files uploaded by the app go under PREFIX/.
"""
import argparse
import json
import mimetypes
import os
import re
import subprocess
import sys
import time
import urllib.parse

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

import storage_core as sc  # same folder (scripts/)

PREFIX = "ytbridge"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


# Same defaults as scripts/storage_core.py (used when the Secret is empty/missing).
DEFAULTS = {
    "ARVAN_ENDPOINT": "https://s3.ir-thr-at1.arvanstorage.ir",
    "ARVAN_BUCKET": "my-files-telegram",
}


_SECRETS = {}
_SLOT = ["main"]        # the bucket every helper below works on
_REQUESTED = ["main"]   # what --slot asked for ("all" is only meaningful for list)


def secrets():
    if not _SECRETS:
        _SECRETS.update(sc.load_secrets())
    return _SECRETS


def prefix(slot):
    return "ARVAN" if slot == "main" else f"ARVAN_{slot}"


def use_slot(slot):
    _SLOT[0] = (slot or "main").strip() or "main"


def raw_secret(name, strip=True):
    """ARVAN_<SUFFIX> of the current bucket as stored in the secrets ('' when missing)."""
    value = secrets().get(f"{prefix(_SLOT[0])}_{name[len('ARVAN_'):]}") or ""
    return value.strip() if strip else value


def env(name):
    if name.startswith("ARVAN_"):
        value = raw_secret(name)
        if _SLOT[0] == "main":
            return value or DEFAULTS.get(name, "")
        return value or (DEFAULTS["ARVAN_ENDPOINT"] if name == "ARVAN_ENDPOINT" else "")
    return (os.environ.get(name) or "").strip()


def s3_client():
    ep, ak, sk = env("ARVAN_ENDPOINT"), env("ARVAN_ACCESS_KEY"), env("ARVAN_SECRET_KEY")
    if not (ep and ak and sk and env("ARVAN_BUCKET")):
        print(f"::error::Arvan secrets are missing for bucket '{_SLOT[0]}' "
              f"({prefix(_SLOT[0])}_ACCESS_KEY / _SECRET_KEY / _BUCKET / _ENDPOINT)")
        sys.exit(1)
    return boto3.client(
        "s3", endpoint_url=ep, aws_access_key_id=ak, aws_secret_access_key=sk,
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"},
                      region_name="default", retries={"max_attempts": 5, "mode": "standard"}),
    )


def bucket():
    return env("ARVAN_BUCKET")


def public_url(key):
    return f"{env('ARVAN_ENDPOINT').rstrip('/')}/{bucket()}/{urllib.parse.quote(key, safe='/')}"


_DIAG_DONE = set()


def diag():
    """Print safe hints (once per bucket) about why the bucket was not found."""
    if _SLOT[0] in _DIAG_DONE:
        return
    _DIAG_DONE.add(_SLOT[0])
    raw_b = raw_secret("ARVAN_BUCKET", strip=False)
    raw_e = raw_secret("ARVAN_ENDPOINT", strip=False)
    b, ep = env("ARVAN_BUCKET"), env("ARVAN_ENDPOINT")
    host = urllib.parse.urlparse(ep).netloc
    # Spaced out so GitHub's secret masking does not turn it into ***.
    # Only bucket name + endpoint host (never the keys); repo is private.
    print("::warning::[diag] bucket   = " + " ".join(b))
    print("::warning::[diag] endpoint = " + " ".join(host))
    print("::warning::[diag] bucket_len=%d edge_space=%s has_upper=%s has_slash=%s"
          % (len(b), raw_b != b, b != b.lower(), "/" in b))
    print("::warning::[diag] endpoint_edge_space=%s scheme_ok=%s host_has_bucket_prefix=%s"
          % (raw_e != ep, ep.startswith(("http://", "https://")),
             bool(b) and host.startswith(b + ".")))
    try:
        names = [x["Name"] for x in s3_client().list_buckets().get("Buckets", [])]
        shown = ["<ARVAN_BUCKET>" if n == b else n for n in names]
        print("::warning::[diag] buckets visible to these keys on this endpoint (%d): %s"
              % (len(names), ", ".join(shown) or "none"))
        if b and b not in names:
            print("::warning::[diag] ARVAN_BUCKET is NOT among them -> wrong name, "
                  "wrong endpoint/region, or keys of another account/project")
    except Exception as e:  # noqa: BLE001
        print("::warning::[diag] list_buckets failed: " + (
            f"{e.response.get('Error', {}).get('Code', '')}"
            if isinstance(e, ClientError) else str(e)[:120]))


def err_text(e):
    if isinstance(e, ClientError):
        c = e.response.get("Error", {})
        if c.get("Code") == "NoSuchBucket":
            diag()
        return f"{c.get('Code', '')}: {c.get('Message') or 'bucket not found - see [diag] warnings above'}"
    return str(e)


def safe_name(name):
    name = re.sub(r"[\\/\x00-\x1f]", "", name or "").strip().strip(".")
    return name or "downloaded_file"


def unique_key(s3, name):
    base = f"{PREFIX}/{name}"
    try:
        s3.head_object(Bucket=bucket(), Key=base)
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
            return base
        raise
    stem, ext = os.path.splitext(name)
    return f"{PREFIX}/{stem}-{int(time.time())}{ext}"


def upload_one(s3, path):
    name = safe_name(os.path.basename(path))
    key = unique_key(s3, name)
    ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
    s3.upload_file(path, bucket(), key, ExtraArgs={"ContentType": ctype, "ACL": "public-read"})
    return {"name": name, "key": key, "url": public_url(key), "size": os.path.getsize(path),
            "slot": _SLOT[0], "bucket": bucket()}


def write_result(args, ok, failed):
    res = {"ok": ok, "failed": failed}
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False)
    if getattr(args, "notes", None):
        # Hidden block read by the app (same shape as scripts/storage_publish.py): the release has
        # no asset, so Release History shows these files as "kept on Arvan" with their links.
        meta = {"files": [{"name": r["name"], "url": r["url"], "size": r.get("size", 0)}
                          for r in ok if r.get("url")]}
        if failed:
            meta["warn"] = [f"{r['name']}: {r['error']}" for r in failed]
        block = json.dumps(meta, ensure_ascii=False).replace("--", "\\u002d\\u002d")
        lines = [f"<!--ytb-storage:{block}-->", ""]
        for r in ok:
            lines.append(f"Arvan: {r['name']}\n{r['url']}\n")
        for r in failed:
            lines.append(f"FAILED: {r['name']} - {r['error']}\n")
        with open(args.notes, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
    print(f"done: {len(ok)} uploaded, {len(failed)} failed")
    return 1 if failed else 0


# ---------------------------------------------------------------- upload-release
def cmd_upload_release(args):
    items = json.loads(env("ITEMS") or "[]")
    if not items:
        print("::error::no items given")
        return 1
    s3 = s3_client()
    repo = os.environ["GITHUB_REPOSITORY"]
    os.makedirs("dl", exist_ok=True)
    ok, failed = [], []
    for it in items:
        name = safe_name(it.get("name", "file"))
        try:
            path = os.path.join("dl", name)
            with open(path, "wb") as out:
                subprocess.run(
                    ["gh", "api", "-H", "Accept: application/octet-stream",
                     f"repos/{repo}/releases/assets/{int(it['asset_id'])}"],
                    stdout=out, check=True)
            ok.append(upload_one(s3, path))
            os.remove(path)
            print("uploaded", name)
        except Exception as e:  # noqa: BLE001
            print(f"::warning::{name}: {err_text(e)}")
            failed.append({"name": name, "error": err_text(e)})
    return write_result(args, ok, failed)


# -------------------------------------------------------------------- from-link
def header_name(url, referer):
    try:
        out = subprocess.run(
            ["curl", "-sIL", "-m", "30", "-A", UA, "-e", referer, url],
            capture_output=True, text=True).stdout
    except Exception:  # noqa: BLE001
        return ""
    m = None
    for line in out.splitlines():
        if line.lower().startswith("content-disposition:"):
            m = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', line, re.I)
    return urllib.parse.unquote(m.group(1).strip()) if m else ""


def cmd_from_link(args):
    urls = [u for u in re.split(r"\s+", env("URLS")) if u.startswith(("http://", "https://"))]
    if not urls:
        print("::error::no valid link (must start with http:// or https://)")
        return 1
    s3 = s3_client()
    referer = env("REFERER")
    os.makedirs("dl", exist_ok=True)
    ok, failed = [], []
    for raw in dict.fromkeys(urls):
        url, hint = raw, ""
        if "#ytb-name=" in raw:
            url, hint = raw.split("#ytb-name=", 1)
            hint = urllib.parse.unquote(hint)
        ref = referer or url
        name = hint or header_name(url, ref) or urllib.parse.unquote(
            os.path.basename(urllib.parse.urlparse(url).path))
        name = safe_name(name)
        try:
            path = os.path.join("dl", name)
            r = subprocess.run(
                ["aria2c", "-x16", "-s16", "-k1M", "--connect-timeout=20", "--max-tries=5",
                 "--retry-wait=5", f"--user-agent={UA}", f"--referer={ref}",
                 "--allow-overwrite=true", "-d", "dl", "-o", name, url])
            if r.returncode != 0 or not os.path.isfile(path) or os.path.getsize(path) == 0:
                raise RuntimeError(f"download failed (aria2c exit {r.returncode})")
            with open(path, "rb") as f:
                if f.read(7) == b"#EXTM3U":
                    raise RuntimeError("this is an HLS playlist (.m3u8), not a file")
            ok.append(upload_one(s3, path))
            os.remove(path)
            print("uploaded", name)
        except Exception as e:  # noqa: BLE001
            print(f"::warning::{name}: {err_text(e)}")
            failed.append({"name": name, "error": err_text(e)})
    return write_result(args, ok, failed)


# ------------------------------------------------------------------------- list
def list_bucket():
    """Every object of the current bucket (tagged with its slot and bucket name)."""
    s3 = s3_client()
    objs, token = [], None
    while True:
        kw = {"Bucket": bucket(), "MaxKeys": 1000}
        if token:
            kw["ContinuationToken"] = token
        resp = s3.list_objects_v2(**kw)
        for o in resp.get("Contents", []):
            if o["Key"].endswith("/"):
                continue
            objs.append({"key": o["Key"], "size": o["Size"], "modified": o["LastModified"].isoformat(),
                         "url": public_url(o["Key"]), "slot": _SLOT[0], "bucket": bucket()})
        if resp.get("IsTruncated"):
            token = resp.get("NextContinuationToken")
        else:
            break
    return objs


def cmd_list(args):
    if _REQUESTED[0] == "all":
        slots = [b.id for b in sc.discover_buckets(secrets())]
        if not slots:
            print("::error::no Arvan bucket is configured (ARVAN_* secrets)")
            return 1
    else:
        slots = [_SLOT[0]]
    objs, summary = [], []
    for slot in slots:
        use_slot(slot)
        try:
            part = list_bucket()
        except Exception as e:  # noqa: BLE001
            if len(slots) == 1:
                raise
            print(f"::warning::bucket {slot}: {err_text(e)}")
            summary.append({"id": slot, "bucket": bucket(), "count": 0, "total_size": 0,
                            "error": err_text(e)[:150]})
            continue
        objs += part
        summary.append({"id": slot, "bucket": bucket(), "count": len(part),
                        "total_size": sum(o["size"] for o in part)})
    objs.sort(key=lambda x: x["modified"], reverse=True)
    res = {"bucket": ", ".join(s["bucket"] for s in summary), "count": len(objs),
           "total_size": sum(o["size"] for o in objs),
           "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "buckets": summary, "objects": objs}
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False)
    print(f"listed {len(objs)} objects, {res['total_size']} bytes in {len(summary)} bucket(s)")
    return 0


# ----------------------------------------------------------------------- delete
def cmd_delete(args):
    """KEYS = JSON list of keys (current bucket) or of {"slot": ..., "key": ...} objects."""
    items = json.loads(env("KEYS") or "[]")
    if not items:
        print("::error::no keys given")
        return 1
    default = _SLOT[0]
    clients, ok, failed = {}, [], []
    for it in items:
        if isinstance(it, dict):
            slot, k = (it.get("slot") or default), it.get("key")
        else:
            slot, k = default, it
        if not k:
            continue
        try:
            use_slot(slot)
            if slot not in clients:
                clients[slot] = s3_client()
            clients[slot].delete_object(Bucket=bucket(), Key=k)
            ok.append({"name": k, "key": k, "slot": slot})
            print("deleted", k, f"({slot})")
        except Exception as e:  # noqa: BLE001
            failed.append({"name": k, "slot": slot, "error": err_text(e)})
    return write_result(args, ok, failed)


# ----------------------------------------------------------------------- rename
def cmd_rename(args):
    old, new = env("OLD_KEY"), env("NEW_KEY")
    if not old or not new:
        print("::error::old and new key are required")
        return 1
    new = new.lstrip("/")
    s3 = s3_client()
    try:
        try:
            s3.head_object(Bucket=bucket(), Key=new)
            raise RuntimeError("a file with the new name already exists")
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") not in ("404", "NoSuchKey", "NotFound"):
                raise
        s3.copy_object(Bucket=bucket(), Key=new, ACL="public-read",
                       CopySource={"Bucket": bucket(), "Key": old},
                       MetadataDirective="COPY")
        s3.delete_object(Bucket=bucket(), Key=old)
        print("renamed", old, "->", new)
        return write_result(args, [{"name": new, "key": new, "url": public_url(new)}], [])
    except Exception as e:  # noqa: BLE001
        return write_result(args, [], [{"name": old, "error": err_text(e)}])


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, fn in (("upload-release", cmd_upload_release), ("from-link", cmd_from_link),
                     ("list", cmd_list), ("delete", cmd_delete), ("rename", cmd_rename)):
        sp = sub.add_parser(name)
        sp.add_argument("--out", required=True)
        sp.add_argument("--notes")
        sp.add_argument("--slot", default="")
        sp.set_defaults(fn=fn)
    a = p.parse_args()
    _REQUESTED[0] = (a.slot or os.environ.get("SLOT") or "main").strip() or "main"
    use_slot("main" if _REQUESTED[0] == "all" else _REQUESTED[0])
    try:
        sys.exit(a.fn(a))
    except (BotoCoreError, ClientError) as e:
        print(f"::error::{err_text(e)}")
        sys.exit(1)


if __name__ == "__main__":
    main()
