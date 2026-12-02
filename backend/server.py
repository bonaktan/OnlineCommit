"""Run the OnlineCommit HTTP service or administer local accounts."""

import argparse
import base64
import binascii
import getpass
import hashlib
import hmac
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import mimetypes
import os
from pathlib import Path
import re
import secrets
import tempfile
from threading import BoundedSemaphore, Lock
from time import monotonic
from urllib.parse import unquote, urlsplit

from .repository import AppError, GitHub, Submissions, asset_path


ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "frontend" / "dist"
SESSION_AGE = 8 * 60 * 60
FILE_LIMIT = 20 * 1024 * 1024
BATCH_LIMIT = 40 * 1024 * 1024
BODY_LIMIT = 55 * 1024 * 1024
USER_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]{0,38}")
COOKIE = "onlinecommit_session"


def load_accounts(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1).hex()


def update_account(path, username, remove):
    if not USER_PATTERN.fullmatch(username):
        raise SystemExit("Use 1–39 lowercase letters, numbers, or hyphens, starting with a letter or number.")
    accounts = load_accounts(path)
    if remove:
        if accounts.pop(username, None) is None:
            raise SystemExit("Account not found.")
    else:
        password = getpass.getpass("Password: ")
        if not 12 <= len(password) <= 256:
            raise SystemExit("Use a password with 12–256 characters.")
        if password != getpass.getpass("Confirm password: "):
            raise SystemExit("Passwords do not match.")
        salt = secrets.token_bytes(16)
        accounts[username] = {"salt": salt.hex(), "hash": password_hash(password, salt)}
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temp:
        temporary = Path(temp.name)
        try:
            json.dump(accounts, temp, indent=2)
            temp.flush()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    print(f"{'Removed' if remove else 'Saved'} account {username}.")


def decode_batch(payload):
    items = payload.get("files")
    if not isinstance(items, list) or not 1 <= len(items) <= 32:
        raise AppError(400, "Choose between 1 and 32 files.")
    files = {}
    total = 0
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("data"), str):
            raise AppError(400, "Each file needs a destination and base64 content.")
        path = asset_path(item.get("path"))
        if path in files:
            raise AppError(400, f"More than one file uses {path}.")
        encoded = item["data"]
        if len(encoded) > 4 * ((FILE_LIMIT + 2) // 3):
            raise AppError(413, "Each file must be 20 MiB or smaller.")
        try:
            data = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error) as error:
            raise AppError(400, f"Invalid base64 content for {path}.") from error
        total += len(data)
        if len(data) > FILE_LIMIT or total > BATCH_LIMIT:
            raise AppError(413, "Files must be at most 20 MiB each and 40 MiB together.")
        files[path] = data

    for path in files:
        parts = path.split("/")
        if any("/".join(parts[:count]) in files for count in range(2, len(parts))):
            raise AppError(400, "A destination cannot be both a file and a directory.")
    return files


