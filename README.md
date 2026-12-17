# MV Jukebox

Plays music videos from the Kodi library on any Kodi (picked in Home Assistant), following Music Assistant playlists,
in random order, with optional MTV-style bumpers between videos and an MTV-style song caption.
Also plays TV episodes: a random "TV channel" of chosen shows, or a show from a chosen episode. No user interface: it shows up in
Home Assistant as one MQTT device.

## Requirements

**Required**

- **Docker** on a Linux machine on the same network (the jukebox runs as one container; Python 3.13
  and its packages are in the image).
- **Kodi 20 or later** (tested on 22) with music videos in its library, and with Settings > Services >
  Control > *Allow remote control via HTTP* and *Allow remote control from applications on other
  systems* turned on (JSON-RPC on port 8080, notifications on 9090).
- **Music Assistant**, whose playlists choose the songs, and a long-lived access token for it.
- **Home Assistant** with the **MQTT** integration, and the MQTT broker it uses.

**Optional**

- The **Kodi add-on** from `kodi-addon/` on each Kodi: MTV-style song captions, and the Kodi shows up
  as a player in Home Assistant. Without it, a plain Kodi notification shows the song.
- A **second, always-on Kodi** on the same MySQL/MariaDB library, so the library stays readable
  while the playback Kodi is off.
- A **caption font** (`.otf`/`.ttf`) of your own, e.g. Kabel Black for the MTV look.
- **TV shows** in the Kodi library, for the TV page.
- A folder of short **bumper** clips, reachable both by Kodi and by the container.
- A **video scraper** script on another host, run over SSH by the "Run video scraper" button.

| Music videos | TV shows |
|---|---|
| ![The Jukebox page in Home Assistant](docs/images/dashboard-music.png) | ![The TV page in Home Assistant](docs/images/dashboard-tv.png) |

![MTV-style song caption over a music video (mock-up)](docs/images/caption-mock.jpg)

*The song caption, drawn by the jukebox in the font of your choice and slid in by the Kodi add-on
(mock-up over a made-up background).*

Setting it up with an AI agent? Point it at [`SETUP-AGENT.md`](SETUP-AGENT.md): step-by-step setup
that asks you only what it cannot find out itself.

## How it works

1. Reads the Music Assistant playlists (HTTP API, long-lived token).
2. Reads Kodi's music video library (JSON-RPC) and matches every playlist track to a video by artist
   and title. Names are normalized (case, accents, curly quotes, `(Remastered)`, `- 2015 Remaster`,
   `feat. X`, `&`/`and`, a leading "The"), then compared exactly, then fuzzily (rapidfuzz).
3. A **mix** is a group of playlists (see `config.example.yaml`). Starting a mix shuffles its videos and
   plays them in Kodi's video playlist, kept as a small sliding window (10 behind for Previous, 3 ahead).
   When every video has played, it is reshuffled, so a mix never ends.
4. With **TV bumpers** on, a random file from the bumpers folder plays after every 2-4 videos.
   Files longer than 90 s (compilations) play as a random 20-45 s slice.

Kodi only lists folders that are Kodi sources, so the app lists the bumpers folder itself through a
read-only mount and hands Kodi the `smb://` path of the chosen file.

## Home Assistant device "Music Video Jukebox" (MQTT discovery)

| Entity | |
|---|---|
| `select.jukebox_mix` | the mix to play; changing it while playing switches at once |
| `switch.jukebox_bumpers` | TV bumpers on/off (applies from the next item) |
| `button.jukebox_play` / `_pause` / `_stop` / `_next` / `_previous` | transport |
| `button.jukebox_reshuffle` | restart the mix with a new shuffle |
| `button.jukebox_refresh` | re-read Music Assistant and the Kodi library |
| `button.jukebox_scan` | ask Kodi to scan the music videos folder for new videos, then refresh |
| `sensor.jukebox_state` | playing / paused / idle / unavailable |
| `sensor.jukebox_now_playing` | "Artist – Title (Year)", details as attributes |
| `sensor.jukebox_coverage` | % of the selected mix's tracks that have a video; missing songs as attributes |
| `switch.jukebox_song_info` | MTV-style caption (artist, "title", year) over each video for 5 s |
| `select.jukebox_player` | the Kodi to play on (see Players below); what was playing starts again there |

