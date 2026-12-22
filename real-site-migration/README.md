# Static migration of podcast.scateu.me and openmic.scateu.me

From this directory, run `make` to build both sites or `make compare` to rebuild and compare their `feed.xml` files against the downloaded `podcast.xml` and `openmic.xml` using `cmp`. You can also run `make` or `make compare` in either hostname directory.

The backup was unpacked once. Builds use the restored media, artwork, episode sidecars, and public feed settings already in each directory. They do not read the `.tar` or run PHP. An existing episode with a sidecar uses that XML and the media file's modification time; keep that time unchanged when moving the files. New MP3s without sidecars use ID3 metadata. The downloaded feeds are comparison inputs, not used in the build.

For each hostname, publish **only** `index.html`, `feed.xml`, `images/`, and `media/` to the site root. Preserve the hostnames and URL paths. Keep `.legacy.json`, `metadata/`, the backup, source code, and downloaded feeds off the public server. The Open Mic slides PDF is intentionally retained as a separate RSS item and offered as a download on the page. The unlisted `OpenMic-E01.m4a` backup is copied into `media/` but is not added to the RSS feed.

The archived podcast.scateu.me sidecars differ from its published feed on nine artwork values. `artwork-overrides.json` records those published values, including the missing Bai artwork and the legacy `href="1"` value for Abu. JPEGs referenced under the old `/media/` locations were copied there during the migration. Neither feed's old GUIDs, enclosure URLs, dates, or XML formatting are intentionally modernized.

`make` also exports embedded MP3 images into each site's `images/embedded/`. The episode list displays the first embedded JPEG when available. These images do not replace the legacy artwork referenced by the feeds, so `make compare` still checks the original XML byte for byte.

To show an Apple Podcasts button, add `"apple_podcasts_url": "https://podcasts.apple.com/..."` to that site's `.legacy.json` and run `make`. For a new episode, you can run `python3 ../../encode_mp3.py recording.wav media/2026-12-22-episode.mp3` from a hostname directory. After you publish a new episode, the updated feed will no longer match the archived reference, as expected.
