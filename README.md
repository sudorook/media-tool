<!--
SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>

SPDX-License-Identifier: GPL-3.0-or-later
-->

# Media Tool

Media Tool renames movie and TV files for Kodi and Jellyfin, organizes them into
library folders, removes release and encoder metadata from containers, and
embeds companion subtitles.

The package provides four workflows:

- `prepare`: rename, strip metadata, and embed subtitles in one run.
- `rename`: rename files and organize library folders.
- `strip`: remove metadata from one media or JPEG file.
- `subtitles`: embed companion subtitles into one video file.

## Requirements

- Python 3.10 or later.
- FFmpeg, including `ffprobe`, on `PATH`. These programs are used for movie
  version labels, metadata stripping, and subtitle embedding.
- ImageMagick on `PATH` for JPEG metadata stripping.

The Python package installs `charset-normalizer` and `pycountry` as its
dependencies.

## Installation

### Python virtual environment

From a source checkout:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
media-tool --help
```

The installation creates `media-tool` in the virtual environment's `bin`
directory.

If you use `pipx`, you can install the checkout with:

```bash
pipx install .
```

### Nix

Build the package and run the result directly:

```bash
nix-build
./result/bin/media-tool --help
```

To enter a development shell with the dependencies and the lint, type
check, and YAML tools available:

```bash
nix-shell
media-tool --help
python -m unittest discover -s tests -p 'test_*.py'
```

In that shell `media-tool` runs the working tree in `src/` rather than a
built package, so edits take effect without rebuilding. Use `nix-build`
and `./result/bin/media-tool` to exercise the packaged version.

## Quick start

Run a command from the library you want to process, or pass a target path:

```bash
media-tool prepare --type movie /path/to/movies
media-tool prepare --type tvshow --lookup /path/to/tv
media-tool rename --type tv /path/to/show
```

`rename` and `prepare` use the current directory when no target is supplied.
Directory targets are scanned recursively. Hidden files, symlinks, and common
extras directories such as `Extras`, `Featurettes`, `Samples`, and `Trailers`
are skipped.

When the rename plan contains changes, both commands print it and wait for
confirmation. Enter `y` or `yes` to continue. Any other answer cancels without
changing files.

### Media types

- `movie`: organizes each movie into a folder named from its title and year,
  then adds a version label based on the film edition, resolution, and audio
  channels.
- `tv`: renames episode files in place. Existing directory names are left alone.
- `tvshow`: organizes episodes into show and season directories.

Movie version labels require `ffprobe`. Online lookup is optional; without
`--lookup`, titles are normalized from the existing filenames.

## Commands

Run `media-tool <command> --help` for the complete option list.

### prepare

```bash
media-tool prepare --type {movie,tv,tvshow} [options] [target]
```

`prepare` performs the rename stage first, then strips metadata and embeds
subtitles for each primary video. If the planned rename is declined, no later
stage runs.

The `--type` option selects the organization rules described above. The
remaining options are:

- `--lookup`: correct titles using an online metadata provider.
- `--provider {tmdb,tvdb}`: choose the provider. It defaults to TMDB for movies
  and TVDB for TV. This option requires `--lookup`, and TVDB does not support
  movies.
- `--web-fallback`: try public provider pages when the API is unavailable. This
  option requires `--lookup`.
- `-c`, `--container {m4v,mkv,mp4}`: choose the container for the subtitle
  remux. The default is the video's current container, with the exceptions
  described under `subtitles` below.
- `-f`, `--force`: replace all existing subtitle streams. For H.264 video this
  also removes SEI units, such as encoder settings. Other video codecs are
  copied unchanged.
- `-n`, `--nodefault`: do not mark any subtitle stream as default.
- `-l`, `--language LANGUAGE`: default language for untagged subtitles. The
  default is `eng`.
- `-k`, `--keep`, `--backup`: retain the run-level backup after success.
- `--names {literal,portable}`: filename style. See
  [Portable names](#portable-names).
- `--debug`: enable debug logging and preserve failed outputs.

Supported input containers are `.avi`, `.m4v`, `.mkv`, and `.mp4`. Matching
audio and subtitle companion files are moved with their video.

### rename

```bash
media-tool rename --type {movie,tv,tvshow} [options] [target]
```

`rename` changes filenames and library directories only. It does not strip
metadata or embed subtitles. It accepts the same `--type`, `--lookup`,
`--provider`, `--web-fallback`, `--names`, and `--debug` options as
`prepare`.

Companion audio and subtitle files that share the video's base name are renamed
with it.

`rename` recognizes more containers than `prepare` does, because it only
changes names: `.avi`, `.flv`, `.m2ts`, `.m4v`, `.mkv`, `.mov`, `.mp4`,
`.mpeg`, `.mpg`, `.ts`, `.webm`, and `.wmv`. The metadata and subtitle
stages are limited to the four listed under `prepare`.

### strip

```bash
media-tool strip [-k] [--debug] input
```

`strip` rebuilds a file in place to remove container tags, track titles, and
release or encoder metadata. Media streams are copied rather than re-encoded. It
accepts the container formats handled by the metadata planner, including AVI,
Matroska, MP4, M4V, MOV, and WebM, plus JPEG files with `.jpg` or `.jpeg`
extensions.

The rebuilt file carries no creation date and does not name the FFmpeg version
that wrote it. Matroska files keep a bare `Lavf` as their encoder and muxing
application, which FFmpeg always writes and which the format requires.
Embedding subtitles leaves the same.

This command changes the input immediately. Use `-k`, `--keep`, or `--backup` to
retain the original after success, as a file named
`<filename>_YYYYMMDD-HHMMSS.bak` beside it. This differs from `prepare` and
`subtitles`, which retain a `backup_YYYYMMDD-HHMMSS` directory.

### subtitles

```bash
media-tool subtitles [-c {m4v,mkv,mp4}] [-f] [-n] [-l LANGUAGE]
                     [--backup] [--debug] video
