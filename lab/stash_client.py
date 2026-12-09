"""Lab tool: talk to a Stash server that is already running.

The phone does not run Stash or ffmpeg. Scan asks the server to hash frames
(ffmpeg on that machine). Identify sends those hashes to the configured
stash-box and writes the matched title. The API key stays in host.store.
"""

import urllib.parse


def normalize_base(url):
    url = (url or "").strip().rstrip("/")
    if not url:
        return ""
    if not url.startswith("http://") and not url.startswith("https://"):
        url = "http://" + url
    return url


def graphql_endpoint(base):
    return normalize_base(base) + "/graphql"


def absolute_url(base, path):
    path = (path or "").strip()
    if path.startswith("http://") or path.startswith("https://"):
        return path
    root = normalize_base(base)
    if not path:
        return root
    if path.startswith("/"):
        return root + path
    return root + "/" + path


def with_apikey(url, key):
    key = (key or "").strip()
    if not key or "apikey=" in url:
        return url
    sep = "&" if "?" in url else "?"
    return url + sep + "apikey=" + urllib.parse.quote(key, safe="")


def graphql_error(payload):
    errs = (payload or {}).get("errors") or []
    if not errs:
        return ""
    first = errs[0]
    if isinstance(first, dict):
        return str(first.get("message") or first)[:300]
    return str(first)[:300]


def scan_input(path, rescan):
    body = {
        "scanGenerateCovers": True,
        "scanGenerateSprites": True,
        "scanGeneratePhashes": True,
        "rescan": bool(rescan),
    }
    path = (path or "").strip()
    if path:
        body["paths"] = [path]
    return body


def generate_input(scene_ids):
    return {
        "sceneIDs": [str(i) for i in scene_ids],
        "phashes": True,
        "sprites": True,
        "covers": True,
        "overwrite": False,
    }


def identify_input(scene_ids, endpoint):
    endpoint = (endpoint or "").strip()
    source = {"stash_box_endpoint": endpoint} if endpoint else {"stash_box_index": 0}
    body = {
        "sources": [{"source": source}],
        "options": {
            "setCoverImage": True,
            "setOrganized": True,
            "skipMultipleMatches": True,
            "fieldOptions": [
                {"field": "title", "strategy": "OVERWRITE"},
                {"field": "date", "strategy": "OVERWRITE"},
                {"field": "details", "strategy": "MERGE"},
                {"field": "studio", "strategy": "MERGE", "createMissing": True},
                {"field": "performers", "strategy": "MERGE", "createMissing": True},
                {"field": "tags", "strategy": "MERGE", "createMissing": True},
            ],
        },
    }
    if scene_ids:
        body["sceneIDs"] = [str(i) for i in scene_ids]
    return body


def clip(text, limit=64):
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def scene_label(scene):
    title = (scene.get("title") or "").strip()
    if not title:
        files = scene.get("files") or []
        if files:
            title = files[0].get("basename") or ""
    title = clip(title or ("scene " + str(scene.get("id"))))
    mark = ""
    files = scene.get("files") or []
    has_phash = any((f.get("fingerprint") or "") for f in files)
    if not has_phash:
        mark += " · بدون هش"
    if not scene.get("organized"):
        mark += " · نامرتب"
    date = (scene.get("date") or "")[:10]
    if date:
        mark += " · " + date
    return title + mark


def summarize_status(data):
    version = ((data.get("version") or {}).get("version")) or "?"
    system = data.get("systemStatus") or {}
    stats = data.get("stats") or {}
    general = ((data.get("configuration") or {}).get("general")) or {}
    libraries = [s.get("path") for s in (general.get("stashes") or []) if s.get("path")]
    boxes = []
    for box in general.get("stashBoxes") or []:
        boxes.append(box.get("name") or box.get("endpoint") or "?")
    ffmpeg = (system.get("ffmpegPath") or general.get("ffmpegPath") or "").strip()
    lines = [
        "Stash %s روی %s" % (version, system.get("os") or "?"),
        "تعداد صحنه: %s" % stats.get("scene_count"),
        "کتابخانه: %s" % (", ".join(libraries) or "(هیچ)"),
        "stash-box: %s" % (", ".join(boxes) or "(هیچ — نام از روی تصویر پیدا نمی‌شود)"),
    ]
    if ffmpeg:
        lines.append("ffmpeg سرور: " + ffmpeg)
    else:
        lines.append("مسیر ffmpeg خالی است. Stash از PATH همان دستگاه استفاده می‌کند.")
    return "\n".join(lines)


STATUS_QUERY = """
query Status {
  version { version }
  systemStatus { status os ffmpegPath }
  stats { scene_count }
  configuration {
    general {
      ffmpegPath
      stashes { path }
      stashBoxes { name endpoint }
    }
  }
}
"""

