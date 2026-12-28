import json
import tempfile
import unittest
from pathlib import Path

from pipe2tube import (
    extract_video_id,
    make_playlist,
    safe_filename,
    write_playlist,
)


class VideoIdTests(unittest.TestCase):

    def test_standard_watch_url(self):
        self.assertEqual(
            extract_video_id(
                "https://www.youtube.com/watch?v=abcDEF12_-3"
            ),
            "abcDEF12_-3",
        )

    def test_short_url(self):
        self.assertEqual(
            extract_video_id("https://youtu.be/abcDEF12_-3"),
            "abcDEF12_-3",
        )

    def test_shorts_url(self):
        self.assertEqual(
            extract_video_id(
                "https://www.youtube.com/shorts/abcDEF12_-3"
            ),
            "abcDEF12_-3",
        )

    def test_non_youtube_url(self):
        self.assertIsNone(
            extract_video_id("https://example.com/video")
        )

    def test_invalid_video_id(self):
        self.assertIsNone(
            extract_video_id(
                "https://www.youtube.com/watch?v=not-valid"
            )
        )

    def test_missing_url(self):
        self.assertIsNone(extract_video_id(None))


class FilenameTests(unittest.TestCase):

    def test_unsafe_characters(self):
        self.assertEqual(
            safe_filename("My: Playlist/Name"),
            "My_ Playlist_Name",
        )

    def test_empty_name(self):
        self.assertEqual(safe_filename("   "), "playlist")


class PlaylistTests(unittest.TestCase):

    def test_playlist_structure(self):
        videos = [
            {
                "videoId": "abcDEF12_-3",
                "title": "Example",
                "author": "Example channel",
                "authorId": "",
                "published": "",
                "lengthSeconds": 120,
                "timeAdded": 1234567890000,
                "type": "video",
                "playlistItemId": "test-entry-id",
            }
        ]

        playlist = make_playlist("Example playlist", videos)

        self.assertEqual(
            playlist["playlistName"],
            "Example playlist",
        )
        self.assertEqual(playlist["videos"], videos)
        self.assertTrue(
            playlist["_id"].startswith("ft-playlist--")
        )
        self.assertIsInstance(playlist["createdAt"], int)
        self.assertIsInstance(playlist["lastUpdatedAt"], int)

    def test_write_and_read_playlist(self):
        playlist = make_playlist("Example", [])

        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "example.db"

            result = write_playlist(playlist, destination)

            self.assertEqual(result, "written")
            self.assertTrue(destination.is_file())

            with destination.open(encoding="utf-8") as handle:
                loaded = json.load(handle)

            self.assertEqual(loaded["playlistName"], "Example")
            self.assertEqual(loaded["videos"], [])

    def test_existing_file_is_not_overwritten_by_default(self):
        playlist = make_playlist("Example", [])

        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "example.db"
            destination.write_text("original", encoding="utf-8")

            result = write_playlist(playlist, destination)

            self.assertEqual(result, "exists")
            self.assertEqual(
                destination.read_text(encoding="utf-8"),
                "original",
            )

    def test_overwrite(self):
        playlist = make_playlist("Example", [])

        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "example.db"
            destination.write_text("original", encoding="utf-8")

            result = write_playlist(
                playlist,
                destination,
                overwrite=True,
            )

            self.assertEqual(result, "written")

            with destination.open(encoding="utf-8") as handle:
                loaded = json.load(handle)

            self.assertEqual(loaded["playlistName"], "Example")


if __name__ == "__main__":
    unittest.main()
