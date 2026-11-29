import http.client
import json
import tempfile
import threading
import tomllib
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from app import (
    Handler,
    Inbox,
    JobError,
    Server,
    Sessions,
    load_config,
    load_destinations,
    parse_link,
    password_digest,
    prepare_file,
    private_file,
    reported_total,
)

LINK = "https://archive.org/download/example/Printed%20Matter/Some%20Book.zip"


class InboxTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch("app.MIN_FREE", 0))
        self.root = Path(temp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.downloads = self.root / "downloads"
        self.downloads.mkdir()
        self.config = {
            "default_destination": "general",
            "show_destinations": True,
            "destinations": {
                "general": {"label": "General", "directory": "general"},
                "documents": {
                    "label": "Documents",
                    "directory": "reading",
                    "extensions": [".pdf", ".epub"],
                    "unpack_single_zip": True,
                },
            },
        }
        self.inbox = Inbox(self.state, self.downloads, self.config)

    def test_default_accepts_any_extension_and_hides_selector(self):
        default, slug, show, _ = load_destinations(self.downloads, {})
        self.assertFalse(show)
        self.assertEqual(default[slug].directory, self.downloads)
        self.assertEqual(
            parse_link(LINK, default[slug]), ("example", "Printed Matter/Some Book.zip", None)
        )
        self.assertFalse(default[slug].unpack_single_zip)
        self.assertEqual(
            parse_link("https://archive.org/download/example/README", default[slug]),
            ("example", "README", None),
        )

    def test_reads_sizes_from_cli_and_archive_member_output(self):
        self.assertEqual(reported_total(b"0%|          | 1.00k/128M [00:05]"), 128 * 1024**2)
        self.assertEqual(reported_total(b"0%| | 0.00/2.00GiB [00:00]"), 2 * 1024**3)
        self.assertEqual(reported_total(b"IA_WEBUI_TOTAL=1234567\n"), 1234567)
        self.assertIsNone(reported_total(b"Archive has not reported a size."))

    def test_existing_history_recovers_size_from_saved_file(self):
        self.inbox.add(LINK, "general")
        job = self.inbox.jobs[0]
        output = self.downloads / "general" / "saved.pdf"
        output.parent.mkdir()
        output.write_bytes(b"saved file")
        self.inbox.update(job, status="done", message="Imported saved.pdf")
        restored = Inbox(self.state, self.downloads, self.config)
        self.assertEqual(restored.snapshot()[0]["size"], 10)

    def test_parse_zip_member(self):
        destination = self.inbox.destinations["documents"]
        url = "https://archive.org/download/example/folder/collection.zip/Books%2FSome%20Book.zip"
        self.assertEqual(
            parse_link(url, destination),
            ("example", "Books/Some Book.zip", "folder/collection.zip"),
        )
        with self.assertRaises(JobError):
            parse_link(url.replace("Books%2F", "%2E%2E%2F"), destination)

    def test_settings_are_toml_only(self):
        toml = self.root / "ia-webui.toml"
        toml.write_text(
            'default_destination = "documents"\n'
            "[destinations.documents]\n"
            'label = "Documents"\n'
            'directory = "reading"\n'
            'extensions = [".pdf", ".epub"]\n'
            "unpack_single_zip = true\n"
        )
        config = load_config(toml)
        self.assertEqual(config["destinations"]["documents"]["directory"], "reading")
        options, key, show, _ = load_destinations(self.downloads, config)
        self.assertEqual(options[key].extensions, {".pdf", ".epub"})
        self.assertFalse(show)
        invalid = self.root / "config.json"
        invalid.write_text(json.dumps(config))
        with self.assertRaises(tomllib.TOMLDecodeError):
            load_config(invalid)

    def test_retry_uses_same_file_and_destination_at_end_of_queue(self):
        self.inbox.add(LINK, "documents")
        failed = self.inbox.jobs[0]
        self.inbox.update(failed, status="failed", message="test error", interruptions=2)
        self.inbox.add(LINK, "general")
        self.inbox.control(failed["id"], "retry")
        self.assertIs(self.inbox.jobs[-1], failed)
        self.assertEqual(failed["destination"], "documents")
        self.assertEqual(failed["status"], "queued")
        self.assertEqual(failed["message"], "")
        self.assertEqual(failed["interruptions"], 0)
        with self.assertRaisesRegex(JobError, "Only failed"):
            self.inbox.control(failed["id"], "retry")

    def test_rejects_other_hosts_and_unsafe_paths(self):
        for url in (
            LINK.replace("archive.org/", "archive.org.evil.invalid/"),
            LINK.replace("https:", "http:"),
            LINK.replace("archive.org/", "archive.org@evil.invalid/"),
            LINK.replace("Printed%20Matter", "%2e%2e"),
            LINK.replace("Printed%20Matter", "x%2fy"),
            LINK + "?token=sensitive",
            "https://archive.org/details/example",
        ):
            with self.subTest(url=url), self.assertRaises(JobError):
                parse_link(url, self.inbox.destinations["general"])
        with self.assertRaises(ValueError):
            load_destinations(self.downloads, {"staging": "../outside"})
        with self.assertRaises(JobError):
            self.inbox.add("https://archive.org/download/example/test.bin", "documents")

    def test_hide_selector_forces_default(self):
        config = dict(self.config, show_destinations=False)
        inbox = Inbox(self.state, self.downloads, config)
        inbox.add(LINK, "documents")
        self.assertEqual(inbox.jobs[0]["destination"], "general")

    def test_format_override_keeps_zip_intact_but_not_unsafe_urls(self):
        with self.assertRaisesRegex(JobError, "override is not enabled"):
            self.inbox.add(LINK, "documents", True)
        inbox = Inbox(self.state, self.downloads, dict(self.config, allow_extension_override=True))
        with self.assertRaises(JobError):
            inbox.add(LINK.replace("Printed%20Matter", "%2e%2e"), "documents", True)
        inbox.add(LINK, "documents", True)
        job = inbox.jobs[0]

        def fake_download(_, area):
            archive = area / "fixture.zip"
            archive.write_bytes(b"archive preserved")
            return archive

        with patch.object(inbox, "download", side_effect=fake_download):
            inbox.run_job(job, inbox.staging / job["id"])
        self.assertEqual(
            (self.downloads / "reading/fixture.zip").read_bytes(), b"archive preserved"
        )

    def test_move_updates_pending_job_and_moves_finished_file_without_overwriting(self):
        self.inbox.add(LINK, "general")
        job = self.inbox.jobs[0]
        self.inbox.move(job["id"], "documents")
        self.assertEqual(job["destination"], "documents")
        self.inbox.update(job, status="downloading")
        with self.assertRaisesRegex(JobError, "Pause"):
            self.inbox.move(job["id"], "general")
        original = self.downloads / "reading/book.pdf"
        target = self.downloads / "general/book.pdf"
        for file in (original, target):
            file.parent.mkdir()
            file.write_bytes(file.parent.name.encode())
        self.inbox.update(job, status="done", message="Imported book.pdf")
        with self.assertRaisesRegex(JobError, "already contains"):
            self.inbox.move(job["id"], "general")
        self.assertEqual(original.read_bytes(), b"reading")
        self.assertEqual(target.read_bytes(), b"general")
        target.unlink()
        self.inbox.move(job["id"], "general")
        self.assertEqual(job["destination"], "general")
        self.assertFalse(original.exists())
        self.assertEqual(target.read_bytes(), b"reading")
        target.write_bytes(b"replaced")
        with self.assertRaisesRegex(JobError, "has changed"):
            self.inbox.move(job["id"], "documents")

    def test_legacy_queue_preserves_partial_and_destination(self):
        self.inbox.add(LINK, "documents")
        job = self.inbox.jobs[0]
        part = self.inbox.staging / job["id"] / "download" / job["file"]
        part.parent.mkdir(parents=True)
        part.write_bytes(b"partial")
        job["platform"] = job.pop("destination")
        self.inbox.update(job, status="downloading")
        restarted = Inbox(self.state, self.downloads, self.config)
        self.assertEqual(restarted.jobs[0]["destination"], "documents")
        self.assertEqual(restarted.jobs[0]["status"], "queued")
        self.assertEqual(part.read_bytes(), b"partial")

    def test_resume_cancel_and_history(self):
        self.inbox.add(LINK, "documents")
        self.inbox.add(LINK, "general")
        active, complete = self.inbox.jobs
        target = self.downloads / "saved.bin"
        target.write_bytes(b"finished")
        self.inbox.update(complete, status="done")
        self.inbox.control(active["id"], "pause")
        self.assertEqual(active["status"], "paused")
        self.assertEqual(self.inbox.clear_history(), 1)
        self.assertTrue(target.is_file())
        self.inbox.control(active["id"], "resume")
        self.assertEqual(active["status"], "queued")
        self.inbox.control(active["id"], "cancel")
        self.assertEqual(active["status"], "cancelled")
        self.assertEqual(self.inbox.clear_history(active["id"]), 1)

    def test_optional_zip_extraction_and_no_overwrite(self):
        self.inbox.add(LINK, "documents")
        job = self.inbox.jobs[0]
        stage = self.inbox.staging / job["id"]
        target = self.downloads / "reading/book.pdf"

        def fake_download(_, area):
            archive = area / "fixture.zip"
            with zipfile.ZipFile(archive, "w") as file:
                file.writestr("nested/book.pdf", "test data")
                file.writestr("notes.txt", "ignored")
            return archive

        with patch.object(self.inbox, "download", side_effect=fake_download):
            self.assertEqual(self.inbox.run_job(job, stage), "book.pdf")
            self.assertEqual(target.read_bytes(), b"test data")
            target.unlink()
            target.write_bytes(b"existing")
            with self.assertRaisesRegex(JobError, "not overwritten"):
                self.inbox.run_job(job, stage)
        self.assertEqual(target.read_bytes(), b"existing")

    def test_rejects_zip_traversal(self):
        archive = self.root / "test.zip"
        with zipfile.ZipFile(archive, "w") as file:
            file.writestr("../../unsafe.pdf", "test")
        with self.assertRaisesRegex(JobError, "unsafe"):
            prepare_file(archive, self.root, self.inbox.destinations["documents"])

    def test_require_private_credentials(self):
        path = self.root / "example.secret"
        path.touch(mode=0o600)
        self.assertEqual(private_file(path), path)
        path.chmod(0o644)
        with self.assertRaises(RuntimeError):
            private_file(path)

    def test_login_routes(self):
        with Server(("127.0.0.1", 0), Handler) as server:
            password = "example for test only"
            salt = bytes(16)
            origin = "https://ia.example.org"
            server.auth = (b"admin", salt, password_digest(password.encode(), salt))
            server.origins = {origin}
            server.sessions = Sessions()
            server.inbox = self.inbox
            service = threading.Thread(target=server.serve_forever)
            service.start()

            def request(method, path, data=None, cookie="", origin=origin):
                conn = http.client.HTTPConnection(*server.server_address, timeout=5)
                try:
                    headers = {
                        "Origin": origin,
                        "Content-Type": "application/json",
                        "Cookie": cookie,
                    }
                    body = json.dumps(data).encode() if data is not None else None
                    conn.request(method, path, body, headers)
                    response = conn.getresponse()
                    payload = response.read()
                    return response.status, response.headers, payload
                finally:
                    conn.close()

            try:
                self.assertEqual(request("GET", "/")[0], 303)
                self.assertEqual(request("POST", "/api/history/clear", {})[0], 401)
                login = {"username": "admin", "password": password}
                self.assertEqual(
                    request("POST", "/api/login", login, origin="https://other")[0], 403
                )
                status, headers, _ = request("POST", "/api/login", login)
                self.assertEqual(status, 200)
                session = headers["Set-Cookie"]
                for attribute in ("__Host-ia-webui=", "Secure", "HttpOnly", "SameSite=Strict"):
                    self.assertIn(attribute, session)
                cookie = session.split(";", 1)[0]
                status, _, payload = request("GET", "/api/destinations", cookie=cookie)
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(payload)["default"], "general")
                self.assertEqual(request("POST", "/api/jobs", {"url": LINK}, cookie=cookie)[0], 202)
                self.assertEqual(request("POST", "/api/history/clear", {}, cookie=cookie)[0], 200)
                self.assertEqual(self.inbox.jobs[0]["status"], "queued")
                self.inbox.update(self.inbox.jobs[0], status="failed")
                retry_path = f"/api/jobs/{self.inbox.jobs[0]['id']}/retry"
                self.assertEqual(request("POST", retry_path, {}, cookie=cookie)[0], 200)
                self.assertEqual(self.inbox.jobs[0]["status"], "queued")
                move_path = f"/api/jobs/{self.inbox.jobs[0]['id']}/move"
                self.assertEqual(
                    request("POST", move_path, {"destination": "documents"}, cookie=cookie)[0],
                    200,
                )
                self.assertEqual(self.inbox.jobs[0]["destination"], "documents")
                self.assertEqual(request("POST", "/api/logout", {}, cookie=cookie)[0], 200)
                self.assertEqual(request("GET", "/api/jobs", cookie=cookie)[0], 401)
                server.auth = None  # A trusted proxy is now the only authentication boundary.
                self.assertEqual(request("GET", "/")[0], 200)
                self.assertEqual(request("GET", "/login")[0], 303)
                self.assertFalse(json.loads(request("GET", "/api/destinations")[2])["web_login"])
                self.assertEqual(request("POST", "/api/login", login)[0], 404)
                self.assertEqual(
                    request("POST", "/api/jobs", {"url": LINK}, origin="https://other")[0],
                    403,
                )
            finally:
                server.shutdown()
                service.join()


if __name__ == "__main__":
    unittest.main()
