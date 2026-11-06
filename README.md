# Media Tool

Tool for taking media files, cleaning up the file and stream names, and renaming
them based on their TVDB/TMDB metadata. It also embeds subtitles when present.

## Usage

```txt
usage: media-tool [-h] {prepare,rename,strip,subtitles}

Prepare media or run one normalization, stripping, or subtitle workflow.

positional arguments:
  {prepare,rename,strip,subtitles}
                        workflow to run

options:
  -h, --help            show this help message and exit
```

```txt
usage: media-tool prepare [-h] --type {movie,tv,tvshow} [--lookup] [--provider {tmdb,tvdb}] [--web-fallback] [-k] [--debug] [-c {m4v,mkv,mp4}] [-f] [-n] [-l LANGUAGE] [target]

Rename media, strip metadata, and embed companion subtitles.

positional arguments:
  target                directory tree or video to prepare; defaults to the current directory

options:
  -h, --help            show this help message and exit
  --type {movie,tv,tvshow}
                        media type; movie organizes movies into folders, tv renames in place, and tvshow organizes episodes into show/season folders
  --lookup              correct titles using an online metadata provider
  --provider {tmdb,tvdb}
                        metadata provider; defaults to tmdb for movies and tvdb for tv/tvshow; requires --lookup
  --web-fallback        try static public provider pages when the API is unavailable
  -k, --keep, --backup  retain a run-level backup after a successful prepare
  --debug               enable debug logging and preserve failed outputs
  -c, --container {m4v,mkv,mp4}
                        subtitle output container; defaults to the input container
  -f, --force           replace all existing subtitle streams
  -n, --nodefault       do not mark any subtitle stream as default
  -l, --language LANGUAGE
                        default subtitle language (default: eng)
```

```txt
usage: media-tool rename [-h] --type {movie,tv,tvshow} [--lookup] [--provider {tmdb,tvdb}] [--web-fallback] [--debug] [target]

Normalize media filenames in the current directory tree.

positional arguments:
  target                directory tree or video to process; defaults to the current directory

options:
  -h, --help            show this help message and exit
  --type {movie,tv,tvshow}
                        media type; movie organizes movies into folders, tv renames in place, and tvshow organizes episodes into show/season folders
  --lookup              correct titles using an online metadata provider
  --provider {tmdb,tvdb}
                        metadata provider; defaults to tmdb for movies and tvdb for tv/tvshow; requires --lookup
  --web-fallback        try static public provider pages when the API is unavailable
  --debug               enable debug logging
```

```txt
usage: media-tool strip [-h] [-k] [--debug] input

Remove metadata while preserving media streams.

positional arguments:
  input                 media or image file to strip

options:
  -h, --help            show this help message and exit
  -k, --keep, --backup  retain the original file as a timestamped backup
  --debug               enable debug logging and preserve failed outputs
```

```txt
usage: media-tool subtitles [-h] [-c {m4v,mkv,mp4}] [-f] [-n] [-l LANGUAGE] [--backup] [--debug] video

Embed companion subtitles into a video file.

positional arguments:
  video                 video file to remux

options:
  -h, --help            show this help message and exit
  -c, --container {m4v,mkv,mp4}
                        output container; defaults to the input container
  -f, --force           replace all existing subtitle streams
  -n, --nodefault       do not mark any subtitle stream as default
  -l, --language LANGUAGE
                        default subtitle language (default: eng)
  --backup              retain the original video and subtitles as a backup
  --debug               enable debug logging and preserve failed outputs
```

## Entry points

The package installs four console commands:

- `media-tool`: unified dispatcher for the `prepare`, `rename`, `strip`, and
  `subtitles` subcommands.
- `vidname-cleanup`: normalize filenames in place.
- `strip-metadata`: remove metadata while preserving media streams.
- `add-subtitles`: embed companion subtitle files into a video.

## License

This project is licensed under the GNU General Public License, version 3 or
later. See [LICENSES/GPL-3.0-or-later.txt](LICENSES/GPL-3.0-or-later.txt) for
the full license text.

This program is distributed in the hope that it will be useful, but WITHOUT
ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
FOR A PARTICULAR PURPOSE.
