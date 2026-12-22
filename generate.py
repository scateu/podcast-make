"""Build RSS and HTML from local audio and editable episode files."""

import argparse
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
from uuid import NAMESPACE_URL, UUID, uuid5
from xml.etree import ElementTree as ET

from id3 import read_m4a, read_tag, tag_pictures, text_fields
from show_notes import render_notes, web_url


ITUNES = "http://www.itunes.com/dtds/podcast-1.0.dtd"
ATOM = "http://www.w3.org/2005/Atom"
FEED = "feed.xml"
COVER = "podcast-cover.png"
MEDIA_TYPES = {".mp3": "audio/mpeg", ".m4a": "audio/mp4"}
EPISODE_FIELDS = ("title", "description", "author", "guid", "published", "duration")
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
    media_type: str = "audio/mpeg"
    artwork: str = ""

    @property
    def url_path(self):
        return quote(self.filename, safe="")

    @property
    def anchor(self):
        # Migrated GUIDs can be legacy URLs, not safe HTML fragment IDs.
        return self.guid if re.fullmatch(r"[0-9a-f-]{36}", self.guid) else str(uuid5(NAMESPACE_URL, self.guid))


def clean(text):
    """Drop characters that XML 1.0 cannot represent."""
    return re.sub(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "", text).strip()


def date_and_source(path, tags, mtime, tag_source):
    old_date = tags.get("TDAT", "")  # v2.3 stores DDMM separately from the year.
    year = tags.get("TYER", "")
    legacy = f"{year}-{old_date[2:]}-{old_date[:2]}" if len(old_date) == 4 else ""
    match = re.match(ISO_DATE + r"(?![0-9])", path.name)
    for candidate, source in ((tags.get("TDRL", ""), tag_source), (tags.get("TDRC", ""), tag_source),
                              (legacy, tag_source), (match[0] if match else "", "filename")):
        if re.match(ISO_DATE, candidate):
            try:
                date = datetime.fromisoformat(candidate.replace("Z", "+00:00"))
            except ValueError:
                continue
            utc = date.replace(tzinfo=timezone.utc) if date.tzinfo is None else date.astimezone(timezone.utc)
            return utc, source
    return datetime.fromtimestamp(mtime, timezone.utc), "file mtime"


def report(label, action, filename, detail=""):
    print(f"    {label:<6} {action:<8} {filename}" + (f"  ({detail})" if detail else ""))


def audio_files(root):
    return (path for path in root.iterdir()
            if path.is_file() and path.suffix.lower() in MEDIA_TYPES and not path.name.startswith("."))


def episode_metadata(sidecar, defaults):
    """Apply optional per-episode JSON on top of the saved site overrides."""
    if not isinstance(defaults, dict):
        raise ValueError("site episode metadata must be a JSON object")
    if not sidecar.is_file():
        return defaults
    metadata = json.loads(sidecar.read_text(encoding="utf-8"))
    if not isinstance(metadata, dict):
        raise ValueError(f"{sidecar.name}: expected a JSON object")
    unknown = metadata.keys() - set(EPISODE_FIELDS)
    if unknown:
        raise ValueError(f"{sidecar.name}: unknown fields: {', '.join(sorted(unknown))}")
    return defaults | metadata


def inspect_audio(path, *, metadata, artwork):
    if not metadata and not artwork:
        return {}, None
    try:
        if path.suffix.lower() == ".m4a":
            tags, jpeg = read_m4a(path, metadata=metadata, artwork=artwork)
        else:
            tag = read_tag(path)
            tags = text_fields(*tag) if metadata else {}
            jpeg = next((data for suffix, data in tag_pictures(*tag) if suffix == ".jpg"), None) if artwork else None
    except ValueError as error:
        print(f"warning: {path.name}: could not read embedded metadata: {error}", file=sys.stderr)
        return {}, None
    return {key: clean(value) for key, value in tags.items()}, jpeg


def has_embedded_tags(path, tags):
    # M4A duration can come from the container header even without any tags.
    return bool(tags.keys() - {"TLEN"} if path.suffix.lower() == ".m4a" else tags)


