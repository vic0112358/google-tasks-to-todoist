# Google Tasks → Todoist (one-time migration)

This local Python utility copies Google Tasks to new Todoist personal projects.
It never updates or deletes Google Tasks and does not run on a schedule.
It does not require Zapier or Make.

## 1. Set up Python

Requires Python 3.12 and uv. On macOS, if uv is not already available:
```sh
brew install uv
```

Unzip this project, open Terminal in the extracted folder and run:
```sh
uv python install 3.12
uv sync
```
Dependencies are installed in the local .venv; uv generates a lockfile on first
successful resolution.

## 2. Authorize Google Tasks (read-only)

1. Open https://console.cloud.google.com/ and choose or create a project.
2. Enable the Google Tasks API:
   https://console.cloud.google.com/apis/library/tasks.googleapis.com
3. In Google Auth Platform, configure Branding and Audience. For a personal
   account, choose External and add your own Google email as a test user
   if the application is still in Testing.
4. Under Clients, create an OAuth client ID with the Desktop app type.
5. Download the client JSON into this folder as credentials.json.
6. On first run the script opens your browser for Google authorization.
   Verify the Google account and approve only read-only Tasks access.

Official guide: https://developers.google.com/workspace/tasks/quickstart/python

Never post credentials.json or token.json to a chat or commit them to Git.

## 3. Dry-run and review the backup

```sh
uv run python migrate.py plan
```

Default: migrate all open tasks and retain all accessible completed tasks
in the JSON and CSV backups. If you want every accessible completed task
copied into Todoist as well, use this command **instead** on the first run:

```sh
uv run python migrate.py plan --include-completed
```

The program creates migration-data/ with google-tasks-backup.json (raw API
snapshot), google-tasks-backup.csv (convenient human-readable export),
and plan.json (the exact data to import). The plan prints counts per section.
No Todoist token or write occurs at this stage.

If you need a different destination name, add --project-name "My Tasks".
Do not edit a plan after applying; its checksum is stored in the journal.
To preview another independent migration without replacing this one, use
--data-dir other-migration **before** the plan/apply subcommand. Do not apply
multiple overlapping plans, since each creates new projects.

## 4. Authorize Todoist and apply

In the Todoist web app, open Settings → Integrations → Developer and copy
your API token. It grants access to your account, so treat it as a password.

```sh
uv run python migrate.py apply
```

Review the counts, type IMPORT and paste the token at the hidden prompt.
Alternatively you can set TODOIST_API_TOKEN in your local environment.

The script creates a new personal project named Imported Google Tasks
(and additional numbered projects only if required). Each source list is
represented by a section. It preflights free-plan project slots, and splits
large inputs across projects with no more than 300 active tasks or 20
sections per project. One active subtask tree cannot be split. The tool
conservatively enforces the free plan's five personal project limit, even
if you have a paid Todoist plan.

Keep migration-data/state.json. If an interruption occurs, repeat the same
apply command using the same Todoist account and unchanged plan. Successful
commands are skipped locally. Uncertain commands use the same Sync API UUID
to avoid duplicate writes; the server guarantees deduplication for at least
14 days. Unresolved commands older than 13 days are blocked for manual review.
Do not delete the journal or start a fresh plan to recover from an interruption.
Do not edit, move, or complete items in the new destination project until
the import finishes. An independent copy of this project has its own state.

## What is preserved

- List names, active task titles, notes, due calendar dates (no timezone shift),
  active parent/subtask structure and sibling order within the source list.
- Completed/hidden tasks from the Google API in the raw and CSV backups.
  With --include-completed, completed tasks are created and immediately closed
  as top-level tasks; their original completion timestamp is recorded in
  descriptions, but Todoist's actual completion timestamp is the import time.
- Google links returned by the API are added to descriptions. Google deadline
  metadata is retained in descriptions, not applied as a Todoist Pro deadline.
- Assigned tasks returned by Google are copied as private personal tasks;
  sharing, assignments, comments and external attachments are not reproduced.
- Todoist limits titles to 500 characters; longer titles are retained in
  descriptions, and exceptionally long descriptions are shortened in Todoist
  while the raw backup preserves them.

Important: The Google Tasks API does not expose recurrence patterns or scheduled
times/reminders. Recreate these manually. In particular, check your daily
routines and reminders in Google Tasks before retiring the original app.
When a parent isn't present among active tasks, an active child is imported
as a root. Completed hierarchies are flattened to avoid inadvertently
closing an active descendant. Deleted tasks are intentionally excluded.

## 5. Verify and retain source

Compare task and section counts with the dry-run plan, open a few subtasks,
check due dates, and restore recurring schedules manually. Keep the originals
and backups until you are satisfied. No existing Google or Todoist content
is deliberately changed; all destination items are created in new projects.

## Tests

```sh
uv run python -m unittest -v
```

The offline test suite mocks the Todoist API and covers pagination, limits,
parent/child ordering, date mapping, completion, long titles, and retry
deduplication. Live account authentication/import has not been tested.

API references:
- https://developers.google.com/workspace/tasks/reference/rest/v1/tasks/list
- https://developers.google.com/workspace/tasks/reference/rest/v1/tasks
- https://developer.todoist.com/api/v1/
- https://www.todoist.com/help/account-and-billing/plans/usage-limits-in-todoist-e5rcSY
