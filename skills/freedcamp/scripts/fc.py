#!/usr/bin/env python3
"""
fc.py — a tiny, dependency-free Freedcamp API v1 client with bulk support.

Freedcamp signs every request with an HMAC-SHA1 hash so the secret never
travels over the wire. Getting that signature right (and remembering to attach
api_key/timestamp/hash to *every* call) is the fiddly part, so this script owns
it. You give it a method + path (+ optional JSON body) and it handles auth,
encoding, retries, pagination, and pretty-printing.

Auth (from the official docs):
    hash = hmac_sha1( api_key + timestamp, api_secret )   # hex digest
    timestamp = current unix time in SECONDS
Reads: api_key/timestamp/hash go in the query string.
Writes (POST): they go in the form body alongside the `data` field.

Credentials come from the environment:
    FREEDCAMP_API_KEY      (required)
    FREEDCAMP_API_SECRET   (required for writes; optional for public reads)

Single calls:
    fc.py request GET  /tasks --query project_id=123 --query limit=50
    fc.py get  /projects
    fc.py post /tasks --data '{"project_id":123,"task_group_id":45,"title":"Ship it"}'
    fc.py post /tasks/987/edit --data '{"status":1}'      # update
    fc.py delete /tasks/987
    fc.py post /files --data '{"project_id":123}' --file ./report.pdf
    fc.py check                                            # verify creds + connectivity

Read EVERYTHING (auto-paginate past the 200-item cap):
    fc.py paginate GET /tasks --query project_id=123      # loops offset, merges pages
    fc.py get-all /issues --query project_id=123 > issues.json

Bulk writes (concurrent, retry-safe, resumable-friendly):
    fc.py bulk create /tasks   --input new_tasks.jsonl --concurrency 4
    fc.py bulk update /tasks   --input updates.jsonl               # each line needs "id"
    fc.py bulk delete /tasks   --input ids.txt                     # one id per line, or JSONL
    fc.py bulk create /tasks   --input - --dry-run                 # preview from stdin

Bulk input accepts a JSON array, JSONL (one object per line), or — for delete —
plain ids one per line. Results are written as JSONL (one record per item) so a
partial failure is fully recoverable: re-run with only the failed rows.

Exit codes: 0 = all good; 2 = the API returned an error (single call) or one or
more items failed (bulk); 1 = a local/usage error (bad JSON, missing creds).
"""

import argparse
import concurrent.futures
import hashlib
import hmac
import io
import json
import mimetypes
import os
import random
import sys
import time
import urllib.parse
import urllib.request
import urllib.error

BASE_URL = "https://freedcamp.com/api/v1"

# Statuses worth retrying: rate-limit + transient server/gateway errors.
RETRY_STATUS = {429, 500, 502, 503, 504}


def _fail(msg, code=1):
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(code)


def _log(msg):
    print(msg, file=sys.stderr)


def _credentials(require_secret):
    api_key = os.environ.get("FREEDCAMP_API_KEY")
    api_secret = os.environ.get("FREEDCAMP_API_SECRET")
    if not api_key:
        _fail(
            "FREEDCAMP_API_KEY is not set. Get your key at Freedcamp → "
            "profile menu → Settings → API, then export it "
            "(and FREEDCAMP_API_SECRET) into the environment."
        )
    if require_secret and not api_secret:
        _fail(
            "FREEDCAMP_API_SECRET is not set. It is required to sign writes "
            "and most reads. Export it from Freedcamp → Settings → API."
        )
    return api_key, api_secret


def _auth_params(api_key, api_secret):
    """Fresh api_key/timestamp/hash for a signed request (timestamp = now)."""
    timestamp = str(int(time.time()))
    if api_secret:
        digest = hmac.new(
            api_secret.encode("utf-8"),
            (api_key + timestamp).encode("utf-8"),
            hashlib.sha1,
        ).hexdigest()
        return {"api_key": api_key, "timestamp": timestamp, "hash": digest}
    # Public read: api_key alone is accepted for some endpoints.
    return {"api_key": api_key}


def _parse_pairs(query):
    pairs = []
    for item in query or []:
        if "=" not in item:
            _fail(f"--query expects key=value, got: {item!r}")
        k, v = item.split("=", 1)
        pairs.append((k, v))
    return pairs


