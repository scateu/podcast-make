"""Preview the generated podcast over HTTP, including byte-range playback."""

import argparse
import json
import mimetypes
import os
import re
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

from generate import COVER, FEED


def byte_range(header, size):
    """Return inclusive bounds, None for an ignored header, or raise for 416."""
    match = re.fullmatch(r"bytes=([0-9]*)-([0-9]*)", header, re.IGNORECASE)
    if not match or not any(match.groups()):
        return None  # Including multipart ranges, which this server does not implement.
    first, last = match.groups()

    def number(value):
        # Saturate at the file size so arbitrarily large offsets don't overflow.
        digits = value.lstrip("0") or "0"
        return min(size, int(digits)) if len(digits) <= 20 else size

    if first:
        start, end = number(first), min(number(last), size - 1) if last else size - 1
    else:
        start, end = size - number(last), size - 1
    if start > end or not size:
        raise ValueError("unsatisfiable byte range")
    return start, end


class PreviewHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_HEAD(self):
        self.serve_file(send_body=False)

    def do_GET(self):
        self.serve_file(send_body=True)

    def serve_file(self, send_body):
        name = unquote(self.path.partition("?")[0][1:]) or "index.html"
        if (not self.path.startswith("/") or name.startswith(".") or any(c in name for c in "/\\\0")
                or (name not in self.server.public_files and not name.lower().endswith(".mp3"))):
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        path = self.server.root / name
        try:
            if path.is_symlink() or not path.is_file():
                raise FileNotFoundError(name)
            source = path.open("rb")
        except OSError:
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        with source:
            info = os.fstat(source.fileno())
            size = info.st_size
            modified = self.date_time_string(info.st_mtime)
            bounds = None
            if send_body and self.headers.get("If-Range", modified) == modified:
                try:
                    bounds = byte_range(self.headers.get("Range", ""), size)
                except ValueError:
                    self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

            start, end = bounds if bounds is not None else (0, size - 1)
            remaining = end - start + 1
            self.send_response(HTTPStatus.PARTIAL_CONTENT if bounds is not None else HTTPStatus.OK)
            if bounds is not None:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            if name == FEED:
                mime_type = "application/rss+xml; charset=utf-8"
            elif path.suffix.lower() == ".mp3":
                mime_type = "audio/mpeg"
            else:
                mime_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
            self.send_header("Content-Type", mime_type)
            self.send_header("Content-Length", str(remaining))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Last-Modified", modified)
            self.end_headers()
            if send_body:
                source.seek(start)
                try:
                    while remaining and (chunk := source.read(min(remaining, 64 * 1024))):
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    self.close_connection = True
                if remaining:
                    self.close_connection = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", default=8000, type=int)
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    artwork = json.loads((root / "podcast.json").read_text(encoding="utf-8"))["artwork"].strip() or COVER
    try:
        with ThreadingHTTPServer((args.bind, args.port), PreviewHandler) as server:
            server.root = root
            server.public_files = {"index.html", FEED, artwork}
            print(f"Serving feed at http://{args.bind}:{server.server_port}/{FEED} (Ctrl-C to stop)", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (OSError, OverflowError) as error:
        parser.exit(1, f"Cannot serve on {args.bind}:{args.port}: {error}\n")


if __name__ == "__main__":
    main()
