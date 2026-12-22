"""Interactive terminal editor for Forecast-style podcast metadata."""

import argparse
import os
import re
import shutil
import stat
import struct
import sys
import tempfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from id3 import MAX_TAG_SIZE, comment, pack_syncsafe, picture_extension, read_id3, read_tag_body, syncsafe, text_fields
from show_notes import web_url


FIELDS = {
    "TIT2": "Title", "TALB": "Show / album", "TPE1": "Artist / author", "notes": "Show notes",
    "date": "Recording date (YYYY or YYYY-MM-DD)", "TRCK": "Track (number or number/total)",
    "TLEN": "Duration (milliseconds)",
}


@dataclass(frozen=True)
class Chapter:
    start_ms: int
    title: str
    url: str = ""
    picture: bytes | None = None


def raw_frames(tag, version):
    """Keep unedited frames byte-for-byte; reject ambiguous/truncated tags."""
    result = []
    start = 0
    while start < len(tag) and tag[start]:
        header = tag[start:start + 10]
        key = header[:4]
        if len(header) != 10 or not re.fullmatch(rb"[A-Z0-9]{4}", key):
            raise ValueError("invalid ID3 frame header; original left untouched")
        size = syncsafe(header[4:8]) if version == 4 else int.from_bytes(header[4:8], "big")
        end = start + 10 + size
        if end > len(tag):
            raise ValueError("truncated ID3 frame; original left untouched")
        result.append((key.decode("ascii"), tag[start:end]))
        start = end
    if any(tag[start:]):
        raise ValueError("nonzero data after ID3 frames; original left untouched")
    return result


def make_frame(key, text, version):
    if version == 4:
        encoding, codec, terminator = 3, "utf-8", b"\0"
    else:
        encoding, codec, terminator = 1, "utf-16-le", b"\0\0"
    bom = b"\xff\xfe" if version == 3 else b""
    body = bytes([encoding])
    if key in ("COMM", "USLT"):
        body += b"eng" + bom + terminator  # Forecast's empty short description
    body += bom + text.encode(codec)
    return frame_bytes(key, body, version)


def frame_bytes(key, body, version):
    size = pack_syncsafe(len(body)) if version == 4 else len(body).to_bytes(4, "big")
    return key.encode("ascii") + size + b"\0\0" + body


def picture_frame(picture, version, kind):
    mime = {".jpg": b"image/jpeg", ".png": b"image/png"}.get(picture_extension(picture))
    if not mime or len(picture) >= MAX_TAG_SIZE:
        raise ValueError("artwork must be a JPEG or PNG smaller than 32 MiB")
    return frame_bytes("APIC", b"\0" + mime + b"\0" + bytes([kind]) + b"\0" + picture, version)


def chapter_frames(chapters, duration, version):
    if not 0 < duration < 0xffffffff:
        raise ValueError("chapters require a known WAV duration under 49 days")
    if len(chapters) > 255:
        raise ValueError("at most 255 chapters are supported")
    ids = [f"chp{n}".encode("ascii") + b"\0" for n in range(len(chapters))]
    # Flags 0x03 mark this table of contents as top-level and ordered.
    yield frame_bytes("CTOC", b"toc\0\x03" + bytes([len(chapters)]) + b"".join(ids), version)
    previous = -1
    for index, chapter in enumerate(chapters):
        start = chapter.start_ms
        end = chapters[index + 1].start_ms if index + 1 < len(chapters) else duration
        if not previous < start < end <= duration:
            raise ValueError("chapter start times must increase and fall within the WAV duration")
        previous = start
        if not chapter.title.strip() or "\0" in chapter.title:
            raise ValueError("chapters require a title without NUL characters")
        data = ids[index] + struct.pack(">4I", start, end, 0xffffffff, 0xffffffff)
        data += make_frame("TIT2", chapter.title, version)
        if chapter.url:
            url = web_url(chapter.url)
            if not url or not url.isascii():
                raise ValueError("chapter links must be ASCII HTTP(S) URLs (percent-escape non-ASCII characters)")
            data += frame_bytes("WXXX", b"\0chapter url\0" + url.encode("ascii"), version)
        if chapter.picture is not None:
            data += picture_frame(chapter.picture, version, 0)
        yield frame_bytes("CHAP", data, version)


def validate(key, value):
    if "\0" in value:
        raise ValueError("text cannot contain a NUL character")
    if not value:
        return
    if key == "date":
        if not re.fullmatch(r"[0-9]{4}(?:-[0-9]{2}-[0-9]{2})?", value):
            raise ValueError("enter YYYY or YYYY-MM-DD")
        date.fromisoformat(value if len(value) == 10 else value + "-01-01")
    if key == "TLEN" and not re.fullmatch(r"[0-9]{1,12}", value):
        raise ValueError("duration must be an integer in milliseconds")
    if key == "TRCK" and not re.fullmatch(r"[0-9]{1,9}(?:/[0-9]{1,9})?", value):
        raise ValueError("enter a track number or track/total")


