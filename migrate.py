#!/usr/bin/env python3
"""One-time, read-only Google Tasks -> new Todoist personal project(s)."""
import argparse
import csv
import datetime as dt
import getpass
import fcntl
import hashlib
import json
import os
import sys
import time
import uuid
from pathlib import Path

SCOPE = "https://www.googleapis.com/auth/tasks.readonly"
API = "https://api.todoist.com/api/v1/sync"
MAX_TASKS = 300
MAX_SECTIONS = 20
MAX_PROJECTS = 5  # conservative Beginner plan limit


def now():
    return dt.datetime.now(dt.timezone.utc)


def save_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        json.dump(value, out, ensure_ascii=False, indent=2)
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, path)


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def google_service(credentials, token):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    creds = Credentials.from_authorized_user_file(str(token), [SCOPE]) if token.exists() else None
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            creds = InstalledAppFlow.from_client_secrets_file(
                str(credentials), [SCOPE]
            ).run_local_server(port=0)
        save_json(token, json.loads(creds.to_json()))
    return build("tasks", "v1", credentials=creds, cache_discovery=False)


def pages(method, **kwargs):
    token = None
    while True:
        result = method(**kwargs, **({"pageToken": token} if token else {})).execute(num_retries=4)
        yield from result.get("items", [])
        token = result.get("nextPageToken")
        if not token:
            return


def snapshot(service):
    lists = []
    for item in pages(service.tasklists().list, maxResults=100):
        tasks = list(pages(service.tasks().list, tasklist=item["id"], maxResults=100,
                           showCompleted=True, showHidden=True, showDeleted=False,
                           showAssigned=True))
        lists.append({"list": item, "tasks": [t for t in tasks if not t.get("deleted")]})
    return {"captured_at": now().isoformat(), "lists": lists}


def archive_csv(path, source):
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(["list", "list_id", "task_id", "parent_id", "title", "notes",
                         "due", "status", "completed", "deadline_json", "links_json"])
        for group in source["lists"]:
            lst = group["list"]
            for t in group["tasks"]:
                writer.writerow([lst["title"], lst["id"], t["id"], t.get("parent", ""),
                                 t.get("title", ""), t.get("notes", ""), t.get("due", ""),
                                 t.get("status", ""), t.get("completed", ""),
                                 json.dumps(t.get("deadline")), json.dumps(t.get("links", []))])


def task_payload(t):
    title = t.get("title") or "(Untitled task)"
    notes = t.get("notes", "")
    extras = []
    if t.get("completed"):
        extras.append("Original Google completion: " + t["completed"])
    if t.get("deadline"):
        extras.append("Google deadline: " + json.dumps(t["deadline"], ensure_ascii=False))
    for link in t.get("links", []):
        if link.get("link"):
            extras.append(f"Google link: {link['link']}")
    if t.get("assignmentInfo"):
        extras.append("Originally assigned via Google; assignment not transferred.")
    if len(title) > 500:
        extras.insert(0, "Full original title: " + title)
        title = title[:499] + "…"
    description = "\n\n".join(filter(None, [notes, "\n".join(extras)]))
    if len(description) > 16383:
        description = description[:16300] + "\n[Full text preserved in Google Tasks backup.]"
    args = {"content": title, "auto_reminder": False, "auto_parse_labels": False}
    if description:
        args["description"] = description
    if t.get("due"):
        # Google returns calendar dates with a UTC suffix. Never timezone-shift.
        args["due"] = {"date": dt.date.fromisoformat(t["due"][:10]).isoformat()}
    return args


def is_done(t):
    return t.get("status") == "completed"


def active_groups(tasks):
    """Preserve task trees; fall back to roots if source parent is unavailable."""
    active = {t["id"]: t for t in tasks if not is_done(t)}
    children = {}
    for t in active.values():
        parent = t.get("parent")
        children.setdefault(parent if parent in active else None, []).append(t)
    for siblings in children.values():
        siblings.sort(key=lambda t: (t.get("position", ""), t["id"]))
    seen = set()

    def tree(t):
        if t["id"] in seen:
            raise ValueError("Cyclic or duplicated Google task hierarchy")
        seen.add(t["id"])
        yield t
        for child in children.get(t["id"], []):
            yield from tree(child)

    groups = [list(tree(t)) for t in children.get(None, [])]
    if len(seen) != len(active):
        raise ValueError("Unresolved cyclic Google Tasks hierarchy")
    return groups


