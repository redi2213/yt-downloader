"""GitHub Actions workflow dispatch/polling calls.

Pure API-layer functions: given inputs, talk to GitHub and return data.
No business logic (retry policies, job bookkeeping, etc.) lives here -
that belongs in the services layer.
"""
import re
import threading
import time
import uuid

import requests

from api import storage_prefs
from api.github import client
from core import rerun, run_labels, run_title, timeutil
from core.config import API_BASE, GITHUB_BRANCH, NETWORK_GRACE_SECONDS
from core.exceptions import NetworkError

# Name of the optional workflow input the app fills with a unique token. A
# workflow that declares it and puts it in its ``run-name`` lets the app find
# exactly the run it dispatched, however many links are sent at once.
RUN_TOKEN_INPUT = "job_id"
# Optional second input: a short ASCII name for the run (see core/run_title.py)
RUN_TITLE_INPUT = "run_title"
# Optional third input: the other inputs packed into one short text that the
# workflow adds to its run-name, so "Run again" can repeat the run (core/rerun.py)
RERUN_INPUT = "rerun"

# GitHub sometimes holds a freshly dispatched run until someone approves it on
# the website ("workflow file may be malicious"): the run ends at once with this
# conclusion and no job starts. The API cannot approve such a run, so the app
# dispatches the same thing again (a new run is usually let through).
APPROVAL_CONCLUSION = "action_required"
AUTO_REDISPATCH = 2

# Workflows that can keep their file on Arvan Cloud as well as (or instead of)
# a GitHub Release. They all declare the two inputs below.
STORAGE_WORKFLOWS = {
    "download.yml", "upload-file.yml", "Any-Site-Upload.yml",
    "filimo-direct-link.yml", "google-play-download.yml",
    "aparat-download.yml", "telegram-download.yml", "Series-Links.yml",
    "download-batch.yml",
}
STORAGE_INPUT = "storage"
STORAGE_BUCKET_INPUT = "arvan_bucket"

# Only used for workflows that don't know the token input yet: dispatch + find
# must not overlap, otherwise two quick dispatches can pick each other's run.
_legacy_lock = threading.Lock()

# Runs this app already matched to one of its jobs. A time-based lookup skips
# them: GitHub timestamps have one-second resolution, so a run created in the
# same second as the NEXT dispatch would otherwise look like the new one.
_claimed_runs = set()

# "...[a1b2c3d4e5f6]" suffix added by run-name; hidden in run lists.
# (and the packed inputs after it: "[token] ~eNodykEK...")
_TOKEN_SUFFIX_RE = re.compile(r"\s*\[[0-9a-f]{12}\]" + rerun.PACKED_TAIL_RE + r"\s*$")


def dispatch_workflow(workflow_file: str, inputs: dict, api_base: str = None, ref: str = None) -> str:
    """Dispatch a workflow and return the UTC timestamp (ISO, second
    precision) just before dispatch, so the caller can reliably find *this*
    run afterwards instead of guessing "the latest run belongs to me".

    ref is GITHUB_BRANCH, not hardcoded - every workflow this app dispatches
    (list-formats, list-playlist, download, upload-file, ...) runs on
    whichever branch this specific APK was built from, since they all funnel
    through this one function."""
    dispatch_time = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
    url = f"{api_base or API_BASE}/actions/workflows/{workflow_file}/dispatches"
    client.post(url, json={"ref": ref or GITHUB_BRANCH, "inputs": inputs})
    return dispatch_time


def get_run_id_after(workflow_file: str, dispatch_time: str, attempts: int = 10, delay: float = 1.5):
    """Poll for the run created at/after dispatch_time, instead of blindly
    trusting 'most recent run' (which can grab someone else's run if two
    dispatches happen close together)."""
    url = f"{API_BASE}/actions/workflows/{workflow_file}/runs?per_page=5"
    for _ in range(attempts):
        r = client.get(url)
        runs = r.json().get("workflow_runs", [])
        for run in runs:
            created_at = run.get("created_at", "").rstrip("Z")
            if created_at >= dispatch_time:
                return run["id"]
        time.sleep(delay)
    return None