```

`subtitles` finds external subtitles beside the video and in sibling `Subs` or
`Subtitles` directories. It copies the video and audio streams into a new
container while adding the subtitle tracks.

When there are subtitles to embed, the command prints the input, output, and
matched subtitle files, then changes the file without asking for confirmation.
Use `--backup` to retain the original video and subtitle files after success.

- `-c`, `--container`: choose the output container. The default is the input
  container, except that AVI video is written as MKV and image subtitles such as
  PGS or VobSub force MKV output.
- `-f`, `--force`: replace all existing subtitle streams. If no external
  subtitles are found, this removes the current subtitle tracks. For H.264
  video this also removes SEI units, such as encoder settings. Other video
  codecs are copied unchanged.
- `-n`, `--nodefault`: do not mark any subtitle stream as default.
- `-l`, `--language`: default language for untagged subtitles. The default is
  `eng`.
- `--backup`: retain the original video and subtitles after success.
- `--debug`: enable debug logging and preserve failed outputs.

Supported input containers are `.avi`, `.m4v`, `.mkv`, and `.mp4`. If changing
the container would overwrite an existing file, the command stops with an error.

## Online lookup

Pass `--lookup` to `rename` or `prepare` to fetch canonical titles, years, and
provider identifiers. Without `--lookup`, no provider request is made.

TMDB credentials can use either a read access token or an API key:

- `TMDB_READ_ACCESS_TOKEN` or `TMDB_READ_ACCESS_TOKEN_FILE`
- `TMDB_API_KEY` or `TMDB_API_KEY_FILE`

TVDB uses an API key and an optional PIN:

- `TVDB_API_KEY` or `TVDB_API_KEY_FILE`
- `TVDB_PIN` or `TVDB_PIN_FILE`

The `_FILE` variables point to files containing the value. For each credential,
Media Tool checks the environment variable first, then the matching `_FILE`
path, then a default file under `$XDG_CONFIG_HOME/media-tool`. The fallback
directory is `~/.config/media-tool` when `XDG_CONFIG_HOME` is unset. The default
credential files are:

- `tmdb-read-access-token`
- `tmdb-api-key`
- `tvdb-api-key`
- `tvdb-pin`

The values are plain text and surrounding whitespace is ignored. Create the
directory before placing a credential file:

```bash
mkdir -p "${XDG_CONFIG_HOME:-$HOME/.config}/media-tool"
```

Put only the credential value in the file, with no variable name or quotes.

If a lookup returns more than one possible match, select one by number at the
prompt. Entering an empty answer cancels the lookup.

`--web-fallback` can be used when API credentials are unavailable or the API
lookup fails. It still uses the network and is only tried when `--lookup` is
enabled.

TVDB TV lookups prefer English series and episode titles. When TVDB has no
English translation, Media Tool uses the provider's original-language metadata
instead. Search-result labels are not translated.

### Episodes without SxxEyy

Episodes downloaded from a broadcaster's or channel's own site often carry no
episode number, only the series and episode titles:

```text
EXAMPLE SERIES - Example Episode [1234567890].mp4
Example Episode ｜ Example Channel Show [ExAmPlE0001].mkv
```

In TV modes the trailing site id is dropped and both titles are kept, joined
with ` - `. With `--lookup` and TVDB, Media Tool reads the name as series and
episode at each ` - `, in both orders, because sites put the series on either
side. It then looks for a TVDB series with a closely matching name and compares
the episode title with every episode of that series, across all seasons:

```text
Example Series (1983) S2024E09 - Example Episode.mp4
Example Channel Show (2023) S01E30 - Example Episode.mkv
```

Both comparisons ignore case, accents and punctuation, and tolerate small
differences, so `Example Quest Two` finds `Example Quest: Two`. One
clear match is used directly. When several episodes match about as well, or the
best match is only close, they are listed and you pick one by number. An empty
answer leaves that file as it is.

A file with no matching episode is left under its original name with a warning,
and the other files are still renamed. Matching by title needs TVDB. With
`--provider tmdb` or the web fallback alone, such files are skipped.

## Portable names

By default the literal title is used, because that is the correct name:
`Avengers: Endgame (2019).mkv` is what the film is called, and ext4, APFS
and ZFS all store it.

Windows refuses `:`, `*`, `?`, `"`, `<`, `>` and `|` anywhere in a path,
silently drops trailing dots and spaces, and reserves device names such
as `CON` and `NUL`. The same restriction applies when reading a library
over SMB, because it belongs to the Windows client rather than to the
server's filesystem.