def build_plan(source, title, include_completed):
    """Pack sections into up to five personal projects, never split active trees."""
    if not title.strip() or len(title) > 115:
        raise ValueError("Choose a project name of 1–115 characters.")
    projects = []
    current = None

    def new_project():
        nonlocal current
        current = {"name": title if not projects else f"{title} ({len(projects)+1})",
                   "sections": [], "active": 0}
        projects.append(current)

    def section_for(lst, needed, previous):
        nonlocal current
        if current is None or current["active"] + needed > MAX_TASKS or (
            previous is not None and previous not in current["sections"] and
            len(current["sections"]) >= MAX_SECTIONS
        ):
            new_project()
        if previous is not None and any(s is previous for s in current["sections"]):
            return previous
        if len(current["sections"]) >= MAX_SECTIONS:
            new_project()
        section = {"name": lst.get("title") or "(Untitled list)", "list_id": lst["id"], "tasks": []}
        current["sections"].append(section)
        return section

    for group in source["lists"]:
        lst, tasks = group["list"], group["tasks"]
        previous = None
        for tree in active_groups(tasks):
            if len(tree) > MAX_TASKS:
                raise ValueError("One active task tree exceeds Todoist's 300-task limit.")
            previous = section_for(lst, len(tree), previous)
            ids = {t["id"] for t in tree}
            for t in tree:
                previous["tasks"].append({"id": t["id"], "parent": t.get("parent") if t.get("parent") in ids else None,
                                          "completed": False, "args": task_payload(t)})
            current["active"] += len(tree)
        if include_completed:
            for t in sorted((t for t in tasks if is_done(t)), key=lambda t: t.get("completed", "")):
                # Close immediately, before adding active tasks. Flatten history
                # to prevent closing one parent from completing live children.
                if previous is None:
                    previous = section_for(lst, 1, previous)
                previous["tasks"].insert(0, {"id": t["id"], "parent": None,
                                             "completed": True, "args": task_payload(t)})
        if previous is None:
            section_for(lst, 0, None)
    if len(projects) > MAX_PROJECTS:
        raise ValueError(f"Need {len(projects)} projects, above the 5-project free-plan limit. "
                         "The complete source backup is saved; split the migration or use Pro.")
    return {"version": 1, "id": str(uuid.uuid4()), "include_completed": include_completed,
            "created_at": now().isoformat(), "projects": projects}


class Todoist:
    def __init__(self, token):
        import requests
        self.session = requests.Session()
        self.session.headers["Authorization"] = "Bearer " + token

    def sync(self, payload):
        # Sync commands have stable UUIDs. Retry only transient errors.
        import requests
        for attempt in range(5):
            try:
                response = self.session.post(API, data=payload, timeout=(10, 60))
                if response.status_code not in (429, 500, 502, 503, 504):
                    if not response.ok:
                        raise RuntimeError(f"Todoist HTTP {response.status_code}: {response.text[:500]}")
                    return response.json()
                retry = response.headers.get("Retry-After", "")
                delay = min(60, int(retry)) if retry.isdigit() else 2 ** attempt
            except (requests.ConnectionError, requests.Timeout):
                delay = 2 ** attempt
            if attempt < 4:
                time.sleep(delay)
        raise RuntimeError("Todoist transient failure; keep migration state and retry.")

    def account(self):
        result = self.sync({"sync_token": "*", "resource_types": json.dumps(["user", "projects"])})
        return str(result["user"]["id"]), result.get("projects", [])

    def command(self, command):
        result = self.sync({"commands": json.dumps([command])})
        status = result.get("sync_status", {}).get(command["uuid"])
        if status != "ok":
            raise RuntimeError(f"Todoist rejected {command['type']}: {status}")
        if "temp_id" in command:
            mapped = result.get("temp_id_mapping", {}).get(command["temp_id"])
            if not mapped:
                raise RuntimeError("No Todoist resource ID returned; retry without deleting state.")
            return str(mapped)
        return True


class Journal:
    def __init__(self, path, plan, account):
        self.path = path
        digest = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
        self.state = load_json(path) if path.exists() else {
            "plan_id": plan["id"], "plan_sha256": digest, "account": account, "commands": {}}
        if (self.state["plan_id"] != plan["id"] or self.state["account"] != account
                or self.state["plan_sha256"] != digest):
            raise RuntimeError("Migration state belongs to a different plan or Todoist account.")

    def run(self, client, key, kind, args, create=True):
        records = self.state["commands"]
        if key not in records:
            command = {"type": kind, "uuid": str(uuid.uuid4()), "args": args}
            if create:
                command["temp_id"] = str(uuid.uuid4())
            records[key] = {"command": command, "started": now().isoformat()}
            save_json(self.path, self.state)
        record = records[key]
        if record["command"]["type"] != kind or record["command"]["args"] != args:
            raise RuntimeError("Plan was changed after execution started; stop.")
        if "result" not in record:
            age = now() - dt.datetime.fromisoformat(record["started"])
            if age >= dt.timedelta(days=13):
                raise RuntimeError("Unresolved request older than 13 days; manual reconciliation required.")
            record["result"] = client.command(record["command"])
            save_json(self.path, self.state)
        return record["result"]


