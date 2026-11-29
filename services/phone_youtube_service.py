"""YouTube steps done by the phone itself with yt-dlp (no GitHub run).

* ``list_playlist(url)``  - the videos of a playlist (titles + links). A flat
  listing: no player requests, so it works without any YouTube tricks.
* ``list_qualities(url)`` - the qualities of one video as (format_id, label,
  size_label, codec_label), the same tuples the GitHub list gives.

Honest limit: the GitHub workflow uses extra tools the phone does not have
(a JavaScript runtime and a PO-token server), so the phone may see fewer
qualities or fail for some videos - the caller then falls back to GitHub.
Because the phone's format ids do not exist in the GitHub downloader, every
quality here uses the height rule ``bestvideo[height<=N]``, which the Download
workflow understands (the same one the Quick Download buttons send).

Blocking functions (call them from a background thread). Pure helpers, no Kivy.
"""

# None = yt-dlp's own default clients (what Link Lab uses). All are read at the same time and merged,
# so every height any client can see is listed, and the wait is that of the slowest one (max _WAIT s).
_PLAYER_CLIENT_TRIES = (None, ["android_vr"], ["tv"], ["web_safari"], ["ios"])
_WAIT = 20


def _yt_dlp():
    try:
        import yt_dlp
        return yt_dlp
    except Exception as e:
        raise RuntimeError("yt-dlp is not inside this build") from e


def _options(extra=None, clients=None):
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": 15,
        "retries": 2,
    }
    if clients:
        opts["extractor_args"] = {"youtube": {"player_client": clients}}
    opts.update(extra or {})
    return opts


POPULAR_POOL = 500


def channel_list_url(url, sort="latest"):
    """The videos tab of a channel / page link ("popular" = most viewed first).
    A playlist link is returned unchanged."""
    url = (url or "").strip().split("#")[0]
    base, _, query = url.partition("?")
    if "list=" in query or "/playlist" in base:
        return url
    base = base.rstrip("/")
    for tab in ("/videos", "/streams", "/shorts", "/featured", "/live"):
        if base.endswith(tab):
            base = base[: -len(tab)]
    return base + "/videos"


def list_playlist(url, sort=None, limit=None):
    """[{"url", "title"}] in playlist order (empty list when nothing was found).
    ``sort`` ("latest" / "popular") + ``limit`` are for channel / page links."""
    yt_dlp = _yt_dlp()
    extra = {"extract_flat": "in_playlist", "noplaylist": False}
    if sort:
        url = channel_list_url(url, sort)
        if sort == "popular":
            # yt-dlp cannot ask YouTube for "most viewed": read the newest POPULAR_POOL videos
            # with their view counts and sort them here
            extra["playlistend"] = max(int(limit or 30), POPULAR_POOL)
        elif limit:
            extra["playlistend"] = int(limit)
    opts = _options(extra)
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    entries, seen = [], set()
    for entry in (info or {}).get("entries") or []:
        video_id = (entry or {}).get("id")
        if not video_id or video_id in seen:
            continue
        seen.add(video_id)
        entries.append({
            "url": f"https://www.youtube.com/watch?v={video_id}",
            "title": (entry.get("title") or "").strip() or video_id,
            "views": entry.get("view_count") or 0,
        })
    if sort == "popular":
        entries.sort(key=lambda e: e["views"], reverse=True)   # stable: ties keep the newest first
    if sort and limit:
        entries = entries[:int(limit)]
    return entries


def _size_label(size_bytes):
    if not size_bytes:
        return None
    mib = size_bytes / (1024 * 1024)
    return f"{mib / 1024:.2f} GB" if mib >= 1024 else f"{mib:.0f} MB"


_FAMILIES = ("avc1", "vp9", "vp09", "av01", "hev1", "hvc1")


def _family(vcodec):
    vcodec = (vcodec or "").lower()
    for name in _FAMILIES:
        if vcodec.startswith(name):
            return "vp9" if name == "vp09" else name
    return None


def qualities_from_info(info):
    """The (format_id, label, size_label, codec_label) list for one video's
    yt-dlp info dict: one row per height, ascending."""
    formats = (info or {}).get("formats") or []
    audio = [f for f in formats if f.get("vcodec") in (None, "none") and f.get("acodec") not in (None, "none")]
    audio_size = max(((f.get("filesize") or f.get("filesize_approx") or 0) for f in audio), default=0)
    by_height = {}
    for f in formats:
        height = f.get("height")
        if not height or f.get("vcodec") in (None, "none"):
            continue
        row = by_height.setdefault(height, {"fps": 0, "families": [], "size": 0})
        row["fps"] = max(row["fps"], f.get("fps") or 0)
        family = _family(f.get("vcodec"))
        if family and family not in row["families"]:
            row["families"].append(family)
        row["size"] = max(row["size"], f.get("filesize") or f.get("filesize_approx") or 0)
    results = []
    for height in sorted(by_height):
        row = by_height[height]
        label = f"{height}p" + (str(int(row["fps"])) if row["fps"] and row["fps"] > 30 else "")
        total = row["size"] + audio_size if row["size"] else 0
        results.append((f"bestvideo[height<={height}]", label, _size_label(total),
                        "/".join(row["families"]) or None))
    return results


def _read_info(yt_dlp, url, clients):
    with yt_dlp.YoutubeDL(_options(clients=clients)) as ydl:
        return ydl.extract_info(url, download=False)


def list_qualities(url):
    """The qualities of one video (every height any player client sees), or raises when the phone
    could not read it. The clients run in parallel; their formats are merged."""
    from concurrent.futures import ThreadPoolExecutor, wait
    yt_dlp = _yt_dlp()
    pool = ThreadPoolExecutor(max_workers=len(_PLAYER_CLIENT_TRIES))
    futures = [pool.submit(_read_info, yt_dlp, url, c) for c in _PLAYER_CLIENT_TRIES]
    done, _pending = wait(futures, timeout=_WAIT)
    pool.shutdown(wait=False)
    formats, last_error = [], None
    for fut in futures:
        if fut not in done:
            continue
        try:
            formats.extend((fut.result() or {}).get("formats") or [])
        except Exception as e:
            last_error = e
    results = qualities_from_info({"formats": formats})
    if results:
        return results
    raise RuntimeError(str(last_error)[:80] if last_error else "no qualities came back")