FIND_QUERY = """
query Find($filter: FindFilterType, $scene_filter: SceneFilterType) {
  findScenes(filter: $filter, scene_filter: $scene_filter) {
    count
    scenes {
      id
      title
      date
      organized
      paths { stream }
      files { basename fingerprint(type: "phash") }
    }
  }
}
"""

SCAN_MUTATION = """
mutation Scan($input: ScanMetadataInput!) {
  metadataScan(input: $input)
}
"""

GENERATE_MUTATION = """
mutation Generate($input: GenerateMetadataInput!) {
  metadataGenerate(input: $input)
}
"""

IDENTIFY_MUTATION = """
mutation Identify($input: IdentifyMetadataInput!) {
  metadataIdentify(input: $input)
}
"""

JOB_QUERY = """
query Job($id: ID!) {
  findJob(input: { id: $id }) {
    id
    status
    description
    progress
    error
  }
}
"""


def _need(host):
    base = normalize_base(host.store.get("url", ""))
    key = (host.store.get("api_key") or "").strip()
    if not base or not key:
        raise RuntimeError("اول در «اتصال» آدرس و API key را ذخیره کن")
    return base, key


def call(host, query, variables=None):
    base, key = _need(host)
    response = host.post(
        graphql_endpoint(base),
        json={"query": query, "variables": variables or {}},
        headers={"ApiKey": key},
        timeout=120,
    )
    raw = response.text or ""
    try:
        payload = response.json()
    except Exception:
        raise RuntimeError("HTTP %s: %s" % (response.status_code, raw[:180]))
    if response.status_code >= 400:
        raise RuntimeError("HTTP %s: %s" % (response.status_code, graphql_error(payload) or raw[:180]))
    err = graphql_error(payload)
    if err:
        raise RuntimeError(err)
    return payload.get("data") or {}


def _remember_job(host, job_id):
    job_id = str(job_id or "").strip()
    if job_id:
        host.store.set("last_job", job_id)
    return job_id


def build(host):
    host.title("Stash")
    host.text(
        "Stash روی گوشی نصب نمی‌شود. این صفحه به Stashی وصل می‌شود که روی کامپیوتر یا NAS روشن است "
        "(همان وای‌فای، Tailscale، یا آدرسی که از بیرون باز شود).\n"
        "ffmpeg لازم است، ولی روی همان دستگاه Stash، نه روی گوشی. اسکن با ffmpeg از فریم‌های ویدیو "
        "هش تصویری (phash) می‌سازد. شناسایی، آن هش را با stash-box (مثلاً StashDB) تطبیق می‌دهد و نام درست را می‌نویسد.\n"
        "فایل باید از قبل داخل پوشه‌ی کتابخانه‌ی Stash باشد. API key فقط روی گوشی می‌ماند."
    )
    host.status()
    url = normalize_base(host.store.get("url", ""))
    host.set_status(url or "هنوز وصل نشده")
    host.button("اتصال", lambda: host.show(settings))
    host.button("تست اتصال", lambda: host.show(test_connection))
    host.button("جستجو و پخش", lambda: host.show(search))
    host.button("اسکن کتابخانه (ساخت هش فریم)", lambda: host.show(scan))
    host.button("هش برای صحنه‌های بدون phash", lambda: host.show(
        run_collect, "ساخت هش", {"is_missing": "phash"}, "generate"))
    host.button("شناسایی نام از روی تصویر", lambda: host.show(
        run_collect, "شناسایی نام", {"organized": False}, "identify"))
    host.button("وضعیت آخرین کار", lambda: host.show(last_job))
    host.back_button("Back")


def settings(host):
    host.title("اتصال Stash")
    host.text("API key را از Stash بگیر: Settings > Security > Authentication. اینجا در گیت ذخیره نمی‌شود.")
    url = host.input("آدرس، مثل http://192.168.1.10:9999", text=host.store.get("url", ""))
    key = host.input("API key (خالی = همان کلید قبلی)")
    box = host.input(
        "آدرس stash-box (خالی = اولین مورد داخل خود Stash)",
        text=host.store.get("box", ""),
    )
    path = host.input(
        "فقط این پوشه اسکن شود (خالی = همه‌ی کتابخانه)",
        text=host.store.get("path", ""),
    )
    host.status()
    if host.store.get("api_key"):
        host.set_status("یک API key ذخیره شده است")

    def save():
        base = normalize_base(url.text)
        if not base:
            host.set_status("آدرس خالی است")
            return
        host.store.set("url", base)
        typed = (key.text or "").strip()
        if typed:
            host.store.set("api_key", typed)
            key.text = ""
        host.store.set("box", (box.text or "").strip())
        host.store.set("path", (path.text or "").strip())
        if not host.store.get("api_key"):
            host.set_status("آدرس ذخیره شد، ولی API key هنوز نیست")
            return
        host.set_status("ذخیره شد")

    def wipe():
        host.store.delete("api_key")
        host.set_status("کلید پاک شد")

    host.button("ذخیره", save)
    host.button("پاک کردن کلید", wipe)
    host.back_button("Back")


