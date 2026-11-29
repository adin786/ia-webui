"""A single-worker HTTP inbox for downloading individual Archive.org files."""

import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import threading
import time
import tomllib
import uuid
import zipfile
from collections import deque
from contextlib import suppress
from dataclasses import dataclass
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

CREDENTIALS = Path("/credentials")
STATE = Path("/state")
DOWNLOADS = Path("/downloads")
ASSETS = Path(__file__).parent
ITERATIONS = 600_000
SESSION_SECONDS = 8 * 60 * 60
SESSION_COOKIE = "__Host-ia-webui"
GIB = 1024**3
MAX_BYTES = 32 * GIB
MIN_FREE = 4 * GIB
ACTIVE = {"queued", "downloading", "importing", "pausing", "paused", "cancelling"}
TRANSITIONS = {
    "queued": {"pause": "paused", "cancel": "cancelled"},
    "downloading": {"pause": "pausing", "cancel": "cancelling"},
    "paused": {"resume": "queued", "cancel": "cancelled"},
}
ASSET_TYPES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/login": ("login.html", "text/html; charset=utf-8"),
    "/login.js": ("login.js", "text/javascript; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
}
PUBLIC_ASSETS = {"/login", "/login.js", "/app.css"}


class JobError(Exception):
    """A fixed diagnostic safe to show in the UI."""


@dataclass(frozen=True)
class Destination:
    label: str
    directory: Path
    extensions: frozenset[str] = frozenset()
    unpack_single_zip: bool = False


def relative_directory(root, value):
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or (root / path).resolve() != root / path:
        raise ValueError("Directories must be relative to /downloads and must not use symlinks.")
    return root / path


def load_destinations(root, config):
    rows = config.get("destinations", {"default": {"label": "Downloads", "directory": "."}})
    if not isinstance(rows, dict) or not 1 <= len(rows) <= 100:
        raise ValueError("Configure between 1 and 100 destinations.")
    default = config.get("default_destination", next(iter(rows)))
    show = config.get("show_destinations", len(rows) > 1)
    staging = relative_directory(root, config.get("staging", ".ia-webui-staging"))
    if staging == root or default not in rows or not isinstance(show, bool):
        raise ValueError("Invalid staging directory or destination selector configuration.")
    options = {}
    for key, value in rows.items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", key):
            raise ValueError("Invalid destination ID.")
        label = value["label"]
        directory = relative_directory(root, value["directory"])
        extensions = value.get("extensions", [])
        unpack = value.get("unpack_single_zip", False)
        if (
            not isinstance(label, str)
            or not 1 <= len(label) <= 100
            or not isinstance(extensions, list)
            or not all(isinstance(x, str) and re.fullmatch(r"\.[a-z0-9]+", x) for x in extensions)
            or not isinstance(unpack, bool)
            or directory.is_relative_to(staging)
        ):
            raise ValueError("Invalid destination label, directory, or file options.")
        options[key] = Destination(label, directory, frozenset(extensions), unpack)
    return options, default, show, staging


def password_digest(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password, salt, ITERATIONS)


