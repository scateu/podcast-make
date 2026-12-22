"""Build a static podcast site from previously restored local files."""

import json
import re
import sys
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from html import unescape
from pathlib import Path
from urllib.parse import quote
from uuid import NAMESPACE_URL, uuid5
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from generate import ATOM, FEED, ITUNES, Episode, air_date, clean, episode_artwork, page
from id3 import read_id3


TYPES = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".pdf": "application/pdf"}
LEGACY = ".legacy.json"
CST = timezone(timedelta(hours=8))
GOOGLE = "http://www.google.com/schemas/play-podcasts/1.0"


def xml_text(value):
    return (value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#039;"))


def tag(name, value, level=2):
    return "\t" * level + f"<{name}>{value}</{name}>\n"


def cdata(value):
    return "<![CDATA[" + value.replace("]]>", "]]]]><![CDATA[>") + "]]>"


def header(config, date):
    old = config["version"] == "3.1"
    version, lang, base = config["version"], config["feed_language"], config["url"]
    title, desc = (xml_text(config[k]) for k in ("podcast_title", "podcast_description"))
    name, email = (xml_text(config[k]) for k in ("author_name", "author_email"))
    cover = base + config["img_dir"] + config.get("podcast_cover", "itunes_image.jpg")
    out = f'<?xml version="1.0" encoding="{config["feed_encoding"]}"?>\n'
    comment = f'<!-- generator="Podcast Generator {version}" -->\n'
    if old:
        out += f'    {comment}    <rss xmlns:itunes="{ITUNES}" xmlns:googleplay="{GOOGLE}" '
        out += f'xml:lang="{lang}" version="2.0" xmlns:atom="{ATOM}">\n'
    else:
        out += comment + f'<rss xmlns:itunes="{ITUNES}"\n     xmlns:googleplay="{GOOGLE}"\n'
        out += f'     xml:lang="{lang}"\n     version="2.0"\n     xmlns:atom="{ATOM}"\n'
        out += '     xmlns:podcast="https://podcastindex.org/namespace/1.0">\n'
    out += "\t<channel>\n" + tag("title", title) + tag("link", base)
    out += f'\t\t<atom:link href="{base}{FEED}" rel="self" type="application/rss+xml" />\n'
    out += tag("description", desc) + tag("generator", f"Podcast Generator {version} - http://www.podcastgenerator.net")
    out += tag("lastBuildDate", format_datetime(date)) + tag("language", lang[:2] if old else lang)
    out += tag("copyright", xml_text(config["copyright"]))
    if not old:
        out += tag("managingEditor", email) + tag("webMaster", xml_text(config["webmaster"]))
    out += f'\t\t<itunes:image href="{cover}" />\n\t\t<image>\n'
    out += tag("url", cover, 3) + tag("title", title, 3) + tag("link", base, 3) + "\t\t</image>\n"
    out += tag("itunes:summary", desc) + tag("itunes:subtitle", xml_text(config["podcast_subtitle"]))
    out += tag("itunes:author", name) + "\t\t<itunes:owner>\n"
    out += tag("itunes:name", name, 3) + tag("itunes:email", email, 3) + "        </itunes:owner>\n"
    out += f'        <itunes:explicit>{config["explicit_podcast"]}</itunes:explicit>\n'
    for index in range(3):
        if value := config.get(f"itunes_category[{index}]"):
            main, _, sub = xml_text(value).partition(":")
            if old:
                out += f'\t\t<itunes:category text="{xml_text(value)}"></itunes:category>\n'
            elif sub:
                out += f'\t\t<itunes:category text="{main}">\n\t\t\t<itunes:category text="{sub}"/>\n\t\t</itunes:category>\n'
            else:
                out += f'\t\t<itunes:category text="{main}"/>\n'
    return out


def render_item(root, config, path, sidecar, published, tags, artwork_overrides):
    old = config["version"] == "3.1"
    base = config["url"]
    url = base + config["upload_dir"] + quote(path.name, safe="")
    key = config["link"].replace("$url", "").replace("?", "").replace("=", "")
    permalink = f"{base}?{key}={quote(path.name, safe='')}"
    original_guid = f"{base}?{key}={path.name}"

    def value(field, default=""):
        return sidecar.findtext(field, default) if sidecar is not None else default

    def line(name, content):
        return tag(name, content, 3)

    title = value("titlePG", tags.get("TIT2") or path.stem)
    notes = value("shortdescPG", tags.get("COMM") or tags.get("USLT") or "")
    long_desc = value("longdescPG")
    desc = long_desc if not old and long_desc.strip() else notes
    name, email = value("authorPG/namePG", tags.get("TPE1", "")), value("authorPG/emailPG")
    author = (f"{email} ({name})" if name else email) if email else f'{config["author_email"]} ({config["author_name"]})'
    image = value("imgPG")
    if path.name in artwork_overrides:
        saved = artwork_overrides[path.name]
        image = base + saved if saved.startswith("media/") else saved
    elif not image:
        for suffix in (".png", ".jpg"):
            candidate = config["img_dir"] + path.stem + suffix
            if (root / candidate).is_file():
                image = base + candidate
                break

    duration = value("fileInfoPG/duration")
    if sidecar is None and re.fullmatch(r"[0-9]{1,12}", tags.get("TLEN", "")):
        duration = str(int(tags["TLEN"]) // 1000)
    mime = TYPES[path.suffix.lower()]
    # In 3.1 the editor stored pre-escaped XML text in CDATA. New ID3 input must be escaped.
    raw31 = old and sidecar is not None
    out = "\n        <item>\n" if old else "\n    <item>\n"
    out += line("title", title if raw31 else xml_text(title))
    if not old:
        for field in ("episode", "season"):
            if number := value(field + "NumPG"):
                out += line("itunes:" + field, number) + line("podcast:" + field, number)
    text = (lambda entry: entry if raw31 else xml_text(entry)) if old else cdata
    out += line("itunes:subtitle", text(notes)) + line("description", text(desc))
    if not old or value("longdescPG") == "<![CDATA[]]>":
        out += line("itunes:summary", cdata(value("longdescPG") if old else notes))
    out += line("link", permalink)
    out += f'\t\t\t<enclosure url="{xml_text(url)}" length="{path.stat().st_size}" type="{mime}"></enclosure>\n'
    guid = original_guid if old else value("guid", original_guid)
    out += line("guid", guid if raw31 else xml_text(guid)) + line("itunes:duration", duration)
    out += line("author", author if raw31 else xml_text(author))
    out += line("itunes:author", (name or config["author_name"]) if raw31 else xml_text(name or config["author_name"]))
    keywords = value("keywordsPG")
    if (old and keywords == "<![CDATA[]]>") or (not old and keywords):
        out += line("itunes:keywords", keywords)
    out += line("itunes:explicit", value("explicitPG", config["explicit_podcast"]))
    if image:
        out += f'\t\t\t<itunes:image href="{xml_text(image)}" />\n'
        if not old:
            out += f'\t\t\t<googleplay:image href="{xml_text(image)}" />\n'
    out += line("pubDate", format_datetime(published))
    if not old and sidecar is not None and sidecar.find("customTagsPG") is not None:
        out += "".join(f"\t\t\t{entry}\n" for entry in value("customTagsPG").split("\n"))
    body = Episode(path.name, str(uuid5(NAMESPACE_URL, guid)), path.stat().st_size,
                   unescape(title) if raw31 else title, desc,
                   name, published, None, mime)
    return out + "\t\t</item>\n", body


def build(root):
    config = json.loads((root / LEGACY).read_text(encoding="utf-8"))
    overrides = root / "artwork-overrides.json"
    artwork_overrides = json.loads(overrides.read_text(encoding="utf-8")) if overrides.exists() else {}
    episodes = []
    for path in sorted((root / config["upload_dir"]).iterdir()):
        if not path.is_file() or path.name.startswith(".") or path.suffix.lower() not in TYPES:
            continue
        saved = root / "metadata" / (path.stem + ".xml")
        tags = {}
        mtime = path.stat().st_mtime
        if saved.is_file():
            metadata = ET.parse(saved).getroot().find("episode")
            if metadata is None:
                raise ValueError(f"missing <episode> in {saved}")
            published = datetime.fromtimestamp(int(mtime), CST)
        elif path.suffix.lower() == ".mp3":
            metadata = None
            tags = {key: clean(val) for key, val in read_id3(path).items()}
            published = air_date(path, tags, mtime).astimezone(CST)
        else:
            continue  # Non-MP3 attachments must have historical metadata to become feed items.
        xml, episode = render_item(root, config, path, metadata, published, tags, artwork_overrides)
        if path.suffix.lower() == ".mp3":
            try:
                episode.artwork = episode_artwork(path, root)
            except ValueError as error:
                print(f"warning: could not extract artwork from {path.name}: {error}", file=sys.stderr)
        episodes.append((xml, episode))
    if not episodes:
        raise ValueError("no episodes to migrate")
    episodes.sort(key=lambda pair: pair[1].published, reverse=True)
    built = max(datetime.fromtimestamp(config["build_time"], CST), episodes[0][1].published)
    footer = "\n    </channel>\n" + ("    " if config["version"] == "3.1" else "") + "</rss>\n"
    rss = (header(config, built) + "".join(xml for xml, _ in episodes) + footer).encode("utf-8")
    ET.fromstring(rss)
    show = dict(title=config["podcast_title"], description=config["podcast_description"],
                language=config["feed_language"], artwork=config["img_dir"] + config.get("podcast_cover", "itunes_image.jpg"),
                apple_podcasts_url=config.get("apple_podcasts_url", ""))
    html = page(show, [episode for _, episode in episodes], media_dir=config["upload_dir"])
    (root / FEED).write_bytes(rss)
    (root / "index.html").write_text(html, encoding="utf-8")
    print(f"Built {root.name}: {len(episodes)} items, {len(rss)} feed bytes")


if __name__ == "__main__":
    try:
        build(Path.cwd())
    except (OSError, ValueError, ET.ParseError, KeyError) as error:
        sys.exit(f"make podcast: {error}")