def update_tag(tag, version, edits, picture=None, chapters=()):
    original = raw_frames(tag, version)
    fields = text_fields(tag, version)
    replacements = dict(edits)
    if "date" in replacements:
        value = replacements.pop("date")
        # Remove conflicting old recording-date fields, but leave release dates alone.
        replacements.update({"TYER": "", "TDAT": "", "TDRC": ""})
        if version == 3:
            replacements["TYER"] = value[:4]
            if len(value) == 10:
                replacements["TDAT"] = value[8:10] + value[5:7]
        else:
            replacements["TDRC"] = value

    notes = replacements.pop("notes", None)
    old_notes = fields.get("COMM") or fields.get("USLT", "")
    has_separate_lyrics = False
    kept = []
    for key, frame in original:
        if key in replacements:
            continue
        if notes is not None and key in ("COMM", "USLT"):
            # Don't reinterpret flagged (e.g. compressed) or labeled frames.
            decoded = comment(frame[11:], frame[10]) if len(frame) > 10 and not frame[9] and frame[10] < 4 else None
            if decoded is not None:
                descriptor, text = decoded
                if not descriptor and (key == "COMM" or text == old_notes):
                    continue
                if key == "USLT" and not descriptor:
                    has_separate_lyrics = True
            elif key == "USLT":
                has_separate_lyrics = True
        kept.append(frame)

    if notes is not None:
        replacements["COMM"] = notes
        if not has_separate_lyrics:
            replacements["USLT"] = notes
    new_frames = [make_frame(key, value, version) for key, value in replacements.items() if value]
    if sum(len(chapter.picture or b"") for chapter in chapters) + len(picture or b"") >= MAX_TAG_SIZE:
        raise ValueError("combined artwork exceeds the 32 MiB tag limit")
    if picture is not None:
        new_frames.append(picture_frame(picture, version, 3))
    if chapters:
        new_frames.extend(chapter_frames(chapters, int(edits.get("TLEN") or 0), version))
    tag_data = b"".join(kept + new_frames)
    if len(tag_data) > len(tag) and any(key in ("CHAP", "ASPI", "SEEK", "RBUF", "AENC", "POSS") for key, _ in original):
        raise ValueError("not enough ID3 padding to edit without moving audio offsets; original left untouched")
    size = len(tag) if len(tag_data) <= len(tag) else len(tag_data) + 1024
    if size > MAX_TAG_SIZE:
        raise ValueError("edited ID3 tag exceeds 32 MiB")
    return b"ID3" + bytes([version, 0, 0]) + pack_syncsafe(size) + tag_data.ljust(size, b"\0")


def identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def update(path, edits, expected=None, *, picture=None, chapters=()):
    if not edits and picture is None and not chapters:
        return
    for key, value in edits.items():
        if key not in FIELDS:
            raise ValueError(f"can't edit field {key}")
        validate(key, value)
    if path.suffix.lower() != ".mp3" or path.is_symlink() or not path.is_file():
        raise ValueError("choose a regular .mp3 file (not a symbolic link)")
    temp_path = None
    try:
        with path.open("rb") as source:
            info = os.fstat(source.fileno())
            if expected is not None and expected != identity(info):
                raise ValueError("file changed while you were editing; reopen it and try again")
            header = source.read(10)
            if header[:3] == b"ID3":
                if len(header) != 10 or header[3] not in (3, 4) or header[4:6] != b"\0\0":
                    raise ValueError("editing requires ID3v2.3/v2.4 without tag-level flags")
                version, tag = header[3], read_tag_body(source, header)
            elif len(header) >= 2 and header[0] == 0xff and header[1] & 0xe0 == 0xe0:
                version, tag = 3, b""
                source.seek(0)
            else:
                raise ValueError("file does not start with ID3 or an MPEG audio frame")

            new_tag = update_tag(tag, version, edits, picture, chapters)
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".id3-", delete=False) as target:
                temp_path = Path(target.name)
                target.write(new_tag)
                shutil.copyfileobj(source, target)
                os.fchmod(target.fileno(), stat.S_IMODE(info.st_mode))
                target.flush()
                os.fsync(target.fileno())
        # Preserve mtime so feeds using it as their fallback date don't move an episode.
        os.utime(temp_path, ns=(info.st_atime_ns, info.st_mtime_ns))
        if identity(path.lstat()) != identity(info):
            raise ValueError("file changed while you were editing; original left untouched")
        os.replace(temp_path, path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def interact(path):
    if path.suffix.lower() != ".mp3" or path.is_symlink() or not path.is_file():
        raise ValueError("choose a regular .mp3 file (not a symbolic link)")
    expected = identity(path.stat())
    tags = read_id3(path)
    year, day_month = tags.get("TYER", ""), tags.get("TDAT", "")
    if len(year) == len(day_month) == 4:
        year += "-" + day_month[2:] + "-" + day_month[:2]
    values = {key: tags.get(key, "") for key in FIELDS}
    values.update(date=tags.get("TDRC") or year, notes=tags.get("COMM") or tags.get("USLT", ""))
    keys = list(FIELDS)
    edits = {}
    while True:
        print(f"\nID3 editor: {path.name!r}")
        for index, key in enumerate(keys, 1):
            preview = edits.get(key, values[key]).split("\n")[0]
            preview = repr(preview[:75] + ("…" if len(preview) > 75 else "")) if preview else "(empty)"
            print(f"  {index}. {FIELDS[key]}: {preview}{'  *' if key in edits else ''}")
        action = input("Edit field number, [s]ave, or [q]uit without saving: ").strip().lower()
        if action == "q":
            return
        if action == "s":
            update(path, edits, expected)
            print("Tags saved." if edits else "No changes.")
            return
        if action not in tuple(str(index) for index in range(1, len(keys) + 1)):
            continue
        key = keys[int(action) - 1]
        if key == "notes":
            print("Enter replacement notes (a single '.' finishes; enter it first to clear):")
            lines = []
            while (line := input()) != ".":
                lines.append(line)
            value = "\n".join(lines)
        else:
            value = input(f"New {FIELDS[key]} (blank clears): ").strip()
        try:
            validate(key, value)
        except ValueError as error:
            print(f"Not changed: {error}")
            continue
        if value == values[key]:
            edits.pop(key, None)
        else:
            edits[key] = value


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mp3", type=Path, help="MP3 file to edit in place (changes require Save)")
    try:
        interact(parser.parse_args().mp3)
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nCancelled without saving.")
    except (OSError, ValueError) as error:
        sys.exit(f"ID3 editor: {error}")
