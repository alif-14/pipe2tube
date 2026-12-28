import unittest

from pipe2tube import (
    extract_video_id,
    make_playlist,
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


if __name__ == "__main__":
    unittest.main()
