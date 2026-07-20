# Freedcamp API v1 — Endpoint Reference

Source of truth for endpoint paths, field names, and query syntax. Base URL for
everything: `https://freedcamp.com/api/v1`. All calls go through
`scripts/fc.py` (which signs them); paths below are what you pass as the `path`
argument.

Details here are verified against three independent open-source Freedcamp
clients plus the indexed official docs. A few write-path specifics genuinely
differ between clients — those are flagged **⚠️ verify** and listed together in
[Verify before you rely on it](#verify-before-you-rely-on-it). The official docs
(`https://freedcamp.com/api/v1/docs`) block automated fetching but open fine in a
browser if you want to confirm a flagged item.

> **When a path or field isn't listed, or is flagged:** the API is highly
> consistent (CRUD-by-path, a `data` form field, the shared envelope), so the
> generic `request` command reaches anything. Discover the live shape by fetching
> a small page and reading it — e.g. `get /sessions/current` returns your whole
> project/group/user hierarchy, and a one-item `get /tasks?limit=1` shows real
> field names for the account you're on.

## Table of contents
- [Response envelope](#response-envelope)
- [Application (app_id) table](#application-app_id-table)
- [Sessions — the bootstrap call](#sessions--the-bootstrap-call)
- [Projects & groups](#projects--groups)
- [Task lists / groups](#task-lists--groups)
- [Tasks (to-dos)](#tasks-to-dos)
- [Issue tracker](#issue-tracker)
- [Milestones](#milestones)
- [Discussions](#discussions)
- [Time tracking](#time-tracking)
- [Files](#files)
- [Calendar & events](#calendar--events)
- [Comments](#comments)
- [Notifications](#notifications)
- [CRM](#crm)
- [Users](#users)
- [Pagination, filtering & ordering](#pagination-filtering--ordering)
- [Verify before you rely on it](#verify-before-you-rely-on-it)

---

## Response envelope

Every response is wrapped:

```json
{
  "http_code": 200,
  "msg": "",
  "error_id": 0,
  "data": { "tasks": [ ... ], "meta": { "has_more": false } }
}
```

- Real payload lives under `data`; the resource array is keyed by name
  (`data.tasks`, `data.issues`, …) and paging under `data.meta`.
- Treat it as an error when the HTTP status is ≥400 **or** `http_code` is ≥400;
  the human message is in `msg`. `fc.py` already exits non-zero in those cases.
- Maintenance looks like `{"http_code":503,"msg":"Maintenance is in
  progress","maintenance":{...},"data":{}}` — back off and retry.

## Application (app_id) table

App ids are **fixed**, not per-account (a given app just may or may not be
enabled on a project). You pass one to `/lists/{app_id}` and to `/comments`
(`app_id` = the app the commented item belongs to).

| app_id | Application    | Key          |
|-------:|----------------|--------------|
| 2      | Tasks (to-dos) | TODOS        |
| 3      | Discussions    | DISCUSSIONS  |
| 4      | Milestones     | MILESTONES   |
| 5      | Time           | TIME         |
| 6      | Files          | FILES        |
| 7      | Invoices       | INVOICES     |
| 13     | Issue Tracker  | BUGTRACKER   |
| 14     | Wiki           | WIKI         |
| 16     | CRM            | CRM          |
| 17     | Passwords      | PASSMAN      |
| 19     | Calendar       | CALENDAR     |
| 47     | Planner        | PLANNER      |

Which apps are *enabled* on a given project comes from the `applications[]`
array on each project in the `/sessions/current` response.

---

## Sessions — the bootstrap call

`GET /sessions/current` is your entry point: one call returns the authenticated
user plus the entire hierarchy you'll need for every other request. Use it as the
credentials/connectivity check too (`fc.py check` hits exactly this).

| Method | Path                | Returns                                        |
|--------|---------------------|------------------------------------------------|
| GET    | `/sessions/current` | `user_id`, `projects[]`, `groups[]`, `users[]` |

```bash
python3 scripts/fc.py get /sessions/current
```

- `data.projects[]` — each has `id`, `project_name`, `applications[]` (enabled
  app ids). This is where `project_id`s come from.
- `data.groups[]` — project groups: `group_id`, `name`, `projects[]`.
- `data.users[]` — workspace users; use to resolve `assigned_to_id` (name → id).

## Projects & groups

Projects/groups come back inside `/sessions/current` (above). A dedicated
`/projects` endpoint is referenced in the docs for filtering/favorites but the
session call is the reliable way to enumerate them.

Hierarchy:

```
Groups → Projects → Apps (Tasks, Issues, Milestones, …) → Items → Comments/Files
```

## Task lists / groups

Tasks live inside a task list (Freedcamp calls the container a "group"). To
create a task you need its id, passed as `task_group_id`.

| Method | Path                                | Purpose                              |
|--------|-------------------------------------|--------------------------------------|
| GET    | `/lists/{app_id}?project_id={id}`   | Lists/groups for an app in a project |

Use `app_id=2` for task lists:

```bash
python3 scripts/fc.py get /lists/2 --query project_id=1234567
```

List objects include `id` (← the `task_group_id`), `name`/`title`,
`description`, `order`, `project_id`, `app_id`.

## Tasks (to-dos)

The workhorse. `app_id` = 2.

| Method | Path                  | Purpose                                   |
|--------|-----------------------|-------------------------------------------|
| GET    | `/tasks`              | List/search tasks (filters below)         |
| GET    | `/tasks/{id}`         | One task (add `?f_cf=1` for custom fields) |
| POST   | `/tasks`              | **Create** — new id at `data.tasks[0].id` |
| POST   | `/tasks/{id}/edit`    | **Update** — send only changed fields ⚠️  |
| DELETE | `/tasks/{id}`         | Delete                                     |

**Create/update `--data` fields:**

| Field            | Notes                                                          |
|------------------|----------------------------------------------------------------|
| `project_id`     | Required on create.                                            |
| `title`          | Task name. Required on create.                                 |
| `task_group_id`  | Task list id (from `/lists/2`). Sets which list it lands in.   |
| `description`    | Body text — **HTML** (wrap plain text in `<p>…</p>`).          |
| `priority`       | Integer `0`–`3`. ⚠️ exact label→int mapping varies — verify.  |
| `assigned_to_id` | User id. `0` = unassigned.                                     |
| `due_date`       | Unix epoch **seconds** (some clients pass it as a string).     |
| `status`         | Integer — see status model below.                             |

**Status model** (5-value; matches the documented `status[]` filter range 0–4):

`0` = not started · `1` = completed · `2` = in progress · `3` = invalid ·
`4` = review. ⚠️ One client uses a reduced 0/1/2 (open/completed/closed) — if a
status write behaves oddly, confirm the mapping against a live task.

```bash
# Create
python3 scripts/fc.py post /tasks --data '{
  "project_id": 1234567,
  "task_group_id": 89012,
  "title": "Cut the 2.0 release",
  "description": "<p>Tag, build, publish notes.</p>",
  "priority": 2,
  "due_date": 1793923200
}'

# Complete a task (update path)
python3 scripts/fc.py post /tasks/98765/edit --data '{"status":1}'

# Delete
python3 scripts/fc.py delete /tasks/98765
```

## Issue tracker

Bug/issue tracking, premium app. `app_id` = 13. Same CRUD shape as tasks.

| Method | Path            | Purpose                                        |
|--------|-----------------|------------------------------------------------|
| GET    | `/issues`       | List issues — `limit`, `offset`, `substring`   |
| GET    | `/issues/{id}`  | One issue (incl. comments)                     |
| POST   | `/issues`       | Create ◐                                        |
| POST   | `/issues/{id}/edit` | Update ◐                                    |
| DELETE | `/issues/{id}`  | Delete ◐                                        |

Issue fields seen: `id`, `project_id`, `number_prefixed` (human ref, e.g.
`ABC-1234`), `title`, `description` (HTML), `assigned_to_fullname`,
`status_title`, `priority_title`, `url`, `comments[]`. Scopes to your primary
project unless you pass `project_id`.

## Milestones

`app_id` = 4. Standard CRUD (◐ inferred from the consistent pattern — verify
fields on first use).

| Method | Path                | Purpose        |
|--------|---------------------|----------------|
| GET    | `/milestones`       | List           |
| GET    | `/milestones/{id}`  | One            |
| POST   | `/milestones`       | Create         |
| POST   | `/milestones/{id}/edit` | Update     |
| DELETE | `/milestones/{id}`  | Delete         |

Likely fields: `project_id`, `title`, `description`, `due_date` (unix seconds),
`assigned_to_id`, `status`. Supports `limit`/`offset`/`project_id`.

## Discussions

`app_id` = 3. Standard CRUD (◐). Replies are added via [comments](#comments).

| Method | Path                  | Purpose  |
|--------|-----------------------|----------|
| GET    | `/discussions`        | List     |
| GET    | `/discussions/{id}`   | One      |
| POST   | `/discussions`        | Create   |
| DELETE | `/discussions/{id}`   | Delete   |

Likely fields: `project_id`, `title`, `description` (HTML), visibility/notify
options.

## Time tracking

`app_id` = 5. Time entries attach to a task or issue. Path is `/times` in the
indexed docs (◐ — confirm on first use; entry fields vary with how the Time app
is configured).

| Method | Path            | Purpose            |
|--------|-----------------|--------------------|
| GET    | `/times`        | List time entries  |
| GET    | `/times/{id}`   | One entry          |
| POST   | `/times`        | Create an entry    |
| DELETE | `/times/{id}`   | Delete             |

Likely fields: `project_id`, the parent (`item_id` + its `app_id`, e.g. `2` for
a task / `13` for an issue), `description`, and a duration in seconds or
`start`/`end` unix timestamps, plus `billable`. Fetch a `GET /times` sample
before batch writes.

## Files

`app_id` = 6. Uploads are multipart — a `data` JSON part plus the binary `file`
part. `fc.py --file` builds both (and adds the auth fields).

| Method | Path           | Purpose        |
|--------|----------------|----------------|
| GET    | `/files`       | List files ◐   |
| POST   | `/files`       | Upload a file  |
| DELETE | `/files/{id}`  | Delete ◐       |

Upload `data` fields: `project_id`, `application_id` (app the file belongs to,
e.g. `2` for Tasks), `item_id` (parent item id), `temporary` (staging flag).

```bash
python3 scripts/fc.py post /files \
  --data '{"project_id":1234567,"application_id":2,"item_id":98765}' \
  --file ./design-spec.pdf
```

## Calendar & events

`app_id` = 19.

| Method | Path                | Purpose                                            |
|--------|---------------------|----------------------------------------------------|
| GET    | `/events`           | Events you can access. Filters: `project_id`,      |
|        |                     | `event_id`, `from_ts`, `to_ts` (unix seconds). ◐   |
| GET    | `/calendar_items`   | Aggregated calendar for a project — tasks,         |
|        |                     | milestones, issues, events, CRM. Needs `project_id`.|

```bash
python3 scripts/fc.py get /calendar_items --query project_id=1234567
```

Event fields (◐): `project_id`, `title`, `description`, `start_date`,
`end_date` (unix seconds), `f_all_day`.

## Comments

Comments attach to any item (task, issue, discussion, milestone, file…) via the
item's id + its app id.

| Method | Path               | Purpose        |
|--------|--------------------|----------------|
| GET    | `/comments`        | List comments  |
| POST   | `/comments`        | Add a comment  |
| DELETE | `/comments/{id}`   | Delete         |

Create fields: `item_id` (parent item id), `app_id` (parent's app id, e.g. `2`
for a task), `description` (**HTML**).

> **Gotcha:** Freedcamp mangles comment formatting if the body isn't wrapped in
> `<p>` tags. Always send `"<p>…</p>"`, not bare text.

```bash
python3 scripts/fc.py post /comments \
  --data '{"item_id":98765,"app_id":2,"description":"<p>Bumping priority — client is waiting.</p>"}'
```

## Notifications

| Method | Path             | Purpose                                             |
|--------|------------------|-----------------------------------------------------|
| GET    | `/notifications` | List. Params: `following=1`, `from_ts` (unix secs). |
| POST   | `/notifications` | Mark read: `{"new_state":"read","items":[{"item_u_key":"<uid>"}]}` |

## CRM

`app_id` = 16. CRM tasks live under CRM groups (◐).

| Method | Path                          | Purpose                     |
|--------|-------------------------------|-----------------------------|
| GET    | `/crm_tasks?group_id={id}`    | List CRM tasks in a group   |
| GET    | `/crm_tasks/{id}`             | One CRM task                |

## Users

Users come back in `/sessions/current` (`data.users[]`) — that's the reliable
source for resolving a name to the `assigned_to_id` you pass on tasks/issues.

---

## Pagination, filtering & ordering

**Pagination** (all list endpoints):

- `limit` — default **and maximum 200**.
- `offset` — skip N; page with `offset=200`, `400`, …
- `data.meta.has_more` (boolean) tells you when to stop. Loop
  `offset += limit` until it's false; one call is never proof you got everything.

```bash
python3 scripts/fc.py get /tasks --query project_id=1234567 --query limit=200 --query offset=200
```

**Task filters** (repeat `--query` per param; array params use repeated keys —
`fc.py` preserves them):

| Query param                       | Effect                                              |
|-----------------------------------|-----------------------------------------------------|
| `project_id`                      | Scope to one project (omit = all the key can see).  |
| `status[]`                        | Status codes `0`–`4`; repeat for several.           |
| `assigned_to_id[]`                | Assignee user ids; `0` = unassigned, `-1` = anyone. |
| `due_date[from]` / `due_date[to]` | `YYYY-MM-DD`.                                        |
| `created_date[from]` / `[to]`     | `YYYY-MM-DD`.                                        |
| `list_status`                     | `active` \| `archived` \| `all`.                    |
| `f_with_archived`                 | `1` include archived projects, `0` exclude.         |
| `order[due_date]` / `order[priority]` | `asc` \| **`dsc`** (Freedcamp spells it `dsc`). |
| `substring`                       | Free-text/reference search.                         |
| `f_cf`                            | `1` to include custom-field data.                   |

```bash
# Open + in-progress tasks assigned to user 444, soonest due first
python3 scripts/fc.py get /tasks \
  --query project_id=1234567 \
  --query 'status[]=0' \
  --query 'status[]=2' \
  --query 'assigned_to_id[]=444' \
  --query 'order[due_date]=asc'
```

Ordering quirks: tasks with no priority sort lowest; tasks with no due date sort
to the end regardless of direction. Other list endpoints support at least
`project_id` + `limit`/`offset`; not all support the full task filter grammar —
fetch a small page and inspect before relying on a filter.

> ⚠️ **Invalid filter/order values can trigger a throttle penalty.** Passing a
> bad `status[]` code, an unknown filter key, or `desc` instead of `dsc` doesn't
> just error — it can get you rate-limited. Validate values against this doc
> before firing large or repeated reads.

> ⚠️ One client uses a `filter[status][]` / `filter[assigned_to_id][]` prefix
> instead of the bare `status[]` shown above. The bare form is the more widely
> documented one; if a filter seems ignored, try the `filter[...]` variant.

---

## Verify before you rely on it

A handful of write-path details differ between the open-source clients this
reference was built from. They don't affect reads; confirm them against a live
call (or the browser docs) before automating bulk writes:

1. **Task/issue update path** — `POST /tasks/{id}/edit` (used by the most
   established client) vs `POST /tasks/{id}`. Try `/edit` first.
2. **Status & priority integer mappings** — the 5-value status model and the
   `0`–`3` priority are the documented ranges, but one client maps them
   differently. Verify against a real item.
3. **Discussions / Milestones / Time / Files / Calendar fields** — the paths
   follow the consistent resource pattern (marked ◐) but exact required fields
   weren't code-verified. Fetch one item to learn the real shape.
4. **Filter param naming** — `status[]` vs `filter[status][]` (see above).

Everything else in this doc (auth, base URL, envelope, pagination, the app-id
table, sessions/tasks/issues/comments/notifications paths, the `data`-form write
format) is confirmed across sources.
