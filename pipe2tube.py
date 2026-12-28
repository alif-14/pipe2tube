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
PLAYLIST_ERRORS = (*YTDLP_ERRORS, ValueError, sqlite3.Error)

VIDEO_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{11}$")


def now_ms() -> int:
    """Return the current Unix timestamp in milliseconds."""
    return time.time_ns() // 1_000_000


def safe_filename(name: str) -> str:
    """Replace characters that are unsafe in common filesystems."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    name = name.strip(" .")
    return (name[:120] or "playlist")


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


def write_playlist(
    playlist: dict,
    destination: Path,
    *,
    overwrite: bool = False,
) -> str:
    """Validate and atomically write a FreeTube-compatible JSON file."""
    if destination.exists() and not overwrite:
        return "exists"

    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(
        destination.name + f".{uuid.uuid4().hex}.tmp"
    )

    try:
        temporary.write_text(
            json.dumps(
                playlist,
                ensure_ascii=False,
                separators=(",", ":"),
            ) + "\n",
            encoding="utf-8",
        )

        with temporary.open(encoding="utf-8") as handle:
            verification = json.load(handle)

        if not isinstance(verification.get("videos"), list):
            raise ValueError("Generated playlist has no videos list")

        if not verification.get("_id"):
            raise ValueError("Generated playlist has no ID")

        if not verification.get("playlistName"):
            raise ValueError("Generated playlist has no name")

        if destination.exists() and not overwrite:
            return "exists"

        temporary.replace(destination)
        return "written"

    finally:
        temporary.unlink(missing_ok=True)


def limited(items: list, limit: int | None) -> list:
    """Return at most limit items, or all items when limit is None."""
    return items if limit is None else items[:limit]


def convert_remote_playlists(
    database: Path,
    output: Path,
    *,
    limit: int | None = None,
    overwrite: bool = False,
) -> tuple[list[str], dict[str, int]]:
    """Convert saved remote playlists."""
    rows = limited(read_remote_playlists(database), limit)

    report = []
    stats = {"successful": 0, "skipped": 0, "failed": 0}

    print("\n" + "=" * 60)
    print(f"REMOTE PLAYLISTS: processing {len(rows)}")

    for uid, service_id, name, url, expected_count in rows:
        if not name or not name.strip() or not url:
            message = f"FAILED remote uid={uid}: missing name or URL"
            print(message)
            report.append(message)
            stats["failed"] += 1
            continue

        name = name.strip()
        destination = output / f"{uid}_{safe_filename(name)}.db"

        if destination.exists() and not overwrite:
            message = f"SKIPPED remote {name}: output already exists"
            print(message)
            report.append(message)
            stats["skipped"] += 1
            continue

        if service_id != YOUTUBE_SERVICE_ID:
            message = (
                f"SKIPPED remote {name}: unsupported service "
                f"{service_id}"
            )
            print(message)
            report.append(message)
            stats["skipped"] += 1
            continue

        try:
            print(f"\nRemote playlist: {name}")
            data = run_ytdlp(url, flat_playlist=True)
            entries = data.get("entries") or []

            if not entries:
                raise RuntimeError("No playlist entries returned")

            videos = []
            missing = []

            for index, entry in enumerate(entries, start=1):
                if not entry:
                    missing.append(f"entry-{index}")
                    continue

                video = remote_video_metadata(entry)

                if video:
                    videos.append(video)
                else:
                    missing.append(str(entry.get("id", f"entry-{index}")))

                print(f"\r  Processed {index}/{len(entries)} entries", end="")
            
            print()

            if not videos:
                raise RuntimeError("No usable YouTube videos found")

            playlist = make_playlist(name, videos)
            result = write_playlist(
                playlist,
                destination,
                overwrite=overwrite,
            )

            if result == "exists":
                message = f"SKIPPED remote {name}: output already exists"
                stats["skipped"] += 1
            else:
                message = (
                    f"SUCCESS remote uid={uid} | {name} | "
                    f"{len(videos)} videos | {destination.name}"
                )
                stats["successful"] += 1

            if expected_count is not None and len(videos) != expected_count:
                message += f" | NewPipe expected {expected_count}"

            if missing:
                message += f" | {len(missing)} entries unavailable"
                report.append(
                    f"  Unavailable entries for {name}: "
                    + ", ".join(missing)
                )

            print(message)
            report.append(message)

        except PLAYLIST_ERRORS as exc:
            message = f"FAILED remote uid={uid} | {name} | {exc}"
            print(message)
            report.append(message)
            stats["failed"] += 1

    return report, stats


def convert_local_playlists(
    database: Path,
    output: Path,
    *,
    limit: int | None = None,
    overwrite: bool = False,
) -> tuple[list[str], dict[str, int]]:
    """Convert playlists created locally in NewPipe."""
    rows = limited(read_local_playlists(database), limit)

    report = []
    stats = {"successful": 0, "skipped": 0, "failed": 0}

    print("\n" + "=" * 60)
    print(f"LOCAL PLAYLISTS: processing {len(rows)}")

    connection = connect_readonly(database)

    try:
        for uid, name in rows:
            if not name or not name.strip():
                message = f"FAILED local uid={uid}: missing playlist name"
                print(message)
                report.append(message)
                stats["failed"] += 1
                continue

            name = name.strip()
            destination = output / (
                f"own_{uid}_{safe_filename(name)}.db"
            )

            if destination.exists() and not overwrite:
                message = f"SKIPPED local {name}: output already exists"
                print(message)
                report.append(message)
                stats["skipped"] += 1
                continue

            try:
                entries = connection.execute(
                    """
                    SELECT
                        s.service_id,
                        s.url,
                        s.title,
                        s.uploader,
                        s.uploader_url,
                        s.duration
                    FROM playlist_stream_join AS j
                    JOIN streams AS s ON s.uid = j.stream_id
                    WHERE j.playlist_id = ?
                    ORDER BY j.join_index
                    """,
                    (uid,),
                ).fetchall()

                videos = []
                unsupported = 0

                for (
                    service_id,
                    url,
                    title,
                    author,
                    author_url,
                    duration,
                ) in entries:
                    if service_id != YOUTUBE_SERVICE_ID:
                        unsupported += 1
                        continue

                    video = local_video_metadata(
                        url,
                        title,
                        author,
                        author_url,
                        duration,
                    )

                    if video:
                        videos.append(video)
                    else:
                        unsupported += 1

                if not videos:
                    raise RuntimeError(
                        "No supported YouTube videos in playlist"
                    )

                playlist = make_playlist(name, videos)

                result = write_playlist(
                    playlist,
                    destination,
                    overwrite=overwrite,
                )

                if result == "exists":
                    message = f"SKIPPED local {name}: output already exists"
                    stats["skipped"] += 1
                else:
                    message = (
                        f"SUCCESS local uid={uid} | {name} | "
                        f"{len(videos)} videos | {destination.name}"
                    )
                    stats["successful"] += 1

                if unsupported:
                    message += f" | {unsupported} unsupported entries"

                print(message)
                report.append(message)

            except PLAYLIST_ERRORS as exc:
                message = f"FAILED local uid={uid} | {name} | {exc}"
                print(message)
                report.append(message)
                stats["failed"] += 1

    finally:
        connection.close()

    return report, stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Convert NewPipe remote and local playlists to "
            "FreeTube-compatible files."
        )
    )

    parser.add_argument(
        "backup",
        type=Path,
        help="Your NewPipe backup: the .zip file, or the newpipe.db inside it.",
    )

    parser.add_argument(
        "--output",
        type=Path,
        default=Path("output"),
        help="Output directory for FreeTube playlist files.",
    )

    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help=(
            "Process at most N playlists of EACH selected type. "
            "For example, --limit 1 processes one remote and one local."
        ),
    )

    parser.add_argument(
        "--type",
        choices=("all", "remote", "local"),
        default="all",
        help="Which playlist types to process (default: all).",
    )

    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace existing generated playlist files.",
    )

    args = parser.parse_args(argv)

    if args.limit is not None and args.limit < 0:
        parser.error("--limit must be zero or greater")

    output = args.output.expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)

    report = []
    totals = {"successful": 0, "skipped": 0, "failed": 0}

    try:
        with open_backup(args.backup) as database:
            if args.type in ("all", "remote"):
                lines, stats = convert_remote_playlists(
                    database,
                    output,
                    limit=args.limit,
                    overwrite=args.overwrite,
                )
                report.extend(lines)

                for key in totals:
                    totals[key] += stats[key]

            if args.type in ("all", "local"):
                lines, stats = convert_local_playlists(
                    database,
                    output,
                    limit=args.limit,
                    overwrite=args.overwrite,
                )
                report.extend(lines)

                for key in totals:
                    totals[key] += stats[key]

    except (OSError, sqlite3.Error, ValueError, zipfile.BadZipFile) as exc:
        print(f"Fatal error: {exc}", file=sys.stderr)
        return 2

    report.extend([
        "",
        "=" * 60,
        "MIGRATION SUMMARY",
        f"Successful: {totals['successful']}",
        f"Skipped: {totals['skipped']}",
        f"Failed: {totals['failed']}",
    ])

    report_path = output / "migration-report.txt"
    report_path.write_text(
        "\n".join(report) + "\n",
        encoding="utf-8",
    )

    print("\n" + "\n".join(report[-6:]))
    print(f"\nReport: {report_path}")

    return 1 if totals["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