### TV page

| Entity | |
|---|---|
| `text.jukebox_tv_search` | "Find a show": narrows the show list (word starts, accents ignored, typos tolerated); a single hit is opened at once |
| `select.jukebox_tv_show` | the show to browse (every show when the search is empty) |
| `select.jukebox_tv_season` | its seasons (picked for you when there is only one) |
| `select.jukebox_tv_episode` | its episodes, ✓ = watched; picking one plays it, then the following episodes in order |
| `switch.jukebox_tv_in_channel` | puts the browsed show in the TV channel, or takes it out |
| `select.jukebox_tv_remove` | take a show out of the channel |
| `sensor.jukebox_tv_channel_shows` | number of shows in the channel; the list as attributes |
| `button.jukebox_tv_channel` / `_tv_shuffle_show` / `_tv_clear` | play the channel / random episodes of the browsed show / empty the channel |

The **TV channel** plays random episodes of its shows, forever: every show gets the same airtime
whatever its number of episodes, the same show never airs twice in a row, and an episode comes back
only once every other episode of its show has aired. Next, Previous, Pause, Stop and Up next work as
for music; Play and Reshuffle restart whatever played last (mix or channel); picking a mix switches
back to music videos. Shows from another language folder (`.../TVShowsES/...`, `.../TVShowsFR/...`) are listed as
`Title (year) [ES]`, and the tag can be searched ("simpson es"); `tv.main_language` in `config.yaml`
sets the language left untagged. When two files are filed as the same episode, the one whose file
name has the episode's title is kept. The channel is kept in `/data/state.json`; the TV library (same ids on both
Kodis) is re-read with the music videos, and saved to `/data/tv.json` for when no Kodi is reachable.

### Players