def private_file(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
        raise RuntimeError(f"{path.name} must be a private (0400 or 0600) regular file.")
    return path


def safe_name(name):
    return (
        name not in {"", ".", ".."}
        and not name.startswith(".")
        and len(name.encode()) <= 255
        and not re.search(r'[\\/:*?"<>|\x00-\x1f\x7f]', name)
    )


def reported_total(output):
    # ia uses tqdm's byte units; the ZIP-member worker can report exact bytes.
    exact = re.findall(rb"IA_WEBUI_TOTAL=(\d{1,12})\n", output)
    if exact:
        total = int(exact[-1])
    else:
        matches = re.findall(
            rb"\|\s+\d+(?:\.\d+)?[kKMGTPEZY]?(?:iB)?/"
            rb"(\d+(?:\.\d+)?)([kKMGTPEZY]?)(?:iB)?\s+\[",
            output,
        )
        if not matches:
            return None
        number, prefix = matches[-1]
        magnitude = b" KMGTPEZY".index(prefix.upper() or b" ")
        total = round(float(number) * 1024**magnitude)
    return total if 0 < total <= MAX_BYTES else None


def check_file_type(name, destination, override=False):
    allowed = destination.extensions | ({".zip"} if destination.unpack_single_zip else set())
    if not override and destination.extensions and Path(name).suffix.lower() not in allowed:
        raise JobError("This file type is not accepted by the selected destination.")


def parse_link(url, destination, override=False):
    if not isinstance(url, str) or len(url) > 4096:
        raise JobError("Paste a valid file URL.")
    try:
        address = urlsplit(url.strip())
        parts = [unquote(part, errors="strict") for part in address.path.split("/")]
    except ValueError:
        raise JobError("Invalid Internet Archive file URL.") from None
    if (
        address.scheme != "https"
        or address.netloc.lower() != "archive.org"
        or address.query
        or address.fragment
        or len(parts) < 4
        or parts[:2] != ["", "download"]
        or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}", parts[2])
    ):
        raise JobError("Paste a direct https://archive.org/download/... file link.")
    path = parts[3:]
    outer = None
    if len(path) >= 2 and path[-2].lower().endswith(".zip"):
        outer = "/".join(path[:-1])
        member = path[-1].split("/")
        if not all(map(safe_name, path[:-1] + member)):
            raise JobError("Invalid ZIP member path.")
        name = member[-1]
        file = "/".join(member)
    else:
        if not all(map(safe_name, path)):
            raise JobError("Invalid Archive file path.")
        name = path[-1]
        file = "/".join(path)
    check_file_type(name, destination, override)
    return parts[2], file, outer


def prepare_file(source, directory, destination, override=False):
    if override or not destination.unpack_single_zip or source.suffix.lower() != ".zip":
        os.chmod(source, 0o644)
        return source
    try:
        with zipfile.ZipFile(source) as archive:
            candidates = [
                info
                for info in archive.infolist()
                if not info.is_dir()
                and (
                    not destination.extensions
                    or Path(info.filename).suffix.lower() in destination.extensions
                )
                and not info.filename.startswith("__MACOSX/")
            ]
            if len(candidates) != 1:
                raise JobError("ZIP must contain exactly one matching file.")
            member = candidates[0]
            parts = member.filename.split("/")
            if not all(safe_name(part) for part in parts) or stat.S_ISLNK(
                member.external_attr >> 16
            ):
                raise JobError("The ZIP contains an unsafe file entry.")
            if (
                not 0 < member.file_size <= MAX_BYTES
                or shutil.disk_usage(directory).free < member.file_size + MIN_FREE
            ):
                raise JobError("Not enough free disk space to unpack the file, or it is too large.")
            output = directory / parts[-1]
            with archive.open(member) as stream, output.open("xb") as target:
                shutil.copyfileobj(stream, target, 1024 * 1024)
                if target.tell() != member.file_size:
                    raise JobError("The extracted size did not match the ZIP.")
            os.chmod(output, 0o644)
            return output
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError):
        raise JobError("This ZIP is corrupt, encrypted, or uses unsupported compression.") from None