def test_connection(host):
    host.title("تست اتصال")
    host.status()
    host.set_status("در حال وصل شدن...")
    host.back_button("Back")

    def work():
        return summarize_status(call(host, STATUS_QUERY))

    def done(result, error):
        host.set_status(str(error)[:300] if error else result)

    host.background(work, done=done)


def search(host):
    host.title("جستجو")
    field = host.input("نام یا بخشی از اسم فایل", text=host.store.get("q", ""))
    host.status()

    def go():
        host.store.set("q", field.text or "")
        host.show(result_page, field.text or "", 1)

    host.button("جستجو", go)
    host.button("صحنه‌های نامرتب", lambda: host.show(result_page, "", 1, "unorganized"))
    host.back_button("Back")


def result_page(host, query, page, mode="search"):
    host.title("نتایج")
    host.status()
    host.set_status("در حال گرفتن...")
    host.back_button("Back")
    variables = {
        "filter": {"q": query, "page": int(page), "per_page": 25, "sort": "updated_at", "direction": "DESC"},
        "scene_filter": {},
    }
    if mode == "unorganized":
        variables["scene_filter"] = {"organized": False}
        variables["filter"]["q"] = ""

    def work():
        return call(host, FIND_QUERY, variables)

    def done(result, error):
        if error:
            host.set_status(str(error)[:300])
            return
        host.replace(show_scenes, result, query, page, mode)

    host.background(work, done=done)


def show_scenes(host, payload, query, page, mode):
    found = (payload or {}).get("findScenes") or {}
    scenes = found.get("scenes") or []
    count = found.get("count") or 0
    host.title("نتایج")
    host.text("%s صحنه، صفحه %s" % (count, page))
    host.status()
    if not scenes:
        host.set_status("چیزی پیدا نشد")
    for scene in scenes:
        host.button(scene_label(scene), lambda s=scene: host.show(scene_screen, s))
    if page * 25 < count:
        host.button("صفحه بعد", lambda: host.show(result_page, query, page + 1, mode))
    if page > 1:
        host.button("صفحه قبل", lambda: host.show(result_page, query, page - 1, mode))
    host.back_button("Back")


def scene_screen(host, scene):
    host.title(clip(scene.get("title") or "صحنه", 40))
    files = scene.get("files") or []
    names = ", ".join(f.get("basename") or "" for f in files)
    has_phash = any((f.get("fingerprint") or "") for f in files)
    host.text("فایل: %s\nهش فریم: %s\nمرتب: %s" % (
        names or "(ناشناس)",
        "دارد" if has_phash else "ندارد — اول اسکن یا ساخت هش",
        "بله" if scene.get("organized") else "نه",
    ))
    host.status()

    def play():
        try:
            base, key = _need(host)
        except Exception as exc:
            host.set_status(str(exc)[:200])
            return
        path = ((scene.get("paths") or {}).get("stream")) or ""
        url = with_apikey(absolute_url(base, path), key)
        if host.open_url(url):
            host.set_status("پخش باز شد")
        else:
            host.set_status("باز نشد")

    host.button("پخش", play)
    host.button("شناسایی نام همین صحنه", lambda: _identify_ids(host, [scene.get("id")]))
    if not has_phash:
        host.button("ساخت هش همین صحنه", lambda: _generate_ids(host, [scene.get("id")]))
    host.back_button("Back")


def scan(host):
    host.title("اسکن")
    host.text(
        "Stash پوشه‌های کتابخانه‌اش را می‌خواند. ffmpeg روی سرور از فریم‌ها phash و تصویر کوچک می‌سازد. "
        "پوشه‌ی اختیاری همان است که در اتصال ذخیره شده."
    )
    again = host.choice([("فقط فایل جدید", False), ("اسکن دوباره", True)], default=False)
    host.status()

    def go():
        path = host.store.get("path", "")
        host.show(run_mutation, "اسکن", SCAN_MUTATION, {"input": scan_input(path, again.value)}, "metadataScan")

    host.button("شروع اسکن", go)
    host.back_button("Back")


def _ids(host, scene_filter, limit=300):
    found = []
    page = 1
    while len(found) < limit and page <= 12:
        data = call(host, FIND_QUERY, {
            "filter": {"page": page, "per_page": 25, "sort": "updated_at", "direction": "DESC"},
            "scene_filter": scene_filter,
        })
        scenes = ((data.get("findScenes") or {}).get("scenes")) or []
        found.extend(s.get("id") for s in scenes if s.get("id"))
        if len(scenes) < 25:
            break
        page += 1
    return found[:limit]


