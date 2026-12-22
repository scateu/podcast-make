"""Interactively encode a WAV to a podcast-ready, tagged MP3 using LAME."""

import argparse
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

from edit_id3 import Chapter, update
from id3 import MAX_TAG_SIZE, picture_extension


BITRATES = (64, 80, 96, 128, 160, 192, 224, 256, 320)


def check_paths(wav, output):
    with wav.open("rb") as source:
        header = source.read(12)
        if header[:4] not in (b"RIFF", b"RF64") or header[8:] != b"WAVE":
            raise ValueError("input is not a WAV file")
    if output.suffix.lower() != ".mp3":
        raise ValueError("output filename must end in .mp3")
    if output.exists() or output.is_symlink():
        raise ValueError(f"refusing to overwrite {output}")


def wav_info(wav):
    try:
        with wave.open(str(wav), "rb") as source:
            rate = source.getframerate()
            return source.getnframes() * 1000 // rate, rate
    except (EOFError, wave.Error):
        return None, None  # Leave TLEN unset for WAV variants Python cannot inspect.


def encode(wav, output, lame, tags, picture=None, *, bitrate=64, chapters=()):
    check_paths(wav, output)
    if bitrate not in BITRATES:
        raise ValueError("choose one of the listed bitrates")
    duration, rate = wav_info(wav)
    if chapters and not duration:
        raise ValueError("chapters require a known WAV duration")
    # Lower MPEG versions can't represent all bitrates. Resample only when needed
    # so LAME doesn't quietly substitute a lower bitrate for the requested one.
    minimum_rate = 32000 if bitrate > 160 else 16000 if bitrate > 64 else 0
    resample = ["--resample", "32" if minimum_rate == 32000 else "22.05"] if (rate or 0) < minimum_rate else []
    # Temporary files are on the destination filesystem. Publish the finished
    # MP3 via a hard link, which fails rather than overwriting an existing file.
    with tempfile.TemporaryDirectory(prefix=".podcast-encode-", dir=output.parent) as temp:
        staged = Path(temp) / "episode.mp3"
        subprocess.run([lame, "--silent", "--cbr", "-b", str(bitrate), *resample,
                        str(wav.absolute()), str(staged.absolute())], check=True)
        update(staged, {**tags, "TLEN": str(duration) if duration is not None else ""}, picture=picture, chapters=chapters)
        os.link(staged, output)


def entered_path(value):
    path = Path(value).expanduser()
    if not path.exists():
        # A path dragged into a terminal can arrive with spaces shell-escaped.
        try:
            parts = shlex.split(value)
        except ValueError:
            return path
        if len(parts) == 1:
            path = Path(parts[0]).expanduser()
    return path


def read_picture(label):
    value = input(label + " (JPEG/PNG; blank skips): ").strip()
    if not value:
        return None
    with entered_path(value).open("rb") as source:
        picture = source.read(MAX_TAG_SIZE)
    if len(picture) == MAX_TAG_SIZE or picture_extension(picture) not in (".jpg", ".png"):
        raise ValueError("artwork must be a JPEG or PNG smaller than 32 MiB")
    return picture


def chapter_time(value):
    if not re.fullmatch(r"(?:(?:\d{1,4}:)?[0-5]?\d:)?[0-5]?\d(?:\.\d{1,3})?", value, re.ASCII):
        raise ValueError("enter a start time as MM:SS or HH:MM:SS, with optional milliseconds")
    whole, _, fraction = value.partition(".")
    seconds = 0
    for part in whole.split(":"):
        seconds = seconds * 60 + int(part)
    return seconds * 1000 + int(fraction.ljust(3, "0"))


def read_chapters(duration, cover_size):
    chapters = []
    while len(chapters) < 255:
        value = input(f"Chapter {len(chapters) + 1} start (MM:SS[.mmm]; blank finishes): ").strip()
        if not value:
            break
        try:
            start = chapter_time(value)
            if not duration or start >= duration or (chapters and start <= chapters[-1].start_ms):
                raise ValueError("chapter starts must increase and be before the end of the WAV")
        except ValueError as error:
            print(error)
            continue
        title = input("Chapter title: ").strip()
        if not title:
            print("A chapter title is required.")
            continue
        url = input("Chapter link URL (optional): ").strip()
        picture = read_picture("Chapter artwork path")
        cover_size += len(picture or b"")
        if cover_size >= MAX_TAG_SIZE:
            raise ValueError("combined artwork exceeds the 32 MiB tag limit")
        chapters.append(Chapter(start, title, url, picture))
    return chapters


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wav", type=Path, nargs="?", help="input WAV file; prompted if omitted")
    parser.add_argument("output", metavar="output.mp3", type=Path, nargs="?", help="defaults to the input name with .mp3")
    parser.add_argument("--bitrate", type=int, choices=BITRATES, help="skip the bitrate prompt (default: 64 kbps)")
    parser.add_argument("--artist", help="override the artist tag (defaults to the podcast title)")
    args = parser.parse_args()
    try:
        if not (lame := shutil.which("lame")):
            raise ValueError("LAME is not on PATH (on macOS: brew install lame)")
        wav = args.wav or entered_path(input("Import WAV path: ").strip())
        output = args.output or wav.with_suffix(".mp3")
        check_paths(wav, output)
        bitrate = args.bitrate
        if bitrate is None:
            options = "/".join(map(str, BITRATES))
            while bitrate not in BITRATES:
                value = input(f"Bitrate in kbps ({options}) [64]: ").strip() or "64"
                bitrate = next((n for n in BITRATES if str(n) == value), None)
                if bitrate is None:
                    print("Choose one of the listed bitrates.")
        album = input("Podcast title (optional): ").strip()
        title = input(f"Episode title [{wav.stem}]: ").strip() or wav.stem
        print("Summary / show notes. Finish with a single '.' on its own line:")
        notes = []
        while (line := input()) != ".":
            notes.append(line)
        picture = read_picture("Episode artwork path")
        chapters = ()
        if input("Add chapters? [y/N]: ").strip().lower() in {"y", "yes"}:
            duration, _ = wav_info(wav)
            if not duration:
                raise ValueError("chapters require a known WAV duration")
            chapters = read_chapters(duration, len(picture or b""))
        tags = {"TALB": album, "TPE1": args.artist if args.artist is not None else album, "TIT2": title,
                "notes": "\n".join(notes)}
        encode(wav, output, lame, tags, picture, bitrate=bitrate, chapters=chapters)
        print(f"Wrote {output}")
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nCancelled without publishing an MP3.")
    except subprocess.CalledProcessError as error:
        sys.exit(f"LAME encoding failed (exit {error.returncode}); no MP3 published")
    except (OSError, ValueError) as error:
        sys.exit(f"MP3 encoder: {error}")


if __name__ == "__main__":
    main()