class Inbox:
    def __init__(self, state=STATE, downloads=DOWNLOADS, config=None, ia_config=None):
        config = config or {}
        self.queue_file = state / "queue.json"
        self.downloads = downloads
        self.ia_config = ia_config
        self.destinations, self.default, self.show_destinations, self.staging = load_destinations(
            downloads, config
        )
        self.allow_override = config.get("allow_extension_override", False)
        if not isinstance(self.allow_override, bool):
            raise ValueError("allow_extension_override must be a boolean.")
        self.staging.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.lock = threading.Condition()
        self.transfer = None
        self.sample = None
        self.jobs = json.loads(self.queue_file.read_text()) if self.queue_file.exists() else []
        for job in self.jobs:
            job.setdefault("destination", job.pop("platform", self.default))
            job.pop("total_size", None)
            if job["status"] == "pausing":
                job.update(status="paused", progress=None)
            elif job["status"] == "paused":
                continue
            elif job["status"] == "cancelling":
                job.update(status="cancelled", progress=None)
                shutil.rmtree(self.staging / job["id"], ignore_errors=True)
            elif job["status"] in ACTIVE:
                if job["status"] != "queued":
                    job["interruptions"] = job.get("interruptions", 0) + 1
                    if job["interruptions"] > 2:
                        job.update(
                            status="failed",
                            progress=None,
                            message="Download was interrupted repeatedly. It was not imported.",
                        )
                        shutil.rmtree(self.staging / job["id"], ignore_errors=True)
                        continue
                job.update(status="queued", progress=None)
            elif (folder := self.staging / job["id"]).exists():
                shutil.rmtree(folder)
            if job["status"] == "done" and "saved_size" not in job:
                destination = self.destinations.get(job["destination"])
                name = self.saved_filename(job)
                if (
                    destination
                    and name
                    and destination.directory.resolve() == destination.directory
                ):
                    with suppress(OSError):
                        info = (destination.directory / name).lstat()
                        if stat.S_ISREG(info.st_mode):
                            job["saved_size"] = info.st_size
        self.save()

    def save(self):
        temp = self.queue_file.with_suffix(".tmp")
        temp.write_text(json.dumps(self.jobs))
        temp.replace(self.queue_file)

    def check_override(self, override):
        if not isinstance(override, bool) or (override and not self.allow_override):
            raise JobError("The file-type override is not enabled.")

    def add(self, url, key=None, override=False):
        self.check_override(override)
        key = key if self.show_destinations and key is not None else self.default
        if not isinstance(key, str) or key not in self.destinations:
            raise JobError("Choose a configured destination.")
        item, file, outer = parse_link(url, self.destinations[key], override)
        with self.lock:
            active = [job for job in self.jobs if job["status"] in ACTIVE]
            self.check_queue_capacity(active, item, file, key, outer)
            history = [job for job in self.jobs if job["status"] not in ACTIVE][-30:]
            self.jobs = history + active
            self.jobs.append(
                {
                    "id": uuid.uuid4().hex,
                    "item": item,
                    "file": file,
                    "outer": outer,
                    "destination": key,
                    "keep_as_is": override,
                    "status": "queued",
                    "progress": None,
                    "message": "",
                }
            )
            self.save()
            self.lock.notify()

    def check_queue_capacity(self, active, item, file, key, outer):
        if len(active) >= 20:
            raise JobError("Queue is full. Wait for a download to finish.")
        if any(
            (job["item"], job["file"], job["destination"], job.get("outer"))
            == (item, file, key, outer)
            for job in active
        ):
            raise JobError("This file is already queued.")

    def snapshot(self):
        with self.lock:
            items = []
            for job in reversed(self.jobs):
                item = {
                    **{k: job[k] for k in ("id", "status", "destination", "message", "progress")},
                    "name": job["file"].rsplit("/", 1)[-1],
                    "speed": None,
                    "downloaded": None,
                    "keep_as_is": job.get("keep_as_is", False),
                    "size": job.get("saved_size")
                    if job["status"] == "done"
                    else job.get("total_size"),
                }
                if job["status"] in {"downloading", "paused", "pausing"}:
                    item["downloaded"] = self.downloaded_bytes(job)
                    if job["status"] == "downloading":
                        item["speed"] = self.sample_speed(job["id"], item["downloaded"])
                items.append(item)
            return items

    def clear_history(self, job_id=None):
        with self.lock:
            removed = [
                job
                for job in self.jobs
                if job["status"] not in ACTIVE and (job_id is None or job["id"] == job_id)
            ]
            if job_id is not None and not removed:
                raise JobError("Only finished entries can be removed from history.")
            self.jobs = [job for job in self.jobs if job not in removed]
            self.save()
            return len(removed)

    def downloaded_bytes(self, job):
        part = self.staging / job["id"] / "download" / job["file"]
        try:
            return part.stat().st_size
        except FileNotFoundError:
            return 0

    def sample_speed(self, job_id, total):
        now = time.monotonic()
        if self.sample and self.sample[0] == job_id:
            _, then, previous, rate = self.sample
            # Multiple open tabs shouldn't reset each other's measurement window.
            if now - then < 2:
                return rate
            rate = round(max(0, total - previous) / (now - then))
        else:
            rate = None
        self.sample = (job_id, now, total, rate)
        return rate

    def control(self, job_id, action):
        with self.lock:
            job = next((job for job in self.jobs if job["id"] == job_id), None)
            if job is None:
                raise JobError("Download not found.")
            if action == "retry":
                if job["status"] != "failed":
                    raise JobError("Only failed downloads can be retried.")
                key = job["destination"]
                if key not in self.destinations:
                    raise JobError("This destination is no longer configured.")
                active = [candidate for candidate in self.jobs if candidate["status"] in ACTIVE]
                self.check_queue_capacity(active, job["item"], job["file"], key, job.get("outer"))
                job.update(status="queued", progress=None, message="", interruptions=0)
                job.pop("total_size", None)
                self.jobs.remove(job)
                self.jobs.append(job)
                self.save()
                self.lock.notify()
                return
            status = TRANSITIONS.get(job["status"], {}).get(action)
            if status is None:
                raise JobError("This action is not available for the current download state.")
            job.update(status=status, progress=None, message="")
            self.save()
            if status in {"pausing", "cancelling"} and self.transfer is not None:
                with suppress(ProcessLookupError):
                    self.transfer.terminate()
            elif status == "cancelled":
                shutil.rmtree(self.staging / job_id, ignore_errors=True)
            elif status == "queued":
                self.lock.notify()

    def move(self, job_id, key, override=False):
        self.check_override(override)
        if not isinstance(key, str) or key not in self.destinations:
            raise JobError("Choose a configured destination.")
        with self.lock:
            job = next((job for job in self.jobs if job["id"] == job_id), None)
            if job is None:
                raise JobError("Download not found.")
            if job["status"] not in {"queued", "paused", "failed", "done"}:
                raise JobError("Pause the download before changing its destination.")
            if job["status"] == "done":
                self.move_finished(job, key, override)
                return
            check_file_type(job["file"], self.destinations[key], override)
            if key != job["destination"] and any(
                (j["item"], j["file"], j["destination"], j.get("outer"))
                == (job["item"], job["file"], key, job.get("outer"))
                for j in self.jobs
                if j["status"] in ACTIVE
            ):
                raise JobError("This file is already queued for that destination.")
            self.update(job, destination=key, keep_as_is=override)

    def move_finished(self, job, key, override):
        original = self.destinations.get(job["destination"])
        destination = self.destinations[key]
        if original is None:
            raise JobError("The original destination is no longer configured.")
        name = self.saved_filename(job)
        if not name:
            raise JobError("The saved filename could not be identified.")
        # A move never extracts or transforms a completed file.
        if (
            not override
            and destination.extensions
            and Path(name).suffix.lower() not in destination.extensions
        ):
            raise JobError("This file type is not accepted by the selected destination.")
        if original.directory.resolve() != original.directory or (
            destination.directory.resolve() != destination.directory
        ):
            raise JobError("The source or destination uses a symbolic link.")
        source, target = (d.directory / name for d in (original, destination))
        try:
            info = source.lstat()
            if not stat.S_ISREG(info.st_mode):
                raise JobError("The original file is not a regular file.")
            fingerprint = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]
            if job.get("saved_identity", fingerprint) != fingerprint:
                raise JobError("The original file has changed. Nothing was moved.")
            if source == target:
                self.update(job, destination=key)
                return
            destination.directory.mkdir(parents=True, exist_ok=True)
            os.link(source, target, follow_symlinks=False)
        except FileExistsError:
            raise JobError("The destination already contains that filename.") from None
        except OSError:
            raise JobError("Could not move the saved file. Check that it still exists.") from None
        try:
            source.unlink()
        except OSError:
            target.unlink(missing_ok=True)
            raise JobError("Could not remove the original; the move was undone.") from None
        self.update(
            job,
            destination=key,
            saved_name=name,
            saved_size=info.st_size,
            saved_identity=fingerprint,
            message=f"Imported {name}",
        )

    @staticmethod
    def saved_filename(job):
        message = job.get("message", "")
        name = job.get("saved_name") or (
            message.removeprefix("Imported ") if message.startswith("Imported ") else ""
        )
        return name if safe_name(name) else None

    def check_download_state(self, job):
        if job["status"] in {"pausing", "cancelling"}:
            raise JobError("Transfer stopped.")

    def update(self, job, **changes):
        with self.lock:
            job.update(changes)
            self.save()

    def download(self, job, area):
        source = area / job["file"]
        if shutil.disk_usage(area).free < MIN_FREE:
            raise JobError("Less than 4 GiB of free disk space remains.")
        config_args = []
        if self.ia_config:
            try:
                config_args = ["-c", str(private_file(self.ia_config))]
            except (OSError, RuntimeError):
                raise JobError("Archive session file is missing or not private.") from None
        command = [
            "ia",
            *config_args,
            "download",
            "--no-directories",
            "--destdir",
            str(area),
            "--timeout",
            "30",
            "--retries",
            "2",
            f"{job['item']}/{job['file']}",
        ]
        if outer := job.get("outer"):
            command = [
                sys.executable,
                str(ASSETS / "zip_member.py"),
                job["item"],
                outer,
                job["file"],
                str(source),
                *([str(self.ia_config)] if self.ia_config else []),
            ]
        with self.lock:
            self.check_download_state(job)
            resumed = self.downloaded_bytes(job) > 0
            self.transfer = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
            )
        try:
            with self.transfer as cli:
                tail = b""
                while chunk := cli.stderr.read1(4096):
                    tail = (tail + chunk)[-4096:]
                    if (not resumed or job.get("outer")) and (total := reported_total(tail)):
                        with self.lock:
                            job["total_size"] = total
                    # The CLI reports percent of the remaining HTTP response on resume.
                    if not resumed and b"|" in chunk:
                        matches = re.findall(rb"(?<!\d)(\d{1,3})%\|", tail)
                        if matches:
                            with self.lock:
                                if job["status"] == "downloading":
                                    job["progress"] = min(int(matches[-1]), 99)
                    if (
                        self.downloaded_bytes(job) > MAX_BYTES
                        or shutil.disk_usage(area).free < MIN_FREE
                    ):
                        cli.kill()
                        raise JobError("Download stopped: file too large or disk space is low.")
                if cli.wait() or not source.is_file() or source.stat().st_size == 0:
                    if re.search(rb"\b(401|403)\b", tail):
                        raise JobError("Archive denied access. Configure or renew its session.")
                    raise JobError("Download failed. Check the file link or try again later.")
        finally:
            with self.lock:
                self.transfer = None
        if source.stat().st_size > MAX_BYTES:
            raise JobError("The file exceeds the 32 GiB limit.")
        return source

    def run_job(self, job, folder):
        area = folder / "download"
        unpacked = folder / "unpacked"
        destination = self.destinations.get(job["destination"])
        if destination is None:
            raise JobError("This destination is no longer configured.")
        library = destination.directory
        if library.resolve() != library:
            raise JobError("The destination uses a symbolic link. Nothing was imported.")
        # If the process was interrupted just after publishing, the completed
        # target already points to the staged inode. Do not extract it again.
        for staged in [area / job["file"], *unpacked.glob("*")]:
            target = library / staged.name
            if staged.is_file() and target.is_file() and target.samefile(staged):
                return staged.name
        area.mkdir(parents=True, mode=0o700, exist_ok=True)
        source = self.download(job, area)
        with self.lock:
            self.check_download_state(job)
            self.update(job, status="importing", progress=None)
        if unpacked.exists():
            shutil.rmtree(unpacked)
        unpacked.mkdir()
        ready = prepare_file(source, unpacked, destination, job.get("keep_as_is", False))
        library.mkdir(parents=True, exist_ok=True)
        target = library / ready.name
        try:
            os.link(ready, target)
        except FileExistsError:
            if not target.samefile(ready):
                raise JobError("That file already exists. It was not overwritten.") from None
        return ready.name

    def work(self):
        while True:
            with self.lock:
                self.lock.wait_for(lambda: any(j["status"] == "queued" for j in self.jobs))
                job = next(j for j in self.jobs if j["status"] == "queued")
                job.update(status="downloading", progress=None)
                self.sample = (job["id"], time.monotonic(), self.downloaded_bytes(job), None)
                self.save()
            folder = self.staging / job["id"]
            try:
                name = self.run_job(job, folder)
            except JobError as error:
                outcome = ("failed", str(error))
            except OSError:
                outcome = ("failed", "Unable to write the finished file.")
            else:
                outcome = ("done", f"Imported {name}")
            with self.lock:
                status, message = {
                    "pausing": ("paused", ""),
                    "cancelling": ("cancelled", ""),
                }.get(job["status"], outcome)
                if status not in {"paused", "done"}:
                    job.pop("total_size", None)
                self.update(
                    job,
                    status=status,
                    progress=100 if status == "done" else None,
                    message=message,
                    **self.saved_file(job, name) if status == "done" else {},
                )
                if status != "paused":
                    shutil.rmtree(folder, ignore_errors=True)

    def saved_file(self, job, name):
        saved = {"saved_name": name}
        with suppress(OSError):
            info = (self.destinations[job["destination"]].directory / name).stat()
            saved["saved_identity"] = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]
            saved["saved_size"] = info.st_size
        return saved


