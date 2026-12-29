# pipe2tube

Move your [NewPipe](https://newpipe.net) playlists to
[FreeTube](https://freetubeapp.io).

FreeTube can import your NewPipe subscriptions, but not your playlists.
pipe2tube converts both kinds:

- **your own playlists**, read directly from the NewPipe database, in order;
- **saved playlists** from other people. NewPipe only stores their link, so
  pipe2tube looks up their videos on YouTube with
  [yt-dlp](https://github.com/yt-dlp/yt-dlp).

*Do not underestimate the power of a good playlist.*

## Install

You need Python 3.10 or newer.

```bash
git clone https://github.com/alif-14/pipe2tube.git
cd pipe2tube
python3 -m venv .venv
.venv/bin/pip install .
```

## Use

1. In NewPipe, go to **Settings > Backup and restore** and export the database.
   You get a `.zip` file.
2. Copy it to your computer.
3. See which playlists are in it. This works offline and creates no files:

   ```bash
   .venv/bin/pipe2tube NewPipeData.zip --list
   ```

4. Try it on one playlist of each kind:

   ```bash
   .venv/bin/pipe2tube NewPipeData.zip --limit 1
   ```

5. In FreeTube, go to **Settings > Data > Import Playlists** and choose
   `freetube-playlists.db`. It contains all the converted playlists. **Export
   your current FreeTube playlists first**, as a backup.
6. If it looks right, run the command again with `--overwrite` instead of
   `--limit 1`, and import the new file.

Your own playlists are converted almost instantly, because everything needed is in
the backup. Saved playlists take longer, because their videos are looked up on
YouTube. For example, a real backup with 130 saved playlists, from 3 to more than
500 videos each, took 25 minutes. Your time will depend on your playlists and your
connection.

If you stop with Ctrl+C, the playlists that are already finished are still written
to the file.

You can also give it the `newpipe.db` file from inside the `.zip`.

| Option | What it does |
|---|---|
| `--list` | only show the playlists in the backup |
| `--type local` | only your own playlists (no internet needed) |
| `--type remote` | only saved playlists |
| `--limit N` | at most N playlists of each kind |
| `--output FILE.db` | choose another name or place for the file |
| `--overwrite` | replace the file if it already exists |

`migration-report.txt`, next to the output file, lists what worked and what
didn't.

Tested with FreeTube 0.26.1 Beta (Flatpak) and a real NewPipe backup.

## Limitations

- YouTube only. SoundCloud, PeerTube and other services are skipped.
- A saved playlist gets the videos it has on YouTube **today**, which may differ
  from when you saved it. Private or deleted playlists fail.
- Private and deleted videos are left out of saved playlists, and counted in the
  report. Your own playlists keep all their videos, because pipe2tube doesn't
  check them on YouTube.
- FreeTube recognises playlists by name. If two have the same name in your
  backup, the second becomes "Music (2)". If FreeTube already has a playlist
  with that name, it adds the videos to it.
- NewPipe doesn't record when you added a video, so FreeTube shows the date of
  the conversion.
- FreeTube may change its playlist format in the future.

## Privacy

Your backup stays on your computer and is never changed. From a `.zip`, only the
playlist database is read, through a temporary copy that is deleted at the end.
Your NewPipe settings are not touched. For saved playlists, pipe2tube contacts
YouTube: yt-dlp fetches the list of videos, and any missing channel names are
looked up separately. Use `--type local` to stay offline.

## Alternative

[playlistcarry](https://github.com/Rezarys/playlistcarry) does a similar job in
the browser, with nothing to install. It lists saved playlists as text instead
of converting their videos.

## Development

```bash
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest
.venv/bin/ruff check .
.venv/bin/ruff format --check .
```

## Licence

MIT. This project is not affiliated with NewPipe, FreeTube or YouTube.
