# podcast-make

Turn a directory of tagged MP3s into an RSS feed and a static episode page. Building the site requires only **Python 3.10+** and `make`; no packages, encoding tools, or server-side code.

## Build and publish

1. Put your `.mp3` files next to `podcast.json`. Use ASCII filenames (letters, digits, hyphens, underscores, and periods) for Apple Podcasts.
2. In `podcast.json`, set `base_url` to the public **directory** URL where you will host the files, for example `https://example.org/podcast/`. Set the description, category, language, explicit flag, and contact email for your show. Blank title and author fields use the first available album and artist tags. The optional owner email appears publicly in RSS; blank omits it. For a new show, generate a fresh `guid_namespace` with `python3 -c 'import uuid; print(uuid.uuid4())'` before publishing.
3. Run `make`. It writes `feed.xml`, `index.html`, and (if no custom artwork is set) `podcast-cover.png`. To use your own art, place a square RGB JPG or PNG (1400–3000 pixels per side) next to the config and set `artwork` to its filename. The fallback is a 1400×1400 RGB PNG.
4. Publish the generated files, the referenced artwork, and your MP3s at the configured URL. Serve them without authentication from a host that supports `HEAD` and byte-range requests. Serve `feed.xml` as `application/rss+xml` or `application/xml` and MP3s as `audio/mpeg`. Sample audio and the Forecast ZIP are not tracked in Git.
5. In Apple Podcasts on macOS, choose **File → Add a Show by URL…** and enter your public `feed.xml` URL. This tests playback without listing the show. Directory publication is a separate step in Apple Podcasts Connect.

For `episode.mp3`, `make` creates `episode.publish.json` for publication state, exports tags to `episode.mp3.json`, and extracts the first embedded JPEG to `episode.mp3.jpeg`. It also supports `.m4a` with common iTunes-style tags, using `.m4a.json` and `.m4a.jpeg` names. If the audio lacks tags, `make` warns and writes editable JSON defaults. If it lacks a JPEG, `make` warns and leaves the image absent. Existing artwork and metadata overrides are reused; the source audio is unchanged.

`make clean` removes the generated `index.html` and `feed.xml`, audio JSON with usable tags and no overrides or the same values as a fresh export, and JPEGs that match the embedded bytes exactly. It leaves audio, publication records (`*.publish.json`), legacy `.guid` files, edited sidecars, and JSON for untagged audio alone. As a safeguard when upgrading, it keeps an old feed if a local episode listed in it lacks a valid publication record. Run `make` to migrate older records or regenerate the removed files before serving the site.

The HTML page renders basic show-note formatting, including escaped HTML from the legacy feeds. Only a small set of formatting tags and HTTP(S) links is allowed. The RSS descriptions retain their original content.