class Server(ThreadingHTTPServer):
    daemon_threads = True
    slots = threading.BoundedSemaphore(12)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class Sessions:
    def __init__(self):
        self.lock = threading.Lock()
        self.tokens = {}
        self.attempts = deque()

    def allow_attempt(self):
        now = time.monotonic()
        with self.lock:
            while self.attempts and now - self.attempts[0] >= 60:
                self.attempts.popleft()
            if len(self.attempts) >= 8:
                return False
            self.attempts.append(now)
            return True

    def create(self):
        token = secrets.token_urlsafe(32)
        now = time.monotonic()
        with self.lock:
            self.tokens = {key: expiry for key, expiry in self.tokens.items() if expiry > now}
            if len(self.tokens) >= 16:
                self.tokens.pop(next(iter(self.tokens)))
            self.tokens[token] = now + SESSION_SECONDS
        return token

    def valid(self, token):
        with self.lock:
            return self.tokens.get(token, 0) > time.monotonic()

    def revoke(self, token):
        with self.lock:
            self.tokens.pop(token, None)


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, *_):
        pass  # Never log URLs, job names or headers.

    def respond(self, status, body, content_type="application/json", headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
        )
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def json_response(self, status, data, headers=None):
        self.respond(status, json.dumps(data).encode(), headers=headers)

    def token(self):
        header = self.headers.get("Cookie", "")
        if len(header) <= 8192:
            try:
                value = SimpleCookie(header).get(SESSION_COOKIE)
            except CookieError:
                pass
            else:
                if value and re.fullmatch(r"[a-zA-Z0-9_-]{43}", value.value):
                    return value.value
        return ""

    def session_cookie(self, value, max_age):
        return (
            f"{SESSION_COOKIE}={value}; Path=/; Max-Age={max_age}; "
            "Secure; HttpOnly; SameSite=Strict"
        )

    def serve_asset(self):
        file, content_type = ASSET_TYPES[self.path]
        self.respond(200, (ASSETS / file).read_bytes(), content_type)

    def signed_in(self, token):
        return self.server.auth is None or self.server.sessions.valid(token)

    def do_GET(self):
        if self.path == "/login" and self.server.auth is None:
            self.respond(303, b"", headers={"Location": "/"})
            return
        if self.path in PUBLIC_ASSETS:
            self.serve_asset()
            return
        if not self.signed_in(self.token()):
            if self.path == "/":
                self.respond(303, b"", headers={"Location": "/login"})
            else:
                self.json_response(401, {"error": "Please sign in."})
            return
        if self.path in ASSET_TYPES:
            self.serve_asset()
        elif self.path == "/api/jobs":
            self.json_response(200, self.server.inbox.snapshot())
        elif self.path == "/api/destinations":
            inbox = self.server.inbox
            self.json_response(
                200,
                {
                    "default": inbox.default,
                    "show": inbox.show_destinations,
                    "items": [{"id": k, "label": v.label} for k, v in inbox.destinations.items()],
                    "web_login": self.server.auth is not None,
                    "allow_override": inbox.allow_override,
                },
            )
        else:
            self.json_response(404, {"error": "Not found."})

    def do_POST(self):
        control = re.fullmatch(r"/api/jobs/([a-f0-9]{32})/(pause|resume|cancel|retry)", self.path)
        move = re.fullmatch(r"/api/jobs/([a-f0-9]{32})/move", self.path)
        history = re.fullmatch(r"/api/history(?:/([a-f0-9]{32}))?/clear", self.path)
        if (
            not control
            and not move
            and not history
            and self.path not in {"/api/login", "/api/logout", "/api/jobs"}
        ):
            self.json_response(404, {"error": "Not found."})
            return
        if self.headers.get("Origin") not in self.server.origins:
            self.json_response(403, {"error": "Open the app using its configured address."})
            return
        if self.headers.get_content_type() != "application/json":
            self.json_response(415, {"error": "Expected JSON."})
            return
        token = self.token()
        if self.path in {"/api/login", "/api/logout"} and self.server.auth is None:
            self.json_response(404, {"error": "Built-in login is disabled."})
            return
        if self.path != "/api/login" and not self.signed_in(token):
            self.json_response(401, {"error": "Please sign in."})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 8192:
                raise ValueError
            data = json.loads(self.rfile.read(size))
            if self.path == "/api/login":
                self.login(data)
                return
            if self.path == "/api/logout":
                self.server.sessions.revoke(token)
                self.json_response(
                    200, {"signedOut": True}, {"Set-Cookie": self.session_cookie("", 0)}
                )
                return
            if control:
                self.server.inbox.control(*control.groups())
                self.json_response(200, {"updated": True})
                return
            if history:
                self.json_response(200, {"removed": self.server.inbox.clear_history(history[1])})
                return
            if move:
                self.server.inbox.move(move[1], data["destination"], data.get("override", False))
                self.json_response(200, {"updated": True})
                return
            self.server.inbox.add(data["url"], data.get("destination"), data.get("override", False))
        except (ValueError, KeyError, TypeError, AttributeError):
            self.json_response(400, {"error": "Invalid submission."})
        except JobError as error:
            self.json_response(400, {"error": str(error)})
        else:
            self.json_response(202, {"queued": True})

    def login(self, data):
        username, password = data["username"], data["password"]
        if not isinstance(username, str) or not isinstance(password, str):
            raise ValueError
        if not self.server.sessions.allow_attempt():
            self.json_response(
                429,
                {"error": "Too many sign-in attempts. Try again in a minute."},
                {"Retry-After": "60"},
            )
            return
        user, salt, digest = self.server.auth
        valid_password = len(password) <= 128 and hmac.compare_digest(
            password_digest(password.encode(), salt), digest
        )
        if not valid_password or not hmac.compare_digest(username.encode(), user):
            self.json_response(401, {"error": "Incorrect username or password."})
            return
        self.server.sessions.revoke(self.token())
        cookie = self.session_cookie(self.server.sessions.create(), SESSION_SECONDS)
        self.json_response(200, {"signedIn": True}, {"Set-Cookie": cookie})


