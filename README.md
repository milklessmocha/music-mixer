# music-mixer

Telegram bot that turns a list of tracks into one DJ-style mix. Built to run on a Raspberry Pi 5.

## Deploy on the Pi

On a Raspberry Pi with 64-bit Raspberry Pi OS:

```bash
git clone https://github.com/milklessmocha/music-mixer.git
cd music-mixer
cp .env.example .env
nano .env
./deploy/install.sh
```

In `.env`, set `BOT_TOKEN` (from @BotFather) and `OWNER_ID` (your id, from @userinfobot). `./deploy/install.sh` installs Docker if it is missing, starts the bot in Docker, and sets up a timer that pulls `main` and rebuilds within 5 minutes of every push. Running it again is safe.

| What | Command on the Pi |
| --- | --- |
| Bot logs | `docker compose logs -f` (inside the repo) |
| Deploy history | `journalctl -u music-mixer-deploy` |
| Deploy now | `./deploy/deploy.sh --force` |
| Stop auto-deploy | `sudo systemctl disable --now music-mixer-deploy.timer` |
| Stop the bot | `docker compose down` |

A deploy that would overwrite changes made by hand on the Pi refuses and shows up as failed in the deploy history.

### YouTube blocks ("Sign in to confirm you're not a bot")

YouTube flags some IP addresses and then refuses downloads from them. Three things guard against it:

- Deno in the image, the JavaScript runtime yt-dlp needs to talk to YouTube like a normal client.
- A second container, `pot-provider` (bgutil), that makes the "proof of origin" tokens YouTube checks; yt-dlp asks it when YouTube wants one.
- yt-dlp reinstalled once a day by the deploy timer, since YouTube changes often and yt-dlp fixes follow within days.

If it still happens, add a cookies file from a logged-in YouTube session:

1. Use a spare Google account, not your main one: YouTube can lock accounts used this way.
2. On any computer, open a private/incognito window, log in to YouTube with it, then go to `https://www.youtube.com/robots.txt` in the same tab.
3. Export the cookies for youtube.com in Netscape format, e.g. with the "Get cookies.txt LOCALLY" browser extension, then close the private window (logging out would invalidate them).
4. Copy the file to the Pi: `scp cookies.txt <user>@<pi>:~/music-mixer/cookies/youtube.txt`

The bot picks it up on the next link, no restart needed. The file is a login, so keep it private: `cookies/` is git-ignored. If the error comes back weeks later, repeat with fresh cookies.

## Setup by hand

Copy `.env.example` to `.env` next to `docker-compose.yml` and fill it in:

```
BOT_TOKEN=123456789:AAH...
OWNER_ID=11111111
```

`OWNER_ID` is required: it's your Telegram id, and you add everyone else from Telegram (see Users). The bot downloads any link it is sent, so it ignores anyone who isn't added.

Run it (restarts on crash and on boot):

```bash
docker compose up -d --build
docker compose logs -f
```

Update yt-dlp when links stop working: `docker compose build --no-cache && docker compose up -d`.