`--names portable` rewrites the names this tool chooses so those
consumers can open them:

```text
Avengers: Endgame (2019).mkv  ->  Avengers - Endgame (2019).mkv
Who? What? (2020).mkv         ->  Who What (2020).mkv
con.mkv                       ->  con_.mkv
```

`--names literal` keeps them as they are. The default is `portable` on
Windows and `literal` everywhere else, so pass the flag explicitly when
the machine running Media Tool is not the machine reading the library --
for example when writing to a share that Windows clients browse.

The directory passed on the command line is never rewritten, only the
names Media Tool generates beneath it.

## Output names

Movies are placed in their own directories, and each video gets a version label:

```text
Movie (2020)/
  Movie (2020) - 1080p 5.1ch.mkv

Movie (2020) [tmdbid-90011]/
  Movie (2020) [tmdbid-90011] - 1080p 5.1ch.mkv
```

Online lookup adds the provider identifier. Existing provider identifiers in
movie and show directory names are preserved when working offline.

`tvshow` output uses a show directory and season subdirectories. `tv` renames
episode files without moving them:

```text
Show (2020) [tvdbid-123]/
  Season 01/
    Show (2020) S01E02 - Episode Title.mkv
```

That example assumes `--lookup`: the year, the provider identifier, and the
episode title all come from a provider. Offline, the same file becomes
`Show/Season 01/Show S01E02.mkv`.

