"""Build the RSS feed and a plain HTML episode list from local MP3s."""

import json
import re
import struct
import sys
import zlib
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import format_datetime
from html import escape
from pathlib import Path
from urllib.parse import quote, urlsplit
from uuid import UUID, uuid5
from xml.etree import ElementTree as ET

from id3 import read_id3


ITUNES = "http://www.itunes.com/dtds/podcast-1.0.dtd"
ATOM = "http://www.w3.org/2005/Atom"
COVER = "podcast-cover.png"
ISO_DATE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
for prefix, uri in (("itunes", ITUNES), ("atom", ATOM)):
    ET.register_namespace(prefix, uri)


@dataclass
class Episode:
    filename: str
    guid: str
    size: int
    title: str
    description: str
    author: str
    published: datetime
    duration: int | None

    @property
    def url_path(self):
        return quote(self.filename, safe="")


def clean(text):
    """Drop characters that XML 1.0 cannot represent."""
    return re.sub(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "", text).strip()


def air_date(path, tags, mtime):
    old_date = tags.get("TDAT", "")  # v2.3 stores DDMM separately from the year.
    year = tags.get("TYER", "")
    legacy = f"{year}-{old_date[2:]}-{old_date[:2]}" if len(old_date) == 4 else ""
    match = re.match(ISO_DATE + r"(?![0-9])", path.name)
    for candidate in (tags.get("TDRL", ""), tags.get("TDRC", ""), legacy, match[0] if match else ""):
        if re.match(ISO_DATE, candidate):
            try:
                date = datetime.fromisoformat(candidate.replace("Z", "+00:00"))
            except ValueError:
                continue
            return date.replace(tzinfo=timezone.utc) if date.tzinfo is None else date.astimezone(timezone.utc)
    return datetime.fromtimestamp(mtime, timezone.utc)


def collect(root, namespace):
    episodes = []
    album = artist = ""
    for path in sorted(root.iterdir()):
        if not path.is_file() or path.suffix.lower() != ".mp3" or path.name.startswith("."):
            continue
        if not re.fullmatch(r"[A-Za-z0-9._-]+", path.name):
            print(f"warning: use an ASCII filename for Apple Podcasts: {path.name}", file=sys.stderr)
        try:
            tags = {k: clean(v) for k, v in read_id3(path).items()}
            info = path.stat()
            if info.st_size == 0:
                raise ValueError("empty MP3")
        except (OSError, ValueError) as error:
            raise ValueError(f"{path.name}: {error}") from error
        album = album or tags.get("TALB", "")
        artist = artist or tags.get("TPE1", "")
        title = tags.get("TIT2") or clean(path.stem)
        milliseconds = tags.get("TLEN", "")
        duration = (int(milliseconds) + 500) // 1000 if re.fullmatch(r"[0-9]{1,12}", milliseconds) else None
        episodes.append(Episode(
            path.name, str(uuid5(namespace, path.name)), info.st_size, title,
            tags.get("COMM") or tags.get("USLT") or title, tags.get("TPE1", ""),
            air_date(path, tags, info.st_mtime), duration or None,
        ))
    if not episodes:
        raise ValueError("no MP3 episodes found alongside podcast.json")
    episodes.sort(key=lambda episode: (episode.published, episode.filename), reverse=True)
    return episodes, album, artist


def rss(show, episodes):
    def text(parent, tag, value):
        ET.SubElement(parent, tag).text = value

    i = f"{{{ITUNES}}}"
    base = show["base_url"]
    root = ET.Element("rss", {"version": "2.0", "xmlns:content": "http://purl.org/rss/1.0/modules/content/"})
    channel = ET.SubElement(root, "channel")
    text(channel, "title", show["title"])
    text(channel, "link", base)
    ET.SubElement(channel, f"{{{ATOM}}}link", href=base + "podcast.xml", rel="self", type="application/rss+xml")
    text(channel, "description", show["description"])
    text(channel, "language", show["language"])
    text(channel, i + "author", show["author"])
    text(channel, i + "explicit", "true" if show["explicit"] else "false")
    text(channel, i + "type", "episodic")
    ET.SubElement(channel, i + "image", href=base + quote(show["artwork"]))
    category, _, subcategory = show["category"].partition(":")
    category_element = ET.SubElement(channel, i + "category", text=category.strip())
    if subcategory.strip():
        ET.SubElement(category_element, i + "category", text=subcategory.strip())
    if show["owner_email"]:
        owner = ET.SubElement(channel, i + "owner")
        text(owner, i + "name", show["author"])
        text(owner, i + "email", show["owner_email"])

    for episode in episodes:
        item = ET.SubElement(channel, "item")
        text(item, "title", episode.title)
        text(item, "description", episode.description)
        text(item, "link", base + "#" + episode.guid)
        ET.SubElement(item, "enclosure", url=base + episode.url_path, length=str(episode.size), type="audio/mpeg")
        ET.SubElement(item, "guid", isPermaLink="false").text = episode.guid
        text(item, "pubDate", format_datetime(episode.published))
        text(item, i + "author", episode.author or show["author"])
        text(item, i + "explicit", "true" if show["explicit"] else "false")
        if episode.duration is not None:
            text(item, i + "duration", str(episode.duration))
    ET.indent(root)
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8", xml_declaration=False) + b"\n"


