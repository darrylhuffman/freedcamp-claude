---
name: freedcamp
description: >-
  Connect to and operate the Freedcamp project-management API (v1). Use this
  skill whenever the user wants to read from or write to Freedcamp — listing or
  creating projects, tasks/to-dos, task lists, milestones, discussions, time
  entries, files, calendar events, comments, or users; syncing data in or out of
  Freedcamp; or building any automation on top of Freedcamp. Trigger it even when
  the user only names their board, project, or task tool by name (e.g. "add a
  task in Freedcamp", "what's on my Freedcamp project", "log time in FC") rather
  than saying "API". It handles the HMAC-SHA1 request signing that Freedcamp
  requires, so reach for it instead of hand-rolling curl calls.
---

# Freedcamp API

Freedcamp is a project-management platform (projects containing apps: Tasks,
Discussions, Milestones, Time, Files, Calendar, Issue Tracker, etc.). Its REST
API (v1) signs every request with an HMAC-SHA1 hash so the API secret never
travels over the wire. This skill wraps that signing in a small script so you can
hit any endpoint without re-deriving the signature each time.

**Base URL:** `https://freedcamp.com/api/v1`

## Setup: credentials

The user needs an API key + secret from Freedcamp:
**profile menu → Settings → API** (URL: `https://freedcamp.com/account/api`).
There are two values — the **public API key** and the **secret**.

The script reads them from the environment:

```bash
export FREEDCAMP_API_KEY="…"
export FREEDCAMP_API_SECRET="…"
```

If they aren't set, ask the user for them and export them for the session (never
hard-code a secret into a file you commit). To confirm everything works:

```bash
python3 scripts/fc.py check      # signs a request to GET /sessions/current
```

## How authentication works

Every request carries three query-string params. The secret is only used to
compute the hash locally — it is never sent:

```
timestamp = <current unix time in SECONDS>
hash      = HMAC_SHA1( api_key + timestamp, api_secret )   # hex digest
→ append ?api_key=…&timestamp=…&hash=…  to the URL
```

`scripts/fc.py` does this for you. You rarely need to compute it by hand, but if
you must (e.g. quick one-off curl), that formula is the whole trick.

## The tool: `scripts/fc.py`

A dependency-free (stdlib-only) client. The generic `request` subcommand reaches
**any** endpoint — current or future — so you're never limited to a hard-coded
list. Prefer it over raw curl because it handles signing, encoding, and error
detection (non-zero exit on API errors).

```bash
# Reads
python3 scripts/fc.py get /projects
python3 scripts/fc.py get /tasks --query project_id=123 --query limit=50
python3 scripts/fc.py get /tasks/98765

# Create — POST to the collection. Body is a JSON string via --data.
python3 scripts/fc.py post /tasks \
  --data '{"project_id":123,"task_group_id":45,"title":"Ship the release","priority":2}'

# Update — POST to the item's /edit path; send only what changes.
python3 scripts/fc.py post /tasks/98765/edit --data '{"status":1}'

# Delete
python3 scripts/fc.py delete /tasks/98765

# File upload — data field + a file part
python3 scripts/fc.py post /files --data '{"project_id":123}' --file ./spec.pdf

# Fully explicit form (any HTTP method)
python3 scripts/fc.py request GET /sessions/current
```

Flags: `--data '<json>'` (the request body, sent as Freedcamp's `data` form
field — **not** a raw JSON body), `--query k=v` (repeatable), `--file <path>`
(uploads), `--raw` (skip pretty-printing). Single calls auto-retry transient
5xx/429 failures.

## Bulk & high-volume work

Freedcamp has **no native batch endpoint** — every item is its own request — so
for volume the script loops efficiently, concurrently, and safely. Two commands:

```bash
# Read EVERYTHING past the 200-item page cap (loops offset, merges pages)
python3 scripts/fc.py paginate GET /tasks --query project_id=123 > tasks.json
python3 scripts/fc.py get-all /issues --query project_id=123          # GET-assumed alias

# Write many items concurrently, with retries and a per-item result log
python3 scripts/fc.py bulk create /tasks --input new_tasks.jsonl --dry-run   # preview first!
python3 scripts/fc.py bulk create /tasks --input new_tasks.jsonl --output results.jsonl
python3 scripts/fc.py bulk update /tasks --input updates.jsonl               # rows need "id"
python3 scripts/fc.py bulk delete /tasks --input ids.txt                     # one id per line
```

