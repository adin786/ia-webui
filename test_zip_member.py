import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from zip_member import TransferError, member_url, transfer


class Response:
    def __init__(self, status, headers, body=b""):
        self.status_code = status
        self.headers = headers
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def iter_content(self, chunk_size):
        yield self.body


class Session:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    def get(self, url, **kwargs):
        self.requests.append((url, kwargs))
        return next(self.responses)


URL = member_url("example", "foo/outer.zip", "Documents/book.pdf")


class MemberTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch("zip_member.MIN_FREE", 0))
        self.target = Path(folder.name) / "book.pdf"

    def test_streams_only_member_after_archive_redirect(self):
        redirect = "https://ia123.us.archive.org/member"
        session = Session(
            Response(302, {"Location": redirect}),
            Response(200, {}, b"inner file"),
        )
        transfer(session, URL, self.target)
        self.assertEqual(session.requests[0][0], URL)
        self.assertIn("Documents%2Fbook.pdf", URL)
        self.assertEqual(session.requests[1][0], redirect)
        self.assertEqual(self.target.read_bytes(), b"inner file")

    def test_refuses_offsite_redirect(self):
        session = Session(Response(302, {"Location": "https://example.org/member"}))
        with self.assertRaisesRegex(TransferError, "unsupported host"):
            transfer(session, URL, self.target)
        self.assertEqual(len(session.requests), 1)
        self.assertFalse(self.target.exists())

    def test_restarts_from_zero_if_archive_ignores_range(self):
        self.target.write_bytes(b"old")
        session = Session(Response(200, {"Content-Length": "7"}, b"newdata"))
        transfer(session, URL, self.target)
        self.assertEqual(session.requests[0][1]["headers"]["Range"], "bytes=3-")
        self.assertEqual(self.target.read_bytes(), b"newdata")

    def test_resumes_if_range_is_honored(self):
        self.target.write_bytes(b"old")
        session = Session(Response(206, {"Content-Range": "bytes 3-6/7"}, b"data"))
        transfer(session, URL, self.target)
        self.assertEqual(self.target.read_bytes(), b"olddata")