Season directories follow Jellyfin's documented form: `Season` and the season
number padded to two digits, so specials go in `Season 00` and the first
season in `Season 01`. Seasons numbered by year keep the year, as in
`Season 2026`. Existing season directories in other spellings, such as
`Season 1`, `S01` or `Specials`, are still read for their season number, and
their episodes are moved into the padded directory.

The movie version label includes the video resolution and, when a default audio
stream is available, its channel layout. A trailing `+` means at least one other
audio stream has a different channel layout:

```text
Movie (2020) [tmdbid-90011] - 1080p 5.1ch+.mkv
```

The `+` is based on channel layouts, not languages. Several audio tracks with
the same layout do not add it, and the label does not list every track.

### Film editions

When a movie filename names an edition of the film, it leads the version label.
Jellyfin reads the text after ` - ` as the version name, so two cuts of one film
become separate versions of one movie instead of colliding on the same name:

```text
Movie (2020)/
  Movie (2020) - Director's Cut 1080p 5.1ch.mkv
  Movie (2020) - Theatrical Cut 1080p 5.1ch.mkv
  Movie (2020) - 1080p 5.1ch.mkv
```

Recognized editions are Director's Cut (also `DC`), Extended, Theatrical Cut,
Uncut, Unrated, Special Edition, Remastered, Criterion, and BFI. Each is written
in one canonical spelling, so `DC` and `Directors.Cut` produce the same name.

Only the film's own release counts. Details describing the upload rather than
the film -- `REPACK`, `PROPER`, `REMUX`, `UPSCALE`, `LIMITED`, and release group
names -- are stripped and never appear in a filename.

Editions apply to movies only; an episode has no edition. An edition word is
only read after the year, so a film titled `Extended Family` keeps its title.
Renaming is idempotent: a file already carrying an edition label reads back
unchanged rather than gaining a second one.

## Subtitle names

Companion subtitles normally share the video's base name:

```text
Movie (2020) - 1080p 5.1ch.mkv
Movie (2020) - 1080p 5.1ch.en.srt
Movie (2020) - 1080p 5.1ch.en.forced.srt
```

The language and flags after the base name are parsed when possible. Subtitle
files in a sibling `Subs` or `Subtitles` directory may either share the base
name or contain only language and flag information.

Supported subtitle files are `.ass`, `.smi`, `.srt`, `.ssa`, `.sub`, `.sup`, and
`.vtt`. VobSub subtitles use a matching `.idx` and `.sub` pair with the same
base name. A standalone `.idx` file is ignored.

## Backups and failures

`prepare` snapshots its inputs before stripping and embedding. On failure it
restores the snapshots and reverses completed renames. On success it removes the
run backup unless `-k` is supplied. Retained backups are named
`backup_YYYYMMDD-HHMMSS`.

`strip` and `subtitles` replace files directly but keep temporary backups while
working. Their backup options retain those files after success. If replacement
fails after an original has been moved aside, the backup is kept for recovery.

After each video remux, the packet counts of the output's video and audio
streams are compared with the original's. If they differ, the original is kept
and the command reports an error. JPEG files have no packets to count, so this
check does not apply to them.

Add `--debug` to a command to collect a log and keep failed outputs. Debug
records are buffered and only written when the run fails: a successful
`--debug` run leaves nothing behind. On failure a `debug_YYYYMMDD-HHMMSS`
directory is created near the input or target, holding `debug.log` and any
preserved outputs. Debug records are also printed to standard error as the run
proceeds.

`--debug` may be given either to the subcommand or before it, so both of these
are equivalent:

```bash
media-tool strip --debug input.mkv
media-tool --debug strip input.mkv
```

In the second form it must come first, before the subcommand name.

## Entry points

`media-tool` is the only installed command, and every workflow is one of
its subcommands:

```text
media-tool prepare
media-tool rename
media-tool strip
media-tool subtitles
media-tool version
```