def make_episode(path, info, namespace, tags, saved, tag_source):
    if not isinstance(saved, dict):
        raise ValueError(f"{path.name}: episode metadata must be a JSON object")
    title = tags.get("TIT2") or clean(path.stem)
    description = tags.get("COMM") or tags.get("USLT")
    milliseconds = tags.get("TLEN", "")
    duration = (int(milliseconds) + 500) // 1000 if re.fullmatch(r"[0-9]{1,12}", milliseconds) else None
    published, date_source = date_and_source(path, tags, info.st_mtime, tag_source)
    episode = Episode(path.name, str(uuid5(namespace, path.name)), info.st_size, title, description,
                      tags.get("TPE1", ""), published, duration or None, MEDIA_TYPES[path.suffix.lower()])
    for field in ("title", "description", "author", "guid", "duration"):
        if field in saved:
            value = saved[field]
            if field == "duration" and (value is None or type(value) is int and value >= 0):
                episode.duration = value
            elif field != "duration" and isinstance(value, str) and (field != "guid" or clean(value)):
                setattr(episode, field, clean(value))
            else:
                raise ValueError(f"{path.name}: invalid {field} override")
    if "published" in saved:
        if not isinstance(saved["published"], str):
            raise ValueError(f"{path.name}: published date must be an ISO 8601 string")
        episode.published = datetime.fromisoformat(saved["published"])
        if episode.published.tzinfo is None:
            raise ValueError(f"{path.name}: published date needs a time zone")
        date_source = "site override"
    if "description" not in saved and not description:
        episode.description = episode.title
    return episode, date_source


def episode_json(episode):
    metadata = {key: getattr(episode, key) for key in EPISODE_FIELDS}
    metadata["published"] = episode.published.isoformat()
    return metadata


def collect(root, namespace, overrides=None, *, infer_show=True):
    if overrides is not None and not isinstance(overrides, dict):
        raise ValueError("episodes must be an object keyed by MP3 filename")
    overrides = overrides or {}
    episodes = []
    album = artist = ""
    paths = sorted(audio_files(root))
    missing = overrides.keys() - {path.name for path in paths}
    if missing:
        raise ValueError(f"missing published audio: {', '.join(sorted(missing))}")
    for path in paths:
        print(f"\n  · {path.name}")
        if not re.fullmatch(r"[A-Za-z0-9._-]+", path.name):
            print(f"warning: use an ASCII filename for Apple Podcasts: {path.name}", file=sys.stderr)
        sidecar = path.with_name(path.name + ".json")
        artwork = path.with_name(path.name + ".jpeg")
        has_metadata, has_art = sidecar.is_file(), artwork.is_file()
        is_m4a = path.suffix.lower() == ".m4a"
        tag_source = "M4A tags" if is_m4a else "ID3"
        try:
            info = path.stat()
            if info.st_size == 0:
                raise ValueError("empty audio file")
            saved = episode_metadata(sidecar, overrides.get(path.name, {}))
            tags, jpeg = inspect_audio(path, metadata=infer_show or not has_metadata or any(key not in saved for key in EPISODE_FIELDS),
                                       artwork=not has_art)
        except (OSError, ValueError) as error:
            raise ValueError(f"{path.name}: {error}") from error
        album = album or tags.get("TALB", "")
        artist = artist or tags.get("TPE1", "")
        episode, date_source = make_episode(path, info, namespace, tags, saved, tag_source)
        if not has_metadata:
            has_tags = has_embedded_tags(path, tags)
            if not has_tags:
                print(f"    ! {path.name}: no usable embedded tags", file=sys.stderr)
            with sidecar.open("x", encoding="utf-8") as output:
                output.write(json.dumps(episode_json(episode), ensure_ascii=False, indent=2) + "\n")
            source = tag_source + " + defaults" if has_tags else "defaults; no usable embedded tags"
            if saved:
                source += " + site overrides: " + ", ".join(key for key in EPISODE_FIELDS if key in saved)
            report("JSON", "created", sidecar.name, source)
            print(f"                    title: {'site override' if 'title' in saved else tag_source if tags.get('TIT2') else 'filename'}; "
                  f"date: {date_source}")
        else:
            report("JSON", "reused", sidecar.name, "exists; export skipped")
        if has_art:
            report("JPEG", "reused", artwork.name, "exists; export skipped")
            episode.artwork = artwork.name
        elif jpeg:
            with artwork.open("xb") as output:
                output.write(jpeg)
            report("JPEG", "exported", artwork.name, "M4A cover art" if is_m4a else "ID3 APIC")
            episode.artwork = artwork.name
        else:
            report("JPEG", "missing", artwork.name, "no embedded JPEG; nothing created")
        episodes.append(episode)
    if not episodes:
        raise ValueError(f"no MP3 or M4A episodes found in {root}")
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
    ET.SubElement(channel, f"{{{ATOM}}}link", href=base + FEED, rel="self", type="application/rss+xml")
    text(channel, "description", show["description"])
    text(channel, "language", show["language"])
    text(channel, i + "author", show["author"])
    text(channel, i + "explicit", "true" if show["explicit"] else "false")
    text(channel, i + "type", "episodic")
    if show["artwork"]:
        ET.SubElement(channel, i + "image", href=base + quote(show["artwork"]))
    for value in (show["category"], *show.get("extra_categories", [])):
        category, _, subcategory = value.partition(":")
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
        text(item, "link", base + "#" + episode.anchor)
        ET.SubElement(item, "enclosure", url=base + episode.url_path, length=str(episode.size), type=episode.media_type)
        ET.SubElement(item, "guid", isPermaLink="false").text = episode.guid
        text(item, "pubDate", format_datetime(episode.published))
        text(item, i + "author", episode.author or show["author"])
        text(item, i + "explicit", "true" if show["explicit"] else "false")
        if episode.duration is not None:
            text(item, i + "duration", str(episode.duration))
        if episode.artwork:
            ET.SubElement(item, i + "image", href=base + quote(episode.artwork))
    ET.indent(root)
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8", xml_declaration=False) + b"\n"