def run_collect(host, title, scene_filter, kind):
    host.title(title)
    host.status()
    host.set_status("در حال جمع کردن صحنه‌ها...")
    host.back_button("Back")

    def work():
        return _ids(host, scene_filter)

    def done(ids, error):
        if error:
            host.set_status(str(error)[:300])
            return
        if not ids:
            host.set_status("صحنه‌ای برای این کار نیست")
            return
        if kind == "generate":
            _generate_ids(host, ids)
        else:
            _identify_ids(host, ids)

    host.background(work, done=done)


def _generate_ids(host, ids):
    host.show(run_mutation, "ساخت هش", GENERATE_MUTATION, {"input": generate_input(ids)}, "metadataGenerate")


def _identify_ids(host, ids):
    endpoint = host.store.get("box", "")
    host.show(
        run_mutation,
        "شناسایی نام",
        IDENTIFY_MUTATION,
        {"input": identify_input(ids, endpoint)},
        "metadataIdentify",
    )


def run_mutation(host, title, query, variables, field):
    host.title(title)
    host.status()
    host.set_status("فرستاده شد...")
    host.back_button("Back")

    def work():
        data = call(host, query, variables)
        return _remember_job(host, data.get(field))

    def done(job_id, error):
        if error:
            host.set_status(str(error)[:300])
            return
        host.show(job_screen, job_id)

    host.background(work, done=done)


def last_job(host):
    job_id = host.store.get("last_job", "")
    if not job_id:
        host.title("کار")
        host.text("هنوز کاری از این ابزار شروع نشده.")
        host.back_button("Back")
        return
    job_screen(host, job_id)


def job_screen(host, job_id):
    host.title("کار Stash")
    host.text("شماره: " + str(job_id))
    host.status()
    host.set_status("در حال پرسیدن...")
    state = {"stop": False}

    def tick():
        if state["stop"]:
            return

        def work():
            data = call(host, JOB_QUERY, {"id": str(job_id)})
            return data.get("findJob")

        def done(job, error):
            if state["stop"]:
                return
            if error:
                host.set_status(str(error)[:300])
                return
            if not job:
                state["stop"] = True
                host.set_status("کار در صف نیست. احتمالاً تمام شده.")
                return
            progress = job.get("progress")
            if isinstance(progress, (int, float)) and progress <= 1:
                progress = "%d%%" % int(progress * 100)
            line = "%s — %s" % (job.get("status") or "?", job.get("description") or "")
            if progress not in (None, ""):
                line += " — " + str(progress)
            if job.get("error"):
                line += "\n" + str(job.get("error"))[:200]
            host.set_status(line)
            if job.get("status") in ("FINISHED", "FAILED", "CANCELLED"):
                state["stop"] = True

        host.background(work, done=done)

    host.every(4, tick)
    tick()
    host.button("به‌روزرسانی", tick)
    host.back_button("Back")


if __name__ == "__main__":
    assert graphql_endpoint("192.168.1.5:9999") == "http://192.168.1.5:9999/graphql"
    assert graphql_endpoint("http://h:9999/") == "http://h:9999/graphql"
    assert absolute_url("http://h:9999", "/scene/1/stream") == "http://h:9999/scene/1/stream"
    assert with_apikey("http://h/scene/1/stream", "a b") == "http://h/scene/1/stream?apikey=a%20b"
    assert with_apikey("http://h/scene/1/stream?apikey=a", "b") == "http://h/scene/1/stream?apikey=a"
    body = identify_input(["7"], "")
    assert body["sources"][0]["source"] == {"stash_box_index": 0}
    assert body["sceneIDs"] == ["7"]
    assert identify_input([], "https://stashdb.org/graphql")["sources"][0]["source"]["stash_box_endpoint"].startswith("https://")
    assert "api_key" not in str(body)
    assert scan_input("", False)["scanGeneratePhashes"] is True
    assert "paths" not in scan_input("  ", True)
    assert scan_input("/media", True)["paths"] == ["/media"]
    assert generate_input([1, "2"])["phashes"] is True
    sample = {"title": "", "organized": False, "files": [{"basename": "clip.mp4", "fingerprint": ""}]}
    assert "بدون هش" in scene_label(sample)
    hidden = summarize_status({
        "version": {"version": "v0.32.0"},
        "systemStatus": {"os": "linux", "ffmpegPath": ""},
        "stats": {"scene_count": 3},
        "configuration": {"general": {
            "stashes": [{"path": "/v"}],
            "stashBoxes": [{"name": "StashDB", "endpoint": "https://stashdb.org/graphql", "api_key": "secret"}],
            "ffmpegPath": "",
        }},
    })
    assert "secret" not in hidden
    assert "StashDB" in hidden
    assert graphql_error({"errors": [{"message": "nope"}]}) == "nope"
    print("ok")
