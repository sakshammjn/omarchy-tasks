"""Run with: python3 -m unittest discover -s tests"""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import tasks  # noqa: E402


class FakeGoogle:
    """Just enough of the Tasks API, in memory."""

    def __init__(self):
        self.lists = {"L1": {"title": "My Tasks", "tasks": []}, "L2": {"title": "Work", "tasks": []}}
        self.online = True
        self.calls = []
        self.next_id = 100

    def task(self, lst, **fields):
        t = {"id": "S%d" % self.next_id, "title": "", "status": "needsAction",
             "position": "%020d" % self.next_id}
        self.next_id += 1
        t.update(fields)
        self.lists[lst]["tasks"].append(t)
        return t

    def http(self, method, url, body=None, form=None, token=None):
        if not self.online:
            raise tasks.Offline("no network")
        if url == tasks.TOKEN_URL:
            if form and form.get("grant_type") == "authorization_code":
                self.token_form = dict(form)
                return 200, {"access_token": "AT", "refresh_token": "NEW-RT", "expires_in": 3600}
            return 200, {"access_token": "AT", "expires_in": 3600}
        path = url[len(tasks.API):]
        self.calls.append((method, path.split("?")[0], body))
        parts = path.split("?")[0].strip("/").split("/")
        if parts[:3] == ["users", "@me", "lists"]:
            return 200, {"items": [{"id": k, "title": v["title"]} for k, v in self.lists.items()]}
        lst = self.lists.get(parts[1])
        if lst is None:
            raise tasks.HttpError(404, "{}")
        if len(parts) == 3 and method == "GET":
            return 200, {"items": lst["tasks"]}
        if len(parts) == 3 and method == "POST":
            t = self.task(parts[1], **body)
            t["position"] = "0" * 20  # Google puts new tasks first
            return 200, t
        found = [t for t in lst["tasks"] if t["id"] == parts[3]]
        if not found:
            raise tasks.HttpError(404, json.dumps({"error": {"status": "NOT_FOUND"}}))
        if method == "PATCH":
            found[0].update({k: v for k, v in body.items() if v is not None})
            if body.get("completed", 1) is None:
                found[0].pop("completed", None)
            return 200, found[0]
        if method == "DELETE":
            lst["tasks"].remove(found[0])
            return 204, None
        raise AssertionError("unexpected " + method + " " + path)


