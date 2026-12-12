#!/usr/bin/env python3
"""Google Tasks backend for the saksham.tasks Omarchy plugin.

Standard library only. Every command prints one JSON object on stdout.

    tasks.py setup [client_secret.json]   store your Google OAuth client, then sign in
    tasks.py auth                         sign in again in the browser
    tasks.py logout                       forget the stored tokens
    tasks.py sync                         push queued changes, pull everything
    tasks.py add <list> <title> [YYYY-MM-DD]
    tasks.py toggle <list> <task>
    tasks.py edit <list> <task> <title> [YYYY-MM-DD|-]
    tasks.py delete <list> <task>
    tasks.py clear <list>                 delete every completed task in a list
    tasks.py flush                        push queued changes only

How it fits together: the popup only ever reads the cache file. A change is
applied to the cache and appended to a queue straight away (so the popup
updates instantly and works offline), then a background `flush` sends the
queue to Google in order. `sync` flushes, pulls every list, and re-applies
whatever is still queued on top of what Google returned.
"""

import base64
import fcntl
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

SCOPE = "https://www.googleapis.com/auth/tasks"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://tasks.googleapis.com/tasks/v1"

HTTP_TIMEOUT = 15
MAX_RESPONSE = 8 * 1024 * 1024
MAX_LISTS = 100
MAX_TASKS_PER_LIST = 3000
MAX_COMPLETED_PER_LIST = 100
MAX_TITLE = 1024
MAX_NOTES = 4000
KEYRING_ATTRS = ["service", "omarchy-tasks", "account", "google"]

ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,200}$")
DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")
STAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T[0-9:.]+(Z|[+-]\d{2}:\d{2})$")
POSITION_RE = re.compile(r"^\d{1,40}$")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


# ---------------------------------------------------------------- paths

def _dir(env, fallback, sub="omarchy-tasks"):
    root = os.environ.get("OMARCHY_TASKS_HOME")
    if root:
        return os.path.join(root, fallback.strip(".").replace("/", "_"))
    return os.path.join(os.environ.get(env) or os.path.expanduser("~/" + fallback), sub)


def config_dir():
    return _dir("XDG_CONFIG_HOME", ".config")


def state_dir():
    return _dir("XDG_STATE_HOME", ".local/state")


def cache_dir():
    return _dir("XDG_CACHE_HOME", ".cache")


def client_path():
    return os.path.join(config_dir(), "client.json")


def cache_path():
    return os.path.join(cache_dir(), "tasks.json")


def queue_path():
    return os.path.join(state_dir(), "queue.json")


def idmap_path():
    return os.path.join(state_dir(), "idmap.json")


def access_path():
    return os.path.join(state_dir(), "access.json")


def refresh_file_path():
    return os.path.join(state_dir(), "refresh_token")


# ---------------------------------------------------------------- files

def read_json(path, fallback):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return fallback


def write_json(path, data, private=False):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600 if private else 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


@contextmanager
def lock(name, blocking=True, timeout=60.0):
    """flock on a file in the state dir. Yields False if not blocking and busy."""
    os.makedirs(state_dir(), mode=0o700, exist_ok=True)
    fd = os.open(os.path.join(state_dir(), name), os.O_RDWR | os.O_CREAT, 0o600)
    got = False
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                got = True
                break
            except BlockingIOError:
                if not blocking or time.monotonic() > deadline:
                    break
                time.sleep(0.05)
        yield got
    finally:
        if got:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def now_stamp():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


# ---------------------------------------------------------------- validation
# Everything that comes back from Google, or in on the command line, passes
# through here before it reaches the cache the popup renders.

def clean_text(value, limit):
    if not isinstance(value, str):
        return ""
    return CONTROL_RE.sub("", value)[:limit]


def clean_id(value):
    return value if isinstance(value, str) and ID_RE.match(value) else ""