def page(show, episodes, *, media_dir=""):
    title, description = escape(show["title"]), escape(show["description"])
    apple = show.get("apple_podcasts_url", "")
    if not isinstance(apple, str) or (apple.strip() and not web_url(apple)):
        raise ValueError("apple_podcasts_url must be an HTTP(S) URL or an empty string")
    apple_link = f'<a href="{escape(web_url(apple))}">Apple Podcasts</a>' if apple.strip() else ""
    cover = f'<img src="{quote(show["artwork"])}" alt="" width="80" height="80">' if show["artwork"] else ""
    entries = []
    for episode in episodes:
        date = episode.published.date().isoformat()
        url = "./" + quote(media_dir) + episode.url_path
        notes = render_notes(episode.description) if episode.description != episode.title else ""
        artwork = (f'<img class="episode-artwork" src="{quote(episode.artwork)}" alt="" loading="lazy" decoding="async">'
                   if episode.artwork else "")
        player = f'<audio controls preload="none" src="{url}"></audio>' if episode.media_type.startswith("audio/") else ""
        download = escape(Path(episode.filename).suffix[1:].upper())
        entries.append(f'''<article id="{episode.anchor}">
  <h2>{escape(episode.title)}</h2>
  <time datetime="{date}">{date}</time>
  {artwork}
  {notes}
  {player}
  <a href="{url}" download>Download {download}</a>
</article>''')
    return f'''<!doctype html>
<html lang="{escape(show['language'])}">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="alternate" type="application/rss+xml" title="{title}" href="{FEED}">
<style>
  :root {{ color-scheme: light dark; font: 1rem/1.55 system-ui, sans-serif; --rule: #d8dfde; --accent: #17685c; }}
  @media (prefers-color-scheme: dark) {{ :root {{ --rule: #3c4545; --accent: #8bd8c9; }} }}
  body {{ max-width: 42rem; margin: clamp(1.5rem, 6vw, 4rem) auto; padding: 0 1.25rem; overflow-wrap: anywhere; }}
  header {{ padding-bottom: 1.5rem; }}
  header img {{ width: 5rem; height: 5rem; border-radius: .75rem; object-fit: cover; }}
  h1 {{ margin: .5rem 0; font-size: clamp(1.7rem, 5vw, 2.4rem); line-height: 1.2; }}
  header p {{ margin: .5rem 0 1rem; }}
  header nav {{ display: flex; flex-wrap: wrap; gap: .5rem; }}
  header a {{ display: inline-block; padding: .25rem .75rem; border: 1px solid currentColor; border-radius: 999px; color: var(--accent); font-size: .875rem; text-underline-offset: .15em; }}
  article {{ border-top: 1px solid var(--rule); padding: 1.25rem 0; }}
  article h2 {{ margin: 0 0 .2rem; font-size: 1.25rem; line-height: 1.35; }}
  time {{ color: GrayText; font-size: .875rem; font-variant-numeric: tabular-nums; }}
  .episode-artwork {{ display: block; max-width: min(100%, 18rem); height: auto; margin: .75rem 0; border-radius: .5rem; }}
  p {{ white-space: pre-wrap; }}
  blockquote {{ margin-inline: 0; padding-inline-start: 1rem; border-inline-start: 2px solid var(--rule); }}
  audio {{ display: block; width: 100%; margin: .75rem 0; }}
</style>
<header>
  {cover}
  <h1>{title}</h1>
  <p>{description}</p>
  <nav aria-label="Subscribe">
    <a href="{FEED}">Subscribe via RSS</a>
    {apple_link}
  </nav>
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


def load_show(root, config, flat):
    config = config or root / ("site_info.json" if flat else "podcast.json")
    show = json.loads(config.read_text(encoding="utf-8"))
    if not isinstance(show, dict) or not isinstance(show.get("base_url"), str):
        raise ValueError(f"{config.name}: base_url must be a string")
    if flat:
        defaults = dict(title="", description="", author="", owner_email="", language="en", category="Society & Culture",
                        artwork="", explicit=False, guid_namespace=str(uuid5(NAMESPACE_URL, show.get("base_url", "").rstrip("/") + "/")))
        show = defaults | show
    for field in ("base_url", "title", "description", "author", "owner_email", "language", "category", "artwork", "guid_namespace"):
        if not isinstance(show.get(field), str):
            raise ValueError(f"{config.name}: {field} must be a string")
        show[field] = clean(show[field])
    parts = urlsplit(show["base_url"])
    if (parts.scheme not in ("https", "http") or not parts.hostname or parts.username is not None
            or parts.query or parts.fragment or re.search(r"[\s?#]|[^\x21-\x7e]", show["base_url"])):
        raise ValueError("base_url must be an absolute HTTP(S) directory URL without a query or fragment")
    show["base_url"] = show["base_url"].rstrip("/") + "/"
    if not show["language"] or not show["category"].partition(":")[0].strip() or not isinstance(show.get("explicit"), bool):
        raise ValueError(f"set language, an Apple category, and a boolean explicit value in {config.name}")
    if show.get("episodes") is not None and not isinstance(show["episodes"], dict):
        raise ValueError("episodes must be an object keyed by audio filename")
    if show.get("cover_jpeg") and not show["artwork"]:
        raise ValueError(f'{config.name}: replace cover_jpeg with "artwork": "podcast-cover.jpeg" and keep the JPEG beside it')
    return show, config, parts.hostname


def build(root, *, config=None, flat=False):
    show, config, hostname = load_show(root, config, flat)
    print(f"\n  Podcast build · {hostname}")
    print(f"  Settings      · {config.name}")
    episodes, album, artist = collect(root, UUID(show["guid_namespace"]), show.get("episodes"),
                                      infer_show=not show["title"] or not show["author"])
    show["title"] = show["title"] or album or "Podcast"
    show["description"] = show["description"] or show["title"]
    show["author"] = show["author"] or artist or show["title"]
    artwork = show["artwork"]
    print("\n  Show cover")
    if artwork:
        if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]*\.(?:png|jpe?g)", artwork, re.IGNORECASE) or not (root / artwork).is_file():
            raise ValueError(f"artwork must be the ASCII filename of an existing JPG or PNG next to {config.name}")
        report("Image", "reused", artwork, config.name)
    elif flat:
        if not (artwork := next((episode.artwork for episode in episodes if episode.artwork), "")):
            report("Image", "missing", "show cover", f"set artwork in {config.name} before submitting")
        else:
            report("JPEG", "reused", artwork, "from an episode")
        show["artwork"] = artwork
    else:
        show["artwork"] = COVER
        (root / COVER).write_bytes(placeholder_cover())
        report("PNG", "created", COVER, "default show cover")

    html = page(show, episodes)
    (root / FEED).write_bytes(rss(show, episodes))
    (root / "index.html").write_text(html, encoding="utf-8")
    if hostname == "example.com":
        print(f"    ! Draft feed: set base_url in {config.name} before publishing.", file=sys.stderr)
    print("\n  Site output")
    report("RSS", "built", FEED, f"{len(episodes)} episode{'s' if len(episodes) != 1 else ''}")
    report("HTML", "built", "index.html", f"{sum(bool(episode.artwork) for episode in episodes)} with artwork")


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON keys")
    return result


def clean_exports(root, *, config=None, flat=False):
    """Remove only sidecars that can be reproduced from the current sources."""
    show, _, hostname = load_show(root, config, flat)
    namespace = UUID(show["guid_namespace"])
    overrides = show.get("episodes") or {}
    print(f"\n  Podcast clean · {hostname}")
    removed = kept = 0
    for path in sorted(audio_files(root)):
        sidecar, artwork = (path.with_name(path.name + suffix) for suffix in (".json", ".jpeg"))
        candidates = [(label, file) for label, file in (("JSON", sidecar), ("JPEG", artwork))
                      if file.exists() or file.is_symlink()]
        if not candidates:
            continue
        print(f"\n  · {path.name}")
        tags, jpeg = inspect_audio(path, metadata=sidecar.is_file() and not sidecar.is_symlink(),
                                   artwork=artwork.is_file() and not artwork.is_symlink())
        tag_source = "M4A tags" if path.suffix.lower() == ".m4a" else "ID3"
        for label, file in candidates:
            matches = False
            if file.is_symlink() or not file.is_file():
                reason = "not a regular file"
            elif label == "JPEG":
                if jpeg is None:
                    reason = "no embedded JPEG"
                else:
                    matches = file.stat().st_size == len(jpeg) and file.read_bytes() == jpeg
                    reason = "matches embedded JPEG byte for byte" if matches else "differs from embedded JPEG"
            elif not has_embedded_tags(path, tags):
                reason = "no usable embedded tags"
            else:
                try:
                    stored = json.loads(file.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
                    episode, _ = make_episode(path, path.stat(), namespace, tags, overrides.get(path.name, {}), tag_source)
                    # Compare content, not indentation or key order; distinguish booleans and numbers.
                    matches = json.dumps(stored, sort_keys=True) == json.dumps(episode_json(episode), sort_keys=True)
                    source = tag_source + (" + site overrides" if overrides.get(path.name) else "")
                    reason = f"{'matches' if matches else 'differs from'} a fresh export ({source} + defaults)"
                except ValueError as error:
                    reason = f"cannot verify JSON: {error}"
            if matches:
                file.unlink()
                removed += 1
            else:
                kept += 1
            report(label, "removed" if matches else "kept", file.name, reason)
    print(f"\n  Clean summary · {removed} removed, {kept} kept")
    if removed:
        print("  Run make to regenerate the removed files.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clean", action="store_true", help="remove only reproducible episode JSON and JPEG files")
    command = clean_exports if parser.parse_args().clean else build
    try:
        project = Path(__file__).resolve().parent
        demo = project / "local" / "demo"
        if (project / "site_info.json").is_file():
            command(project, flat=True)
        elif not any(audio_files(project)) and demo.is_dir() and any(audio_files(demo)):
            print("Using the local demo in local/demo/")
            command(demo, config=project / "podcast.json")
        else:
            command(project)
    except (OSError, ValueError) as error:
        sys.exit(f"make podcast: {error}")
