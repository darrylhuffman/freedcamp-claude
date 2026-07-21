# Freedcamp skill for Claude

A [Claude Code](https://claude.com/claude-code) skill that connects Claude to the
[Freedcamp](https://freedcamp.com) project-management API (v1) and lets it work
across **every** endpoint — projects, tasks, milestones, discussions, time,
files, calendar, issues, comments, and more — including **bulk operations** and
**auto-pagination** for high-volume work.

It handles the fiddly part for you: Freedcamp signs every request with an
HMAC-SHA1 hash so your secret never goes over the wire, and this skill owns that
signing so Claude can just say "create these 40 tasks" and have it work.

---

## What it can do

- **Any endpoint, current or future** — a generic signed-request client, so
  Claude isn't limited to a hard-coded list.
- **Reads**: list/search projects, tasks, issues, milestones, events, comments,
  users; rich task filtering; `paginate` to pull *everything* past the 200-item
  API cap.
- **Writes**: create / update / delete tasks, issues, milestones, discussions,
  time entries, events, comments; upload files.
- **Bulk**: concurrent, retry-safe create/update/delete from a JSON array, JSONL,
  or plain id list, with a per-item result log so partial failures are
  recoverable.
- **Safe by default**: exponential backoff on rate-limit/5xx (never on
  deterministic 4xx), `--dry-run` previews, and clear per-item reporting.

## Requirements

- Claude Code (CLI, desktop, or web).
- Python 3.8+ (the client uses only the standard library — nothing to `pip install`).
- A Freedcamp **API key** and **API secret**.

## Get your Freedcamp credentials

1. In Freedcamp, open the profile menu → **Settings → API**
   (`https://freedcamp.com/account/api`).
2. Copy the **public API key** and the **secret**.
3. Export them into your environment (add to your shell profile to persist):

   ```bash
   export FREEDCAMP_API_KEY="your-key"
   export FREEDCAMP_API_SECRET="your-secret"
   ```

The secret is only used to compute the request signature locally — it is never
transmitted. Never commit it to a repo.

---

## Installing

Pick whichever fits how you work. **Option A** (plugin) is the easiest for using
the skill everywhere; **Option C** (clone) is best if you want to hack on it.

### Option A — Install as a plugin (recommended)

This repo is also a Claude Code plugin marketplace, so you can install it from
inside Claude Code with two commands:

```text
/plugin marketplace add darrylhuffman/freedcamp-claude
/plugin install freedcamp@freedcamp-marketplace
```

The first command registers this repo as a marketplace; the second installs the
`freedcamp` plugin from it. That's it — the skill is now available in every
project. To update later: `/plugin marketplace update freedcamp-marketplace`.
To remove: `/plugin uninstall freedcamp@freedcamp-marketplace`.

> The skill auto-triggers whenever you talk about Freedcamp. If you ever want to
> invoke it explicitly, plugin skills are namespaced: `/freedcamp:freedcamp`.

### Option B — Make it available everywhere (clone + copy)

If you'd rather not use the plugin system, drop the skill into your user-level
skills directory, which Claude Code loads in **every** project:

```bash
git clone https://github.com/darrylhuffman/freedcamp-claude.git
mkdir -p ~/.claude/skills
cp -r freedcamp-claude/skills/freedcamp ~/.claude/skills/freedcamp
```

(Use a symlink instead of `cp -r` if you want `git pull` to keep it updated:
`ln -s "$(pwd)/freedcamp-claude/skills/freedcamp" ~/.claude/skills/freedcamp`.)

### Option C — Use it in one project (clone + copy)

To scope it to a single repo, copy the skill into that project's `.claude/skills`:

```bash
git clone https://github.com/darrylhuffman/freedcamp-claude.git
mkdir -p /path/to/your-project/.claude/skills
cp -r freedcamp-claude/skills/freedcamp /path/to/your-project/.claude/skills/freedcamp
```

Claude Code will pick it up next time you run it in that project.

### Verify it's working

Once installed and your credentials are exported, ask Claude to "check my
Freedcamp connection," or run the client directly:

```bash
python3 <skill-path>/scripts/fc.py check
```

A successful `GET /sessions/current` response means auth and connectivity are
good.

---

## Using it

Just talk to Claude naturally — the skill triggers on Freedcamp intent, even if
you don't say "API":

- *"What's on my Freedcamp project 'Website Relaunch'?"*
- *"Add a task to freeze the release branch, high priority, due Friday."*
- *"Complete every open task assigned to me in project 1234567."*
- *"Import these 30 tasks from my CSV into Freedcamp."*

Under the hood it uses `scripts/fc.py`. You can also drive it yourself:

```bash
# Reads
python3 scripts/fc.py get /sessions/current            # you + your projects/groups/users
python3 scripts/fc.py get /tasks --query project_id=123 --query limit=50
python3 scripts/fc.py get-all /tasks --query project_id=123   # ALL pages, merged

# Writes
python3 scripts/fc.py post /tasks \
  --data '{"project_id":123,"task_group_id":45,"title":"Ship it","priority":2}'
python3 scripts/fc.py post /tasks/987/edit --data '{"status":1}'   # update
python3 scripts/fc.py delete /tasks/987

# Bulk (always dry-run destructive batches first)
python3 scripts/fc.py bulk create /tasks --input new_tasks.jsonl --dry-run
python3 scripts/fc.py bulk create /tasks --input new_tasks.jsonl --output results.jsonl
python3 scripts/fc.py bulk update /tasks --input updates.jsonl     # rows need "id"
python3 scripts/fc.py bulk delete /tasks --input ids.txt           # one id per line
```

## What's in here

```
freedcamp-claude/
├── .claude-plugin/
│   ├── plugin.json          # plugin manifest
│   └── marketplace.json     # marketplace listing (so /plugin install works)
└── skills/freedcamp/
    ├── SKILL.md             # how Claude uses the skill (auth, conventions, workflow)
    ├── scripts/fc.py        # dependency-free signed-request client (single + bulk + paginate)
    ├── references/
    │   ├── endpoints.md     # full endpoint/field/filter/app-id catalog
    │   └── bulk.md          # bulk playbook: options, recovery, jq recipes
    └── examples/            # ready-to-edit bulk input templates
        ├── tasks.create.jsonl
        ├── tasks.update.jsonl
        └── tasks.delete.txt
```

## Notes & limits

- **No native batch endpoint.** Freedcamp has none, so "bulk" loops one request
  per item — concurrently, with retries. Expect N requests for N items.
- **Rate limits are undocumented.** The client defaults to concurrency 4 and
  backs off on 429/5xx. Sending *invalid* filter values (e.g. `desc` instead of
  Freedcamp's `dsc`) can trigger a throttle penalty — validate against
  `references/endpoints.md`.
- **A few write-path details vary between accounts** (the task update path, some
  status/priority integer mappings). These are flagged in `references/endpoints.md`;
  when unsure, `get` one existing item and mirror its shape.

## License

MIT — see [LICENSE](LICENSE).
