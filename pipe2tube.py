"""
pipe2tube: move your NewPipe playlists to FreeTube.

Converts:
  1. NewPipe saved remote playlists.
  2. NewPipe locally created playlists.

Remote playlist contents are retrieved with yt-dlp.
Local playlist contents and metadata are read from NewPipe's database.

The source database is opened read-only.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlparse

DATABASE_NAME = "newpipe.db"
YOUTUBE_SERVICE_ID = 0

# What can go wrong with one playlist or video without stopping the others
YTDLP_ERRORS = (RuntimeError, OSError, subprocess.TimeoutExpired)

VIDEO_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{11}$")


def now_ms() -> int:
    """Return the current Unix timestamp in milliseconds."""
    return time.time_ns() // 1_000_000


def extract_video_id(url: str | None) -> str | None:
    """Extract an 11-character YouTube video ID from a URL."""
    if not url:
        return None

    try:
        parsed = urlparse(url)
        host = parsed.netloc.lower().split(":")[0]

        if host == "youtu.be" or host.endswith(".youtu.be"):
            candidate = parsed.path.strip("/").split("/")[0]

        elif host == "youtube.com" or host.endswith(".youtube.com"):
            query = parse_qs(parsed.query)

            if parsed.path == "/watch":
                candidate = query.get("v", [None])[0]
            else:
                parts = parsed.path.strip("/").split("/")

                if (
                    len(parts) >= 2
                    and parts[0] in {"shorts", "embed", "live", "v"}
                ):
                    candidate = parts[1]
                else:
                    candidate = None
        else:
            return None

        if candidate and VIDEO_ID_PATTERN.fullmatch(candidate):
            return candidate

    except (ValueError, IndexError):
        return None

    return None


@contextmanager
def open_backup(backup: Path) -> Iterator[Path]:
    """Give the path of the database, from a NewPipe .zip backup or a .db file.

    Only the database is taken out of a .zip, into a temporary folder that is
    deleted afterwards. The settings in the backup are never extracted.
    """
    backup = backup.expanduser().resolve()

    if not backup.is_file():
        raise FileNotFoundError(f"File not found: {backup}")

    if not zipfile.is_zipfile(backup):
        yield backup
        return

    with (
        tempfile.TemporaryDirectory(prefix="pipe2tube-") as folder,
        zipfile.ZipFile(backup) as archive,
    ):
        if DATABASE_NAME not in archive.namelist():
            raise ValueError(f"No {DATABASE_NAME} in {backup.name}")

        database = Path(folder) / DATABASE_NAME

        with archive.open(DATABASE_NAME) as source, database.open("wb") as target:
            shutil.copyfileobj(source, target)

        yield database


def connect_readonly(database: Path) -> sqlite3.Connection:
    """Open an existing SQLite database without permitting writes."""
    database = database.expanduser().resolve()

    if not database.is_file():
        raise FileNotFoundError(f"Database not found: {database}")

    return sqlite3.connect(
        database.as_uri() + "?mode=ro",
        uri=True,
    )


def read_remote_playlists(database: Path) -> list[tuple]:
    """Read saved remote playlists from NewPipe."""
    connection = connect_readonly(database)

    try:
        return connection.execute(
            """
            SELECT uid, service_id, name, url, stream_count
            FROM remote_playlists
            ORDER BY display_index, uid
            """
        ).fetchall()
    finally:
        connection.close()


def read_local_playlists(database: Path) -> list[tuple]:
    """Read locally created playlists from NewPipe."""
    connection = connect_readonly(database)

    try:
        return connection.execute(
            """
            SELECT uid, name
            FROM playlists
            ORDER BY display_index, uid
            """
        ).fetchall()
    finally:
        connection.close()


def run_ytdlp(url: str, *, flat_playlist: bool = False) -> dict:
    """Return JSON metadata from yt-dlp without downloading videos."""
    command = [
        sys.executable,
        "-m",
        "yt_dlp",
        "--no-warnings",
        "--skip-download",
        "--dump-single-json",
    ]

    if flat_playlist:
        command.append("--flat-playlist")
    else:
        command.append("--no-playlist")

    command.append(url)

    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )

    if result.returncode != 0:
        message = result.stderr.strip() or "yt-dlp failed"
        raise RuntimeError(message[-2000:])

    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"yt-dlp returned invalid JSON: {exc}"
        ) from exc

    if not isinstance(data, dict):
        raise RuntimeError("yt-dlp returned an unexpected result")

    return data


def remote_video_metadata(entry: dict) -> dict | None:
    """Build FreeTube video metadata from a yt-dlp playlist entry."""
    video_id = entry.get("id")

    if not video_id or not VIDEO_ID_PATTERN.fullmatch(video_id):
        video_id = extract_video_id(entry.get("url"))

    if not video_id:
        return None

    title = entry.get("title")
    author = entry.get("channel") or entry.get("uploader")
    author_id = entry.get("channel_id") or ""
    duration = entry.get("duration")
    upload_date = entry.get("upload_date")

    # Fetch additional metadata only when important fields are missing.
    if not title or not author or not author_id or duration is None:
        try:
            detail = run_ytdlp(
                f"https://www.youtube.com/watch?v={video_id}"
            )

            title = title or detail.get("title")
            author = (
                author
                or detail.get("channel")
                or detail.get("uploader")
                or ""
            )
            author_id = author_id or detail.get("channel_id") or ""

            if duration is None:
                duration = detail.get("duration")

            upload_date = upload_date or detail.get("upload_date")

        except YTDLP_ERRORS as exc:
            # A video may still be usable if its ID is known.
            print(
                f"      Warning: incomplete metadata for "
                f"{video_id}: {exc}"
            )

    if not isinstance(duration, (int, float)):
        duration = 0

    # Match the published representation in the tested FreeTube file.
    published = ""

    if upload_date and re.fullmatch(r"\d{8}", upload_date):
        published = upload_date

    timestamp = now_ms()

    return {
        "videoId": video_id,
        "title": title or f"YouTube video {video_id}",
        "author": author or "",
        "authorId": author_id,
        "published": published,
        "lengthSeconds": int(duration),
        "timeAdded": timestamp,
        "type": "video",
        "playlistItemId": str(uuid.uuid4()),
    }


def local_video_metadata(
    url: str,
    title: str | None,
    author: str | None,
    author_url: str | None,
    duration: int | None,
) -> dict | None:
    """Build FreeTube metadata from a locally stored NewPipe stream."""
    video_id = extract_video_id(url)

    if not video_id:
        return None

    author_id = ""

    if author_url:
        match = re.search(
            r"/channel/([A-Za-z0-9_-]+)",
            author_url,
        )

        if match:
            author_id = match.group(1)

    try:
        length_seconds = max(0, int(duration or 0))
    except (TypeError, ValueError):
        length_seconds = 0

    return {
        "videoId": video_id,
        "title": title or f"YouTube video {video_id}",
        "author": author or "",
        "authorId": author_id,
        "published": "",
        "lengthSeconds": length_seconds,
        "timeAdded": now_ms(),
        "type": "video",
        "playlistItemId": str(uuid.uuid4()),
    }


def make_playlist(name: str, videos: list[dict]) -> dict:
    """Build a playlist in the format that FreeTube imports."""
    timestamp = now_ms()

    return {
        "playlistName": name,
        "videos": videos,
        "_id": f"ft-playlist--{uuid.uuid4()}",
        "createdAt": timestamp,
        "lastUpdatedAt": timestamp,
    }


def write_playlists(playlists: list[dict], destination: Path) -> None:
    """Write all the playlists to one file, with one JSON object per line.

    FreeTube drops whatever follows the last line break, so the file must end
    with one. We write to a temporary file first: if something goes wrong, there
    is no half-written file, and an existing file is not damaged.
    """
    lines = [
        json.dumps(playlist, ensure_ascii=False, separators=(",", ":")) + "\n"
        for playlist in playlists
    ]

    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f"{destination.name}.{uuid.uuid4().hex}.tmp")

    try:
        temporary.write_text("".join(lines), encoding="utf-8")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


class Report:
    """Print what happens to each playlist, and remember it for the report file."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.counts = {"converted": 0, "skipped": 0, "failed": 0}

    def add(self, result: str, message: str) -> None:
        self.counts[result] += 1
        self.note(f"{result.upper()}: {message}")

    def note(self, message: str) -> None:
        print(message)
        self.lines.append(message)


