"""Interactively encode a WAV to a podcast-ready, tagged MP3 using LAME."""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

from edit_id3 import update
from id3 import MAX_TAG_SIZE, picture_extension


def check_paths(wav, output):
    with wav.open("rb") as source:
        header = source.read(12)
        if header[:4] not in (b"RIFF", b"RF64") or header[8:] != b"WAVE":
            raise ValueError("input is not a WAV file")
    if output.suffix.lower() != ".mp3":
        raise ValueError("output filename must end in .mp3")
    if output.exists() or output.is_symlink():
        raise ValueError(f"refusing to overwrite {output}")


def duration_ms(wav):
    try:
        with wave.open(str(wav), "rb") as source:
            rate = source.getframerate()
            return str((source.getnframes() * 1000 + rate // 2) // rate)
    except (EOFError, wave.Error):
        return ""  # Leave TLEN unset for WAV variants this Python cannot inspect.


def encode(wav, output, lame, tags, picture=None):
    check_paths(wav, output)
    # Temporary files are on the destination filesystem. Publish the finished
    # MP3 via a hard link, which fails rather than overwriting an existing file.
    with tempfile.TemporaryDirectory(prefix=".podcast-encode-", dir=output.parent) as temp:
        staged = Path(temp) / "episode.mp3"
        subprocess.run([lame, "--silent", "-V", "4", str(wav.absolute()), str(staged.absolute())], check=True)
        update(staged, {**tags, "TLEN": duration_ms(wav)}, picture=picture)
        os.link(staged, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wav", type=Path, help="input WAV file")
    parser.add_argument("output", metavar="output.mp3", type=Path, nargs="?", help="defaults to the input name with .mp3")
    args = parser.parse_args()
    output = args.output or args.wav.with_suffix(".mp3")
    try:
        if not (lame := shutil.which("lame")):
            raise ValueError("LAME is not on PATH (on macOS: brew install lame)")
        check_paths(args.wav, output)
        title = input(f"Episode title [{args.wav.stem}]: ").strip() or args.wav.stem
        album = input("Show / album (optional): ").strip()
        artist = input("Artist / author (optional): ").strip()
        print("Enter show notes. Finish with a single '.' on its own line:")
        notes = []
        while (line := input()) != ".":
            notes.append(line)
        cover = input("Front cover path (JPEG/PNG; blank skips): ").strip()
        picture = None
        if cover:
            with Path(cover).expanduser().open("rb") as source:
                picture = source.read(MAX_TAG_SIZE)
            if len(picture) == MAX_TAG_SIZE or picture_extension(picture) not in (".jpg", ".png"):
                raise ValueError("front cover must be a JPEG or PNG smaller than 32 MiB")
        encode(args.wav, output, lame, {"TIT2": title, "TALB": album, "TPE1": artist, "notes": "\n".join(notes)}, picture)
        print(f"Wrote {output}")
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nCancelled without publishing an MP3.")
    except subprocess.CalledProcessError as error:
        sys.exit(f"LAME encoding failed (exit {error.returncode}); no MP3 published")
    except (OSError, ValueError) as error:
        sys.exit(f"MP3 encoder: {error}")


if __name__ == "__main__":
    main()