class Accounts:
    def __init__(self, path):
        self.path = path
        self.sessions = {}
        self.attempts = {}
        self.lock = Lock()
        self.dummy = {"salt": secrets.token_hex(16), "hash": secrets.token_hex(64)}

    def login(self, username, password, address, previous):
        if not isinstance(username, str) or not USER_PATTERN.fullmatch(username):
            raise AppError(401, "Invalid username or password.")
        if not isinstance(password, str) or not 1 <= len(password) <= 256:
            raise AppError(401, "Invalid username or password.")
        now = monotonic()
        keys = (("account", username), ("address", address))
        with self.lock:
            self.attempts = {
                key: (count, end) for key, (count, end) in self.attempts.items() if end > now
            }
            if len(self.attempts) > 8192:
                raise AppError(429, "Too many login attempts. Try again in 5 minutes.")
            for key in keys:
                if self.attempts.get(key, (0, 0))[0] >= 8:
                    raise AppError(429, "Too many login attempts. Try again in 5 minutes.")
            for key in keys:
                count, end = self.attempts.get(key, (0, now + 300))
                self.attempts[key] = (count + 1, end)
        record = load_accounts(self.path).get(username, self.dummy)
        try:
            digest = password_hash(password, bytes.fromhex(record["salt"]))
        except UnicodeEncodeError as error:
            raise AppError(401, "Invalid username or password.") from error
        if not hmac.compare_digest(record["hash"], digest):
            raise AppError(401, "Invalid username or password.")
        token = secrets.token_urlsafe(32)
        with self.lock:
            self.sessions = {
                key: value for key, value in self.sessions.items() if value[2] > now
            }
            self.sessions.pop(previous, None)
            self.sessions[token] = (username, digest, now + SESSION_AGE)
            self.attempts.pop(keys[0], None)
            self.attempts.pop(keys[1], None)
        return token

    def username(self, token):
        with self.lock:
            session = self.sessions.get(token)
        if session:
            username, digest, end = session
            record = load_accounts(self.path).get(username)
            if end > monotonic() and record and record["hash"] == digest:
                return username
            self.logout(token)
        raise AppError(401, "Sign in to continue.")

    def logout(self, token):
        with self.lock:
            self.sessions.pop(token, None)


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(30)
        super().setup()

    def send_json(self, status, data, cookie=None):
        body = json.dumps(data, ensure_ascii=True).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        if cookie is not None:
            secure = "; Secure" if self.server.secure else ""
            age = SESSION_AGE if cookie else 0
            self.send_header("Set-Cookie", f"{COOKIE}={cookie}; Path=/; HttpOnly; SameSite=Strict; Max-Age={age}{secure}")
        self.end_headers()
        self.wfile.write(body)

    def token(self):
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
        except CookieError:
            return None
        return cookie[COOKIE].value if COOKIE in cookie else None

    def payload(self):
        if self.headers.get_content_type() != "application/json":
            raise AppError(415, "Send the request as application/json.")
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or not lengths[0].isdigit() or self.headers.get("Transfer-Encoding"):
            raise AppError(400, "A valid Content-Length is required.")
        if len(lengths[0]) > 12 or int(lengths[0]) > BODY_LIMIT:
            raise AppError(413, "The request exceeds the upload limit.")
        try:
            payload = json.loads(self.rfile.read(int(lengths[0])))
        except (ValueError, RecursionError) as error:
            raise AppError(400, "Invalid JSON body.") from error
        if not isinstance(payload, dict):
            raise AppError(400, "Expected a JSON object.")
        return payload

    def do_GET(self):
        self.handle_request(self.get)

    def do_POST(self):
        self.handle_request(self.post)

    def handle_request(self, handler):
        try:
            handler(urlsplit(self.path).path)
        except AppError as error:
            self.send_json(error.status, {"error": str(error)})
        except (BrokenPipeError, ConnectionError, TimeoutError):
            pass
        except Exception:
            logging.exception("OnlineCommit request failed")
            self.send_json(500, {"error": "The server could not complete the request."})

    def get(self, path):
        if path == "/api/session":
            self.send_session(self.token())
        elif path == "/":
            self.static(STATIC / "index.html")
        elif path.startswith("/api/"):
            raise AppError(404, "Endpoint not found.")
        else:
            resolved = (STATIC / unquote(path).lstrip("/")).resolve()
            if not resolved.is_relative_to(STATIC) or not resolved.is_file():
                raise AppError(404, "File not found.")
            self.static(resolved)

    def send_session(self, token, set_cookie=False):
        username = self.server.accounts.username(token)
        self.send_json(200, {
            "username": username,
            "branch": f"assets/{username}",
            "repository": self.server.submissions.github.repository,
        }, token if set_cookie else None)

    def static(self, path):
        if not path.is_file():
            raise AppError(404, "Build the frontend before serving it.")
        content = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(path)[0] or "application/octet-stream")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def post(self, path):
        if self.headers.get("Origin") not in self.server.origins:
            raise AppError(403, "This request must come from the configured OnlineCommit origin.")
        if path == "/api/logout":
            self.server.accounts.logout(self.token())
            self.send_json(200, {}, "")
            return
        if not self.server.capacity.acquire(blocking=False):
            raise AppError(503, "The service is busy. Try again shortly.")
        try:
            self.post_limited(path)
        finally:
            self.server.capacity.release()

    def post_limited(self, path):
        if path == "/api/login":
            payload = self.payload()
            token = self.server.accounts.login(
                payload.get("username"), payload.get("password"), self.client_address[0], self.token(),
            )
            self.send_session(token, set_cookie=True)
            return
        if path not in {"/api/preview", "/api/submit"}:
            raise AppError(404, "Endpoint not found.")
        username = self.server.accounts.username(self.token())
        payload = self.payload()
        files = decode_batch(payload)
        if path == "/api/preview":
            from .render import review_batch

            result = self.server.submissions.preview(username, files, review_batch)
        else:
            with self.server.submit_lock:
                result = self.server.submissions.submit(username, files, payload.get("snapshot"))
        self.send_json(HTTPStatus.OK, result)


def main():
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command")
    account = subparsers.add_parser("account", help="add, update, or remove a collaborator")
    account.add_argument("username")
    account.add_argument("--remove", action="store_true")
    options = parser.parse_args()
    accounts = Path(os.getenv("ONLINECOMMIT_ACCOUNTS", ".onlinecommit-accounts.json"))
    if options.command == "account":
        update_account(accounts, options.username, options.remove)
        return
    token = os.getenv("ONLINECOMMIT_GITHUB_TOKEN")
    if not token:
        raise SystemExit("Set ONLINECOMMIT_GITHUB_TOKEN before starting the server.")
    bind = os.getenv("ONLINECOMMIT_BIND", "127.0.0.1")
    port = int(os.getenv("ONLINECOMMIT_PORT", "8000"))
    origins = {origin.strip() for origin in os.getenv("ONLINECOMMIT_ORIGIN", f"http://127.0.0.1:{port}").split(",")}
    parsed = [urlsplit(origin) for origin in origins]
    secure = all(origin.scheme == "https" for origin in parsed)
    if any(
        origin.scheme not in {"http", "https"} or not origin.hostname or origin.username is not None
        or origin.path or origin.query or origin.fragment for origin in parsed
    ):
        raise SystemExit("ONLINECOMMIT_ORIGIN must contain comma-separated origins without paths.")
    loopback = {"127.0.0.1", "localhost", "::1"}
    if not secure and (
        bind not in loopback or any(origin.scheme != "http" or origin.hostname not in loopback for origin in parsed)
    ):
        raise SystemExit("HTTP mode is available only on loopback. Configure HTTPS for remote access.")
    github = GitHub(os.getenv("ONLINECOMMIT_REPOSITORY", "bonaktan/DND"), token)
    secret = os.getenv("ONLINECOMMIT_SECRET")
    with ThreadingHTTPServer((bind, port), Handler) as server:
        server.accounts = Accounts(accounts)
        server.submissions = Submissions(github, secret.encode() if secret else secrets.token_bytes(32))
        server.origins = origins
        server.secure = secure
        server.capacity = BoundedSemaphore(4)
        server.submit_lock = Lock()
        print(f"OnlineCommit is listening on {bind}:{port}.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