def convert_local_playlists(
    database: Path, report: Report, limit: int | None = None
) -> list[dict]:
    """Convert the playlists created in NewPipe."""
    report.note("Your own playlists")
    playlists = []
    connection = connect_readonly(database)

    try:
        for uid, name in read_local_playlists(database)[:limit]:
            name = (name or "").strip() or f"Playlist {uid}"
            entries = connection.execute(
                """
                SELECT s.service_id, s.url, s.title, s.uploader, s.uploader_url,
                       s.duration
                FROM playlist_stream_join AS j
                JOIN streams AS s ON s.uid = j.stream_id
                WHERE j.playlist_id = ?
                ORDER BY j.join_index
                """,
                (uid,),
            ).fetchall()

            videos = [
                video
                for service_id, *details in entries
                if service_id == YOUTUBE_SERVICE_ID
                and (video := local_video_metadata(*details))
            ]

            if not videos:
                report.add("skipped", f"{name} (no YouTube videos)")
                continue

            playlists.append(make_playlist(name, videos))
            message = f"{name} ({len(videos)} videos)"

            if len(videos) < len(entries):
                message += f", {len(entries) - len(videos)} not from YouTube"

            report.add("converted", message)
    finally:
        connection.close()

    return playlists


def convert_remote_playlists(
    database: Path, report: Report, limit: int | None = None
) -> list[dict]:
    """Convert the playlists saved from other people, using yt-dlp."""
    report.note("\nSaved playlists")
    playlists = []

    for uid, service_id, name, url, expected in read_remote_playlists(database)[:limit]:
        name = (name or "").strip() or f"Saved playlist {uid}"

        if service_id != YOUTUBE_SERVICE_ID:
            report.add("skipped", f"{name} (not from YouTube)")
            continue

        if not url:
            report.add("failed", f"{name} (no link in the backup)")
            continue

        print(f"Looking up {name}...")

        try:
            entries = run_ytdlp(url, flat_playlist=True).get("entries") or []
            videos = [
                video
                for entry in entries
                if entry and (video := remote_video_metadata(entry))
            ]
        except YTDLP_ERRORS as exc:
            report.add("failed", f"{name} ({exc})")
            continue

        if not videos:
            report.add("failed", f"{name} (no videos found)")
            continue

        playlists.append(make_playlist(name, videos))
        message = f"{name} ({len(videos)} videos)"

        if len(videos) < len(entries):
            message += f", {len(entries) - len(videos)} unavailable"

        if expected is not None and len(videos) != expected:
            message += f", NewPipe remembered {expected}"

        report.add("converted", message)

    return playlists


