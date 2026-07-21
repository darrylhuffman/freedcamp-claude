# Bulk & high-volume operations

Freedcamp's API has **no native batch endpoint** — every item is its own
request. So "bulk" here means: loop efficiently, run requests concurrently,
retry the transient failures, and keep a per-item record so a partial failure is
recoverable. `scripts/fc.py` does all of that; this doc is the playbook.

Two commands cover the volume cases:

- `paginate` / `get-all` — read *everything* past the 200-item page cap.
- `bulk create|update|delete` — write many items concurrently.

## Reading everything: `paginate`

The API caps `limit` at 200, so a plain `get /tasks` can silently miss data.
`paginate` loops `offset` for you and merges the pages, stopping when
`data.meta.has_more` is false (or a short page proves you're done).

```bash
# All tasks in a project, merged into one JSON document
python3 scripts/fc.py paginate GET /tasks --query project_id=1234567 > tasks.json

# `get-all` is an alias; GET is assumed so you can drop the method
python3 scripts/fc.py get-all /issues --query project_id=1234567
```

Output is `{"count": N, "<resource>": [ ... ]}`. Add `--raw` to emit just the
bare array (handy for piping). Flags: `--page-size` (default 200),
`--max-pages` (safety cap, default 1000), `--items-key` (override the
auto-detected array key), `--retries`.

To turn a full read into a bulk *write* set, extract the ids/fields you need with
`jq` and feed them to `bulk` (see the recipes below).

## Writing many: `bulk`

```
python3 scripts/fc.py bulk <create|update|delete> <resource> --input <file|-> [options]
```

**Input formats** (auto-detected):

| Format         | Looks like                                  | Good for            |
|----------------|---------------------------------------------|---------------------|
| JSONL          | one JSON object per line                    | create / update     |
| JSON array     | `[ {…}, {…} ]`                              | create / update     |
| Plain lines    | one id per line (or `# comment`)            | delete              |

- **create** — each item is the `data` payload; sent as `POST /<resource>`.
- **update** — each item needs an id (field `id`, or set `--id-field`); the
  remaining fields are the payload, sent as `POST /<resource>/<id>/edit`.
- **delete** — each line is an id (or an object with the id field); sent as
  `DELETE /<resource>/<id>`.

See ready-to-edit templates in `examples/`: `tasks.create.jsonl`,
`tasks.update.jsonl`, `tasks.delete.txt`.

### Always dry-run first

`--dry-run` plans every request and prints it **without sending** — it also
catches malformed rows (missing id, empty update) before you touch live data.
Make this your habit on anything destructive.

```bash
python3 scripts/fc.py bulk delete /tasks --input examples/tasks.delete.txt --dry-run
```

### Then run it

```bash
# Create 200 tasks, 4 at a time, saving a per-item log
python3 scripts/fc.py bulk create /tasks \
  --input examples/tasks.create.jsonl \
  --concurrency 4 \
  --output results.jsonl

# Complete/reassign a batch
python3 scripts/fc.py bulk update /tasks --input examples/tasks.update.jsonl

# Delete a batch
python3 scripts/fc.py bulk delete /tasks --input examples/tasks.delete.txt
```

### Options that matter at volume

| Option              | Default  | Why you'd change it                                   |
|---------------------|----------|-------------------------------------------------------|
| `--concurrency N`   | `4`      | Parallel requests. Freedcamp's rate limits aren't     |
|                     |          | published, so start modest; raise only if it's slow   |
|                     |          | *and* you're not seeing 429s.                         |
| `--retries N`       | `4`      | Per-item retries on 429/5xx/network with exponential  |
|                     |          | backoff (honors `Retry-After`). Bump for flaky links. |
| `--output FILE`     | stdout   | Write per-item JSONL results. Strongly recommended —  |
|                     |          | it's your recovery record.                            |
| `--id-field NAME`   | `id`     | If your update/delete rows key the id differently.    |
| `--update-suffix S` | `/edit`  | Update path suffix. Use `--update-suffix ''` if an    |
|                     |          | endpoint updates via `POST /<resource>/<id>` instead. |
| `--stop-on-error`   | off      | Abort remaining items after the first failure (for    |
|                     |          | "all-or-nothing-ish" runs). Off = finish the batch.   |
| `--dry-run`         | off      | Plan only; send nothing.                              |

### Result records & recovery

Each item yields one JSONL record:

```json
{"i": 0, "ok": true,  "status": 200, "error": null,            "id": 98123}
{"i": 1, "ok": false, "status": 400, "error": "HTTP 400: …",   "id": null}
```

Results are ordered by input index regardless of completion order, and the exit
code is `2` if **any** item failed. To recover, keep only the failed rows and
re-run:

```bash
# Rebuild an input file from the failures, then retry just those
jq -c 'select(.ok==false)' results.jsonl        # inspect failures
# (map them back to your original input rows and re-run bulk on that subset)
```

Because create/update are idempotent per your payload (you control the ids on
update), re-running the failed subset is safe. For create, avoid double-creating
by re-running only rows whose result was `ok:false`.

## Recipes

**Complete every open task in a project:**

```bash
python3 scripts/fc.py get-all /tasks --query project_id=1234567 --query 'status[]=0' --raw \
  | jq -c '.[] | {id: .id, status: 1}' > complete.jsonl
python3 scripts/fc.py bulk update /tasks --input complete.jsonl --dry-run   # check
python3 scripts/fc.py bulk update /tasks --input complete.jsonl --output done.jsonl
```

**Reassign all of user A's tasks to user B:**

```bash
python3 scripts/fc.py get-all /tasks --query project_id=1234567 --query 'assigned_to_id[]=111' --raw \
  | jq -c '.[] | {id: .id, assigned_to_id: 222}' \
  | python3 scripts/fc.py bulk update /tasks --input - --output reassigned.jsonl
```

**Import tasks from a CSV** (title,priority): convert to JSONL first, then bulk
create. A quick `jq`/awk one-liner or a few lines of Python turns rows into
`{"project_id":…, "task_group_id":…, "title":…, "priority":…}` objects.

## Guardrails

- **Confirm destructive bulk actions** with the user first, and dry-run them.
  A 500-row delete is not something to fire on a guess.
- **Respect the platform.** Undocumented rate limits mean concurrency 4–8 is a
  sane ceiling; the retry/backoff will ride out short 429 bursts, but if you see
  sustained 429s, lower concurrency rather than hammering.
- **Keep the `--output` log.** It's the difference between "re-run the 3 that
  failed" and "re-run all 500 and hope."