def get_run_id_by_token(workflow_file: str, token: str, attempts: int = 12, delay: float = 1.5, skip=()):
    """Finds the run whose title (the workflow's ``run-name``) contains
    ``token``."""
    url = f"{API_BASE}/actions/workflows/{workflow_file}/runs?per_page=20"
    last_error = None
    for _ in range(attempts):
        try:
            r = client.get(url)
        except NetworkError as e:   # connection dropped: try again, don't give up
            last_error = e
            time.sleep(delay)
            continue
        last_error = None
        runs = r.json().get("workflow_runs", [])
        for run in runs:
            title = f"{run.get('display_title') or ''} {run.get('name') or ''}"
            if token in title and run["id"] not in skip:
                return run["id"]
        time.sleep(delay)
    if last_error is not None:
        raise last_error
    return None


def _find_unclaimed_run_after(workflow_file: str, dispatch_time: str, attempts: int, delay: float):
    """Time-based lookup that ignores runs already claimed by another job and
    takes the OLDEST new one (the first run created after our dispatch)."""
    url = f"{API_BASE}/actions/workflows/{workflow_file}/runs?per_page=10"
    for _ in range(attempts):
        r = client.get(url)
        runs = r.json().get("workflow_runs", [])
        candidates = [
            run for run in runs
            if run.get("created_at", "").rstrip("Z") >= dispatch_time
            and run["id"] not in _claimed_runs
        ]
        if candidates:
            run_id = candidates[-1]["id"]  # runs are listed newest first
            _claimed_runs.add(run_id)
            return run_id
        time.sleep(delay)
    return None


def _dispatch_and_find_legacy(workflow_file: str, inputs: dict, attempts: int, delay: float, ref: str = None):
    with _legacy_lock:
        dispatch_time = dispatch_workflow(workflow_file, inputs, ref=ref)
        return _find_unclaimed_run_after(workflow_file, dispatch_time, attempts, delay)


def storage_inputs(workflow_file: str) -> dict:
    """The storage choice made in the app, as workflow inputs ({} for a
    workflow that has nothing to store)."""
    if workflow_file not in STORAGE_WORKFLOWS:
        return {}
    return {
        STORAGE_INPUT: storage_prefs.get_mode(),
        STORAGE_BUCKET_INPUT: storage_prefs.get_bucket(),
    }


def _is_422(error) -> bool:
    return getattr(getattr(error, "response", None), "status_code", None) == 422


def dispatch_and_find_run(workflow_file: str, inputs: dict, attempts: int = 12, delay: float = 1.5, ref: str = None):
    """Dispatches a workflow with the app's storage choice added, and returns
    the id of exactly that run (or None).

    A workflow file that does not know the storage inputs yet (an older
    branch) answers HTTP 422; it is then dispatched without them, so it
    still works and simply keeps its files on GitHub."""
    extra = storage_inputs(workflow_file)
    if extra:
        try:
            return _dispatch_and_find_run(workflow_file, {**inputs, **extra}, attempts, delay, ref)
        except requests.exceptions.HTTPError as e:
            if not _is_422(e):
                raise
    return _dispatch_and_find_run(workflow_file, inputs, attempts, delay, ref)