def clean_date(value):
    if not isinstance(value, str):
        return ""
    m = DATE_RE.match(value)
    if not m:
        return ""
    try:
        datetime.strptime(m.group(1), "%Y-%m-%d")
    except ValueError:
        return ""
    return m.group(1)


def clean_stamp(value):
    return value[:40] if isinstance(value, str) and STAMP_RE.match(value[:40]) else ""


def clean_task(raw):
    if not isinstance(raw, dict) or raw.get("deleted"):
        return None
    tid = clean_id(raw.get("id"))
    if not tid:
        return None
    position = raw.get("position")
    return {
        "id": tid,
        "title": clean_text(raw.get("title"), MAX_TITLE),
        "notes": clean_text(raw.get("notes"), MAX_NOTES),
        "status": "completed" if raw.get("status") == "completed" else "needsAction",
        "due": clean_date(raw.get("due")),
        "completed": clean_stamp(raw.get("completed")),
        "parent": clean_id(raw.get("parent")),
        "position": position if isinstance(position, str) and POSITION_RE.match(position) else "",
        "local": False,
    }


def clean_list(raw):
    if not isinstance(raw, dict):
        return None
    lid = clean_id(raw.get("id"))
    if not lid:
        return None
    return {"id": lid, "title": clean_text(raw.get("title"), 200) or "Untitled", "tasks": []}


def trim_completed(tasks):
    """Keep every open task and only the most recent completed ones."""
    done = [t for t in tasks if t["status"] == "completed"]
    if len(done) <= MAX_COMPLETED_PER_LIST:
        return tasks
    keep = set(id(t) for t in sorted(done, key=lambda t: t["completed"], reverse=True)[:MAX_COMPLETED_PER_LIST])
    return [t for t in tasks if t["status"] != "completed" or id(t) in keep]


# ---------------------------------------------------------------- cache & queue

def empty_cache(status):
    return {"version": 1, "status": status, "error": "", "syncedAt": "", "pending": 0, "lists": []}


def load_cache():
    data = read_json(cache_path(), None)
    if not isinstance(data, dict) or not isinstance(data.get("lists"), list):
        return empty_cache("unknown")
    return data


def save_cache(cache, queue=None):
    if queue is not None:
        cache["pending"] = len(queue)
    write_json(cache_path(), cache)


def load_queue():
    data = read_json(queue_path(), [])
    return data if isinstance(data, list) else []


def save_queue(queue):
    write_json(queue_path(), queue, private=True)


def load_idmap():
    data = read_json(idmap_path(), {})
    return data if isinstance(data, dict) else {}


def remember_id(local_id, server_id):
    idmap = load_idmap()
    idmap[local_id] = server_id
    if len(idmap) > 500:
        idmap = dict(list(idmap.items())[-500:])
    write_json(idmap_path(), idmap, private=True)


def find_list(cache, list_id):
    for lst in cache["lists"]:
        if lst["id"] == list_id:
            return lst
    return None


def find_task(lst, task_id):
    for t in lst["tasks"]:
        if t["id"] == task_id:
            return t
    return None


def apply_op(cache, op):
    """Apply one queued change to the cached lists, as Google would."""
    lst = find_list(cache, op.get("list"))
    if lst is None:
        return
    kind = op.get("op")
    if kind == "add":
        if find_task(lst, op["task"]) is None:
            lst["tasks"].insert(0, {
                "id": op["task"], "title": op.get("title", ""), "notes": "",
                "status": "needsAction", "due": op.get("due", ""), "completed": "",
                "parent": "", "position": "", "local": True,
            })
    elif kind == "update":
        t = find_task(lst, op["task"])
        if t is None:
            return
        fields = op.get("fields", {})
        if "title" in fields:
            t["title"] = fields["title"]
        if "due" in fields:
            t["due"] = fields["due"] or ""
        if "status" in fields:
            t["status"] = fields["status"]
            t["completed"] = op.get("at", now_stamp()) if fields["status"] == "completed" else ""
    elif kind == "delete":
        gone = {op["task"]}
        lst["tasks"] = [t for t in lst["tasks"] if t["id"] not in gone and t["parent"] not in gone]


