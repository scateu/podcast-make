import io
import tempfile
import unittest
from email.parser import BytesHeaderParser
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from serve import PreviewHandler


class MemorySocket:
    def __init__(self, request):
        self.request = request
        self.response = io.BytesIO()

    def makefile(self, *args):
        return io.BytesIO(self.request)

    def sendall(self, data):
        self.response.write(data)


class PreviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.server = SimpleNamespace(root=root, public_files={"feed.xml", "index.html", "cover.png"})
        (root / "feed.xml").write_bytes(b"<rss/>")
        (root / "index.html").write_bytes(b"Preview page")
        (root / "episode 1.mp3").write_bytes(b"0123456789")
        (root / "podcast.json").write_bytes(b"Private config")
        (root / "link.mp3").symlink_to(root / "podcast.json")

    def request(self, path, *, method="GET", **headers):
        data = f"{method} {path} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n"
        data += "".join(f"{key.replace('_', '-')}: {value}\r\n" for key, value in headers.items()) + "\r\n"
        sock = MemorySocket(data.encode("ascii"))
        with patch.object(PreviewHandler, "log_message"):
            PreviewHandler(sock, ("127.0.0.1", 11111), self.server)
        head, _, body = sock.response.getvalue().partition(b"\r\n\r\n")
        status, _, raw_headers = head.partition(b"\r\n")
        return int(status.split()[1]), BytesHeaderParser().parsebytes(raw_headers), body

    def test_feed_head_and_default_page(self):
        status, headers, body = self.request("/feed.xml", method="HEAD")
        self.assertEqual((status, body), (200, b""))
        self.assertEqual(headers["Content-Type"], "application/rss+xml; charset=utf-8")
        self.assertEqual(headers["Content-Length"], "6")
        self.assertEqual(headers["Accept-Ranges"], "bytes")
        self.assertEqual(self.request("/")[2], b"Preview page")

    def test_bounded_open_ended_and_suffix_ranges(self):
        for value, bounds, expected in (("0-1", "0-1", b"01"), ("7-", "7-9", b"789"),
                                        ("-3", "7-9", b"789"), ("8-100", "8-9", b"89")):
            with self.subTest(value=value):
                status, headers, body = self.request("/episode%201.mp3?play=1", Range=f"bytes={value}")
                self.assertEqual((status, body), (206, expected))
                self.assertEqual(headers["Content-Range"], f"bytes {bounds}/10")
                self.assertEqual(headers["Content-Length"], str(len(expected)))
                self.assertEqual(headers["Content-Type"], "audio/mpeg")

    def test_out_of_bounds_and_unsupported_ranges(self):
        status, headers, body = self.request("/episode%201.mp3", Range="bytes=10-")
        self.assertEqual((status, body), (416, b""))
        self.assertEqual(headers["Content-Range"], "bytes */10")
        status, _, body = self.request("/episode%201.mp3", Range="bytes=0-1,4-6")
        self.assertEqual((status, body), (200, b"0123456789"))
        status, _, body = self.request("/episode%201.mp3", Range="bytes=0-1", If_Range='"old-etag"')
        self.assertEqual((status, body), (200, b"0123456789"))

    def test_only_podcast_files_are_served(self):
        for path in ("/podcast.json", "/%2e%2e/episode%201.mp3", "/.git/config", "/link.mp3", "/missing.mp3"):
            with self.subTest(path=path):
                self.assertEqual(self.request(path)[0], 404)


if __name__ == "__main__":
    unittest.main()