def _dispatch_once(workflow_file: str, inputs: dict, attempts: int = 12, delay: float = 1.5, ref: str = None,
                   skip=frozenset()):
    """Dispatches a workflow and returns the id of exactly that run (or None
    if it can't be found).

    A unique token is sent as the ``job_id`` input and matched against the
    run's title, so several links dispatched at once never get mixed up.
    Workflows that don't declare that input yet answer HTTP 422; for those the
    old time-based matching is used, serialised by a lock."""
    # A caller that already owns a job_id (the upload flow tags its release
    # with it) keeps it; it becomes the token.
    token = inputs.get(RUN_TOKEN_INPUT) or uuid.uuid4().hex[:12]
    tagged = dict(inputs)
    tagged[RUN_TOKEN_INPUT] = token
    title = inputs.get(RUN_TITLE_INPUT) or run_title.build_title(inputs)
    dispatch_time = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
    url = f"{API_BASE}/actions/workflows/{workflow_file}/dispatches"

    # Newest workflow first: token + title + packed inputs (for Run again);
    # then token + title; then token only; then (a workflow that knows none of
    # them answers HTTP 422 each time) the old way.
    packed = rerun.pack_inputs(inputs)
    payloads = []
    if packed:
        payloads.append({**tagged, **({RUN_TITLE_INPUT: title} if title else {}), RERUN_INPUT: packed})
    if title:
        payloads.append({**tagged, RUN_TITLE_INPUT: title})
    payloads.append(tagged)
    for payload in payloads:
        try:
            client.post(url, json={"ref": ref or GITHUB_BRANCH, "inputs": payload})
            break
        except requests.exceptions.HTTPError as e:
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status != 422:
                raise
    else:
        return _dispatch_and_find_legacy(workflow_file, inputs, attempts, delay, ref)

    # The title carries the token almost at once when the workflow has the new
    # run-name, so this search is short; the long search below only matters
    # for a workflow whose run-name doesn't show the token yet.
    run_id = get_run_id_by_token(workflow_file, token, min(attempts, 10), min(delay, 1.5), skip=skip)
    if run_id is not None:
        _claimed_runs.add(run_id)
        return run_id
    # Workflow accepted the input but its run-name doesn't show it.
    with _legacy_lock:
        return _find_unclaimed_run_after(workflow_file, dispatch_time, attempts, delay)


def _needs_approval(run_id, polls: int = 5, delay: float = 1.5) -> bool:
    """True when GitHub holds the run for approval: it is completed at once
    with ``action_required`` and no job ever starts. A run that is already
    running (or a failed lookup) is never treated as held."""
    url = f"{API_BASE}/actions/runs/{run_id}"
    for _ in range(polls):
        try:
            data = client.get(url).json()
        except Exception:
            return False
        status = data.get("status")
        if status == "completed":
            return data.get("conclusion") == APPROVAL_CONCLUSION
        if status == "in_progress":
            return False
        time.sleep(delay)
    return False


def _dispatch_and_find_run(workflow_file: str, inputs: dict, attempts: int = 12, delay: float = 1.5, ref: str = None):
    """_dispatch_once, repeated (up to AUTO_REDISPATCH times) while GitHub holds
    the new run for approval. The held runs are deleted. If the last one is
    held too, its id is returned and wait_for_run reports ``action_required``."""
    skip = set()
    run_id = None
    for attempt in range(AUTO_REDISPATCH + 1):
        run_id = _dispatch_once(workflow_file, inputs, attempts, delay, ref, skip=skip)
        if run_id is None or not _needs_approval(run_id):
            return run_id
        if attempt < AUTO_REDISPATCH:
            skip.add(run_id)
            try:
                delete_run(run_id)
            except Exception:
                pass
    return run_id


def conclusion_text(conclusion):
    """A run's conclusion for an error message."""
    if conclusion == APPROVAL_CONCLUSION:
        return "GitHub holds the run for approval - open it on the GitHub site and approve"
    return conclusion


def get_run_id_by_job_id(workflow_file: str, job_id: str, attempts: int = 20, delay: float = 2,
                         api_base: str = None):
    """Finds the run whose display name/title equals job_id. Used for
    upload-file.yml, where the workflow's job name is set to the job_id
    input - a more reliable match than dispatch-time comparison since it's
    a unique UUID rather than a timestamp that could theoretically collide."""
    url = f"{api_base or API_BASE}/actions/workflows/{workflow_file}/runs?per_page=20"
    for _ in range(attempts):
        r = client.get(url)
        runs = r.json().get("workflow_runs", [])
        for run in runs:
            if run.get("display_title") == job_id or run.get("name") == job_id:
                return run["id"]
        time.sleep(delay)
    return None