Local run without Docker (needs ffmpeg):

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
mkdir -p data && set -a && source .env && set +a && USERS_DB=data/users.db .venv/bin/python bot.py
```

## Users

The owner (`OWNER_ID`) is always an admin and can't be removed. Everyone else is stored in `/data/users.db` (SQLite, in the `users` Docker volume) with a role:

- **user**: can use `/mix`, `/download`, `/suggest`, `/analyze`.
- **admin**: the same, plus managing users.

Admin commands, in a chat with the bot:

| Command | What it does |
| --- | --- |
| `/adduser 123456789` | Adds that Telegram id as a user. `/adduser 123456789 admin` adds an admin; on an existing user it changes the role. |
| `/adduser` | Shows Telegram's "Choose people to add" button: pick up to 10 people from your chats and they're added as users, no ids needed. |
| `/removeuser 123456789` | Removes them and drops their open session. |
| `/users` | Lists everyone with role, who added them and when. |

The bot sets its own "/" command menu on start, which replaces any list set in @BotFather: everyone sees the normal commands, and admins also see the three admin ones in their own chat. Making someone admin or removing them updates their menu right away. Someone who hasn't opened the bot yet gets their admin menu when they first send `/start`.

New users get a "you now have access" message if they have opened the bot before; Telegram doesn't let bots message anyone who hasn't, so the reply tells you to ask them to open it and send `/start`. Changes apply on the next message, no restart needed.

On the first start with an empty database, ids still in an old `ALLOWED_USERS` line are added as users, so moving from the env var keeps everyone's access. After that `ALLOWED_USERS` is ignored and can be deleted from `.env`.

The volume survives rebuilds and deploys; only `docker compose down -v` deletes it. To back up the users, run `docker cp music-mixer:/data/users.db .` inside the repo on the Pi.

## Usage

1. `/mix` starts a session.
2. Send an audio file or a link (6 s to 10 min).
3. Send the part to use: `beginning - end` or `beginning - end - fade`.
   - Times are `mm:ss` (`1:2` and `01:02` are the same). `start` and `end` mean the track edges.
   - `fade` is how long this track overlaps the next one (or fades out, if last). At least `00:03`, and it must fit twice into the part.
   - Without a fade: 5% of the shorter of this part and the next one, rounded to whole seconds, at least 3 s.
4. Repeat 2 and 3, then `/done`.
5. Send a name for the mix, without extension.
6. Tick the formats you want (mp3, m4a, ogg, flac, wav, or All extensions) and tap Submit. mp3 and m4a arrive as playable audio, the rest as files.

`/cancel` drops the session at any step.

`/download` does the same for a single whole track: send a link, a name, then pick formats. The result is identical to `/mix` with that link, `start - end` and `/done`.

`/suggest` takes two tracks (files or links) and replies with the 5 best ways to mix them, each written as `/mix` input, e.g. `Track 1: start - 03:12 - 00:30 | Track 2: start - end`. Tap a number to mix that one (name, then formats), or copy the lines into `/mix` yourself.

`/analyze` takes 2 to 8 tracks, then `/done`. It lists each track's length, BPM, Camelot key and whether it has a quiet intro or outro, then tries every order and shows the one where neighbours fit best (keys 40, tempo 40, quiet outro into quiet intro 20), with a score per pair. Use `/suggest` on a pair from that order for exact mix points.

The mix and all downloaded files are deleted once the mix is sent.

## Song info (`meta.py`)

The audio comes from the link or file you send. What song it is gets looked up separately, so a YouTube video, which usually carries only a title and a channel name, still ends up with artist, album, year, genre and cover.

- What the link says is the starting point: yt-dlp's `track`/`artists` when the site has them (SoundCloud, YouTube Music), otherwise the title split at " - " with "(Official Video)" and similar removed, and the channel as the artist when the title has none. For a sent file: its title and performer tags, else its file name.
- MusicBrainz, Deezer and a SoundCloud search are asked at the same time. A result counts only on a strict match: its title and one of its artists appear in what the link says, its length is within 3 s (2% for tracks over 2:30) of the downloaded audio, and a remix, live or other version only matches a link that says so too. A tribute cover with the same title, the album version of a video edit, or a remix of the right length are all rejected.
- Matching results are merged per field: title, artist, year and genre from MusicBrainz first (year is the original release, not a reissue), then Deezer, then SoundCloud. Album from MusicBrainz, then Deezer. Cover from Deezer, then SoundCloud, then the link's thumbnail. If nothing matches, the link's own title, channel and thumbnail are used and the reply says so.
- A source that is down or slow (MusicBrainz often answers "busy" and is retried) adds nothing and never stops the flow. A lookup takes a few seconds per track.

Where it shows up:

- The reply to every track, e.g. `Got it: Daft Punk - Around the World (Homework, 1996, electronic / house / electro house), length 07:09. Info from MusicBrainz.`
- `/analyze` and `/suggest` name the tracks.
- `/download` offers `Artist - Title` as the file name with one tap.
- File tags: one track (e.g. `/download`) gets its title, artist, album, year, genre and cover. A mix of several tracks gets its name as title, the artists, and the tracklist in the comment. Covers are embedded in mp3, m4a and flac; ogg and wav get text tags only.
- Telegram's player shows the artist and the cover for mp3 and m4a.

Lookups send the artist and title (never the audio) to musicbrainz.org, api.deezer.com and SoundCloud. Deezer's catalog differs by country, so what it finds depends on where the bot runs.

## How a transition works (`mixer.py`)

- Tempo and a beat grid are measured on 15 s of each track around the transition: the outgoing track at `end - fade`, the incoming one at `beginning + fade`.
- During the overlap both tracks follow one beat grid whose tempo ramps from the outgoing BPM to the incoming BPM (time-stretch with pitch kept). Outside overlaps every track plays at its own tempo, so the overlap lasts exactly `fade` only when both BPMs are equal.
- The overlap starts on an outgoing beat, and the incoming track starts on its first beat.
- During the overlap, mids/highs crossfade with an equal-power curve while the bass (below 200 Hz) swaps over one beat at the midpoint, so two kick drums never play at once.

Tuning knobs are at the top of `mixer.py`.

## How suggestions are picked (`suggest.py`)

No trained model, only measurements, so it runs on the Pi in seconds:

- Beat grid and bars (the downbeat is the beat where the low end hits hardest), phrases every 8 bars lined up with the biggest section change.
- Section changes from a self-similarity matrix of per-bar chroma and timbre.
- Key from chroma against the Krumhansl profiles, shown as a Camelot code (8A, 9B, ...).
- Every phrase start in track 1 × every phrase start in track 2 × fades of 8, 16 and 32 bars is scored: section changes at both cut points (30), leaving in a quieter part and entering on a quieter intro before a louder part (25), compatible keys (25), close tempos (15), keeping most of both songs (5).

## Limits

- Telegram bots can only download files up to 20 MB (send a link for larger ones) and upload up to 50 MB. A format over 50 MB is skipped and reported: about 35 min for mp3/m4a/ogg, 10 min for flac, 5 min for wav.
- Beats are aligned, bars and phrases are not (no downbeat detection).
- Tempo is assumed steady within the 15 s measuring window.
- One mix renders at a time; sessions live in memory and are lost on restart.

## Test

```bash
.venv/bin/python test_mixer.py
```