def _build_url(path, pairs, auth):
    if not path.startswith("/"):
        path = "/" + path
    params = list(pairs) + list(auth.items())
    if not params:
        return f"{BASE_URL}{path}"
    return f"{BASE_URL}{path}?{urllib.parse.urlencode(params)}"


def _multipart(data_json, file_path, extra_fields=None):
    """multipart/form-data body: auth fields + `data` + optional `file`."""
    boundary = "----fcskillboundary7MA4YWxkTrZu0gW"
    buf = io.BytesIO()

    def w(s):
        buf.write(s.encode("utf-8") if isinstance(s, str) else s)

    for k, v in (extra_fields or {}).items():
        w(f"--{boundary}\r\n")
        w(f'Content-Disposition: form-data; name="{k}"\r\n\r\n')
        w(str(v))
        w("\r\n")

    if data_json is not None:
        w(f"--{boundary}\r\n")
        w('Content-Disposition: form-data; name="data"\r\n\r\n')
        w(data_json)
        w("\r\n")

    if file_path:
        if not os.path.isfile(file_path):
            _fail(f"file not found: {file_path}")
        fname = os.path.basename(file_path)
        ctype = mimetypes.guess_type(fname)[0] or "application/octet-stream"
        w(f"--{boundary}\r\n")
        w(f'Content-Disposition: form-data; name="file"; filename="{fname}"\r\n')
        w(f"Content-Type: {ctype}\r\n\r\n")
        with open(file_path, "rb") as fh:
            buf.write(fh.read())
        w("\r\n")

    w(f"--{boundary}--\r\n")
    return buf.getvalue(), f"multipart/form-data; boundary={boundary}"


def _execute(api_key, api_secret, method, path, data=None, pairs=None,
             file_path=None, timeout=60):
    """
    Send ONE signed request. Never exits — returns a structured result so
    callers (single-call, pagination, bulk) can decide what to do:

        {ok, status, api_code, json, text, error, retry_after}
    """
    method = method.upper()
    is_write = method in ("POST", "PUT", "PATCH")
    auth = _auth_params(api_key, api_secret)
    headers = {"Accept": "application/json"}
    body = None

    if is_write:
        # Auth rides in the form body on writes; query holds only filters.
        url = _build_url(path, pairs or [], {})
        if file_path:
            body, ctype = _multipart(data, file_path, extra_fields=auth)
            headers["Content-Type"] = ctype
        else:
            fields = list(auth.items())
            if data is not None:
                fields.append(("data", data))
            body = urllib.parse.urlencode(fields).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
    else:
        url = _build_url(path, pairs or [], auth)

    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    retry_after = None
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            text = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        status = e.code
        text = e.read().decode("utf-8", errors="replace")
        ra = e.headers.get("Retry-After") if e.headers else None
        if ra and ra.isdigit():
            retry_after = int(ra)
    except urllib.error.URLError as e:
        return {"ok": False, "status": None, "api_code": None, "json": None,
                "text": "", "error": f"network error: {e.reason}",
                "retry_after": None}
    except Exception as e:  # timeouts, connection resets, etc.
        return {"ok": False, "status": None, "api_code": None, "json": None,
                "text": "", "error": f"request failed: {e}", "retry_after": None}

    parsed, api_code = None, None
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            api_code = parsed.get("http_code")
    except json.JSONDecodeError:
        pass

    ok = 200 <= (status or 0) < 300 and (
        api_code is None or 200 <= int(api_code) < 300
    )
    error = None
    if not ok:
        msg = ""
        if isinstance(parsed, dict):
            msg = parsed.get("msg") or parsed.get("http_message") or ""
        error = f"HTTP {status}" + (f": {msg}" if msg else "")
    return {"ok": ok, "status": status, "api_code": api_code, "json": parsed,
            "text": text, "error": error, "retry_after": retry_after}


def _execute_retry(api_key, api_secret, method, path, data=None, pairs=None,
                   file_path=None, retries=3, base_delay=1.0, max_delay=30.0):
    """_execute plus exponential backoff on 429/5xx and network errors."""
    attempt = 0
    while True:
        res = _execute(api_key, api_secret, method, path, data, pairs, file_path)
        transient = res["status"] in RETRY_STATUS or res["status"] is None
        if res["ok"] or not transient or attempt >= retries:
            return res
        # Honor Retry-After when the server gives one; else exponential backoff.
        if res.get("retry_after"):
            delay = min(res["retry_after"], max_delay)
        else:
            delay = min(base_delay * (2 ** attempt), max_delay)
            delay += random.uniform(0, delay * 0.25)  # jitter to de-sync workers
        attempt += 1
        _log(f"  transient {res['status'] or 'network'} — retry "
             f"{attempt}/{retries} in {delay:.1f}s ({method} {path})")
        time.sleep(delay)


