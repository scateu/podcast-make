# podcast-make

Turn a directory of tagged MP3s into an RSS feed and a static episode page. Requires **Python 3.10+** and `make`; no packages, encoding tools, or server-side code.

## Build and publish

1. Put your `.mp3` files next to `podcast.json`. Use ASCII filenames (letters, digits, hyphens, underscores, and periods) for Apple Podcasts.
2. In `podcast.json`, set `base_url` to the public **directory** URL where you will host the files, for example `https://example.org/podcast/`. Set the description, category, language, explicit flag, and contact email for your show. Blank title and author fields use the first available album and artist tags. The optional owner email appears publicly in RSS; blank omits it. For a new show, generate a fresh `guid_namespace` with `python3 -c 'import uuid; print(uuid.uuid4())'` before publishing.
3. Run `make`. It writes `feed.xml`, `index.html`, and (if no custom artwork is set) `podcast-cover.png`. To use your own art, place a square RGB JPG or PNG (1400–3000 pixels per side) next to the config and set `artwork` to its filename. The fallback is a 1400×1400 RGB PNG.
4. Publish the generated files, the referenced artwork, and your MP3s at the configured URL. Serve them without authentication from a host that supports `HEAD` and byte-range requests. Serve `feed.xml` as `application/rss+xml` or `application/xml` and MP3s as `audio/mpeg`. Sample audio and the Forecast ZIP are not tracked in Git.
5. In Apple Podcasts on macOS, choose **File → Add a Show by URL…** and enter your public `feed.xml` URL. This tests playback without listing the show. Directory publication is a separate step in Apple Podcasts Connect.

The default `example.com` URL builds a **draft**. Open `index.html` locally to preview the page and its players. See Apple’s [RSS feed requirements](https://podcasters.apple.com/support/823-podcast-requirements) and [test instructions](https://podcasters.apple.com/support/828-test-your-podcast).

### Preview over HTTP

`make serve` rebuilds the site and starts a standard-library server at `http://127.0.0.1:8000/`. Set `base_url` in `podcast.json` to that address for a same-machine feed test, or set it to your LAN address and run `make serve BIND=0.0.0.0` to test from another device on the same network. Set `PORT=8001` (and update `base_url`) if port 8000 is already occupied.

Unlike `python3 -m http.server`, this server supports `HEAD` and single byte ranges. A request with `Range: bytes=0-1` to an episode URL should return `206 Partial Content`. It serves only the page, feed, show cover, and MP3s. It's for previews on a trusted network, not public hosting.

### Episode metadata

| Feed field | Source |
| --- | --- |
| Title | `TIT2`, then filename without extension |
| Notes | `COMM`, then `USLT`, then title |
| Author | `TPE1`, then show author |
| Duration | `TLEN` milliseconds, rounded to seconds; omitted if absent |
| Date | Complete `TDRL`, `TDRC`, or `TYER` + `TDAT`; then a `YYYY-MM-DD` filename prefix; then file modification time. Untimed dates use midnight UTC. |

Episodes are newest first. Keep each published MP3 filename and the show's `guid_namespace` unchanged: they determine the episode GUID, independent of the title or hosting URL. The RSS structure follows [PodcastGenerator](https://github.com/PodcastGenerator/PodcastGenerator)'s `core/feed_generator.php` (inspected at `4e4fcbd`). PodcastGenerator reads XML sidecars; this implementation uses ID3 instead and writes RSS with Python's XML serializer.

## Edit ID3 tags in the terminal

```sh
python3 edit_id3.py 2024-11-24-Bai.mp3
make
```

Select a field by number, then choose **s** to save or **q** to discard changes. For multiline notes, enter a single `.` on its own line to finish. The editor changes title, album/show, artist, show notes, recording date, track, and duration. It follows the supplied Forecast 0.9.7 (142) samples: existing v2.3 files get UTF-16 text and their notes are written as both `COMM` and `USLT` unless the file has separate unlabeled lyrics. ID3v2.4 files stay v2.4; untagged MP3s get v2.3.

Saving replaces the MP3 atomically, without re-encoding. The editor preserves audio, unedited frames (including embedded artwork and chapters), and modification time. It does not edit artwork or chapters, and refuses unsupported tag-level flags or edits that would grow an existing tag with offset-sensitive frames. Work on a copy if you need to keep the original MP3 or its filesystem metadata. This project does not bundle or run Forecast.

Run `make test` for the ID3 and feed tests.