The default `example.com` URL builds a **draft**. Open `index.html` locally to preview the page and its players. See Apple’s [RSS feed requirements](https://podcasters.apple.com/support/823-podcast-requirements) and [test instructions](https://podcasters.apple.com/support/828-test-your-podcast).

### Folder layout

- `linux-sites/` — the local flat upload bundle. Each hostname folder contains its own `site_info.json`, `podcast-cover.jpeg`, build scripts, and audio. Add a new episode to that same folder and run `make`; it generates publication state, episode metadata, JPEGs, `feed.xml`, and `index.html` beside the audio.
- `local/reference/feeds/` — the two original Podcast Generator feeds, kept unchanged for comparison. The flat builds do not read them.
- `local/reference/original-media/` — original audio, slides, and artwork not duplicated byte for byte in the flat sites. Not needed on the server.
- `local/demo/` — local sample MP3s and generated pages, when present. If the repository root has no MP3s, plain `make` builds the demo here using the root `podcast.json`. The preview is `local/demo/index.html`.
- `local/reference/forecast/` — local Forecast ZIP and screenshots. Not needed to build anything.

### Flat-site settings

To start a flat site in a new directory, copy `generate.py`, `id3.py`, `show_notes.py`, and `Makefile` into it. Add your audio and cover JPEG beside a `site_info.json` such as:

```json
{
  "base_url": "https://podcast.example.org/",
  "title": "My podcast",
  "artwork": "podcast-cover.jpeg"
}
```

`site_info.json` is for show settings only. Notes and other audio metadata overrides go in `episode.mp3.json`; the GUID and publication date go in `episode.publish.json`. For an older config with an `episodes` section, copy those values into the matching audio JSON files, preserving any edits already there, before removing the section. The next `make` migrates any legacy GUID and date from that JSON.

`artwork` is a filename, not image data. If your config still contains a base64 `cover_jpeg` field, keep the existing `podcast-cover.jpeg` and replace that field with `artwork`. The cover is read in place and never overwritten in flat mode. When a cover is not configured, the build uses an available episode JPEG or reports a missing cover.

Run `make` in the directory. Configure the web server to expose only `feed.xml`, `index.html`, referenced images, and audio. Do not serve the JSON or build scripts.

Once your show has an Apple Podcasts listing, add this optional top-level field to `podcast.json` or `site_info.json` (with a comma separating it from the other fields):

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
| Duration | Measured on each build from MP3 audio frames or the M4A container. If it cannot be measured, the saved episode duration or ID3 `TLEN` is used when available. |

Edit the generated `episode.mp3.json` (or create your own before the first build) to correct individual fields:

```json
{
  "title": "Early recording",
  "description": "Show notes for this episode"
}
```

You can also set `author`. Fields absent from episode JSON use embedded metadata and the usual defaults. `make` measures duration for the feed and refreshes the `duration` field if it is already in the JSON. Leave it out of an override-only JSON file to keep the file small. To supply missing artwork or replace an exported image, put your own JPEG at `episode.mp3.jpeg`.

### Publication state — keep and back up

`episode.publish.json` stores the permanent RSS ID and the publication time, neither of which can be recovered from audio tags:

```json
{
  "guid": "e130a7a9-f892-5c3d-92df-e089326fe4d5",
  "published": "2019-07-21T15:16:00+08:00"
}
```

For a new episode, `make` records the current UTC time on its first build and generates a GUID. It does not use the filename, modification time, or recording tags for the publication date. If you build before publishing or need to backdate an episode, edit `published` by hand using ISO 8601 with a time zone and rerun `make`. Episodes are sorted newest first. **Do not change the GUID after publishing**, and keep these files when moving the site. If you rename audio, rename its sidecars to match without changing its publication record. MP3 and M4A files in one directory must have distinct stems. You don't need to serve the JSON files publicly.

For upgrades, `make` migrates legacy `.guid` files and `guid`/`published` fields in the audio JSON. It can recover missing values from the previous local `feed.xml` when the enclosure filename matches. It stops on conflicting GUIDs rather than assigning a different one. Keep a copy of the old feed before upgrading; if no saved date can be found, review the assigned first-build date before publishing.

The RSS structure follows [PodcastGenerator](https://github.com/PodcastGenerator/PodcastGenerator)'s `core/feed_generator.php` (inspected at `4e4fcbd`).

For the two migrated sites, see `linux-sites/README.md` in the local upload bundle. The flat builds preserve the published audio GUIDs, but their enclosure URLs point to the site root.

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
python3 edit_id3.py local/demo/2024-11-24-Bai.mp3
make
```

Select a field by number, then choose **s** to save or **q** to discard changes. For multiline notes, enter a single `.` on its own line to finish. The editor changes title, album/show, artist, show notes, recording date, track, and duration. It follows the supplied Forecast 0.9.7 (142) samples: existing v2.3 files get UTF-16 text and their notes are written as both `COMM` and `USLT` unless the file has separate unlabeled lyrics. ID3v2.4 files stay v2.4; untagged MP3s get v2.3.

Saving replaces the MP3 atomically, without re-encoding. The editor preserves audio, unedited frames (including embedded artwork and chapters), and modification time. It does not edit artwork or chapters, and refuses unsupported tag-level flags or edits that would grow an existing tag with offset-sensitive frames. Work on a copy if you need to keep the original MP3 or its filesystem metadata. This project does not bundle or run Forecast.

Run `make test` for the ID3 and feed tests.