def parse_arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Move your NewPipe playlists to FreeTube."
    )
    parser.add_argument(
        "backup",
        type=Path,
        help="Your NewPipe backup: the .zip file, or the newpipe.db inside it.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("freetube-playlists.db"),
        help="File to create for FreeTube (default: %(default)s).",
    )
    parser.add_argument(
        "--type",
        choices=("all", "local", "remote"),
        default="all",
        help="local: playlists you created. remote: playlists you saved. "
        "Default: all.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="Convert at most N playlists of each type, to try it out.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace the output file if it already exists.",
    )
    args = parser.parse_args(argv)

    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be at least 1")

    if args.output.suffix != ".db":
        parser.error(
            f"--output must be a file ending in .db, not '{args.output}'. "
            "For example: --output my-playlists.db"
        )

    # Checked before the conversion, which can take a while
    if args.output.exists() and not args.overwrite:
        parser.error(f"{args.output} already exists (use --overwrite to replace it)")

    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_arguments(argv)
    report = Report()
    playlists = []

    try:
        with open_backup(args.backup) as database:
            if args.type in ("all", "local"):
                playlists += convert_local_playlists(database, report, args.limit)

            if args.type in ("all", "remote"):
                playlists += convert_remote_playlists(database, report, args.limit)

        counts = ", ".join(f"{n} {result}" for result, n in report.counts.items())
        report.note(f"\nPlaylists: {counts}")

        if not playlists:
            print("Nothing to import, so no file was created.")
            return 1

        write_playlists(playlists, args.output)
        report_path = args.output.with_name("migration-report.txt")
        report_path.write_text("\n".join(report.lines) + "\n", encoding="utf-8")

    except (OSError, sqlite3.Error, ValueError, zipfile.BadZipFile) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    print(f"Import this file in FreeTube: {args.output}")
    print(f"Details: {report_path}")
    return 1 if report.counts["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
