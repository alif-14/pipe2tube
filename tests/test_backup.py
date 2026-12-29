"""Run the whole conversion on a small, made-up NewPipe backup."""

import json
import sqlite3
import tempfile
import zipfile

import pytest

import pipe2tube
from pipe2tube import main, open_backup


def read_like_freetube(path):
    """Read a file the way FreeTube 0.26 does, including its quirk.

    It splits on line breaks, then drops the last part without looking at it.
    """
    return [json.loads(line) for line in path.read_text("utf-8").split("\n")[:-1]]


@pytest.fixture
def database(tmp_path):
    """A NewPipe database with two playlists of its own and two saved ones."""
    path = tmp_path / "newpipe.db"
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE streams (uid INTEGER PRIMARY KEY, service_id INTEGER, url TEXT,
            title TEXT, uploader TEXT, uploader_url TEXT, duration INTEGER);
        CREATE TABLE playlists (uid INTEGER PRIMARY KEY, name TEXT,
            display_index INTEGER);
        CREATE TABLE playlist_stream_join (playlist_id INTEGER, stream_id INTEGER,
            join_index INTEGER);
        CREATE TABLE remote_playlists (uid INTEGER PRIMARY KEY, service_id INTEGER,
            name TEXT, url TEXT, stream_count INTEGER, display_index INTEGER);
        INSERT INTO streams VALUES
            (1, 0, 'https://www.youtube.com/watch?v=firstVideo1', 'One', 'A', NULL, 10),
            (2, 0, 'https://www.youtube.com/watch?v=secondVide2', 'Two', 'B', NULL, 20);
        INSERT INTO playlists VALUES (1, 'My list', 0), (2, 'Été 日本', 1);
        INSERT INTO playlist_stream_join VALUES (1, 1, 1), (1, 2, 0), (2, 1, 0);
        INSERT INTO remote_playlists VALUES
            (1, 0, 'Saved', 'https://www.youtube.com/playlist?list=good', 1, 0),
            (2, 0, 'Deleted', 'https://www.youtube.com/playlist?list=bad', 5, 1);
        """
    )
    connection.close()
    return path


@pytest.fixture
def backup(tmp_path, database):
    """The same database in a .zip, next to the settings, as NewPipe exports it."""
    path = tmp_path / "NewPipeData.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.write(database, "newpipe.db")
        archive.writestr("preferences.json", "private settings")
    return path


@pytest.fixture
def fake_youtube(monkeypatch):
    """Answer like yt-dlp, without the internet."""

    def answer(url):
        if url.endswith("list=bad"):
            raise RuntimeError("ERROR: [youtube:tab] bad: YouTube said: It is gone.")
        video = {"id": "remoteVide3", "title": "Three", "duration": 30}
        return {
            "entries": [
                {**video, "channel": "C", "channel_id": "UC3"},
                {"id": "privateVid4", "title": "[Private video]", "duration": None},
                {"id": "deletedVid5", "title": "[Deleted video]", "duration": None},
                None,  # an entry that yt-dlp could not read
            ]
        }

    monkeypatch.setattr(pipe2tube, "run_ytdlp", answer)
    monkeypatch.setattr(pipe2tube, "look_up_channel", lambda _: "Looked up")


@pytest.mark.parametrize("source", ["database", "backup"])
def test_zip_and_db_both_work(source, request, tmp_path):
    output = tmp_path / "playlists.db"
    path = request.getfixturevalue(source)

    assert main([str(path), "--output", str(output), "--type", "local"]) == 0

    first, second = read_like_freetube(output)
    assert first["playlistName"] == "My list"
    assert [video["title"] for video in first["videos"]] == ["Two", "One"]
    assert second["playlistName"] == "Été 日本"


def test_all_playlists_go_in_one_file(backup, fake_youtube, tmp_path):
    output = tmp_path / "playlists.db"

    # 1 means that something failed: here, the deleted playlist
    assert main([str(backup), "--output", str(output)]) == 1

    names = [playlist["playlistName"] for playlist in read_like_freetube(output)]
    assert names == ["My list", "Été 日本", "Saved"]


def test_report_separates_own_and_saved_playlists(backup, fake_youtube, tmp_path):
    main([str(backup), "--output", str(tmp_path / "playlists.db")])

    assert (tmp_path / "migration-report.txt").read_text("utf-8").splitlines() == [
        "Your own playlists",
        "CONVERTED: My list (2 videos)",
        "CONVERTED: Été 日本 (1 videos)",
        "",
        "Saved playlists",
        "CONVERTED: Saved (1 videos), left out 3: 1 private, 1 deleted, 1 unreadable",
        "FAILED: Deleted",
        "        YouTube says: It is gone.",
        "        Check it yourself: https://www.youtube.com/playlist?list=bad",
        "",
        "Playlists: 3 converted, 0 skipped, 1 failed",
    ]


def test_list_shows_playlists_without_converting(
    database, monkeypatch, tmp_path, capsys
):
    def no_internet(_):
        raise AssertionError("--list must stay offline")

    monkeypatch.setattr(pipe2tube, "run_ytdlp", no_internet)
    connection = sqlite3.connect(database)
    connection.execute(
        "INSERT INTO remote_playlists VALUES (3, 1, 'My list', 'soundcloud', -1, 2)"
    )
    connection.commit()
    connection.close()
    output = tmp_path / "playlists.db"

    assert main([str(database), "--list", "--output", str(output)]) == 0

    assert not output.exists()
    assert capsys.readouterr().out.splitlines() == [
        "",
        "Your own playlists (2)",
        "      2  My list  [duplicate name]",
        "      1  Été 日本",
        "",
        "Saved playlists, with the number of videos NewPipe last saw (3)",
        "      1  Saved",
        "      5  Deleted",
        "      ?  My list  [duplicate name]  [not from YouTube, will be skipped]",
    ]


def test_unknown_errors_are_shown_as_they_are():
    message = pipe2tube.explain_error(RuntimeError("ERROR: no connection"))
    assert message == "yt-dlp says: ERROR: no connection"


def test_a_real_video_can_be_called_private_video():
    entry = {"id": "remoteVide3", "title": "[Private video]", "duration": 30}
    assert pipe2tube.why_unavailable(entry) is None


def test_duplicate_names_are_renamed():
    names = ["Music", "Music", "Music (2)", "Music", "music"]
    playlists = [{"playlistName": name, "videos": []} for name in names]
    report = pipe2tube.Report()

    pipe2tube.rename_duplicates(playlists, report)

    assert [playlist["playlistName"] for playlist in playlists] == [
        "Music",
        "Music (3)",
        "Music (2)",
        "Music (4)",
        "music",
    ]
    assert len(report.lines) == 2


def test_only_missing_channels_are_looked_up(fake_youtube):
    videos = [
        {"videoId": "remoteVide3", "author": "C"},
        {"videoId": "remoteVide4", "author": ""},
    ]
    pipe2tube.add_missing_channels(videos)
    assert [video["author"] for video in videos] == ["C", "Looked up"]


def test_channel_lookup_without_internet(monkeypatch):
    def no_internet(*_, **__):
        raise OSError("no internet")

    monkeypatch.setattr(pipe2tube.urllib.request, "urlopen", no_internet)
    assert pipe2tube.look_up_channel("remoteVide3") == ""


def test_ctrl_c_keeps_finished_playlists(backup, fake_youtube, monkeypatch, tmp_path):
    answer = pipe2tube.run_ytdlp

    def stop_at_the_second(url):
        if url.endswith("list=bad"):
            raise KeyboardInterrupt
        return answer(url)

    monkeypatch.setattr(pipe2tube, "run_ytdlp", stop_at_the_second)
    output = tmp_path / "playlists.db"

    assert main([str(backup), "--output", str(output)]) == 1

    names = [playlist["playlistName"] for playlist in read_like_freetube(output)]
    assert names == ["My list", "Été 日本", "Saved"]
    report = (tmp_path / "migration-report.txt").read_text("utf-8")
    assert "STOPPED: 1 saved playlists not converted" in report


def test_every_video_has_what_freetube_requires(backup, fake_youtube, tmp_path):
    output = tmp_path / "playlists.db"
    main([str(backup), "--output", str(output)])

    required = {"videoId", "title", "lengthSeconds", "timeAdded"}
    for playlist in read_like_freetube(output):
        assert all(required <= video.keys() for video in playlist["videos"])


def test_existing_file_is_kept_unless_asked(backup, tmp_path):
    output = tmp_path / "playlists.db"
    output.write_text("precious", encoding="utf-8")
    command = [str(backup), "--output", str(output), "--type", "local"]

    with pytest.raises(SystemExit):
        main(command)
    assert output.read_text("utf-8") == "precious"

    assert main([*command, "--overwrite"]) == 0
    assert len(read_like_freetube(output)) == 2


def test_output_must_be_a_db_file(backup, capsys):
    with pytest.raises(SystemExit):
        main([str(backup), "--output", "output"])
    assert "--output my-playlists.db" in capsys.readouterr().err


def test_only_the_database_is_extracted_then_deleted(backup, tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    with open_backup(backup) as path:
        folder = path.parent
        assert [file.name for file in folder.iterdir()] == ["newpipe.db"]

    assert not folder.exists()


def test_zip_without_a_database(tmp_path, capsys):
    path = tmp_path / "photos.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("cat.jpg", "meow")

    assert main([str(path), "--output", str(tmp_path / "playlists.db")]) == 2
    assert "No newpipe.db in photos.zip" in capsys.readouterr().err