Input is a JSON array, JSONL, or (for delete) plain ids. Runs default to
concurrency 4 with backoff-retry on 429/5xx (never on 400/401/403/404 — those
are deterministic). **Always `--dry-run` destructive batches first**, and keep
`--output` — it records per-item success/failure so you re-run only what failed.
Copy-paste templates live in `examples/`. Full playbook, options, and `jq`
recipes (e.g. "complete every open task", "reassign A→B") are in
`references/bulk.md` — read it before any large or destructive batch.

> **Throttle gotcha:** sending an *invalid* filter/order value (e.g. a bad
> `status[]` code or `desc` instead of `dsc`) can earn a throttle penalty, so
> validate filter values against `references/endpoints.md` before firing a big
> read.

## Request & response conventions

These conventions hold across the whole API — internalize them once:

- **Writes send a `data` form field**, not a raw JSON body. On POST, the auth
  params ride in the form body too (alongside `data`), not the query string —
  `fc.py` handles this. If you ever curl by hand, send `-F 'data={...}'` with the
  auth fields as siblings, never `-d @body.json`.
- **CRUD maps to paths, not verbs.** Create = `POST /collection`,
  read = `GET /collection` or `GET /collection/{id}`, update =
  `POST /collection/{id}/edit`, delete = `DELETE /collection/{id}`.
- **Responses use an envelope:**
  ```json
  { "http_code": 200, "msg": "", "error_id": 0, "data": { "tasks": [ … ], "meta": { "has_more": false } } }
  ```
  The real payload is under `data`, keyed by resource name (`data.tasks`,
  `data.issues`); paging is `data.meta.has_more`. `fc.py` exits non-zero when
  `http_code` isn't 2xx.
- **Pagination:** list endpoints accept `limit` and `offset`
  (`--query limit=200 --query offset=200`). Default and max `limit` is **200** —
  loop `offset` until `data.meta.has_more` is false; don't assume one page is all.
- **Filtering/scoping:** most list endpoints accept `project_id`, and Tasks
  supports rich filtering/ordering plus `f_cf=1` for custom-field data. Note
  Freedcamp spells descending order `dsc`, not `desc`.
- **IDs you'll need first:** almost everything hangs off a `project_id`, and
  tasks belong to a task list (`task_group_id`). So the usual opening move is
  `GET /sessions/current` (returns your projects, groups, and users in one shot)
  → pick the project → `GET /lists/2` for its task lists → then act.
- **Timestamps** (due dates, etc.) are Unix epoch **seconds**.
- **Rich text is HTML.** Task/comment descriptions render HTML — wrap plain text
  in `<p>…</p>` (Freedcamp mangles unwrapped comment bodies).

## Endpoint reference

For the concrete catalog — every app's endpoints, the exact field names for
creating/updating tasks, task lists, milestones, discussions, time entries,
files, calendar events, comments, and users, plus filtering syntax and app IDs —
read `references/endpoints.md`. Load it whenever you need a specific endpoint or
field name rather than guessing; it's the source of truth for this API's shape.

## Working effectively

- **Discover before you write.** If you don't already know the target
  `project_id`/`task_group_id`, fetch them first (`get /sessions/current`, then
  `get /lists/2`) rather than guessing. When unsure of a field name or a write
  path, `get` one existing item and mirror its shape — the endpoints reference
  flags the few write details that differ between accounts.
- **Confirm destructive actions.** `delete` and bulk updates are hard to undo —
  echo back what you're about to change and, unless the user was explicit,
  confirm before firing.
- **Batch reads with the generic command.** Need several projects' tasks? Loop
  `get /tasks --query project_id=<id>` — the signing is cheap and per-call.
- **Report the outcome, not the envelope.** After a call, tell the user what
  changed (the task id/title, the count returned), not the raw JSON dump, unless
  they want the payload.