def apply_plan(plan, journal, client):
    count = 0
    for pi, project in enumerate(plan["projects"]):
        pk = f"project:{pi}"
        pid = journal.run(client, pk, "project_add", {"name": project["name"]})
        for si, section in enumerate(project["sections"]):
            sk = f"{pk}:section:{si}"
            sid = journal.run(client, sk, "section_add", {"name": section["name"], "project_id": pid})
            ids = {}
            for task in section["tasks"]:
                tk = f"{sk}:task:{task['id']}"
                args = {**task["args"], "project_id": pid, "section_id": sid}
                if task["parent"]:
                    args["parent_id"] = ids[task["parent"]]
                task_id = journal.run(client, tk, "item_add", args)
                ids[task["id"]] = task_id
                if task["completed"]:
                    journal.run(client, tk + ":close", "item_close", {"id": task_id}, create=False)
                count += 1
        print(f"Processed {project['name']}: {count} tasks total", flush=True)
    return count


def show_plan(plan):
    for p in plan["projects"]:
        completed = sum(t["completed"] for s in p["sections"] for t in s["tasks"])
        print(f"{p['name']}: {len(p['sections'])} lists/sections, {p['active']} active, {completed} completed")
        for s in p["sections"]:
            print(f"  {s['name']}: {len(s['tasks'])} tasks")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("migration-data"))
    sub = parser.add_subparsers(dest="mode", required=True)
    p = sub.add_parser("plan", help="Read Google Tasks and create a backup and dry-run plan.")
    p.add_argument("--credentials", type=Path, default=Path("credentials.json"))
    p.add_argument("--token-file", type=Path, default=Path("token.json"))
    p.add_argument("--project-name", default="Imported Google Tasks")
    p.add_argument("--include-completed", action="store_true")
    a = sub.add_parser("apply", help="Apply or resume the frozen migration plan.")
    a.add_argument("--yes", action="store_true", help="Skip interactive confirmation.")
    args = parser.parse_args()
    folder = args.data_dir
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = (folder / ".lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise RuntimeError("Another migration process is already running.")
    plan_path = folder / "plan.json"
    state_path = folder / "state.json"
    if args.mode == "plan":
        if plan_path.exists() or state_path.exists():
            raise RuntimeError("Plan already exists. To resume, run apply. Never overwrite a migration journal.")
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        source = snapshot(google_service(args.credentials, args.token_file))
        save_json(folder / "google-tasks-backup.json", source)
        archive_csv(folder / "google-tasks-backup.csv", source)
        plan = build_plan(source, args.project_name, args.include_completed)
        save_json(plan_path, plan)
        show_plan(plan)
        total_done = sum(is_done(t) for g in source["lists"] for t in g["tasks"])
        print(f"Original completed tasks backed up: {total_done}. No Todoist changes made.")
        return

    plan = load_json(plan_path)
    show_plan(plan)
    if not plan["projects"]:
        print("Nothing to migrate.")
        return
    if not args.yes and input("Create these tasks in Todoist? Type IMPORT: ").strip() != "IMPORT":
        print("Cancelled without changes.")
        return
    token = os.environ.get("TODOIST_API_TOKEN") or getpass.getpass("Todoist API token: ").strip()
    client = Todoist(token)
    account, projects = client.account()
    journal = Journal(state_path, plan, account)
    if not state_path.exists():
        names = {p["name"] for p in projects if not p.get("is_deleted")}
        conflicts = names & {p["name"] for p in plan["projects"]}
        if conflicts:
            raise RuntimeError("Destination project name(s) already exist: " + ", ".join(sorted(conflicts)))
        personal = [p for p in projects if not p.get("is_deleted") and not p.get("is_archived")
                    and not p.get("inbox_project") and not p.get("workspace_id")]
        if len(personal) + len(plan["projects"]) > MAX_PROJECTS:
            raise RuntimeError("Not enough free personal project slots. Free up slots first.")
    count = apply_plan(plan, journal, client)
    print(f"Migration complete: {count} tasks processed. Keep the backup and state files.")


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as error:
        print(f"Stopped: {error}", file=sys.stderr)
        sys.exit(1)