def load_auth():
    mode = os.environ.get("WEB_AUTH_MODE", "local")
    if mode == "proxy":
        return None
    if mode != "local":
        raise RuntimeError("WEB_AUTH_MODE must be local or proxy.")
    auth_file = Path(os.environ.get("WEB_AUTH_FILE", "/credentials/web.json"))
    auth = json.loads(private_file(auth_file).read_text())
    if (
        auth["iterations"] != ITERATIONS
        or len(bytes.fromhex(auth["salt"])) != 16
        or len(bytes.fromhex(auth["digest"])) != 32
    ):
        raise RuntimeError("Invalid web credential file; run web setup.")
    return auth["username"].encode(), bytes.fromhex(auth["salt"]), bytes.fromhex(auth["digest"])


def load_config(path):
    if not path:
        return {}
    file = Path(path)
    with file.open("rb") as stream:
        return tomllib.load(stream)


def main():
    os.umask(0o077)
    auth = load_auth()
    with Server(("0.0.0.0", 8080), Handler) as server:
        server.auth = auth
        server.sessions = Sessions()
        server.origins = {
            origin.strip() for origin in os.environ["PUBLIC_ORIGIN"].split(",") if origin.strip()
        }
        config = load_config(os.environ.get("APP_CONFIG_FILE"))
        ia_file = os.environ.get("IA_CONFIG_FILE")
        server.inbox = Inbox(config=config, ia_config=Path(ia_file) if ia_file else None)
        threading.Thread(target=server.inbox.work, daemon=True).start()
        server.serve_forever()


if __name__ == "__main__":
    main()