# --------------------------------------------------------------------------- #
# Single call
# --------------------------------------------------------------------------- #

def do_request(method, path, data=None, query=None, file_path=None, raw=False,
               retries=2):
    method = method.upper()
    needs_secret = method != "GET"
    api_key, api_secret = _credentials(require_secret=needs_secret)
    if data is not None:
        try:
            json.loads(data)
        except json.JSONDecodeError as e:
            _fail(f"--data is not valid JSON: {e}")

    res = _execute_retry(api_key, api_secret, method, path, data=data,
                         pairs=_parse_pairs(query), file_path=file_path,
                         retries=retries)
    if res["status"] is None and res["json"] is None and not res["text"]:
        _fail(res["error"] or "request failed")

    if raw or res["json"] is None:
        print(res["text"])
    else:
        print(json.dumps(res["json"], indent=2, ensure_ascii=False))
    return 0 if res["ok"] else 2


def cmd_check(_args):
    api_key, api_secret = _credentials(require_secret=False)
    _log(f"api_key: set ({api_key[:4]}…)  "
         f"api_secret: {'set' if api_secret else 'NOT set'}")
    _log("Calling GET /sessions/current …")
    return do_request("GET", "/sessions/current")


# --------------------------------------------------------------------------- #
# Pagination — read every page
# --------------------------------------------------------------------------- #

def _resource_key(path, data_obj):
    """Find the array key in a list response (e.g. 'tasks'), ignoring 'meta'."""
    if not isinstance(data_obj, dict):
        return None
    guess = path.strip("/").split("/")[0]  # /tasks -> tasks
    if isinstance(data_obj.get(guess), list):
        return guess
    for k, v in data_obj.items():
        if k != "meta" and isinstance(v, list):
            return k
    return None


def cmd_paginate(args):
    api_key, api_secret = _credentials(require_secret=args.method.upper() != "GET")
    base_pairs = [(k, v) for (k, v) in _parse_pairs(args.query)
                  if k not in ("limit", "offset")]
    page_size = args.page_size
    offset, page, items, key = 0, 0, [], args.items_key

    while page < args.max_pages:
        pairs = base_pairs + [("limit", str(page_size)), ("offset", str(offset))]
        res = _execute_retry(api_key, api_secret, args.method, args.path,
                             pairs=pairs, retries=args.retries)
        if not res["ok"]:
            _fail(res["error"] or "pagination request failed", code=2)
        data = res["json"].get("data") if isinstance(res["json"], dict) else None
        if key is None:
            key = _resource_key(args.path, data)
        chunk = (data or {}).get(key, []) if key else []
        items.extend(chunk)
        page += 1
        meta = (data or {}).get("meta") or {}
        has_more = meta.get("has_more")
        # Stop when the API says so, or when a short/empty page proves we're done.
        if has_more is False or len(chunk) < page_size or not chunk:
            break
        offset += page_size
        _log(f"  fetched {len(items)} {key or 'items'}… (page {page})")

    _log(f"paginate {args.path}: {len(items)} {key or 'items'} across {page} page(s)")
    out = {"count": len(items), key or "items": items}
    print(json.dumps(out if not args.raw else items, indent=2, ensure_ascii=False))
    return 0


# --------------------------------------------------------------------------- #
# Bulk writes
# --------------------------------------------------------------------------- #

