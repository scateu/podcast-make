"""Read ID3v2.3/v2.4 and common M4A podcast metadata and artwork."""

import re
from mmap import ACCESS_READ, mmap
from struct import unpack_from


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


def mpeg_frame(data, offset):
    if offset + 4 > len(data):
        return None
    header, = unpack_from(">I", data, offset)
    version, layer = (header >> 19) & 3, (header >> 17) & 3
    bitrate, rate_index = (header >> 12) & 15, (header >> 10) & 3
    if (header >> 21 != 0x7ff or version == 1 or layer != 1
            or bitrate in (0, 15) or rate_index == 3):
        return None
    rate = (44100, 48000, 32000)[rate_index] // (1 if version == 3 else 2 if version == 2 else 4)
    rates = ((0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320) if version == 3
             else (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160))
    samples = 1152 if version == 3 else 576
    size = samples * rates[bitrate] * 125 // rate + ((header >> 9) & 1)
    if offset + size > len(data):
        return None
    return size, rate, samples


def find_mpeg_frame(data, start):
    end = min(len(data), start + 65536)
    while (offset := data.find(b"\xff", start, end)) != -1:
        start = offset + 1
        first = mpeg_frame(data, offset)
        if first is None:
            continue
        second = mpeg_frame(data, offset + first[0])
        if second is None or second[1:] != first[1:]:
            continue
        following = offset + first[0] + second[0]
        third = mpeg_frame(data, following)
        if (third and third[1:] == first[1:]) or following == len(data):
            return offset
    return None


def mp3_duration(path):
    """Count MPEG Layer III samples, including variable-bitrate files; return ms."""
    with path.open("rb") as source:
        header = source.read(10)
        if len(header) < 10:
            return None
        try:
            start = 10 + syncsafe(header[6:10]) if header.startswith(b"ID3") else 0
        except ValueError:
            return None
        with mmap(source.fileno(), 0, access=ACCESS_READ) as data:
            offset = find_mpeg_frame(data, start)
            if offset is None:
                return None
            size, rate, samples = mpeg_frame(data, offset)
            version = (data[offset + 1] >> 3) & 3
            mono = data[offset + 3] >> 6 == 3
            xing = offset + 4 + ((17 if mono else 32) if version == 3 else (9 if mono else 17))
            clock = 14112000  # A common multiple of all MPEG Layer III sample rates.
            ticks = 0
            # A Xing/Info header occupies its own frame, not part of the audio.
            if xing + 4 <= offset + size and data[xing:xing + 4] in (b"Xing", b"Info"):
                offset += size
            while offset is not None:
                frame = mpeg_frame(data, offset)
                if frame is None or frame[1:] != (rate, samples):
                    # Some encoders leave padding between runs of valid frames.
                    offset = find_mpeg_frame(data, offset)
                    if offset is None:
                        break
                    frame = mpeg_frame(data, offset)
                size, rate, samples = frame
                ticks += samples * (clock // rate)
                offset += size
            return ticks * 1000 // clock if ticks else None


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


def tag_pictures(tag, version, flags):
    """Yield embedded APIC images; linked pictures are never fetched."""
    for _, encoding, frame in frames(tag, version, flags, wanted={b"APIC"}):
        mime, separator, body = frame.partition(b"\0")
        if not separator or not body or mime == b"-->":
            continue
        parts = split_description(body[1:], encoding)  # Skip the one-byte picture type.
        if parts is None or not (extension := picture_extension(parts[1])):
            continue
        yield extension, parts[1]


def pictures(path):
    return tag_pictures(*read_tag(path))


def export_artwork(path, directory):
    """Write APIC pictures verbatim using names derived from the MP3 filename."""
    exported = []
    for extension, data in pictures(path):
        serial = f".{len(exported) + 1}" if exported else ""
        output = directory / (path.name + serial + extension)
        directory.mkdir(parents=True, exist_ok=True)
        output.write_bytes(data)
        exported.append(output)
    return exported


def boxes(source, start, end):
    """Yield the type and payload bounds of boxes without reading audio data."""
    while start + 8 <= end:
        source.seek(start)
        header = source.read(8)
        if len(header) != 8:
            return
        size = int.from_bytes(header[:4], "big")
        payload = start + 8
        if size == 1:
            extended = source.read(8)
            if len(extended) != 8:
                return
            size = int.from_bytes(extended, "big")
            payload += 8
        elif size == 0:
            size = end - start
        limit = start + size
        if not payload <= limit <= end:
            return
        yield header[4:8], payload, limit
        start = limit


def read_m4a(path, *, metadata=True, artwork=True):
    """Read iTunes-style M4A metadata and the first JPEG from moov/udta/meta/ilst."""
    names = {b"\xa9nam": "TIT2", b"\xa9alb": "TALB", b"\xa9ART": "TPE1", b"aART": "TPE1",
             b"\xa9day": "TDRC", b"desc": "COMM", b"ldes": "COMM", b"\xa9cmt": "COMM", b"\xa9lyr": "USLT"}
    fields, jpeg = {}, None
    with path.open("rb") as source:
        source.seek(0, 2)
        end = source.tell()

        def visit(start, stop, parent=b""):
            nonlocal jpeg
            for kind, begin, limit in boxes(source, start, stop):
                if (parent, kind) in {(b"", b"moov"), (b"moov", b"udta"), (b"moov", b"meta"),
                                     (b"udta", b"meta"), (b"meta", b"ilst")}:
                    visit(begin + (4 if kind == b"meta" else 0), limit, kind)
                elif parent == b"moov" and kind == b"mvhd" and metadata:
                    source.seek(begin)
                    header = source.read(min(limit - begin, 32))
                    offset = {0: 12, 1: 20}.get(header[0]) if header else None
                    width = 4 if offset == 12 else 8
                    if offset and len(header) >= offset + 4 + width:
                        scale = int.from_bytes(header[offset:offset + 4], "big")
                        duration = int.from_bytes(header[offset + 4:offset + 4 + width], "big")
                        if scale and duration != (1 << (8 * width)) - 1:
                            fields["TLEN"] = str(duration * 1000 // scale)
                elif parent == b"ilst" and ((metadata and kind in names) or (artwork and kind == b"covr" and jpeg is None)):
                    for type_, data, end in boxes(source, begin, limit):
                        if type_ != b"data" or not 8 < end - data <= MAX_TAG_SIZE:
                            continue
                        source.seek(data)
                        encoding = int.from_bytes(source.read(4), "big") & 0xffffff
                        source.read(4)  # locale
                        value = source.read(end - data - 8)
                        if kind == b"covr":
                            if picture_extension(value) == ".jpg":
                                jpeg = value
                                break
                        elif encoding in (1, 2):
                            text = value.decode("utf-16-be" if encoding == 2 else "utf-8", errors="replace").strip("\ufeff\0 \t\r\n")
                            if text and (names[kind] not in fields or kind in (b"ldes", b"\xa9ART")):
                                fields[names[kind]] = text

        visit(0, end)
    return fields, jpeg
