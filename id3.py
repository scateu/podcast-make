"""Read ID3v2.3/v2.4 podcast metadata and embedded artwork."""

import re


TEXT_FIELDS = {b"TIT2", b"TALB", b"TPE1", b"TDRL", b"TDRC", b"TYER", b"TDAT", b"TLEN", b"TRCK"}
METADATA_FRAMES = TEXT_FIELDS | {b"COMM", b"USLT"}
ENCODINGS = ("latin-1", "utf-16", "utf-16-be", "utf-8")
MAX_TAG_SIZE = 32 * 1024 * 1024


def syncsafe(data):
    if len(data) != 4 or any(byte & 0x80 for byte in data):
        raise ValueError("invalid syncsafe ID3 size")
    a, b, c, d = data
    return (a << 21) | (b << 14) | (c << 7) | d


def pack_syncsafe(size):
    return bytes((size >> shift) & 0x7f for shift in (21, 14, 7, 0))


def decode_text(data, encoding, byte_order_source=b""):
    if encoding == 1 and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
        # A second string without a BOM inherits the byte order of the first.
        codec = "utf-16-be" if byte_order_source.startswith(b"\xfe\xff") else "utf-16-le"
    else:
        codec = ENCODINGS[encoding]
    return data.decode(codec, errors="replace").split("\0", 1)[0].strip("\ufeff \t\r\n")


def split_description(data, encoding):
    if encoding not in (1, 2):
        label, separator, body = data.partition(b"\0")
        return (label, body) if separator else None
    # UTF-16 terminates on a code-unit boundary, not at an arbitrary pair of zero bytes.
    for i in range(0, len(data) - 1, 2):
        if data[i:i + 2] == b"\0\0":
            return data[:i], data[i + 2:]
    return None


def comment(data, encoding):
    if (parts := split_description(data[3:], encoding)) is None:
        return "", ""
    label, body = parts
    return decode_text(label, encoding), decode_text(body, encoding, label)


def frames(tag, version, flags, wanted=METADATA_FRAMES):
    if version == 3 and flags & 0x80:
        tag = tag.replace(b"\xff\x00", b"\xff")
    offset = 0
    if flags & 0x40:
        # v2.4 counts the size field itself; v2.3 does not.
        offset = syncsafe(tag[:4]) if version == 4 else 4 + int.from_bytes(tag[:4], "big")
        if not 6 <= offset <= len(tag):
            return

    while offset + 10 <= len(tag):
        frame_id = tag[offset:offset + 4]
        if not re.fullmatch(rb"[A-Z0-9]{4}", frame_id):
            break  # padding or end of usable frames
        size_bytes = tag[offset + 4:offset + 8]
        size = syncsafe(size_bytes) if version == 4 else int.from_bytes(size_bytes, "big")
        fmt = tag[offset + 9]
        start = offset + 10
        offset = start + size
        if offset > len(tag):
            break
        if frame_id not in wanted:
            continue

        data = tag[start:offset]
        if version == 4:
            if fmt & 0x0C:  # compressed or encrypted
                continue
            if flags & 0x80 or fmt & 0x02:
                data = data.replace(b"\xff\x00", b"\xff")
            data = data[bool(fmt & 0x40) + 4 * bool(fmt & 0x01):]
        else:
            if fmt & 0xC0:
                continue
            data = data[bool(fmt & 0x20):]
        if data and data[0] < len(ENCODINGS):
            yield frame_id.decode("ascii"), data[0], data[1:]


def read_tag_body(source, header):
    size = syncsafe(header[6:10])
    if size > MAX_TAG_SIZE:
        raise ValueError("ID3 tag exceeds 32 MiB")
    tag = source.read(size)
    if len(tag) != size:
        raise ValueError("truncated ID3 tag")
    return tag


def text_fields(tag, version, flags=0):
    fields = {}
    for key, encoding, data in frames(tag, version, flags):
        if key in ("COMM", "USLT"):
            descriptor, text = comment(data, encoding)
            if text and not descriptor.lower().startswith("itun"):
                # Prefer the unlabelled comment/output notes over other entries.
                if not descriptor or key not in fields:
                    fields[key] = text
        elif text := decode_text(data, encoding):
            fields.setdefault(key, text)
    return fields


def read_tag(path):
    with path.open("rb") as mp3:
        header = mp3.read(10)
        if len(header) != 10 or header[:3] != b"ID3" or header[3] not in (3, 4):
            return b"", 0, 0
        return read_tag_body(mp3, header), header[3], header[5]


def read_id3(path):
    return text_fields(*read_tag(path))


def picture_extension(data):
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    return None


def export_artwork(path, directory):
    """Write APIC pictures verbatim; never follow linked pictures or use tag text as a filename."""
    exported = []
    for _, encoding, frame in frames(*read_tag(path), wanted={b"APIC"}):
        mime, separator, body = frame.partition(b"\0")
        if not separator or not body or mime == b"-->":
            continue
        parts = split_description(body[1:], encoding)  # Skip the one-byte picture type.
        if parts is None or not (extension := picture_extension(parts[1])):
            continue
        serial = f".{len(exported) + 1}" if exported else ""
        output = directory / (path.name + serial + extension)
        directory.mkdir(parents=True, exist_ok=True)
        output.write_bytes(parts[1])
        exported.append(output)
    return exported