Any Kodi with the add-on (below) can be the player. With the add-on setting **Jukebox address**
filled in (the jukebox's `CAPTION_URL`, e.g. `http://192.168.1.20:8199`), the add-on's background
service announces its Kodi to the jukebox when Kodi starts and every minute after (`POST /register`
with the Kodi's name and web server port; the jukebox takes the address from the connection), and
says goodbye when Kodi closes. `select.jukebox_player` lists the configured Kodi (`KODI_HOST`, named
`KODI_NAME`) plus every Kodi that registered; one silent for 3 minutes drops off the list, unless it
is the one selected. Picking another player stops playback on the old one and starts the mix or TV
channel again on the new one. The choice and the list are kept in `/data/state.json` and
`/data/players.json`.

Each Kodi needs Settings > Services > Control > **Allow remote control via HTTP** and **Allow remote
control from applications on other systems** on; the add-on reports it in the select's attributes
(`problem`) when they are off. The add-on setting **Player name** overrides the Kodi device name.
`python kodi-addon/build.py --jukebox http://192.168.1.20:8199` builds a zip with the address
already filled in, so there is nothing to type on a game-pad.

### Pi screen players

A Raspberry Pi with an HDMI screen can be a player too, listed in `select.jukebox_player` with the
Kodis and driven the same way from the same dashboard (mixes, bumpers, Next/Previous, song captions,
TV channel). Its agent is in [`pi-player/`](pi-player/README.md); it registers like the add-on does.

- The jukebox converts each item **live** with ffmpeg to H.264 854x480 (MPEG-TS on port 8199,
  `/stream/<token>.ts`), so a Pi 2, which decodes only H.264, plays H.265 videos. VAAPI on the host's
  Intel GPU when it works, else x264 on the CPU.
- The jukebox reads the files itself: every folder Kodi plays from must be mounted read-only in the
  container and mapped in `pi.path_map` (`config.example.yaml`). An item whose file is not mapped is
  skipped, as when Kodi refuses one.
- `/dev/dri` and the host's `render` group in the stack give ffmpeg the GPU (`docker-compose.yml`).
- The Pi has no library: the library comes from the library Kodi (`KODI_LIBRARY_HOST`), else from the
  saved copy, as when the playback Kodi is off.
- In the engine, a Pi is a `PiClient` (`src/mvjukebox/pi.py`) with the same methods as the Kodi client
  (the `PlaybackClient` interface): it keeps the playlist here and turns the agent's events into
  Kodi's notifications.

### Song info caption (Kodi add-on)

The caption is shown by a small Kodi add-on, `script.mvjukebox.overlay` (in `kodi-addon/`). Without
it, the jukebox shows a plain Kodi notification instead.

**Install**

1. Build the zip: `python kodi-addon/build.py` writes `kodi-addon/script.mvjukebox.overlay-<version>.zip`
   (zips are not kept in git).
2. Copy it somewhere Kodi can browse, e.g. a NAS share.
3. In Kodi: Settings > System > Add-ons > Unknown sources on, then Add-ons > Install from zip file.
   To update, install the newer zip the same way.

**How it works**

About 2 s after each music video starts (`song_info.delay_seconds`), the jukebox runs the add-on with
`Addons.ExecuteAddon` and URL-encoded `key=value` parameters: `artist`, `title`, `year`, `seconds`
(`song_info.show_seconds`, default 5), and, when it drew the caption itself, `image`, `w`, `h`.
The add-on opens a skinned dialog (`resources/skins/Default/720p/mvjukebox-caption.xml`) in the
lower-left corner; Kodi slides it in from the left edge and back out with the dialog's open/close
animations, so it costs almost nothing while the video plays. A key on the remote takes it away at
once, and a new caption replaces one still on screen. `switch.jukebox_song_info` turns it on or off.

**Font.** The MTV captions use **Kabel Black**. Put the font file (`.otf` or `.ttf`) in
`/data/fonts/` (on the host: `/media/containerdata/mv-jukebox/fonts/`). The jukebox then draws each
caption as a transparent PNG (slightly soft, `song_info.blur`) and serves it on port 8199;
`CAPTION_URL` must be the address Kodi uses to reach the jukebox. Without a font file the add-on
writes the text with the skin's fonts.

**Notes from testing on Kodi 22 (Xbox)**

- A plain Python `WindowDialog` is not drawn over a video that is already playing, only once the
  next video starts; a `WindowXMLDialog` is. Controls added to the full-screen video window are
  never drawn.
- A picture saved to `special://temp` and shown from there does not appear. The add-on hands Kodi
  the caption's `http://` URL instead, then removes it from Kodi's texture cache
  (`Textures.RemoveTexture`) so the cache does not grow. Caption file names include a timestamp, so
  Kodi never shows an old cached caption after a jukebox restart.
- To debug, the add-on writes its last step to the home window property `mvjukebox.debug`; read it
  with JSON-RPC `XBMC.GetInfoLabels` and `Window(Home).Property(mvjukebox.debug)`. For tests, the
  extra parameter `label=<text>` adds a yellow label above the caption.

Every 6 h the jukebox asks the library Kodi (the headless Kodi on the Docker server) to scan
`scan_directory` for new music videos, then refreshes; also when the Xbox Kodi finishes a library scan,
and with the Refresh / Scan buttons. While the Xbox Kodi is unreachable the device is unavailable in
Home Assistant; the library still comes from the headless Kodi, or from `/data/library.json`.
The full list of songs without a video is written to `/data/missing/<playlist>.txt`.
To force or block a match, create `/data/overrides.yaml` (format at the top of `src/mvjukebox/matcher.py`).

## Home Assistant dashboard

`docs/homeassistant/` has the two pages shown above, ready to paste: a **Jukebox** page (music
videos) and a **TV** page. The jukebox must be running first, so its entities (`*.jukebox_*`) exist.

1. **Script for the Quick start buttons.** Settings > Automations & scenes > Scripts > **Add script**
   > Create new script, then ⋮ > **Edit in YAML**, paste
   [`script-jukebox-play-mix.yaml`](docs/homeassistant/script-jukebox-play-mix.yaml) and save. Check
   that its entity ID is `script.jukebox_play_mix` (⋮ > Settings).
2. **Dashboard.** Settings > Dashboards > **Add dashboard** > New dashboard from scratch, name it
   e.g. "Jukebox". Open it, then ✏️ (edit) > ⋮ > **Raw configuration editor**, replace everything
   with [`dashboard.yaml`](docs/homeassistant/dashboard.yaml) and save.
3. **Your mixes.** The Quick start buttons use the mix names of `config.example.yaml` ("80s", "90s",
   "Rock"...) and the default Kodi mixes ("Kodi: New videos"...). Edit their `label` and `mix` to
   match the names in `select.jukebox_mix`, or delete the ones you do not need.

The cards are all built in (sections view, tile, markdown, shortcut, picture-entity): nothing to
install. If you renamed the jukebox entities in Home Assistant, search and replace `jukebox_` in both files.

## Settings (environment variables)

| Variable | Default | |
|---|---|---|
| `MA_URL` | | e.g. `https://music.example.net` |
| `MA_TOKEN` | | Music Assistant > Settings > Profile > Long-lived access tokens |
| `KODI_HOST` / `KODI_PORT` / `KODI_WS_PORT` | / 8080 / 9090 | the Kodi that plays the videos (always in the Player list) |
| `KODI_NAME` | `Kodi` | its name in the Player list |
| `KODI_USER` / `KODI_PASS` | empty | only if Kodi's web server needs a login |
| `MQTT_HOST` / `MQTT_PORT` / `MQTT_USER` / `MQTT_PASS` | / 1883 | |
| `MQTT_PREFIX` | `mvjukebox` | |
| `LOG_LEVEL` | `INFO` | `DEBUG` also logs every fuzzy match |
| `STREAM_URL` | `CAPTION_URL` | how Pi players reach the jukebox for streams |

Mixes, bumper timing and matching thresholds are in `/data/config.yaml` (copy `config.example.yaml`).

## Deploy (Portainer stack on the jukebox host)

```sh
# on 192.168.1.20, from a copy of this folder in /home/mediauser/mv-jukebox
docker build -t mv-jukebox:latest .
mkdir -p /media/containerdata/mv-jukebox
cp config.example.yaml /media/containerdata/mv-jukebox/config.yaml
```

In Portainer: Stacks > Add stack > `mv-jukebox`, paste `docker-compose.yml`, and add the environment
variables `MA_TOKEN`, `MQTT_USER`, `MQTT_PASS`. To update later: rebuild the image, then
"Update the stack" with "Re-pull image" off.

Check the matching without starting the service:

```sh
docker run --rm --env-file .env -v /media/containerdata/mv-jukebox:/data mv-jukebox:latest mv-jukebox --report --missing 20
```

## Development

```sh
python -m venv .venv && .venv/Scripts/pip install -e ".[dev]" && .venv/Scripts/pytest
```

## Kodi mixes

Besides the Music Assistant mixes, the jukebox builds **Kodi mixes** from Kodi's own metadata, so
videos that are in no playlist can be explored: new videos, recently played, most played, never
played, and one per decade (video year). They are listed after the other mixes as `Kodi: ...` and are
recomputed at every library refresh (every 6 h, or with the Refresh / Scan buttons). Define your own
under `kodi_mixes` in `config.yaml` (see `config.example.yaml`).