def _read_items(input_path, allow_scalar):
    """Load bulk items from a file/stdin: JSON array, JSONL, or plain lines."""
    if input_path in (None, "-"):
        text = sys.stdin.read()
    else:
        if not os.path.isfile(input_path):
            _fail(f"--input file not found: {input_path}")
        with open(input_path, "r", encoding="utf-8") as fh:
            text = fh.read()

    stripped = text.strip()
    if not stripped:
        _fail("--input is empty")

    # A JSON array of objects.
    if stripped[0] == "[":
        try:
            arr = json.loads(stripped)
        except json.JSONDecodeError as e:
            _fail(f"--input looks like a JSON array but won't parse: {e}")
        if not isinstance(arr, list):
            _fail("--input JSON must be an array of items")
        return arr

    # Otherwise line-delimited: each line is a JSON object, or (for delete) a
    # bare id / a bare number.
    items = []
    for n, line in enumerate(stripped.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line[0] in "{[":
            try:
                items.append(json.loads(line))
            except json.JSONDecodeError as e:
                _fail(f"--input line {n} is not valid JSON: {e}")
        elif allow_scalar:
            items.append(line)  # a bare id for delete
        else:
            _fail(f"--input line {n} must be a JSON object: {line[:60]}")
    if not items:
        _fail("--input contained no items")
    return items


def _created_id(res, resource):
    """Best-effort extraction of a newly created item's id from the envelope."""
    data = res.get("json", {})
    if isinstance(data, dict):
        data = data.get("data", {})
    key = _resource_key(resource, data) if isinstance(data, dict) else None
    if key and data.get(key):
        first = data[key][0]
        if isinstance(first, dict):
            return first.get("id")
    if isinstance(data, dict):
        return data.get("id")
    return None


def _plan_one(action, resource, item, id_field, update_suffix):
    """Turn one input item into (method, path, data_json, target_id)."""
    resource = "/" + resource.strip("/")
    if action == "create":
        if not isinstance(item, dict):
            return None, None, None, None, "create item must be a JSON object"
        return "POST", resource, json.dumps(item), None, None

    # update / delete need a target id.
    if isinstance(item, dict):
        target = item.get(id_field)
    else:
        target = item  # bare scalar id
    if target in (None, ""):
        return None, None, None, None, f"item missing id (field '{id_field}')"
    target = str(target)

    if action == "delete":
        return "DELETE", f"{resource}/{target}", None, target, None

    # update
    payload = {k: v for k, v in item.items() if k != id_field} \
        if isinstance(item, dict) else {}
    if not payload:
        return None, None, None, None, "update item has no fields to change"
    return "POST", f"{resource}/{target}{update_suffix}", \
        json.dumps(payload), target, None


def cmd_bulk(args):
    action = args.action
    resource = args.resource
    api_key, api_secret = _credentials(require_secret=True)
    items = _read_items(args.input, allow_scalar=(action == "delete"))

    update_suffix = args.update_suffix if args.update_suffix is not None else "/edit"
    # Pre-plan everything so bad rows fail loudly before any write happens.
    plans = []
    for i, item in enumerate(items):
        method, path, data, target, err = _plan_one(
            action, resource, item, args.id_field, update_suffix)
        plans.append({"i": i, "method": method, "path": path, "data": data,
                      "target": target, "error": err})

    bad = [p for p in plans if p["error"]]
    _log(f"bulk {action} {resource}: {len(items)} item(s) loaded"
         + (f", {len(bad)} unplannable" if bad else ""))

    if args.dry_run:
        for p in plans:
            if p["error"]:
                _log(f"  [{p['i']}] SKIP — {p['error']}")
            else:
                shown = (p["data"][:120] + "…") if p["data"] and len(p["data"]) > 120 else p["data"]
                _log(f"  [{p['i']}] {p['method']} {p['path']}"
                     + (f"  data={shown}" if shown else ""))
        _log(f"dry-run: {len(plans) - len(bad)} request(s) would be sent.")
        return 1 if bad else 0

    results = [None] * len(plans)

    def run(p):
        if p["error"]:
            return {"i": p["i"], "ok": False, "status": None,
                    "id": p["target"], "error": p["error"]}
        res = _execute_retry(api_key, api_secret, p["method"], p["path"],
                             data=p["data"], retries=args.retries)
        rec = {"i": p["i"], "ok": res["ok"], "status": res["status"],
               "error": res["error"]}
        if action == "create":
            rec["id"] = _created_id(res, resource)
        else:
            rec["id"] = p["target"]
        return rec

    started = time.time()
    stop = {"flag": False}
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as ex:
        futures = {}
        for p in plans:
            if stop["flag"]:
                results[p["i"]] = {"i": p["i"], "ok": False, "status": None,
                                   "id": p["target"], "error": "aborted"}
                continue
            futures[ex.submit(run, p)] = p["i"]
        for fut in concurrent.futures.as_completed(futures):
            rec = fut.result()
            results[rec["i"]] = rec
            tag = "ok" if rec["ok"] else f"FAIL {rec['error']}"
            _log(f"  [{rec['i']}] {tag}"
                 + (f" (id {rec['id']})" if rec.get("id") else ""))
            if not rec["ok"] and args.stop_on_error:
                stop["flag"] = True

    results = [r for r in results if r is not None]
    ok_n = sum(1 for r in results if r["ok"])
    fail_n = len(results) - ok_n
    dur = time.time() - started
    _log(f"bulk {action} {resource}: {ok_n} ok, {fail_n} failed "
         f"in {dur:.1f}s (concurrency {args.concurrency})")

    lines = "\n".join(json.dumps(r, ensure_ascii=False) for r in results)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(lines + "\n")
        _log(f"per-item results written to {args.output}"
             + (f" — re-run failures with the {fail_n} rows where ok=false"
                if fail_n else ""))
    else:
        print(lines)
    return 2 if fail_n else 0


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def main(argv=None):
    p = argparse.ArgumentParser(
        prog="fc.py", description="Dependency-free Freedcamp API v1 client.")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_call(sp, with_method):
        if with_method:
            sp.add_argument("method", help="HTTP method: GET/POST/PUT/DELETE")
        sp.add_argument("path", help="Endpoint path, e.g. /tasks or /tasks/123")
        sp.add_argument("--data", help="JSON string sent as the `data` form field")
        sp.add_argument("--query", action="append", metavar="k=v",
                        help="Query param (repeatable), e.g. --query project_id=123")
        sp.add_argument("--file", dest="file_path", help="Path to a file to upload")
        sp.add_argument("--raw", action="store_true", help="Print response unformatted")

    add_call(sub.add_parser("request", help="Make any signed request"), True)
    for verb in ("get", "post", "put", "delete"):
        add_call(sub.add_parser(verb, help=f"Shortcut for `request {verb.upper()}`"),
                 False)

    sub.add_parser("check", help="Verify credentials + connectivity")

    # paginate / get-all
    for name, alias in (("paginate", None), ("get-all", None)):
        pg = sub.add_parser(name, help="Fetch ALL pages of a list endpoint")
        pg.add_argument("method_or_path", help="METHOD then path, or just the path (GET assumed)")
        pg.add_argument("path2", nargs="?", help=argparse.SUPPRESS)
        pg.add_argument("--query", action="append", metavar="k=v")
        pg.add_argument("--items-key", dest="items_key",
                        help="Array key in data (auto-detected if omitted)")
        pg.add_argument("--page-size", type=int, default=200, dest="page_size")
        pg.add_argument("--max-pages", type=int, default=1000, dest="max_pages")
        pg.add_argument("--retries", type=int, default=3)
        pg.add_argument("--raw", action="store_true",
                        help="Print just the merged array (no count wrapper)")

    # bulk
    bk = sub.add_parser("bulk", help="Concurrent bulk create/update/delete")
    bk.add_argument("action", choices=("create", "update", "delete"))
    bk.add_argument("resource", help="Collection path, e.g. /tasks or /issues")
    bk.add_argument("--input", help="JSON array / JSONL file, or - for stdin")
    bk.add_argument("--concurrency", type=int, default=4,
                    help="Parallel requests (default 4; keep modest — limits are undocumented)")
    bk.add_argument("--retries", type=int, default=4,
                    help="Retries per item on 429/5xx (default 4)")
    bk.add_argument("--id-field", default="id", dest="id_field",
                    help="Field holding the target id for update/delete (default 'id')")
    bk.add_argument("--update-suffix", default=None, dest="update_suffix",
                    help="Path suffix for updates (default '/edit'; use '' for /{id})")
    bk.add_argument("--output", help="Write per-item JSONL results here")
    bk.add_argument("--dry-run", action="store_true",
                    help="Show planned requests without sending them")
    bk.add_argument("--stop-on-error", action="store_true",
                    help="Abort remaining items after the first failure")

    args = p.parse_args(argv)

    if args.cmd == "check":
        return cmd_check(args)
    if args.cmd in ("paginate", "get-all"):
        # Accept "paginate GET /tasks" or "paginate /tasks".
        if args.path2 is not None:
            args.method, args.path = args.method_or_path, args.path2
        else:
            args.method, args.path = "GET", args.method_or_path
        return cmd_paginate(args)
    if args.cmd == "bulk":
        return cmd_bulk(args)

    method = args.method if args.cmd == "request" else args.cmd.upper()
    return do_request(method, args.path, data=args.data, query=args.query,
                      file_path=args.file_path, raw=args.raw)


if __name__ == "__main__":
    sys.exit(main())
