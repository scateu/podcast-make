import contextlib
import io
import json
import os
import struct
import subprocess
import tempfile
import unittest
import wave
from email.utils import parsedate_to_datetime
from pathlib import Path
from unittest.mock import patch
from uuid import UUID
from xml.etree import ElementTree as ET

from edit_id3 import Chapter, make_frame, raw_frames, update
from encode_mp3 import BITRATES, chapter_time, encode
from generate import ATOM, ITUNES, build, episode_artwork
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
        self.assertEqual(episode_artwork(self.mp3, self.root), f"images/embedded/{self.mp3.name}.2.jpg")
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
        os.utime(untitled, (0, 0))
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            build(self.root)
        exported = self.root / "images" / "embedded" / (self.mp3.name + ".jpg")
        self.assertEqual(exported.read_bytes(), JPEG)
        channel = ET.parse(self.root / "feed.xml").find("channel")
        self.assertFalse((self.root / "podcast.xml").exists())
        namespace = {"itunes": ITUNES, "atom": ATOM}
        self.assertEqual(channel.findtext("title"), "Test show")
        self.assertEqual(channel.find("atom:link", namespace).get("href"), "https://pod.example/show/feed.xml")
        self.assertEqual(channel.find("itunes:category/itunes:category", namespace).get("text"), "Documentary")
        newest, older = channel.findall("item")
        self.assertEqual(newest.findtext("title"), '中文 <title> & "test"')
        self.assertEqual(parsedate_to_datetime(newest.findtext("pubDate")).date().isoformat(), "2024-11-24")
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
        self.assertIn(f'<img class="episode-artwork" src="images/embedded/{self.mp3.name}.jpg"', html)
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


if __name__ == "__main__":
    unittest.main()