def wait_for_run(run_id, on_status=None, poll_interval: float = 3, stop_event=None,
                 network_grace: float = NETWORK_GRACE_SECONDS, api_base: str = None):
    """Polls until the run completes. If stop_event is set while waiting,
    returns "cancelled_locally" without cancelling the run on GitHub itself
    (use cancel_run for that).

    A dropped connection does not end the wait: the run keeps going on
    GitHub, so polling just tries again. Only if the connection stays down
    for ``network_grace`` seconds in a row is the NetworkError raised."""
    url = f"{api_base or API_BASE}/actions/runs/{run_id}"
    last_status = None
    offline_since = None
    while True:
        if stop_event is not None and stop_event.is_set():
            return "cancelled_locally"
        try:
            r = client.get(url)
        except NetworkError:
            now = time.monotonic()
            if offline_since is None:
                offline_since = now
            if now - offline_since > network_grace:
                raise
            time.sleep(poll_interval)
            continue
        offline_since = None
        data = r.json()
        status = data["status"]
        if on_status and status != last_status:
            on_status(status)
            last_status = status
        if status == "completed":
            return data["conclusion"]
        time.sleep(poll_interval)


def cancel_run(run_id) -> None:
    """Actually cancels the workflow run on GitHub Actions (not just local polling)."""
    url = f"{API_BASE}/actions/runs/{run_id}/cancel"
    client.post(url)


def _run_item(run):
    raw_name = run.get("name") or run.get("display_title", "?")
    had_token = bool(_TOKEN_SUFFIX_RE.search(raw_name))
    name = _TOKEN_SUFFIX_RE.sub("", raw_name)
    workflow = run.get("path", "").split("/")[-1]
    return {
        "name": name,
        "workflow": workflow,
        "tool": run_labels.tool_label(workflow),
        # a run named by the app carries its title (or link) in its name;
        # a plain workflow name ("Download Video") says nothing new
        "short_title": run_labels.short_title(name, 60) or (run_labels.clip_title(name, 60) if had_token else ""),
        "status": run.get("status"),
        "conclusion": run.get("conclusion"),
        "created_at": timeutil.utc_iso_to_local(run.get("created_at"), "%m-%d %H:%M"),
        "run_id": run.get("id"),
        "created_iso": run.get("created_at"),
    }


def get_recent_runs(limit: int = 10):
    """Fetches the most recent workflow runs across all our workflow files
    combined, sorted newest first - used for the always-available status
    check that doesn't depend on the app's own current-job tracking."""
    url = f"{API_BASE}/actions/runs?per_page={limit}"
    r = client.get(url)
    return [_run_item(run) for run in r.json().get("workflow_runs", [])]


def list_workflows():
    """Every workflow file of the repo (also the ones with no app button):
    ``[{"file", "name", "tool"}]`` sorted by file name."""
    r = client.get(f"{API_BASE}/actions/workflows?per_page=100")
    items = []
    for wf in r.json().get("workflows", []):
        file = (wf.get("path") or "").split("/")[-1]
        if not file:
            continue
        items.append({"file": file, "name": wf.get("name") or file, "tool": run_labels.tool_label(file),
                      "state": wf.get("state")})
    items.sort(key=lambda w: w["file"].lower())
    return items


def get_workflow_runs(workflow_file: str, page: int = 1, per_page: int = 15):
    """One page of a workflow's runs, newest first: ``(items, has_next)``."""
    url = f"{API_BASE}/actions/workflows/{workflow_file}/runs?per_page={per_page}&page={page}"
    data = client.get(url).json()
    runs = data.get("workflow_runs", [])
    total = data.get("total_count") or 0
    return [_run_item(run) for run in runs], page * per_page < total


def dispatch_manual(workflow_file: str, inputs: dict) -> str:
    """Runs any workflow of the repo by hand with exactly ``inputs`` (no
    storage / job-id extras). Returns the dispatch time for ``get_run_id_after``."""
    return dispatch_workflow(workflow_file, inputs)


def get_run_jobs(run_id):
    """Every job of a run with its steps (number, name, status, conclusion and
    start/end times) - what the run detail and progress panels show."""
    url = f"{API_BASE}/actions/runs/{run_id}/jobs?per_page=30"
    r = client.get(url)
    jobs = []
    for job in r.json().get("jobs", []):
        jobs.append({
            "id": job.get("id"),
            "name": job.get("name"),
            "status": job.get("status"),
            "conclusion": job.get("conclusion"),
            "steps": [
                {
                    "number": step.get("number"),
                    "name": step.get("name", "?"),
                    "status": step.get("status"),
                    "conclusion": step.get("conclusion"),
                    "started_at": step.get("started_at"),
                    "completed_at": step.get("completed_at"),
                }
                for step in job.get("steps", [])
            ],
        })
    return jobs