def rebase(cache, queue):
    for op in queue:
        apply_op(cache, op)
    cache["pending"] = len(queue)
    return cache


def remap(queue, cache, local_id, server_id):
    for op in queue:
        if op.get("task") == local_id:
            op["task"] = server_id
    for lst in cache["lists"]:
        for t in lst["tasks"]:
            if t["id"] == local_id:
                t["id"] = server_id
                t["local"] = False
            if t["parent"] == local_id:
                t["parent"] = server_id


# ---------------------------------------------------------------- HTTP

class Offline(Exception):
    pass


class AuthNeeded(Exception):
    pass


class HttpError(Exception):
    def __init__(self, code, body):
        super().__init__("HTTP %d" % code)
        self.code = code
        self.body = body

    def reason(self):
        try:
            err = json.loads(self.body).get("error", {})
            details = err.get("details") or err.get("errors") or []
            for d in details:
                r = d.get("reason")
                if r:
                    return str(r)[:80]
            return str(err.get("status") or err.get("message") or "")[:200]
        except (ValueError, AttributeError):
            return ""


def http(method, url, body=None, form=None, token=None):
    """Returns (status, parsed JSON or None). Raises Offline or HttpError."""
    import urllib.error
    import urllib.parse
    import urllib.request

    headers = {"Accept": "application/json", "User-Agent": "omarchy-tasks/1.0"}
    data = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            raw = resp.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                raise HttpError(0, "response too large")
            return resp.status, (json.loads(raw) if raw.strip() else None)
    except urllib.error.HTTPError as e:
        text = e.read(65536).decode("utf-8", "replace")
        if e.code == 429 or e.code >= 500:
            raise Offline("HTTP %d" % e.code)
        raise HttpError(e.code, text)
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise Offline(str(e))
    except ValueError:
        raise HttpError(0, "unreadable response")


# ---------------------------------------------------------------- credentials

def load_client():
    data = read_json(client_path(), None)
    if not isinstance(data, dict):
        return None
    inner = data.get("installed") or data.get("web") or data
    cid, secret = inner.get("client_id"), inner.get("client_secret")
    if isinstance(cid, str) and cid and isinstance(secret, str):
        return {"client_id": cid, "client_secret": secret}
    return None


def use_keyring():
    return os.environ.get("OMARCHY_TASKS_NO_KEYRING") != "1"


def store_refresh_token(token):
    if use_keyring():
        try:
            r = subprocess.run(["secret-tool", "store", "--label=Omarchy Tasks (Google)"] + KEYRING_ATTRS,
                               input=token.encode(), capture_output=True, timeout=10)
            if r.returncode == 0:
                try:
                    os.remove(refresh_file_path())
                except OSError:
                    pass
                return "keyring"
        except (OSError, subprocess.SubprocessError):
            pass
    os.makedirs(state_dir(), mode=0o700, exist_ok=True)
    fd = os.open(refresh_file_path(), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token)
    return "file"


def load_refresh_token():
    if use_keyring():
        try:
            r = subprocess.run(["secret-tool", "lookup"] + KEYRING_ATTRS, capture_output=True, timeout=10)
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.decode().strip()
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        with open(refresh_file_path()) as f:
            return f.read().strip() or None
    except OSError:
        return None


