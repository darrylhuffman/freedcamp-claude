#!/usr/bin/env python3
"""
fc.py — a tiny, dependency-free Freedcamp API v1 client.

Freedcamp signs every request with an HMAC-SHA1 hash so the secret never
travels over the wire. Getting that signature right (and remembering to attach
api_key/timestamp/hash to *every* call) is the fiddly part, so this script owns
it. You give it a method + path (+ optional JSON body) and it handles auth,
encoding, and pretty-printing the response.

Auth (from the official docs):
    hash = hmac_sha1( api_key + timestamp, api_secret )
    timestamp = current unix time in SECONDS
Attach api_key, timestamp, hash as query-string params on every request.
Read-only GETs on public data work with just api_key, but signing always works,
so we always sign.

Credentials come from the environment:
    FREEDCAMP_API_KEY      (required)
    FREEDCAMP_API_SECRET   (required for writes; optional for public reads)

Usage:
    # Generic — works for ANY endpoint, current or future:
    fc.py request GET  /projects
    fc.py request GET  /tasks --query project_id=123 --query limit=50
    fc.py request POST /tasks --data '{"project_id":123,"list_id":45,"title":"Ship it"}'
    fc.py request POST /tasks/987 --data '{"title":"Renamed"}'   # update (POST to item id)
    fc.py request DELETE /tasks/987
    fc.py request POST /files --data '{"project_id":123}' --file ./report.pdf

    # Convenience wrappers (thin sugar over `request`):
    fc.py get  /projects
    fc.py post /tasks --data '{...}'
    fc.py check                      # verify credentials + connectivity

Notes:
  * Write bodies are sent as form fields: a single `data` field containing the
    JSON string (plus an optional `file` part for uploads). This is exactly what
    the Freedcamp API expects — do NOT send a raw JSON request body.
  * On Freedcamp, "create" is POST to the collection (/tasks), "update" is POST
    to the item (/tasks/{id}), and "delete" is DELETE to the item. Some
    endpoints also accept PUT — POST is the reliable default.
  * Exit code is non-zero when the HTTP status or the response envelope's
    http_code indicates an error, so callers can detect failures.
"""

import argparse
import hashlib
import hmac
import io
import json
import mimetypes
import os
import sys
import time
import urllib.parse
import urllib.request
import urllib.error

BASE_URL = "https://freedcamp.com/api/v1"


def _fail(msg, code=1):
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(code)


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
    """Return the api_key/timestamp/hash params for a signed request."""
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


def _build_url(path, query, auth):
    if not path.startswith("/"):
        path = "/" + path
    params = []
    for item in query or []:
        if "=" not in item:
            _fail(f"--query expects key=value, got: {item!r}")
        k, v = item.split("=", 1)
        params.append((k, v))  # list of pairs so repeated keys (status[]) survive
    params.extend(auth.items())
    if not params:
        return f"{BASE_URL}{path}"
    return f"{BASE_URL}{path}?{urllib.parse.urlencode(params)}"


def _multipart(data_json, file_path, extra_fields=None):
    """Build a multipart/form-data body: auth fields + `data` + optional `file`."""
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


def do_request(method, path, data=None, query=None, file_path=None, raw=False):
    method = method.upper()
    is_write = method in ("POST", "PUT", "PATCH")
    needs_secret = method != "GET"
    api_key, api_secret = _credentials(require_secret=needs_secret)
    auth = _auth_params(api_key, api_secret)

    # Validate JSON early so we fail with a clear message, not a server 500.
    if data is not None:
        try:
            json.loads(data)
        except json.JSONDecodeError as e:
            _fail(f"--data is not valid JSON: {e}")

    body = None
    headers = {"Accept": "application/json"}

    if is_write:
        # Freedcamp's reference clients send the auth params as form fields on
        # writes (alongside the `data` field), not in the query string — so we
        # match that. The query string carries only user-supplied filters.
        url = _build_url(path, query, {})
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
        # GET / DELETE: auth rides in the query string; no body.
        url = _build_url(path, query, auth)

    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            status = resp.status
            payload = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        status = e.code
        payload = e.read().decode("utf-8", errors="replace")
    except urllib.error.URLError as e:
        _fail(f"network error contacting Freedcamp: {e.reason}")

    if raw:
        print(payload)
    else:
        try:
            print(json.dumps(json.loads(payload), indent=2, ensure_ascii=False))
        except json.JSONDecodeError:
            print(payload)

    # Surface API-level errors via exit code. Freedcamp wraps responses as
    # {"http_code": ..., "http_message": ..., "msg": ..., "data": ...}.
    api_code = None
    try:
        api_code = json.loads(payload).get("http_code")
    except (json.JSONDecodeError, AttributeError):
        pass
    ok = 200 <= status < 300 and (api_code is None or 200 <= int(api_code) < 300)
    return 0 if ok else 2


def cmd_check(_args):
    """Confirm credentials sign correctly and the API is reachable."""
    api_key, api_secret = _credentials(require_secret=False)
    print(
        f"api_key: set ({api_key[:4]}…)  "
        f"api_secret: {'set' if api_secret else 'NOT set'}",
        file=sys.stderr,
    )
    print("Calling GET /sessions/current …", file=sys.stderr)
    return do_request("GET", "/sessions/current")


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="fc.py", description="Dependency-free Freedcamp API v1 client."
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_common(sp, with_method):
        if with_method:
            sp.add_argument("method", help="HTTP method: GET/POST/PUT/DELETE")
        sp.add_argument("path", help="Endpoint path, e.g. /tasks or /tasks/123")
        sp.add_argument("--data", help="JSON string sent as the `data` form field")
        sp.add_argument(
            "--query", action="append", metavar="k=v",
            help="Query-string param (repeatable), e.g. --query project_id=123",
        )
        sp.add_argument("--file", dest="file_path", help="Path to a file to upload")
        sp.add_argument("--raw", action="store_true", help="Print response unformatted")

    sp = sub.add_parser("request", help="Make any signed request")
    add_common(sp, with_method=True)

    for verb in ("get", "post", "put", "delete"):
        spv = sub.add_parser(verb, help=f"Shortcut for `request {verb.upper()}`")
        add_common(spv, with_method=False)

    sub.add_parser("check", help="Verify credentials + connectivity")

    args = p.parse_args(argv)

    if args.cmd == "check":
        return cmd_check(args)
    method = args.method if args.cmd == "request" else args.cmd.upper()
    return do_request(
        method, args.path, data=args.data, query=args.query,
        file_path=args.file_path, raw=args.raw,
    )


if __name__ == "__main__":
    sys.exit(main())
