# podcast-make

Turn a directory of tagged MP3s into an RSS feed and a static episode page. Building the site requires only **Python 3.10+** and `make`; no packages, encoding tools, or server-side code.

## Build and publish

1. Put your `.mp3` files next to `podcast.json`. Use ASCII filenames (letters, digits, hyphens, underscores, and periods) for Apple Podcasts.
2. In `podcast.json`, set `base_url` to the public **directory** URL where you will host the files, for example `https://example.org/podcast/`. Set the description, category, language, explicit flag, and contact email for your show. Blank title and author fields use the first available album and artist tags. The optional owner email appears publicly in RSS; blank omits it. For a new show, generate a fresh `guid_namespace` with `python3 -c 'import uuid; print(uuid.uuid4())'` before publishing.
3. Run `make`. It writes `feed.xml`, `index.html`, and (if no custom artwork is set) `podcast-cover.png`. To use your own art, place a square RGB JPG or PNG (1400–3000 pixels per side) next to the config and set `artwork` to its filename. The fallback is a 1400×1400 RGB PNG.
4. Publish the generated files, the referenced artwork, and your MP3s at the configured URL. Serve them without authentication from a host that supports `HEAD` and byte-range requests. Serve `feed.xml` as `application/rss+xml` or `application/xml` and MP3s as `audio/mpeg`. Sample audio and the Forecast ZIP are not tracked in Git.
5. In Apple Podcasts on macOS, choose **File → Add a Show by URL…** and enter your public `feed.xml` URL. This tests playback without listing the show. Directory publication is a separate step in Apple Podcasts Connect.

`make` also extracts embedded MP3 artwork to `images/embedded/`, for example `images/embedded/episode.mp3.jpg`. Extra images in the same MP3 use `.2`, `.3`, and so on before the image extension. JPEG, PNG, GIF, and WebP images are exported without re-encoding; linked images are ignored. `index.html` displays the first embedded JPEG for each episode that has one. Publish `images/embedded/` alongside the page. The configured show cover and RSS feed are unchanged.

The HTML page renders basic show-note formatting, including escaped HTML from the legacy feeds. Only a small set of formatting tags and HTTP(S) links is allowed. The RSS descriptions retain their original content.

The default `example.com` URL builds a **draft**. Open `index.html` locally to preview the page and its players. See Apple’s [RSS feed requirements](https://podcasters.apple.com/support/823-podcast-requirements) and [test instructions](https://podcasters.apple.com/support/828-test-your-podcast).

Once your show has an Apple Podcasts listing, add this optional top-level field to `podcast.json` (with a comma separating it from the other fields):

```json
"apple_podcasts_url": "https://podcasts.apple.com/us/podcast/example/id1234567890"
```

Use your show's link and rerun `make`. The button appears next to RSS in `index.html`; the feed is unchanged. Omit the field or set it to `""` to hide the button.

### Episode metadata

| Feed field | Source |
| --- | --- |
| Title | `TIT2`, then filename without extension |
| Notes | `COMM`, then `USLT`, then title |
| Author | `TPE1`, then show author |
| Duration | `TLEN` milliseconds, rounded to seconds; omitted if absent |
| Date | Complete `TDRL`, `TDRC`, or `TYER` + `TDAT`; then a `YYYY-MM-DD` filename prefix; then file modification time. Untimed dates use midnight UTC. |

Episodes are newest first. Keep each published MP3 filename and the show's `guid_namespace` unchanged: they determine the episode GUID, independent of the title or hosting URL. The RSS structure follows [PodcastGenerator](https://github.com/PodcastGenerator/PodcastGenerator)'s `core/feed_generator.php` (inspected at `4e4fcbd`). PodcastGenerator reads XML sidecars; this implementation uses ID3 instead and writes RSS with Python's XML serializer.

For the two archived Podcast Generator sites, see [the migration instructions](real-site-migration/README.md). Their builds preserve the published feeds' GUIDs and formatting.

## Encode a WAV and tag it for the feed

The optional encoder uses [LAME](https://lame.sourceforge.io/). Install it separately and make sure `lame` is on `PATH` (on macOS: `brew install lame`), then run:

```sh
python3 encode_mp3.py recording.wav 2026-12-22-episode.mp3
```

If you omit the output name, the MP3 is written next to the WAV. You can also omit the WAV argument and paste its path when prompted. The helper offers Forecast's bitrate choices (64, 80, 96, 128, 160, 192, 224, 256, or 320 kbps), with **64 kbps** as the default. Use `--bitrate 128` to skip that prompt.

Enter the podcast title, episode title, multiline summary (finish with a single `.`), and an optional JPEG or PNG path. The podcast title also supplies the artist tag unless you pass `--artist`. If you add chapters, enter each one's start time (`MM:SS` or `HH:MM:SS`, with optional milliseconds), title, and optional HTTP(S) link and image. Chapter durations are calculated from the next start time or the end of the WAV.

The helper leaves the WAV untouched and refuses to overwrite an MP3. It writes summary text to both `COMM` and `USLT`, the episode image as the front cover, and chapters as ID3 `CHAP`/`CTOC` frames. Put the MP3 with your other episodes, then run `make`.

The Forecast 0.9.7 (142) binary and archived Forecast-tagged MP3s show the chapter conventions used here: an ordered `toc`, `chp0`/`chp1` IDs, millisecond times, unknown byte offsets, and nested `WXXX` links labeled `chapter url` and `APIC` images. The helper uses those conventions; it does not reproduce Forecast's MP3 bitstream or seek tables.

## Edit ID3 tags in the terminal

```sh
python3 edit_id3.py 2024-11-24-Bai.mp3
make
```

Select a field by number, then choose **s** to save or **q** to discard changes. For multiline notes, enter a single `.` on its own line to finish. The editor changes title, album/show, artist, show notes, recording date, track, and duration. It follows the supplied Forecast 0.9.7 (142) samples: existing v2.3 files get UTF-16 text and their notes are written as both `COMM` and `USLT` unless the file has separate unlabeled lyrics. ID3v2.4 files stay v2.4; untagged MP3s get v2.3.

Saving replaces the MP3 atomically, without re-encoding. The editor preserves audio, unedited frames (including embedded artwork and chapters), and modification time. It does not edit artwork or chapters, and refuses unsupported tag-level flags or edits that would grow an existing tag with offset-sensitive frames. Work on a copy if you need to keep the original MP3 or its filesystem metadata. This project does not bundle or run Forecast.

Run `make test` for the ID3 and feed tests.