def forget_tokens():
    if use_keyring():
        try:
            subprocess.run(["secret-tool", "clear"] + KEYRING_ATTRS, capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass
    for p in (refresh_file_path(), access_path()):
        try:
            os.remove(p)
        except OSError:
            pass


def access_token(force=False):
    if not force:
        cached = read_json(access_path(), {})
        if isinstance(cached, dict) and cached.get("expires", 0) > time.time() + 60:
            return cached["token"]
    client = load_client()
    refresh = load_refresh_token()
    if not client or not refresh:
        raise AuthNeeded("signedout")
    try:
        _, data = http("POST", TOKEN_URL, form={
            "client_id": client["client_id"], "client_secret": client["client_secret"],
            "refresh_token": refresh, "grant_type": "refresh_token",
        })
    except HttpError as e:
        if e.code in (400, 401):
            raise AuthNeeded("reauth")
        raise
    token = data.get("access_token") if isinstance(data, dict) else None
    if not isinstance(token, str):
        raise AuthNeeded("reauth")
    write_json(access_path(), {"token": token, "expires": time.time() + int(data.get("expires_in", 3600))}, private=True)
    return token


def api(method, path, body=None):
    url = API + path
    try:
        return http(method, url, body=body, token=access_token())[1]
    except HttpError as e:
        if e.code != 401:
            raise
    return http(method, url, body=body, token=access_token(force=True))[1]


# ---------------------------------------------------------------- talking to Google

def q(value):
    import urllib.parse
    return urllib.parse.quote(value, safe="")


def due_field(date):
    return (date + "T00:00:00.000Z") if date else None


def send_op(op):
    """Send one queued change. Returns the server id for an add."""
    lst, kind = op["list"], op["op"]
    if kind == "add":
        body = {"title": op.get("title", "")}
        if op.get("due"):
            body["due"] = due_field(op["due"])
        data = api("POST", "/lists/%s/tasks" % q(lst), body)
        return clean_id((data or {}).get("id"))
    if op["task"].startswith("local-"):
        return None  # its add never reached Google; nothing to change there
    if kind == "update":
        fields = op.get("fields", {})
        body = {}
        if "title" in fields:
            body["title"] = fields["title"]
        if "due" in fields:
            body["due"] = due_field(fields["due"])
        if "status" in fields:
            body["status"] = fields["status"]
            if fields["status"] == "needsAction":
                body["completed"] = None
        api("PATCH", "/lists/%s/tasks/%s" % (q(lst), q(op["task"])), body)
    elif kind == "delete":
        api("DELETE", "/lists/%s/tasks/%s" % (q(lst), q(op["task"])))
    return None


def paged(path, key, limit):
    out, token = [], None
    while len(out) < limit:
        sep = "&" if "?" in path else "?"
        data = api("GET", path + sep + "maxResults=100" + ("&pageToken=" + q(token) if token else "")) or {}
        items = data.get(key) or []
        if not isinstance(items, list):
            break
        out.extend(items)
        token = data.get("nextPageToken")
        if not isinstance(token, str) or not token:
            break
    return out[:limit]


def pull():
    lists = []
    for raw in paged("/users/@me/lists", "items", MAX_LISTS):
        lst = clean_list(raw)
        if not lst:
            continue
        raws = paged("/lists/%s/tasks?showCompleted=true&showHidden=true" % q(lst["id"]), "items", MAX_TASKS_PER_LIST)
        lst["tasks"] = trim_completed([t for t in (clean_task(r) for r in raws) if t])
        lists.append(lst)
    return lists


def set_status(status, error=""):
    with lock("state.lock"):
        cache = load_cache()
        cache["status"], cache["error"] = status, error
        save_cache(cache, load_queue())


def explain(e):
    if isinstance(e, HttpError):
        reason = e.reason()
        if e.code == 403 and reason in ("accessNotConfigured", "SERVICE_DISABLED"):
            return "api-disabled"
        return ("HTTP %d %s" % (e.code, reason)).strip()
    return str(e)[:200]


def flush_locked():
    """Send the queue in order. Caller holds flush.lock. Returns a status."""
    while True:
        with lock("state.lock"):
            queue = load_queue()
        if not queue:
            return "ok"
        op = queue[0]
        server_id, dropped = None, ""
        try:
            server_id = send_op(op)
        except Offline:
            set_status("offline")
            return "offline"
        except AuthNeeded as e:
            set_status(str(e))
            return str(e)
        except HttpError as e:
            # Permanent for this change (task gone, bad input). Drop it, so
            # one bad change cannot hold the rest of the queue back forever.
            dropped = explain(e)
        with lock("state.lock"):
            queue = load_queue()
            cache = load_cache()
            if queue and queue[0].get("opid") == op.get("opid"):
                queue.pop(0)
            if op["op"] == "add" and server_id:
                remap(queue, cache, op["task"], server_id)
                remember_id(op["task"], server_id)
            if dropped:
                cache["error"] = dropped
            save_queue(queue)
            save_cache(cache, queue)


def flush():
    """Flush unless another process already is; that one picks up our change."""
    status = "ok"
    while True:
        with lock("flush.lock", blocking=False) as got:
            if not got:
                return status
            status = flush_locked()
        if status != "ok":
            return status
        with lock("state.lock"):
            if not load_queue():
                return status


def spawn_flush():
    """Send queued changes in the background so the popup never waits on the network."""
    if os.environ.get("OMARCHY_TASKS_NO_SPAWN") == "1":
        return
    subprocess.Popen([sys.executable, os.path.abspath(__file__), "flush"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def configured_status():
    if not load_client():
        return "setup"
    if not load_refresh_token():
        return "signedout"
    return None


def synced_within(seconds):
    cache = load_cache()
    try:
        then = datetime.strptime(cache.get("syncedAt", ""), "%Y-%m-%dT%H:%M:%S.000Z").replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    age = (datetime.now(timezone.utc) - then).total_seconds()
    return cache.get("status") == "ok" and 0 <= age < seconds and not load_queue()


def sync(stale=0):
    """Pull everything. With stale > 0, skip it if a sync finished that recently."""
    blocked = configured_status()
    if blocked:
        set_status(blocked)
        return {"ok": False, "status": blocked}
    with lock("flush.lock", timeout=90) as got:
        if not got:
            return {"ok": False, "status": "busy"}
        if stale > 0 and synced_within(stale):
            return {"ok": True, "status": "fresh"}
        status = flush_locked()
        if status != "ok":
            return {"ok": False, "status": status}
        try:
            lists = pull()
        except Offline:
            set_status("offline")
            return {"ok": False, "status": "offline"}
        except AuthNeeded as e:
            set_status(str(e))
            return {"ok": False, "status": str(e)}
        except HttpError as e:
            set_status("error", explain(e))
            return {"ok": False, "status": "error", "error": explain(e)}
        with lock("state.lock"):
            queue = load_queue()
            cache = empty_cache("ok")
            cache["lists"] = lists
            cache["syncedAt"] = now_stamp()
            save_cache(rebase(cache, queue), queue)
    flush()  # anything queued while we were pulling
    return {"ok": True, "status": "ok"}


# ---------------------------------------------------------------- local changes

def enqueue(op):
    # No sign-in check here: without one there are no lists in the cache, and
    # the keyring lookup would put a delay on every keystroke.
    idmap = load_idmap()
    if op.get("task") in idmap:
        op["task"] = idmap[op["task"]]
    op["opid"] = uuid.uuid4().hex
    op["at"] = now_stamp()
    with lock("state.lock"):
        cache = load_cache()
        lst = find_list(cache, op["list"])
        if lst is None:
            return {"ok": False, "error": "unknown list"}
        if op["op"] != "add" and find_task(lst, op["task"]) is None:
            return {"ok": False, "error": "unknown task"}
        if op["op"] == "update" and "status" in op["fields"] and op["fields"]["status"] is None:
            current = find_task(lst, op["task"])["status"]
            op["fields"]["status"] = "needsAction" if current == "completed" else "completed"
        queue = load_queue()
        apply_op(cache, op)
        queue.append(op)
        save_queue(queue)
        save_cache(cache, queue)
    spawn_flush()
    return {"ok": True, "task": op.get("task", "")}


def arg_id(value, what):
    v = clean_id(value)
    if not v:
        raise SystemExit(out({"ok": False, "error": "bad %s id" % what}, code=2))
    return v


def arg_title(value):
    title = clean_text(value, MAX_TITLE).strip()
    if not title:
        raise SystemExit(out({"ok": False, "error": "empty title"}, code=2))
    return title


def arg_due(value):
    if value in (None, "", "-"):
        return ""
    due = clean_date(value)
    if not due or len(value) != 10:
        raise SystemExit(out({"ok": False, "error": "due must be YYYY-MM-DD"}, code=2))
    return due


def clear_completed(list_id):
    with lock("state.lock"):
        lst = find_list(load_cache(), list_id)
        done = [t["id"] for t in lst["tasks"] if t["status"] == "completed"] if lst else []
    for tid in done:
        enqueue({"op": "delete", "list": list_id, "task": tid})
    return {"ok": True, "deleted": len(done)}


# ---------------------------------------------------------------- sign-in

def b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def auth(open_browser=True):
    import http.server as http_server  # not `import http.server`: that rebinds `http`, the request helper
    import urllib.parse

    client = load_client()
    if not client:
        set_status("setup")
        return {"ok": False, "status": "setup"}

    verifier = b64url(os.urandom(48))
    challenge = b64url(hashlib.sha256(verifier.encode()).digest())
    state = secrets.token_urlsafe(24)
    result = {}

    class Handler(http_server.BaseHTTPRequestHandler):
        def do_GET(self):
            params = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if params.get("state", [""])[0] != state:
                self.send_response(400)
                self.end_headers()
                return
            result["code"] = params.get("code", [""])[0]
            result["error"] = params.get("error", [""])[0]
            ok = bool(result["code"])
            page = ("<!doctype html><meta charset=utf-8><title>Omarchy Tasks</title>"
                    "<body style='font-family:sans-serif;padding:3em'><h2>%s</h2><p>%s</p>" % (
                        ("Signed in to Google Tasks", "You can close this tab and go back to Omarchy.") if ok
                        else ("Sign-in was cancelled", "Nothing was stored. Try again from the Tasks popup.")))
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(page.encode())

        def log_message(self, *args):
            pass

    server = http_server.HTTPServer(("127.0.0.1", 0), Handler)
    server.timeout = 1
    redirect = "http://127.0.0.1:%d" % server.server_address[1]
    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client["client_id"], "redirect_uri": redirect, "response_type": "code",
        "scope": SCOPE, "code_challenge": challenge, "code_challenge_method": "S256",
        "state": state, "access_type": "offline", "prompt": "consent",
    })
    sys.stderr.write("Opening your browser to sign in. If it does not open, visit:\n%s\n" % url)
    if open_browser:
        try:
            subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        except OSError:
            pass
    deadline = time.monotonic() + 300
    while "code" not in result and time.monotonic() < deadline:
        server.handle_request()
    server.server_close()

    if not result.get("code"):
        return {"ok": False, "status": "signedout", "error": result.get("error") or "timed out"}
    try:
        _, data = http("POST", TOKEN_URL, form={
            "code": result["code"], "client_id": client["client_id"], "client_secret": client["client_secret"],
            "redirect_uri": redirect, "grant_type": "authorization_code", "code_verifier": verifier,
        })
    except (Offline, HttpError) as e:
        return {"ok": False, "status": "signedout", "error": explain(e)}
    refresh = data.get("refresh_token") if isinstance(data, dict) else None
    if not isinstance(refresh, str) or not refresh:
        return {"ok": False, "status": "signedout", "error": "Google returned no refresh token"}
    where = store_refresh_token(refresh)
    if isinstance(data.get("access_token"), str):
        write_json(access_path(), {"token": data["access_token"],
                                   "expires": time.time() + int(data.get("expires_in", 3600))}, private=True)
    synced = sync()
    return {"ok": synced.get("ok", False), "status": synced.get("status"), "stored": where}


SETUP_HELP = """\
Omarchy Tasks talks to Google Tasks with your own Google Cloud OAuth client
(Google does not allow apps to share one). This takes about three minutes,
once:

  1. Open https://console.cloud.google.com/projectcreate and create a project
     (any name, e.g. "omarchy-tasks").
  2. Enable the Google Tasks API:
     https://console.cloud.google.com/apis/library/tasks.googleapis.com
  3. Configure the consent screen (Google Auth Platform > Branding/Audience):
     User type "External", add your own address as a test user.
     Then on Audience, press "Publish app" (In production). Otherwise Google
     signs you out every 7 days. You will see an "unverified app" warning when
     signing in; that is your own app, choose Advanced > Continue.
  4. Clients > Create client > Application type "Desktop app" > Create,
     then "Download JSON".
  5. Run:  omarchy-tasks setup ~/Downloads/client_secret_XXXX.json
"""


def setup(path):
    if not path:
        sys.stderr.write(SETUP_HELP)
        if not sys.stdin.isatty():
            return {"ok": False, "status": "setup"}
        path = input("\nPath to the downloaded client_secret JSON: ").strip()
    path = os.path.expanduser(path.strip("'\""))
    data = read_json(path, None)
    inner = (data or {}).get("installed") if isinstance(data, dict) else None
    if not isinstance(inner, dict) or not inner.get("client_id") or not inner.get("client_secret"):
        return {"ok": False, "error": "%s is not a Desktop app OAuth client JSON (needs an \"installed\" section)" % path}
    write_json(client_path(), {"installed": {"client_id": inner["client_id"],
                                             "client_secret": inner["client_secret"]}}, private=True)
    return auth()


# ---------------------------------------------------------------- CLI

def out(obj, code=0):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()
    return code


def main(argv):
    if not argv:
        sys.stderr.write(__doc__)
        return 2
    cmd, args = argv[0], argv[1:]
    try:
        if cmd == "sync":
            stale = int(args[1]) if len(args) == 2 and args[0] == "--stale" and args[1].isdigit() else 0
            return out(sync(stale))
        if cmd == "flush":
            return out({"status": flush()})
        if cmd == "auth":
            return out(auth())
        if cmd == "setup":
            return out(setup(args[0] if args else ""))
        if cmd == "logout":
            forget_tokens()
            set_status("signedout")
            return out({"ok": True})
        if cmd == "status":
            cache = load_cache()
            return out({"status": configured_status() or cache.get("status"), "pending": len(load_queue())})
        if cmd == "add" and len(args) in (2, 3):
            return out(enqueue({"op": "add", "list": arg_id(args[0], "list"), "task": "local-" + uuid.uuid4().hex[:16],
                                "title": arg_title(args[1]), "due": arg_due(args[2] if len(args) == 3 else "")}))
        if cmd == "toggle" and len(args) == 2:
            return out(enqueue({"op": "update", "list": arg_id(args[0], "list"), "task": arg_id(args[1], "task"),
                                "fields": {"status": None}}))
        if cmd == "edit" and len(args) in (3, 4):
            fields = {"title": arg_title(args[2])}
            if len(args) == 4:
                fields["due"] = arg_due(args[3])
            return out(enqueue({"op": "update", "list": arg_id(args[0], "list"), "task": arg_id(args[1], "task"),
                                "fields": fields}))
        if cmd == "delete" and len(args) == 2:
            return out(enqueue({"op": "delete", "list": arg_id(args[0], "list"), "task": arg_id(args[1], "task")}))
        if cmd == "clear" and len(args) == 1:
            return out(clear_completed(arg_id(args[0], "list")))
    except KeyboardInterrupt:
        return 130
    sys.stderr.write(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