class Base(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        os.environ["OMARCHY_TASKS_HOME"] = self.home
        os.environ["OMARCHY_TASKS_NO_KEYRING"] = "1"
        os.environ["OMARCHY_TASKS_NO_SPAWN"] = "1"
        self.google = FakeGoogle()
        self._http = tasks.http
        tasks.http = self.google.http
        tasks.write_json(tasks.client_path(), {"installed": {"client_id": "cid", "client_secret": "cs"}}, private=True)
        tasks.store_refresh_token("RT")

    def tearDown(self):
        tasks.http = self._http
        shutil.rmtree(self.home)

    def cache(self):
        return tasks.load_cache()

    def titles(self, list_id="L1"):
        return [t["title"] for t in tasks.find_list(self.cache(), list_id)["tasks"]]


class Setup(Base):
    def test_not_configured(self):
        os.remove(tasks.client_path())
        self.assertEqual(tasks.sync()["status"], "setup")
        self.assertEqual(self.cache()["status"], "setup")

    def test_signed_out(self):
        tasks.forget_tokens()
        self.assertEqual(tasks.sync()["status"], "signedout")

    def test_tokens_are_private(self):
        mode = os.stat(tasks.refresh_file_path()).st_mode & 0o777
        self.assertEqual(mode, 0o600)
        self.assertEqual(os.stat(tasks.client_path()).st_mode & 0o777, 0o600)

    def test_setup_rejects_wrong_json(self):
        bad = os.path.join(self.home, "bad.json")
        with open(bad, "w") as f:
            json.dump({"web": {"client_id": "x"}}, f)
        self.assertFalse(tasks.setup(bad)["ok"])


class Sync(Base):
    def test_pull(self):
        self.google.task("L1", title="Milk", due="2026-12-24T00:00:00.000Z")
        self.google.task("L1", title="Done", status="completed", completed="2026-12-01T10:00:00.000Z")
        self.assertTrue(tasks.sync()["ok"])
        c = self.cache()
        self.assertEqual(c["status"], "ok")
        self.assertEqual([l["title"] for l in c["lists"]], ["My Tasks", "Work"])
        milk = c["lists"][0]["tasks"][0]
        self.assertEqual(milk["due"], "2026-12-24")
        self.assertEqual(c["lists"][0]["tasks"][1]["status"], "completed")

    def test_add_toggle_edit_delete_reach_google(self):
        tasks.sync()
        res = tasks.enqueue({"op": "add", "list": "L1", "task": "local-abc", "title": "Bread", "due": "2026-12-20"})
        self.assertTrue(res["ok"])
        self.assertEqual(self.titles(), ["Bread"])
        self.assertTrue(tasks.find_list(self.cache(), "L1")["tasks"][0]["local"])
        tasks.flush()
        server = self.google.lists["L1"]["tasks"][0]
        self.assertEqual(server["title"], "Bread")
        self.assertEqual(server["due"], "2026-12-20T00:00:00.000Z")
        cached = tasks.find_list(self.cache(), "L1")["tasks"][0]
        self.assertEqual(cached["id"], server["id"])
        self.assertFalse(cached["local"])

        # The popup may still hold the local id; it is translated.
        tasks.enqueue({"op": "update", "list": "L1", "task": "local-abc", "fields": {"status": None}})
        tasks.flush()
        self.assertEqual(server["status"], "completed")
        tasks.enqueue({"op": "update", "list": "L1", "task": server["id"], "fields": {"status": None}})
        tasks.flush()
        self.assertEqual(server["status"], "needsAction")
        self.assertNotIn("completed", server)

        tasks.enqueue({"op": "update", "list": "L1", "task": server["id"], "fields": {"title": "Rye bread", "due": ""}})
        tasks.flush()
        self.assertEqual(server["title"], "Rye bread")
        self.assertIsNone(self.google.calls[-1][2]["due"])

        tasks.enqueue({"op": "delete", "list": "L1", "task": server["id"]})
        tasks.flush()
        self.assertEqual(self.google.lists["L1"]["tasks"], [])
        self.assertEqual(self.titles(), [])
        self.assertEqual(self.cache()["pending"], 0)

    def test_offline_queue_survives_and_replays(self):
        existing = self.google.task("L1", title="Old")
        tasks.sync()
        self.google.online = False
        tasks.enqueue({"op": "add", "list": "L1", "task": "local-1", "title": "A"})
        tasks.enqueue({"op": "update", "list": "L1", "task": "local-1", "fields": {"title": "A2"}})
        tasks.enqueue({"op": "update", "list": "L1", "task": existing["id"], "fields": {"status": None}})
        self.assertEqual(tasks.flush(), "offline")
        self.assertEqual(tasks.sync()["status"], "offline")
        c = self.cache()
        self.assertEqual(c["status"], "offline")
        self.assertEqual(c["pending"], 3)
        self.assertEqual(self.titles(), ["A2", "Old"])

        # Meanwhile someone adds a task on their phone.
        self.google.online = True
        self.google.task("L1", title="From phone")
        self.assertTrue(tasks.sync()["ok"])
        c = self.cache()
        self.assertEqual(c["pending"], 0)
        self.assertEqual(sorted(self.titles()), ["A2", "From phone", "Old"])
        self.assertEqual(existing["status"], "completed")
        self.assertEqual(len([t for t in self.google.lists["L1"]["tasks"] if t["title"] == "A2"]), 1)

    def test_rebase_keeps_unsent_changes_over_fresh_data(self):
        t = self.google.task("L1", title="Old")
        tasks.sync()
        self.google.online = False
        tasks.enqueue({"op": "update", "list": "L1", "task": t["id"], "fields": {"title": "New"}})
        tasks.flush()
        fresh = tasks.empty_cache("ok")
        fresh["lists"] = [{"id": "L1", "title": "My Tasks", "tasks": [tasks.clean_task(t)]}]
        tasks.rebase(fresh, tasks.load_queue())
        self.assertEqual(fresh["lists"][0]["tasks"][0]["title"], "New")

    def test_change_to_a_task_deleted_elsewhere_is_dropped(self):
        t = self.google.task("L1", title="Gone soon")
        tasks.sync()
        self.google.lists["L1"]["tasks"].clear()
        tasks.enqueue({"op": "update", "list": "L1", "task": t["id"], "fields": {"status": None}})
        tasks.enqueue({"op": "add", "list": "L1", "task": "local-2", "title": "After"})
        self.assertEqual(tasks.flush(), "ok")
        self.assertEqual(tasks.load_queue(), [])
        self.assertEqual([x["title"] for x in self.google.lists["L1"]["tasks"]], ["After"])

    def test_clear_completed(self):
        self.google.task("L1", title="Open")
        self.google.task("L1", title="D1", status="completed", completed="2026-12-01T00:00:00.000Z")
        self.google.task("L1", title="D2", status="completed", completed="2026-12-02T00:00:00.000Z")
        tasks.sync()
        self.assertEqual(tasks.clear_completed("L1")["deleted"], 2)
        tasks.flush()
        self.assertEqual([t["title"] for t in self.google.lists["L1"]["tasks"]], ["Open"])

    def test_unknown_list_or_task(self):
        tasks.sync()
        self.assertFalse(tasks.enqueue({"op": "add", "list": "nope", "task": "local-x", "title": "x"})["ok"])
        self.assertFalse(tasks.enqueue({"op": "delete", "list": "L1", "task": "nope"})["ok"])
        self.assertEqual(tasks.load_queue(), [])

    def test_stale_skips_recent_sync(self):
        tasks.sync()
        before = len(self.google.calls)
        self.assertEqual(tasks.sync(stale=300)["status"], "fresh")
        self.assertEqual(len(self.google.calls), before)
        self.assertEqual(tasks.sync()["status"], "ok")
        self.assertGreater(len(self.google.calls), before)

    def test_api_disabled_is_reported(self):
        def disabled(*a, **k):
            raise tasks.HttpError(403, json.dumps({"error": {"status": "PERMISSION_DENIED",
                                                             "details": [{"reason": "SERVICE_DISABLED"}]}}))
        orig, self.google.http = self.google.http, disabled
        tasks.http = lambda m, url, **k: orig(m, url, **k) if url == tasks.TOKEN_URL else disabled()
        self.assertEqual(tasks.sync()["error"], "api-disabled")
        self.assertEqual(self.cache()["error"], "api-disabled")

    def test_revoked_refresh_token_asks_to_sign_in_again(self):
        def revoked(method, url, **k):
            raise tasks.HttpError(400, '{"error":"invalid_grant"}')
        tasks.http = revoked
        self.assertEqual(tasks.sync()["status"], "reauth")
        self.assertEqual(self.cache()["status"], "reauth")


class SignIn(Base):
    def test_browser_round_trip_stores_refresh_token_and_syncs(self):
        # A fake browser: instead of opening the consent page, it reads the
        # redirect and state from the URL and calls back like Google would.
        import threading
        import urllib.parse
        import urllib.request

        tasks.forget_tokens()
        seen = {}

        class FakeBrowser:
            def __init__(self, argv, **kwargs):
                q = urllib.parse.parse_qs(urllib.parse.urlparse(argv[1]).query)
                seen.update({k: v[0] for k, v in q.items()})
                back = "%s/?code=CODE&state=%s" % (q["redirect_uri"][0], q["state"][0])
                threading.Thread(target=lambda: urllib.request.urlopen(back, timeout=5).read()).start()

        orig = tasks.subprocess.Popen
        tasks.subprocess.Popen = FakeBrowser
        try:
            result = tasks.auth()
        finally:
            tasks.subprocess.Popen = orig
        self.assertTrue(result["ok"], result)
        self.assertEqual(tasks.load_refresh_token(), "NEW-RT")
        self.assertEqual(seen["scope"], tasks.SCOPE)
        self.assertEqual(seen["code_challenge_method"], "S256")
        self.assertTrue(seen["redirect_uri"].startswith("http://127.0.0.1:"))
        self.assertEqual(self.google.token_form["code"], "CODE")
        self.assertIn("code_verifier", self.google.token_form)
        self.assertEqual(self.cache()["status"], "ok")

    def test_wrong_state_is_ignored(self):
        import threading
        import urllib.error
        import urllib.parse
        import urllib.request

        tasks.forget_tokens()
        statuses = []

        class ForgedThenReal:
            def __init__(self, argv, **kwargs):
                q = urllib.parse.parse_qs(urllib.parse.urlparse(argv[1]).query)
                base = q["redirect_uri"][0]

                def go():
                    try:
                        urllib.request.urlopen(base + "/?code=EVIL&state=wrong", timeout=5)
                    except urllib.error.HTTPError as e:
                        statuses.append(e.code)
                    urllib.request.urlopen(base + "/?code=CODE&state=" + q["state"][0], timeout=5).read()
                threading.Thread(target=go).start()

        orig = tasks.subprocess.Popen
        tasks.subprocess.Popen = ForgedThenReal
        try:
            self.assertTrue(tasks.auth()["ok"])
        finally:
            tasks.subprocess.Popen = orig
        self.assertEqual(statuses, [400])
        self.assertEqual(self.google.token_form["code"], "CODE")


class Validation(unittest.TestCase):
    def test_clean_task_bounds_and_types(self):
        t = tasks.clean_task({"id": "abc_-1", "title": "x" * 5000, "notes": 7, "status": "weird",
                              "due": "2026-13-45T00:00:00.000Z", "completed": "yesterday",
                              "parent": "../etc", "position": "<b>"})
        self.assertEqual(len(t["title"]), tasks.MAX_TITLE)
        self.assertEqual(t["notes"], "")
        self.assertEqual(t["status"], "needsAction")
        self.assertEqual(t["due"], "")
        self.assertEqual(t["completed"], "")
        self.assertEqual(t["parent"], "")
        self.assertEqual(t["position"], "")

    def test_bad_ids_and_deleted_are_dropped(self):
        self.assertIsNone(tasks.clean_task({"id": "a/b"}))
        self.assertIsNone(tasks.clean_task({"id": ""}))
        self.assertIsNone(tasks.clean_task({"id": "ok", "deleted": True}))
        self.assertIsNone(tasks.clean_task("nope"))
        self.assertIsNone(tasks.clean_list({"id": "?x"}))

    def test_markup_shaped_titles_are_kept_as_plain_data(self):
        # The popup renders titles with Text.PlainText; the backend must not
        # alter or interpret them, only strip control characters.
        title = '<img src="https://example.invalid/tracker"> <b>hi</b>\x00\x1b'
        t = tasks.clean_task({"id": "a", "title": title})
        self.assertEqual(t["title"], '<img src="https://example.invalid/tracker"> <b>hi</b>')

    def test_trim_completed(self):
        many = [{"status": "completed", "completed": "2026-01-%02dT00:00:00.000Z" % (i % 28 + 1)} for i in range(150)]
        many.append({"status": "needsAction", "completed": ""})
        kept = tasks.trim_completed(many)
        self.assertEqual(len(kept), tasks.MAX_COMPLETED_PER_LIST + 1)
        self.assertIn(many[-1], kept)


class Cli(unittest.TestCase):
    def test_bad_arguments_exit_nonzero_with_json(self):
        import subprocess
        script = os.path.join(os.path.dirname(__file__), "..", "tasks.py")
        env = dict(os.environ, OMARCHY_TASKS_HOME=tempfile.mkdtemp(), OMARCHY_TASKS_NO_KEYRING="1")
        r = subprocess.run([sys.executable, script, "add", "L1", "x", "next week"], capture_output=True, env=env)
        self.assertEqual(r.returncode, 2)
        self.assertFalse(json.loads(r.stdout)["ok"])
        r = subprocess.run([sys.executable, script, "delete", "L1", "$(rm -rf ~)"], capture_output=True, env=env)
        self.assertEqual(r.returncode, 2)
        shutil.rmtree(env["OMARCHY_TASKS_HOME"])


if __name__ == "__main__":
    unittest.main()
