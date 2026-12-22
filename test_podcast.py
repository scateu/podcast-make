import contextlib
import io
import json
import os
import struct
import subprocess
import tempfile
import unittest
import wave
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from unittest.mock import patch
from uuid import UUID
from xml.etree import ElementTree as ET

from edit_id3 import Chapter, make_frame, raw_frames, update
from encode_mp3 import BITRATES, chapter_time, encode
from generate import ATOM, ITUNES, build, clean_exports
from id3 import export_artwork, pack_syncsafe, read_id3, read_tag, syncsafe, text_fields
from show_notes import render_notes


AUDIO = b"\xff\xfb\x54\xc4" + b"sample audio bytes" + b"TAG" + bytes(125)
JPEG = b"\xff\xd8\xff\xe0test image\xff\xd9"
PNG = b"\x89PNG\r\n\x1a\ntest image"


def frame(key, value, version=3, flag=0):
    size = pack_syncsafe(len(value)) if version == 4 else len(value).to_bytes(4, "big")
    return key + size + bytes((0, flag)) + value


def tagged(body, version=3, flags=0):
    return b"ID3" + bytes((version, 0, flags)) + pack_syncsafe(len(body)) + body + AUDIO


class PodcastTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.mp3 = self.root / "2024-11-24-Bai.mp3"

    def test_forecast_utf16_with_artwork_and_chapters(self):
        artwork = frame(b"APIC", b"\0image/jpeg\0\x03\0\xff\xd8\xff\xd9")
        chapter = frame(b"CHAP", b"ch1\0" + bytes(16) + make_frame("TIT2", "开场", 3))
        notes = "简介\nForecast & friends"
        tag = (artwork + chapter + make_frame("TIT2", "老白小哥", 3)
               + make_frame("COMM", notes, 3) + make_frame("USLT", notes, 3) + bytes(200))
        self.mp3.write_bytes(tagged(tag))
        old_mtime = self.mp3.stat().st_mtime_ns
        self.assertEqual(read_id3(self.mp3)["COMM"], notes)
        update(self.mp3, {"TIT2": "新标题", "notes": "更新\n第二行", "date": "2024-11-24"})
        data = self.mp3.read_bytes()
        fields = read_id3(self.mp3)
        self.assertEqual(fields["TIT2"], "新标题")
        self.assertEqual(fields["COMM"], "更新\n第二行")
        self.assertEqual(fields["COMM"], fields["USLT"])
        self.assertEqual((fields["TYER"], fields["TDAT"]), ("2024", "2411"))
        self.assertEqual(syncsafe(data[6:10]), len(tag))
        self.assertEqual(data[10 + len(tag):], AUDIO)
        self.assertEqual(dict(raw_frames(data[10:10 + len(tag)], 3))["APIC"], artwork)
        self.assertIn(("CHAP", chapter), raw_frames(data[10:10 + len(tag)], 3))
        self.assertEqual(self.mp3.stat().st_mtime_ns, old_mtime)

    def test_id3v24_size_and_lyrics_preservation(self):
        lyrics = make_frame("USLT", "different from the comment", 4)
        title = "长" * 65
        self.mp3.write_bytes(tagged(make_frame("TIT2", title, 4) + lyrics + make_frame("COMM", "notes", 4), 4))
        self.assertEqual(read_id3(self.mp3)["TIT2"], title)
        update(self.mp3, {"notes": "new notes", "date": "2025-03-04"})
        self.assertEqual(read_id3(self.mp3)["TDRC"], "2025-03-04")
        self.assertEqual(read_id3(self.mp3)["USLT"], "different from the comment")
        self.assertEqual(read_id3(self.mp3)["COMM"], "new notes")
        self.assertTrue(self.mp3.read_bytes().endswith(AUDIO))

    def test_unsigned_tag_flags_supported_for_reading_not_editing(self):
        encoded = b"\0A\xff\x00\xe1"
        body = b"\x00\x00\x00\x06\x00\x00\x00\x00\x00\x00"  # v2.3 extended header
        original = tagged(body + b"TIT2" + b"\0\0\0\x04\0\0" + encoded, flags=0xc0)
        self.mp3.write_bytes(original)
        self.assertEqual(read_id3(self.mp3)["TIT2"], "Aÿá")
        with self.assertRaisesRegex(ValueError, "tag-level flags"):
            update(self.mp3, {"TIT2": "new"})
        self.assertEqual(self.mp3.read_bytes(), original)

    def test_refuses_to_grow_tag_with_chapter_offsets(self):
        original = tagged(frame(b"CHAP", b"ch\0" + bytes(16)))
        self.mp3.write_bytes(original)
        with self.assertRaisesRegex(ValueError, "moving audio offsets"):
            update(self.mp3, {"TIT2": "new"})
        self.assertEqual(self.mp3.read_bytes(), original)

    def test_add_tag_to_untagged_file(self):
        self.mp3.write_bytes(AUDIO)
        update(self.mp3, {"TIT2": "标题", "TRCK": "7/15"})
        self.assertEqual(read_id3(self.mp3), {"TIT2": "标题", "TRCK": "7/15"})
        self.assertTrue(self.mp3.read_bytes().endswith(AUDIO))

    def test_export_multiple_v24_pictures_and_ignore_linked_frames(self):
        # A multibyte description ends on a UTF-16 code-unit boundary.
        utf16 = b"\xff\xfe" + "Cover 图".encode("utf-16-le") + b"\0\0"
        images = (frame(b"APIC", b"\x01image/png\0\x03" + utf16 + PNG, 4)
                  + frame(b"APIC", b"\x03-->\0\x03\0https://example.org/image.jpg", 4)
                  + frame(b"APIC", b"\x03image/svg+xml\0\x00\0<svg/>", 4)
                  + frame(b"APIC", b"\x03image/jpeg\0\x04\0" + JPEG.replace(b"\xff\xe0", b"\xff\x00\xe0"), 4, flag=0x02))
        original = tagged(images, 4)
        self.mp3.write_bytes(original)
        output = export_artwork(self.mp3, self.root / "images" / "embedded")
        self.assertEqual([path.name for path in output], [self.mp3.name + ".png", self.mp3.name + ".2.jpg"])
        self.assertEqual([path.read_bytes() for path in output], [PNG, JPEG])
        self.assertEqual(self.mp3.read_bytes(), original)

    def test_show_notes_render_legacy_markup_and_plain_entities(self):
        rendered = render_notes(
            '&lt;p&gt;打印机&amp;CNC &lt;a href=&quot;https://music.163.com/#/album?id=34867218&quot;&gt;红与黑&lt;/a&gt;&lt;/p&gt;'
            '&lt;p&gt;See Also: &lt;a&gt;https://new.shuge.org/&lt;/a&gt;&lt;/p&gt;'
            '&lt;blockquote&gt;&lt;p&gt;Use promo code tuna&lt;/p&gt;&lt;/blockquote&gt;'
        )
        self.assertIn('<p>打印机&amp;CNC <a href="https://music.163.com/#/album?id=34867218">红与黑</a></p>', rendered)
        self.assertIn('<a href="https://new.shuge.org/">https://new.shuge.org/</a>', rendered)
        self.assertIn('<blockquote><p>Use promo code tuna</p></blockquote>', rendered)
        self.assertEqual(render_notes("打印机&amp;CNC\n3 < 5 & 7 > 5"), "<p>打印机&amp;CNC\n3 &lt; 5 &amp; 7 &gt; 5</p>")

    def test_show_notes_drop_active_markup_and_unsafe_links(self):
        rendered = render_notes(
            '<p onclick="bad()"><script>alert(1)</script><img src=x onerror="bad()">'
            '<a href="java&#x09;script:bad()">unsafe</a> '
            '<a href="https://example.org/?a=1&amp;b=2" onclick="bad()">safe</a></p>'
        )
        self.assertEqual(rendered, '<div class="episode-notes"><p>unsafe <a href="https://example.org/?a=1&amp;b=2">safe</a></p></div>')

    def test_wav_encoder_tags_and_never_overwrites(self):
        wav = self.root / "recording.wav"
        with wave.open(str(wav), "wb") as source:
            source.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            source.writeframes(bytes(32000))
        original = wav.read_bytes()

        def mock_lame(args, *, check):
            self.assertTrue(check)
            self.assertEqual(args[:-2], ["lame", "--silent", "--cbr", "-b", "64"])
            self.assertEqual(Path(args[-2]), wav)
            Path(args[-1]).write_bytes(AUDIO)

        with patch("encode_mp3.subprocess.run", side_effect=mock_lame) as run:
            encode(wav, self.mp3, "lame", {"TIT2": "中文", "TALB": "Show", "notes": "第一行\n第二行"}, JPEG)
            with self.assertRaisesRegex(ValueError, "refusing to overwrite"):
                encode(wav, self.mp3, "lame", {}, JPEG)
            run.assert_called_once()
        fields = read_id3(self.mp3)
        self.assertEqual(fields, {"TIT2": "中文", "TALB": "Show", "COMM": "第一行\n第二行", "USLT": "第一行\n第二行", "TLEN": "1000"})
        self.assertEqual(export_artwork(self.mp3, self.root / "art")[0].read_bytes(), JPEG)
        self.assertTrue(self.mp3.read_bytes().endswith(AUDIO))
        self.assertEqual(wav.read_bytes(), original)

        dest = self.root / "failed.mp3"
        with patch("encode_mp3.subprocess.run", side_effect=subprocess.CalledProcessError(1, "lame")):
            with self.assertRaises(subprocess.CalledProcessError):
                encode(wav, dest, "lame", {})
        self.assertFalse(dest.exists())
        self.assertEqual(list(self.root.glob(".podcast-encode-*")), [])

    def test_forecast_bitrates_and_chapter_metadata(self):
        self.assertEqual(BITRATES, (64, 80, 96, 128, 160, 192, 224, 256, 320))
        self.assertEqual(chapter_time("1:08:30.25"), 4110250)
        with self.assertRaises(ValueError):
            chapter_time("00:60")

        wav = self.root / "chapter.wav"
        with wave.open(str(wav), "wb") as source:
            source.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            source.writeframes(bytes(32000))

        def mock_lame(args, *, check):
            self.assertTrue(check)
            self.assertEqual(args[:-2], ["lame", "--silent", "--cbr", "-b", "320", "--resample", "32"])
            Path(args[-1]).write_bytes(AUDIO)

        chapters = [Chapter(0, "开场", "https://example.org/", PNG), Chapter(500, "结尾")]
        with patch("encode_mp3.subprocess.run", side_effect=mock_lame):
            encode(wav, self.mp3, "lame", {}, JPEG, bitrate=320, chapters=chapters)
            with self.assertRaisesRegex(ValueError, "must increase"):
                encode(wav, self.root / "bad.mp3", "lame", {}, bitrate=320, chapters=chapters[::-1])
        self.assertFalse((self.root / "bad.mp3").exists())
        tag, version, _ = read_tag(self.mp3)
        self.assertEqual(version, 3)
        raw = raw_frames(tag, version)
        self.assertEqual(dict(raw)["CTOC"][10:], b"toc\0\x03\x02chp0\0chp1\0")
        chapter_bodies = [frame[10:] for key, frame in raw if key == "CHAP"]
        for index, start in enumerate((0, 500)):
            element, _, payload = chapter_bodies[index].partition(b"\0")
            self.assertEqual(element, f"chp{index}".encode("ascii"))
            self.assertEqual(struct.unpack(">4I", payload[:16]), (start, start + 500, 0xffffffff, 0xffffffff))
            self.assertEqual(text_fields(payload[16:], version)["TIT2"], chapters[index].title)
            if index == 0:
                nested = dict(raw_frames(payload[16:], version))
                self.assertEqual(nested["WXXX"][10:], b"\0chapter url\0https://example.org/")
                self.assertEqual(nested["APIC"][10:], b"\0image/png\0\0\0" + PNG)
        self.assertEqual(export_artwork(self.mp3, self.root / "art")[0].read_bytes(), JPEG)

    def test_feed_and_page(self):
        config = json.loads(Path(__file__).with_name("podcast.json").read_text())
        config.pop("apple_podcasts_url", None)
        config.update(base_url="https://pod.example/show", category="Society & Culture:Documentary")
        settings = self.root / "podcast.json"
        settings.write_text(json.dumps(config))
        self.mp3.write_bytes(tagged(make_frame("TIT2", '中文 <title> & "test"', 3)
                                    + make_frame("TALB", "Test show", 3)
                                    + make_frame("COMM", "Line 1 & Line 2", 3)
                                    + make_frame("TLEN", "3585841", 3)
                                    + make_frame("TYER", "2023", 3)
                                    + frame(b"APIC", b"\0image/jpeg\0\x03\0" + JPEG)))
        untitled = self.root / "older & untagged.MP3"
        untitled.write_bytes(AUDIO)
        untitled.with_suffix(".publish.json").write_text('{"guid":"older-id","published":"2023-01-01T00:00:00Z"}')
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            build(self.root)
        exported = self.root / (self.mp3.name + ".jpeg")
        self.assertEqual(exported.read_bytes(), JPEG)
        channel = ET.parse(self.root / "feed.xml").find("channel")
        self.assertFalse((self.root / "podcast.xml").exists())
        namespace = {"itunes": ITUNES, "atom": ATOM}
        self.assertEqual(channel.findtext("title"), "Test show")
        self.assertEqual(channel.find("atom:link", namespace).get("href"), "https://pod.example/show/feed.xml")
        self.assertEqual(channel.find("itunes:category/itunes:category", namespace).get("text"), "Documentary")
        newest, older = channel.findall("item")
        self.assertEqual(newest.findtext("title"), '中文 <title> & "test"')
        self.assertEqual(parsedate_to_datetime(newest.findtext("pubDate")), datetime.fromisoformat(
            json.loads(self.mp3.with_suffix(".publish.json").read_text())["published"]))
        self.assertEqual(newest.findtext("itunes:duration", namespaces=namespace), "3586")
        self.assertEqual(newest.find("enclosure").attrib,
                         {"url": "https://pod.example/show/2024-11-24-Bai.mp3",
                          "length": str(self.mp3.stat().st_size), "type": "audio/mpeg"})
        self.assertEqual(older.findtext("title"), "older & untagged")
        self.assertTrue(older.find("enclosure").get("url").endswith("older%20%26%20untagged.MP3"))
        self.assertIsNone(older.find("itunes:duration", namespace))
        guid = newest.find("guid")
        self.assertEqual(guid.get("isPermaLink"), "false")
        self.assertEqual(UUID(guid.text).version, 5)
        html = (self.root / "index.html").read_text()
        self.assertIn(f'id="{guid.text}"', html)
        self.assertIn(f'<img class="episode-artwork" src="{self.mp3.name}.jpeg"', html)
        self.assertEqual(html.count('class="episode-artwork"'), 1)
        self.assertIn("中文 &lt;title&gt; &amp; &quot;test&quot;", html)
        self.assertIn('rel="alternate" type="application/rss+xml" title="Test show" href="feed.xml"', html)
        self.assertIn('<a href="feed.xml">Subscribe via RSS</a>', html)
        self.assertNotIn('>Apple Podcasts</a>', html)
        cover_header = (self.root / "podcast-cover.png").read_bytes()[16:26]
        self.assertEqual(struct.unpack(">IIBB", cover_header), (1400, 1400, 8, 2))
        feed = (self.root / "feed.xml").read_bytes()
        config["apple_podcasts_url"] = "https://podcasts.apple.com/us/podcast/example/id1234567890?a=1&b=2"
        settings.write_text(json.dumps(config))
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            build(self.root)
        self.assertEqual((self.root / "feed.xml").read_bytes(), feed)
        self.assertIn('id1234567890?a=1&amp;b=2">Apple Podcasts</a>', (self.root / "index.html").read_text())
        config["apple_podcasts_url"] = "javascript:alert(1)"
        settings.write_text(json.dumps(config))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaisesRegex(ValueError, "apple_podcasts_url"):
            build(self.root)
        config.pop("apple_podcasts_url")
        config["base_url"] = "https://new.pod.example/"
        settings.write_text(json.dumps(config))
        update(self.mp3, {"TIT2": "new title"})
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            build(self.root)
        self.assertEqual(ET.parse(self.root / "feed.xml").findtext("channel/item/guid"), guid.text)

    def test_flat_site_rebuild_adds_mp3_and_writes_no_directories(self):
        guid = 'http://pod.example/?."name=old.m4a'
        config = self.root / "site_info.json"
        cover = self.root / "podcast-cover.jpeg"
        cover.write_bytes(JPEG)
        cover_mtime = cover.stat().st_mtime_ns
        config.write_text(json.dumps({"base_url": "https://pod.example/", "artwork": cover.name}))
        self.mp3.with_suffix(".mp3.json").write_text(json.dumps({"guid": guid, "published": "2024-11-24T17:38:01+08:00"}))
        self.mp3.write_bytes(tagged(make_frame("TIT2", "Existing episode", 3)))
        with contextlib.redirect_stdout(io.StringIO()):
            build(self.root, flat=True)
        item = ET.parse(self.root / "feed.xml").find("channel/item")
        self.assertEqual(item.findtext("guid"), guid)
        self.assertEqual(json.loads(self.mp3.with_suffix(".publish.json").read_text()),
                         {"guid": guid, "published": "2024-11-24T17:38:01+08:00"})
        self.assertEqual(json.loads(self.mp3.with_suffix(".mp3.json").read_text()), {})
        image = ET.parse(self.root / "feed.xml").find(f"channel/{{{ITUNES}}}image")
        self.assertEqual(image.get("href"), "https://pod.example/podcast-cover.jpeg")
        self.assertIn('<img src="podcast-cover.jpeg"', (self.root / "index.html").read_text())
        self.assertEqual(item.findtext("pubDate"), "Sun, 24 Nov 2024 17:38:01 +0800")
        old_item = ET.tostring(item)
        newcomer = self.root / "2024-11-25-new.mp3"
        audio = tagged(make_frame("TIT2", "New episode", 3) + frame(b"APIC", b"\0image/jpeg\0\x03\0" + JPEG))
        newcomer.write_bytes(audio)
        with contextlib.redirect_stdout(io.StringIO()):
            build(self.root, flat=True)
        new, old = ET.parse(self.root / "feed.xml").findall("channel/item")
        self.assertEqual(ET.tostring(old), old_item)
        self.assertEqual(new.findtext("title"), "New episode")
        self.assertEqual(new.find("enclosure").get("url"), "https://pod.example/2024-11-25-new.mp3")
        self.assertEqual((self.root / (newcomer.name + ".jpeg")).read_bytes(), JPEG)
        self.assertEqual((cover.read_bytes(), cover.stat().st_mtime_ns), (JPEG, cover_mtime))
        self.assertEqual(newcomer.read_bytes(), audio)
        self.assertFalse(any(path.is_dir() for path in self.root.iterdir()))

    def test_episode_json_supplies_missing_tags_and_overrides_selected_fields(self):
        old = self.root / "2024-01-01-untagged.mp3"
        old.write_bytes(AUDIO)
        sidecar = old.with_suffix(".mp3.json")
        sidecar.write_text(json.dumps({"title": "Early recording", "description": "Notes from JSON",
                                       "author": "Guest", "duration": 125, "published": "2024-01-01T15:30:00+08:00"}))
        self.mp3.write_bytes(tagged(make_frame("TIT2", "Title from ID3", 3)
                                    + make_frame("COMM", "Notes from ID3", 3)
                                    + make_frame("TLEN", "90000", 3)))
        (self.root / "podcast-cover.jpeg").write_bytes(JPEG)
        (self.root / "site_info.json").write_text(json.dumps({
            "base_url": "https://pod.example/", "artwork": "podcast-cover.jpeg",
        }))
        self.mp3.with_suffix(".mp3.json").write_text(json.dumps({"title": "Corrected title", "guid": "published-guid"}))
        with contextlib.redirect_stdout(io.StringIO()):
            build(self.root, flat=True)
        tagged_item, old_item = ET.parse(self.root / "feed.xml").findall("channel/item")
        self.assertEqual(tagged_item.findtext("title"), "Corrected title")
        self.assertEqual(tagged_item.findtext("description"), "Notes from ID3")
        self.assertEqual(tagged_item.findtext("guid"), "published-guid")
        self.assertEqual(tagged_item.findtext(f"{{{ITUNES}}}duration"), "90")
        self.assertEqual(old_item.findtext("title"), "Early recording")
        self.assertEqual(old_item.findtext("description"), "Notes from JSON")
        self.assertEqual(old_item.findtext(f"{{{ITUNES}}}author"), "Guest")
        self.assertEqual(old_item.findtext(f"{{{ITUNES}}}duration"), "125")
        self.assertEqual(old_item.findtext("pubDate"), "Mon, 01 Jan 2024 15:30:00 +0800")
        self.assertIn("Notes from JSON", (self.root / "index.html").read_text())
        self.assertEqual(old.read_bytes(), AUDIO)
        sidecar.write_text('{"titel": "typo"}')
        with self.assertRaisesRegex(ValueError, "unknown fields: titel"):
            build(self.root, flat=True)

    def test_make_bootstraps_then_preserves_edited_json_and_jpeg(self):
        config = self.root / "site_info.json"
        config.write_text(json.dumps({"base_url": "https://pod.example/", "title": "Show", "author": "Host"}))
        self.mp3.write_bytes(tagged(make_frame("TIT2", "Original title", 3)
                                    + make_frame("COMM", "Original notes", 3)
                                    + frame(b"APIC", b"\0image/jpeg\0\x03\0" + JPEG)))
        untagged = self.root / "2024-01-01-early.mp3"
        untagged.write_bytes(AUDIO)
        first_build = io.StringIO()
        warnings = io.StringIO()
        with contextlib.redirect_stdout(first_build), contextlib.redirect_stderr(warnings):
            build(self.root, flat=True)
        metadata = self.mp3.with_suffix(".mp3.json")
        artwork = self.mp3.with_suffix(".mp3.jpeg")
        saved = json.loads(metadata.read_text())
        self.assertEqual(saved["title"], "Original title")
        self.assertEqual(saved["description"], "Original notes")
        self.assertEqual(artwork.read_bytes(), JPEG)
        self.assertIn("no usable embedded tags", warnings.getvalue())
        self.assertIn("no embedded JPEG", first_build.getvalue())
        self.assertIn(f"{metadata.name}  (ID3 + defaults)", first_build.getvalue())
        self.assertIn("title: ID3", first_build.getvalue())
        self.assertIn("date: first build UTC", first_build.getvalue())
        self.assertIn(f"{artwork.name}  (ID3 APIC)", first_build.getvalue())
        self.assertIn("defaults; no usable embedded tags", first_build.getvalue())
        self.assertEqual(json.loads(untagged.with_suffix(".mp3.json").read_text())["title"], untagged.stem)
        self.assertFalse(untagged.with_suffix(".mp3.jpeg").exists())
        saved["title"] = "Manually edited"
        metadata.write_text(json.dumps(saved))
        artwork.write_bytes(JPEG + b"manual edit")
        originals = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in (metadata, artwork)}
        stdout = io.StringIO()
        with patch("generate.read_tag") as read, contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
            read.side_effect = AssertionError("the complete episode must not be read again")
            # Supply artwork to the second episode too, so neither needs inspection.
            untagged.with_suffix(".mp3.jpeg").write_bytes(JPEG)
            build(self.root, flat=True)
            read.assert_not_called()
        self.assertIn(f"JSON   reused   {metadata.name}  (exists; export skipped)", stdout.getvalue())
        self.assertIn(f"JPEG   reused   {artwork.name}  (exists; export skipped)", stdout.getvalue())
        self.assertEqual(originals, {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in originals})
        titles = ET.parse(self.root / "feed.xml").findall("channel/item/title")
        self.assertIn("Manually edited", [title.text for title in titles])
        self.assertIn("Manually edited", (self.root / "index.html").read_text())

    def test_m4a_bootstraps_metadata_jpeg_and_audio_mp4_enclosure(self):
        def box(kind, content):
            return struct.pack(">I4s", len(content) + 8, kind) + content

        def entry(kind, value, type_=1):
            return box(kind, box(b"data", struct.pack(">II", type_, 0) + value))

        items = (entry(b"\xa9nam", "M4A 标题".encode()) + entry(b"\xa9cmt", b"M4A notes")
                 + entry(b"\xa9ART", b"Artist") + entry(b"covr", PNG, 14) + entry(b"covr", JPEG, 13))
        duration = box(b"mvhd", struct.pack(">5I", 0, 0, 0, 1000, 73000))
        metadata = box(b"moov", duration + box(b"udta", box(b"meta", bytes(4) + box(b"ilst", items))))
        recording = self.root / "2024-11-25-episode.m4a"
        recording.write_bytes(box(b"mdat", b"sample audio") + metadata)
        (self.root / "site_info.json").write_text('{"base_url": "https://pod.example/"}')
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            build(self.root, flat=True)
        saved = json.loads(recording.with_suffix(".m4a.json").read_text())
        self.assertEqual((saved["title"], saved["description"], saved["author"], saved["duration"]),
                         ("M4A 标题", "M4A notes", "Artist", 73))
        self.assertEqual(recording.with_suffix(".m4a.jpeg").read_bytes(), JPEG)
        self.assertTrue(recording.with_suffix(".publish.json").is_file())
        self.assertIn("(M4A tags + defaults)", stdout.getvalue())
        self.assertIn("(M4A cover art)", stdout.getvalue())
        item = ET.parse(self.root / "feed.xml").find("channel/item")
        self.assertEqual(item.find("enclosure").get("type"), "audio/mp4")
        self.assertEqual(item.find("enclosure").get("url"), "https://pod.example/" + recording.name)

    def test_clean_removes_generated_outputs_and_reproducible_sidecars(self):
        config = self.root / "site_info.json"
        (self.root / "podcast-cover.jpeg").write_bytes(JPEG)
        config.write_text(json.dumps({"base_url": "https://pod.example/", "artwork": "podcast-cover.jpeg"}))
        audio = tagged(make_frame("TIT2", "Tagged title", 3) + frame(b"APIC", b"\0image/jpeg\0\x03\0" + JPEG))
        edited = self.root / "2024-11-25-edited.mp3"
        malformed = self.root / "2024-11-26-invalid.mp3"
        untagged = self.root / "2024-11-27-untagged.mp3"
        published = self.root / "2024-11-28-published.mp3"
        for path in (self.mp3, edited, malformed, published):
            path.write_bytes(audio)
        untagged.write_bytes(AUDIO)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            build(self.root, flat=True)

        metadata, artwork = self.mp3.with_suffix(".mp3.json"), self.mp3.with_suffix(".mp3.jpeg")
        metadata.write_text(json.dumps(json.loads(metadata.read_text()), sort_keys=True))
        original = json.loads(metadata.read_text())
        edit_json, edit_jpeg = edited.with_suffix(".mp3.json"), edited.with_suffix(".mp3.jpeg")
        edit_json.write_text('{"title": "Keep my edit"}')
        edit_jpeg.write_bytes(JPEG + b"edited")
        invalid_json, linked = malformed.with_suffix(".mp3.json"), untagged.with_suffix(".mp3.jpeg")
        invalid_json.write_text('{"title": "Incomplete"')
        linked.symlink_to(edit_jpeg)
        legacy = published.with_suffix(".mp3.json")
        legacy.write_text(json.dumps(json.loads(legacy.read_text()) | {"published": "2024-11-28T00:00:00+00:00"}))
        legacy_guid = published.with_suffix(".guid")
        legacy_guid.write_text("legacy-guid\n")
        records = tuple(self.root.glob("*.publish.json"))
        keep = (edit_json, edit_jpeg, invalid_json, linked, legacy, untagged.with_suffix(".mp3.json"), config, legacy_guid, *records,
                self.mp3, self.root / "podcast-cover.jpeg")
        html_path = self.root / "index.html"
        feed_path = self.root / "feed.xml"
        published_before = {item.findtext("guid"): item.findtext("pubDate")
                            for item in ET.parse(feed_path).findall("channel/item")}
        self.assertTrue(html_path.is_file())
        before = {file: (file.read_bytes(), file.lstat().st_mtime_ns) for file in keep}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            clean_exports(self.root, flat=True)
        self.assertFalse(metadata.exists())
        self.assertFalse(artwork.exists())
        self.assertFalse(html_path.exists())
        self.assertFalse(feed_path.exists())
        self.assertEqual(before, {file: (file.read_bytes(), file.lstat().st_mtime_ns) for file in keep})
        self.assertIn("matches a fresh export (ID3 + defaults)", out.getvalue())
        self.assertIn("legacy publication state in JSON; run make to migrate it first", out.getvalue())
        self.assertIn("not cleaned", out.getvalue())
        self.assertIn("matches embedded JPEG byte for byte", out.getvalue())
        self.assertIn("differs from a fresh export", out.getvalue())
        self.assertIn("differs from embedded JPEG", out.getvalue())
        self.assertIn("no usable embedded tags", out.getvalue())
        self.assertIn("cannot verify JSON", out.getvalue())
        self.assertIn("not a regular file", out.getvalue())
        self.assertIn("HTML   removed  index.html  (generated page)", out.getvalue())
        self.assertIn("RSS    removed  feed.xml  (generated feed)", out.getvalue())
        self.assertIn("Clean summary · 6 removed, 6 kept", out.getvalue())

        invalid_json.unlink()
        legacy_guid.unlink()  # Remove the synthetic conflict before testing regeneration.
        with contextlib.redirect_stdout(io.StringIO()):
            build(self.root, flat=True)
        self.assertEqual(json.loads(metadata.read_text()), original)
        self.assertEqual(artwork.read_bytes(), JPEG)
        self.assertIn("Keep my edit", html_path.read_text())
        self.assertEqual({item.findtext("guid"): item.findtext("pubDate")
                          for item in ET.parse(feed_path).findall("channel/item")}, published_before)

    def test_clean_leaves_an_index_symlink_alone(self):
        (self.root / "site_info.json").write_text('{"base_url": "https://pod.example/"}')
        custom = self.root / "custom.html"
        custom.write_text("Not generated")
        index = self.root / "index.html"
        index.symlink_to(custom)
        with contextlib.redirect_stdout(io.StringIO()):
            clean_exports(self.root, flat=True)
        self.assertTrue(index.is_symlink())
        self.assertEqual(custom.read_text(), "Not generated")

    def test_live_duration_replaces_stale_mp3_values_without_changing_notes(self):
        def mpeg(bitrate_index, size):
            return bytes((0xff, 0xfb, (bitrate_index << 4) | 4, 0xc4)) + bytes(size - 4)

        # 48 kHz, 1,152 samples/frame; mix 64/80 kbps and include a padding gap.
        audio = (mpeg(5, 192) + mpeg(6, 240)) * 21
        self.mp3.write_bytes(tagged(make_frame("TLEN", "99000", 3)).removesuffix(AUDIO) + audio + b"\0" + audio)
        config = self.root / "site_info.json"
        config.write_text(json.dumps({"base_url": "https://pod.example/"}))
        sidecar = self.mp3.with_suffix(".mp3.json")
        self.mp3.with_suffix(".guid").write_text("keep-this-guid\n")
        with contextlib.redirect_stdout(io.StringIO()):
            build(self.root, flat=True)
        self.assertEqual(json.loads(sidecar.read_text())["duration"], 2)
        self.assertFalse(self.mp3.with_suffix(".guid").exists())
        custom = {"title": "Edited title", "description": "Keep my notes", "duration": 300}
        sidecar.write_text(json.dumps(custom))
        self.mp3.write_bytes(audio * 3)
        with contextlib.redirect_stdout(io.StringIO()):
            build(self.root, flat=True)
        self.assertEqual(json.loads(sidecar.read_text()), custom | {"duration": 3})
        item = ET.parse(self.root / "feed.xml").find("channel/item")
        self.assertEqual(item.findtext(f"{{{ITUNES}}}duration"), "3")
        self.assertEqual(item.findtext("guid"), "keep-this-guid")
        stamp = sidecar.stat().st_mtime_ns
        with contextlib.redirect_stdout(io.StringIO()):
            build(self.root, flat=True)
        self.assertEqual(sidecar.stat().st_mtime_ns, stamp)

        overrides = {key: value for key, value in custom.items() if key != "duration"}
        sidecar.write_text(json.dumps(overrides))
        stamp = sidecar.stat().st_mtime_ns
        with contextlib.redirect_stdout(io.StringIO()):
            build(self.root, flat=True)
        self.assertEqual(json.loads(sidecar.read_text()), overrides)
        self.assertEqual(sidecar.stat().st_mtime_ns, stamp)
        self.assertEqual(ET.parse(self.root / "feed.xml").findtext(f"channel/item/{{{ITUNES}}}duration"), "3")

    def test_flat_site_rejects_episode_metadata_in_show_config(self):
        config = self.root / "site_info.json"
        for field, value in (("episodes", {self.mp3.name: {"guid": "published-guid"}}),
                             ("guid", "published-guid"), ("guid_namespace", "unused")):
            with self.subTest(field=field):
                config.write_text(json.dumps({"base_url": "https://pod.example/", field: value}))
                with self.assertRaisesRegex(ValueError, r"GUIDs/dates to \.publish\.json"):
                    build(self.root, flat=True)

    def test_publication_survives_clean_rename_and_site_url_change(self):
        config = self.root / "site_info.json"
        config.write_text('{"base_url": "https://before.example/"}')
        file = self.mp3.with_suffix(".publish.json")
        self.mp3.write_bytes(tagged(make_frame("TIT2", "Title from tag", 3)))
        file.write_text('{"guid":"https://before.example/published-episode","published":"2022-02-12T07:00:00+08:00"}\n')
        self.mp3.with_suffix(".mp3.json").write_text('{}')
        original = (file.read_bytes(), file.stat().st_mtime_ns)
        with contextlib.redirect_stdout(io.StringIO()):
            build(self.root, flat=True)
            clean_exports(self.root, flat=True)
        sidecar = self.mp3.with_suffix(".mp3.json")
        self.assertFalse(sidecar.exists())
        config.write_text('{"base_url": "https://after.example/"}')
        renamed = self.root / "renamed.mp3"
        self.mp3.rename(renamed)
        file = file.rename(renamed.with_suffix(".publish.json"))
        sidecar = renamed.with_suffix(".mp3.json")
        with contextlib.redirect_stdout(io.StringIO()):
            build(self.root, flat=True)
        self.assertFalse({"guid", "published"} & json.loads(sidecar.read_text()).keys())
        self.assertEqual((file.read_bytes(), file.stat().st_mtime_ns), original)
        item = ET.parse(self.root / "feed.xml").find("channel/item")
        self.assertEqual(item.findtext("guid"), "https://before.example/published-episode")
        self.assertEqual(item.findtext("pubDate"), "Sat, 12 Feb 2022 07:00:00 +0800")
        sidecar.write_text('{"guid": "conflicting-guid"}')
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, "GUID differs"):
            build(self.root, flat=True)
        self.assertEqual(sidecar.read_text(), '{"guid": "conflicting-guid"}')
        self.assertEqual((file.read_bytes(), file.stat().st_mtime_ns), original)

    def test_shared_audio_stem_cannot_share_publication_file(self):
        (self.root / "site_info.json").write_text('{"base_url": "https://pod.example/"}')
        self.mp3.write_bytes(AUDIO)
        self.mp3.with_suffix(".m4a").write_bytes(AUDIO)
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, "same stem"):
            build(self.root, flat=True)
        self.assertFalse(self.mp3.with_suffix(".publish.json").exists())

    def test_missing_publication_is_recovered_from_previous_feed(self):
        (self.root / "site_info.json").write_text('{"base_url": "https://pod.example/"}')
        self.mp3.write_bytes(tagged(make_frame("TIT2", "Published episode", 3)))
        old_guid = "an-older-published-id"
        old_date = "Sun, 11 Aug 2019 12:34:56 +0800"
        feed = self.root / "feed.xml"
        feed.write_text(
            f'<rss><channel><item><guid>{old_guid}</guid><pubDate>{old_date}</pubDate>'
            f'<enclosure url="https://before.example/media/{self.mp3.name}"/></item></channel></rss>'
        )
        original = feed.read_bytes()
        cleanup = io.StringIO()
        with contextlib.redirect_stdout(cleanup):
            clean_exports(self.root, flat=True)
        self.assertEqual(feed.read_bytes(), original)
        self.assertIn("missing or invalid; save publication records first", cleanup.getvalue())
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            build(self.root, flat=True)
        self.assertIn("recovered from previous feed", stdout.getvalue())
        self.assertEqual(json.loads(self.mp3.with_suffix(".publish.json").read_text()),
                         {"guid": old_guid, "published": "2019-08-11T12:34:56+08:00"})
        item = ET.parse(self.root / "feed.xml").find("channel/item")
        self.assertEqual((item.findtext("guid"), item.findtext("pubDate")), (old_guid, old_date))
        # A newly added audio file isn't in the old feed and shouldn't block removal.
        (self.root / "unpublished.mp3").write_bytes(AUDIO)
        with contextlib.redirect_stdout(io.StringIO()):
            clean_exports(self.root, flat=True)
        self.assertFalse(feed.exists())

    def test_first_build_records_utc_not_filename_tags_or_mtime(self):
        (self.root / "site_info.json").write_text('{"base_url": "https://pod.example/"}')
        self.mp3.write_bytes(tagged(make_frame("TDRL", "2020-03-01", 4) + make_frame("TDRC", "2021-05-31", 4), 4))
        os.utime(self.mp3, (0, 0))
        file = self.mp3.with_suffix(".publish.json")
        with patch("generate.datetime", wraps=datetime) as clock, contextlib.redirect_stdout(io.StringIO()):
            clock.now.return_value = datetime(2025, 6, 7, 12, 34, 56, 123456, tzinfo=timezone.utc)
            build(self.root, flat=True)
            clock.now.assert_called_once_with(timezone.utc)
        state = json.loads(file.read_text())
        self.assertEqual(state["published"], "2025-06-07T12:34:56+00:00")
        state["published"] = "2024-06-01T16:30:00+08:00"
        file.write_text(json.dumps(state))
        with contextlib.redirect_stdout(io.StringIO()):
            build(self.root, flat=True)
        item = ET.parse(self.root / "feed.xml").find("channel/item")
        self.assertEqual(item.findtext("pubDate"), "Sat, 01 Jun 2024 16:30:00 +0800")
        self.assertEqual(item.findtext("guid"), state["guid"])

    def test_legacy_guid_conflict_leaves_old_publication_files_in_place(self):
        (self.root / "site_info.json").write_text('{"base_url": "https://pod.example/"}')
        self.mp3.write_bytes(AUDIO)
        legacy = self.mp3.with_suffix(".guid")
        legacy.write_text("legacy-id\n")
        feed = self.root / "feed.xml"
        previous = (f'<rss><channel><item><guid>different-id</guid>'
                    f'<enclosure url="https://pod.example/{self.mp3.name}"/></item></channel></rss>')
        feed.write_text(previous)
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, "GUID differs"):
            build(self.root, flat=True)
        self.assertEqual(feed.read_text(), previous)
        self.assertEqual(legacy.read_text(), "legacy-id\n")
        self.assertFalse(self.mp3.with_suffix(".publish.json").exists())


if __name__ == "__main__":
    unittest.main()