def page(show, episodes):
    title, description = escape(show["title"]), escape(show["description"])
    entries = []
    for episode in episodes:
        date = episode.published.date().isoformat()
        url = "./" + episode.url_path
        notes = f"<p>{escape(episode.description)}</p>" if episode.description != episode.title else ""
        entries.append(f'''<article id="{episode.guid}">
  <h2>{escape(episode.title)}</h2>
  <time datetime="{date}">{date}</time>
  {notes}
  <audio controls preload="none" src="{url}"></audio>
  <a href="{url}" download>Download MP3</a>
</article>''')
    return f'''<!doctype html>
<html lang="{escape(show['language'])}">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="alternate" type="application/rss+xml" title="{title}" href="podcast.xml">
<style>
  :root {{ color-scheme: light dark; font: 1rem/1.55 system-ui, sans-serif; }}
  body {{ max-width: 42rem; margin: 3rem auto; padding: 0 1rem; overflow-wrap: anywhere; }}
  header img {{ width: 5rem; height: 5rem; border-radius: .75rem; }}
  article {{ border-top: 1px solid GrayText; padding: 1rem 0; margin-top: 1rem; }}
  article h2 {{ margin: 0; }}
  p {{ white-space: pre-wrap; }}
  audio {{ display: block; width: 100%; margin: .75rem 0; }}
</style>
<header>
  <img src="{quote(show['artwork'])}" alt="" width="80" height="80">
  <h1>{title}</h1>
  <p>{description}</p>
  <a href="podcast.xml">Subscribe via RSS</a>
</header>
<main>
{chr(10).join(entries)}
</main>
</html>
'''


def placeholder_cover():
    """A small, deterministic RGB PNG with a five-bar waveform on it."""
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

    size = 1400
    background, foreground = bytes.fromhex("16303e"), bytes.fromhex("85ebc8")
    bars = (150, 275, 390, 275, 150)
    rows = bytearray()
    for y in range(size):
        rows.extend(b"\0" + background * 340)
        for half_height in bars:
            rows.extend((foreground if abs(y - size // 2) < half_height else background) * 96)
            rows.extend(background * 60)
        rows.extend(background * 280)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def build(root):
    show = json.loads((root / "podcast.json").read_text(encoding="utf-8"))
    for field in ("base_url", "title", "description", "author", "owner_email", "language", "category", "artwork", "guid_namespace"):
        if not isinstance(show.get(field), str):
            raise ValueError(f"podcast.json: {field} must be a string")
        show[field] = clean(show[field])
    parts = urlsplit(show["base_url"])
    if (parts.scheme not in ("https", "http") or not parts.hostname or parts.username is not None
            or parts.query or parts.fragment or re.search(r"[\s?#]|[^\x21-\x7e]", show["base_url"])):
        raise ValueError("base_url must be an absolute HTTP(S) directory URL without a query or fragment")
    show["base_url"] = show["base_url"].rstrip("/") + "/"
    if not show["language"] or not show["category"].partition(":")[0].strip() or not isinstance(show.get("explicit"), bool):
        raise ValueError("set language, an Apple category, and a boolean explicit value in podcast.json")

    episodes, album, artist = collect(root, UUID(show["guid_namespace"]))
    show["title"] = show["title"] or album or "Podcast"
    show["description"] = show["description"] or show["title"]
    show["author"] = show["author"] or artist or show["title"]
    artwork = show["artwork"]
    if artwork:
        if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]*\.(?:png|jpe?g)", artwork, re.IGNORECASE) or not (root / artwork).is_file():
            raise ValueError("artwork must be the ASCII filename of an existing JPG or PNG next to podcast.json")
    else:
        show["artwork"] = COVER
        (root / COVER).write_bytes(placeholder_cover())

    (root / "podcast.xml").write_bytes(rss(show, episodes))
    (root / "index.html").write_text(page(show, episodes), encoding="utf-8")
    if parts.hostname == "example.com":
        print("Draft feed: set base_url in podcast.json before publishing.", file=sys.stderr)
    print(f"Built podcast.xml and index.html ({len(episodes)} episodes)")


if __name__ == "__main__":
    try:
        build(Path(__file__).resolve().parent)
    except (OSError, ValueError) as error:
        sys.exit(f"make podcast: {error}")
