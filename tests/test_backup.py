"""Run the whole conversion on a small, made-up NewPipe backup."""

import json
import sqlite3
import tempfile
import zipfile

import pytest

from pipe2tube import main, open_backup


@pytest.fixture
def database(tmp_path):
    """A NewPipe database with one playlist, whose videos are not in ID order."""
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
        INSERT INTO streams VALUES
            (1, 0, 'https://www.youtube.com/watch?v=firstVideo1', 'One', 'A', NULL, 10),
            (2, 0, 'https://www.youtube.com/watch?v=secondVide2', 'Two', 'B', NULL, 20);
        INSERT INTO playlists VALUES (1, 'My list', 0);
        INSERT INTO playlist_stream_join VALUES (1, 1, 1), (1, 2, 0);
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


@pytest.mark.parametrize("source", ["database", "backup"])
def test_zip_and_db_both_work(source, request, tmp_path):
    output = tmp_path / "output"
    path = request.getfixturevalue(source)

    assert main([str(path), "--output", str(output), "--type", "local"]) == 0

    playlist = json.loads((output / "own_1_My list.db").read_text(encoding="utf-8"))
    assert playlist["playlistName"] == "My list"
    assert [video["title"] for video in playlist["videos"]] == ["Two", "One"]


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

    assert main([str(path), "--output", str(tmp_path / "output")]) == 2
    assert "No newpipe.db in photos.zip" in capsys.readouterr().err