`media-tool version`, or `media-tool --version`, prints which build is
running. A release prints its number, such as `0.7.2`. A build from a later
commit names that commit, such as `0.7.3.dev4+gd13c6a5`, or `0.7.2+gd13c6a5`
from `nix-build`. Run from a git checkout, it describes the checkout and adds
`.dirty` when there are uncommitted changes.

Earlier versions also installed `vidname-cleanup`, `strip-metadata`, and
`add-subtitles` as standalone commands. They have been removed; use the
corresponding `media-tool` subcommand instead.

## Development

`nix-shell` provides Python with the runtime dependencies, FFmpeg,
ImageMagick, Ruff, Pyright, Yamllint, and Actionlint. In that shell
`media-tool` runs the working tree, and `src/` comes first on
`PYTHONPATH`, so the suite exercises your edits rather than an installed
copy.

Run the tests, the linter, and the type checker:

```bash
python -m unittest discover -s tests -p 'test_*.py'
ruff check src tests
pyright src tests
```

Check the CI definitions too:

```bash
yamllint .github .forgejo .yamllint.yaml
actionlint .github/workflows/*.yml
```

`actionlint` validates the GitHub Actions schema, so it is pointed at
`.github` only. The Forgejo workflow uses a self-hosted runner label and
full-URL `uses` values, which are Forgejo extensions it would reject.

A single module, class, or test:

```bash
python -m unittest tests.test_staging
python -m unittest tests.test_staging.ClaimSuffixedPathTests
```

`nix-build` runs the same suite in its check phase, and CI runs the same
three commands, so none of them can drift apart. Both tools read their
settings from `pyproject.toml`.

There are two equivalent pipelines: `.forgejo/workflows/ci.yml` and
`.github/workflows/ci.yml`. Both cover Python 3.10 through 3.13 on Linux,
because `requires-python` allows 3.10 and only the matrix verifies that,
and both run the linter, the type checker, and `nix-build`.

The GitHub workflow additionally runs macOS once, which is what exercises
its case-insensitive filesystem, and Windows without FFmpeg and without
blocking the build, which still catches POSIX-only assumptions while
matching its best-effort status. The Forgejo workflow has no equivalent:
a Docker runner cannot provide those platforms, so that coverage needs a
macOS or Windows runner registered against the instance.

Tests that need FFmpeg or ImageMagick skip themselves when the binary is
absent, so a green run on a machine without them is not a full run; the
skip count is reported.

### Versions and releases

The version comes from git tags through `setuptools-scm`. A build of a tagged
commit is that release, such as `0.7.2`, and a build past it names the distance
and the commit, such as `0.7.3.dev4+gd13c6a5`. The build writes it to
`src/media_tool/_version.py`, which is not tracked.

`nix-build` has no `.git` to read tags from, so `package.nix` passes the
version in: its `release` value, plus the commit when built from a checkout,
such as `0.7.2+gd13c6a5`.

To release, set `release` in `package.nix`, commit, and tag the commit:

```bash
git tag v0.7.3
```

### Platform support

Linux and macOS are supported. Windows is best effort: the code avoids
POSIX-only assumptions and `--names portable` exists for it, but it is not
covered by automated runs. Tests that depend on POSIX file permissions skip
themselves elsewhere.

Windows locks the directory a program is running in, so a run that would
rename that directory, or one above it, stops before the prompt and says
so. Run from outside and pass the directory as the target instead:

```
cd D:\Library
media-tool prepare --type tvshow "Show"
```

Note that `--names` defaults to the platform Media Tool runs on, not the
platform that reads the library. Pass it explicitly when those differ --
writing to a share that Windows clients browse, for instance.

## License

This project is licensed under the GNU General Public License, version 3 or
later. See [LICENSES/GPL-3.0-or-later.txt](LICENSES/GPL-3.0-or-later.txt) for
the full license text.

This program is distributed in the hope that it will be useful, but WITHOUT ANY
WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
PARTICULAR PURPOSE.