def get_run_steps(run_id):
    """Fetches the step-by-step status of a run's first job, like the
    official GitHub Actions app shows."""
    url = f"{API_BASE}/actions/runs/{run_id}/jobs"
    r = client.get(url)
    jobs = r.json().get("jobs", [])
    if not jobs:
        return []
    return jobs[0].get("steps", [])

def get_run_info(run_id):
    """What "Run again" needs from one run: ``{"workflow": file, "name": the
    run's full name (with the packed inputs), "branch": head branch}``."""
    data = client.get(f"{API_BASE}/actions/runs/{run_id}").json()
    path = (data.get("path") or "").split("/")[-1].split("@")[0]
    return {
        "workflow": path,
        "name": data.get("name") or data.get("display_title") or "",
        "branch": data.get("head_branch") or GITHUB_BRANCH,
    }


def get_workflow_file_text(workflow_file: str, ref: str = None) -> str:
    """The text of ``.github/workflows/<file>`` (to read its declared inputs)."""
    headers = dict(client.auth_headers())
    headers["Accept"] = "application/vnd.github.raw+json"
    r = client.get(f"{API_BASE}/contents/.github/workflows/{workflow_file}",
                   params={"ref": ref or GITHUB_BRANCH}, headers=headers)
    return r.text


_STATUS_API = {"success": "success", "failed": "failure"}


def get_runs_page(workflow_file=None, status=None, page: int = 1, per_page: int = 20, created_before=None):
    """One page of runs, newest first: all workflows or one file, optionally only
    one GitHub status (in_progress, queued, success, failure, completed...) and
    only runs created before a date (YYYY-MM-DD). Returns ``(items, has_next)``."""
    if workflow_file:
        url = f"{API_BASE}/actions/workflows/{workflow_file}/runs"
    else:
        url = f"{API_BASE}/actions/runs"
    params = {"per_page": per_page, "page": page}
    if status:
        params["status"] = status
    if created_before:
        params["created"] = f"<{created_before}"
    data = client.get(url, params=params).json()
    runs = data.get("workflow_runs", [])
    total = data.get("total_count") or 0
    return [_run_item(run) for run in runs], page * per_page < total


def get_status_runs(workflow_file=None, status=None, page: int = 1, per_page: int = 20):
    """The runs of the status screen. ``status``: None (all), "running" (in
    progress + queued), "success" or "failed". Returns ``(items, has_next)``."""
    if status != "running":
        return get_runs_page(workflow_file, _STATUS_API.get(status), page, per_page)
    items, has_next = get_runs_page(workflow_file, "in_progress", page, per_page)
    if page == 1:
        have = {r["run_id"] for r in items}
        queued, _more = get_runs_page(workflow_file, "queued", 1, per_page)
        items = items + [r for r in queued if r["run_id"] not in have]
        items.sort(key=lambda r: r.get("created_iso") or "", reverse=True)
    return items, has_next


def collect_run_ids(workflow_file=None, status=None, created_before=None, max_pages: int = 10):
    """Ids of every matching run (up to ``max_pages`` x 100), for a clean-up."""
    ids = []
    for page in range(1, max_pages + 1):
        items, has_next = get_runs_page(workflow_file, status, page, 100, created_before)
        ids.extend(r["run_id"] for r in items)
        if not has_next:
            break
    return ids


def delete_run(run_id) -> None:
    """Deletes one finished run (and its logs) from GitHub."""
    client.delete(f"{API_BASE}/actions/runs/{run_id}")


def set_workflow_enabled(workflow_file: str, enabled: bool) -> None:
    """Turns a workflow on or off (a disabled one no longer runs on its schedule)."""
    action = "enable" if enabled else "disable"
    client.request("PUT", f"{API_BASE}/actions/workflows/{workflow_file}/{action}")
