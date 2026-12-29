import tempfile
import unittest
from pathlib import Path
from migrate import build_plan, Journal, apply_plan, pages

def t(task_id, **fields):
    return {"id": task_id, "title": "Task " + task_id, "status": "needsAction", **fields}

def source(*lists):
    return {"lists": [{"list": {"id": str(i), "title": f"List {i}"}, "tasks": tasks}
                      for i, tasks in enumerate(lists)]}

class FakeTodoist:
    def __init__(self):
        self.calls = []
        self.results = {}
        self.fail_once = False
    def command(self, cmd):
        self.calls.append(cmd)
        result = self.results.setdefault(cmd["uuid"], str(len(self.results) + 1))
        if self.fail_once:
            self.fail_once = False
            raise RuntimeError("Lost response after server success")
        return result if "temp_id" in cmd else True

class Tests(unittest.TestCase):
    def test_mapping(self):
        plan = build_plan(source([t("child", parent="parent"), t("parent", due="2027-01-02T00:00:00.000Z", notes="hello"),
                                  t("old", status="completed")]), "Test", False)
        tasks = plan["projects"][0]["sections"][0]["tasks"]
        self.assertEqual([x["id"] for x in tasks], ["parent", "child"])
        self.assertEqual(tasks[0]["args"]["due"]["date"], "2027-01-02")
        self.assertEqual(tasks[0]["args"]["description"], "hello")
        self.assertEqual(tasks[1]["parent"], "parent")
    def test_limits(self):
        plan = build_plan(source([t(str(i)) for i in range(301)], *([[]] * 21)), "Test", False)
        self.assertTrue(all(p["active"] <= 300 and len(p["sections"]) <= 20 for p in plan["projects"]))
        self.assertEqual(sum(p["active"] for p in plan["projects"]), 301)
        self.assertEqual(len(plan["projects"]), 3)
    def test_completed_and_parent(self):
        plan = build_plan(source([t("p", status="completed", completed="2026-12-01T10:00:00Z"),
                                  t("c", parent="p")]), "Test", True)
        tasks = plan["projects"][0]["sections"][0]["tasks"]
        self.assertTrue(tasks[0]["completed"])
        self.assertIsNone(tasks[1]["parent"])
        self.assertIn("2026-12-01", tasks[0]["args"]["description"])
    def test_resume_and_account_binding(self):
        plan = build_plan(source([t("p"), t("c", parent="p"), t("done", status="completed")]), "Test", True)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "state.json"
            api = FakeTodoist()
            api.fail_once = True
            with self.assertRaises(RuntimeError):
                apply_plan(plan, Journal(path, plan, "123"), api)
            self.assertEqual(apply_plan(plan, Journal(path, plan, "123"), api), 3)
            self.assertEqual(api.calls[0]["uuid"], api.calls[1]["uuid"])
            n = len(api.calls)
            self.assertEqual(apply_plan(plan, Journal(path, plan, "123"), api), 3)
            self.assertEqual(len(api.calls), n)
            self.assertEqual(sum(c["type"] == "item_close" for c in api.calls), 1)
            with self.assertRaises(RuntimeError):
                Journal(path, plan, "different")
    def test_pagination(self):
        seen = []
        class Request:
            def __init__(self, token):
                self.token = token
            def execute(self, **kwargs):
                return {"items": [2]} if self.token else {"items": [1], "nextPageToken": "next"}
        def method(**kwargs):
            seen.append(kwargs)
            return Request(kwargs.get("pageToken"))
        self.assertEqual(list(pages(method, maxResults=100)), [1,2])
        self.assertEqual(seen[1]["pageToken"], "next")
    def test_long_title(self):
        p = build_plan(source([t("x", title="x"*600)]), "Test", False)
        args = p["projects"][0]["sections"][0]["tasks"][0]["args"]
        self.assertEqual(len(args["content"]), 500)
        self.assertIn("x"*600, args["description"])

if __name__ == "__main__":
    unittest.main()
