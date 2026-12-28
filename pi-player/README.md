# MV Jukebox Pi player

A Raspberry Pi with an HDMI screen becomes a jukebox player: it shows up in `select.jukebox_player`
next to the Kodis, and everything works the same way (mixes, bumpers, Next/Previous, song captions,
the TV channel), controlled from Home Assistant. The screen needs no touch.

Built for a **Raspberry Pi 2** and a **1920x462 bar screen**:

| | |
|---|---|
| left 820x462 | the video (16:9 at full height) |
| right 1100x462 | info panel: what plays, up next, a strip of PC vitals and the clock |
| nothing playing | the panel takes the whole width: clock, PC CPU/RAM/network, disks, top processes |
| Music Assistant playing on the Pi | cover, title, artist, album, progress, PC column |

![Layouts](../docs/images/pi-panel.png)

## How it works

- **Live conversion.** The Pi 2 decodes only H.264 in hardware. For every item the jukebox runs
  ffmpeg on the original file (H.265 or anything else) and streams H.264 854x480 to the Pi
  (`/stream/<token>.ts` on the jukebox's port 8199), on the host's Intel GPU when VAAPI works, else on
  its CPU. A bumper slice or a resume is a new stream from that point.
- **The agent** (`mvpi`, this folder) runs mpv on the bare console (DRM/KMS, no desktop). The jukebox
  drives it over HTTP and follows its events on a websocket (protocol in `src/mvjukebox/pi.py`);
  the agent announces itself to the jukebox every minute, like the Kodi add-on.
- **Info panel.** Drawn with Pillow from Home Assistant (REST API, long-lived token) and shown as an mpv
  overlay. PC vitals come from PC Monitor (`X:\PC_Monitor`), the music from this Pi's Music Assistant
  player.
- **Alerts.** With an `mqtt:` section the agent joins lcd_notifier's LCD displays (`X:\lcd_notifier`) on
  MQTT: it announces itself as display `bar` (protocol 2, `alert_v2`) and shows each alert as a banner in
  the alert's colour (info blue, ok green, warn orange, alarm red). lcd_notifier sends it what its
  `alerts.devices` / `printer.devices` name. `POST /notify {"title", "message", "ms", "level"}` shows one too.
- **Idle pages** (turning every `idle_page_s`): clock / weather / network / PC; the PC details while the PC
  is on; the same page for each host under `servers:` (PC Monitor on Linux, with temperature, load and network
  when it has few cores); **Home lab** (display3's systems tiles and backups lines), **NAS** (pools, shares, disk
  temperatures) and **Backups** (jobs, backup disks), all from lcd_notifier's retained `lcd/summary`,
  while it comes. While the 3D printer prints, its progress replaces weather and network.
  The main page (clock, weather, network, PC), the music and video layouts, PC details, Home lab, NAS and Backups pages can each have
  a background photo (`backgrounds:` in
  the config: one path per page, plus `dim`, `blur` and `glass`). It is scaled to cover the page,
  softened and darkened, and each section of the page sits on a frosted glass panel over it. Replace the file to change it; a missing file leaves the plain colour. While a video plays, the video photo spans the whole screen and the video sits in a
  rounded frame cut from it, like the panel beside it (`video_bezel`, on by default).
- **Music page.** What plays takes 60% of the screen (`MUSIC_CARD` in `panel.py`), the clock card the rest: time,
  date and the weather in short, over a tile that changes every `tile_s` (15 s): the news and the agenda in turn,
  or without them notes + PC, weather, NAS, shares and backups.
- **Music.** squeezelite makes the Pi a Music Assistant player on the USB audio adapter. A video pauses
  the music; music started from Music Assistant pauses the video (shown as paused in HA).

## Architecture

```
 Home Assistant ──REST──┐            ┌── MQTT broker ── lcd_notifier (alerts, lcd/summary)
 Music Assistant ──API──┤            │
                        ▼            ▼
 MV Jukebox ──HTTP/ws──► mvpi agent (asyncio) ──JSON IPC──► mpv (DRM/KMS, no desktop) ──► HDMI screen
   (transcodes to          │  draws pictures with Pillow,         plays the H.264 stream and
    H.264, streams it)     │  hands them over as overlays         composites the overlays
                           │
 Stream Deck + ──USB──► mvdeck ──► Music Assistant API, Home Assistant API, the agent's HTTP API
 squeezelite ──────────► USB audio (the Pi as a Music Assistant speaker)
```

Three services, all systemd units started at boot and configured in `/etc/mvpi/config.yaml` (secrets in
`/etc/mvpi/mvpi.env`):

| Service | What it does |
|---|---|
| `mvpi` (`mvpi/`) | The agent. Runs mpv, talks to the jukebox, reads Home Assistant, Music Assistant and MQTT, and draws everything on the screen except the video itself. HTTP API on port 8090. |
| `mvdeck` (`mvdeck/`) | The Stream Deck +: draws its keys and touch strip, turns presses and dials into Music Assistant and Home Assistant calls. |
| `squeezelite` | Plays Music Assistant's audio on the USB adapter. |

### The agent's modules

| Module | Role |
|---|---|
| `agent.py` | The asyncio program: HTTP/websocket API for the jukebox, polling loops, which page is on screen, and the overlay loops below. |
| `mpv.py` | mpv's JSON IPC socket: commands, properties, events. |
| `ha.py` | Home Assistant REST: weather, PC Monitor sensors, the printer, the music player. |
| `lcdbus.py` | MQTT client: joins lcd_notifier as display `bar`, receives alerts and `lcd/summary`. |
| `panel.py` | The layouts (idle, music, video) drawn with Pillow; `Painter` holds the drawing helpers. |
| `gadgets.py` | The pieces drawn on the panel: station clock, weather, network meter, PC, home lab, NAS, backups, 3D printer. |
| `scenes.py` | Animated weather scenes: a weather photo sliding slowly sideways under rain, snow, stars, fog, wind, lightning. |
| `meters.py` | Storage bars and rings that grow in and shine once when their page or tile appears. |

### How the screen is drawn

The Pi 2 cannot redraw a 1920-pixel picture many times a second, so the screen is built from **mpv
overlays**, each a raw BGRA picture in shared memory (`/dev/shm`) that mpv composites over the video.
Higher ids are drawn on top:

| Id | Overlay | Updated |
|---|---|---|
| 0 | the panel (everything still) | only when what it shows changes |
| 1 | song caption over the video | when a song starts |
| 2 | a notification's weather icon | 6 fps while the banner shows |
| 3 | the weather scene's photo | up to 16 times a second, but costs nothing: the wide photo is written once and mpv is only given a new read offset |
| 4 | the clock (red second hand) | 5 fps |
| 5 | the weather scene's effects, text and icon | 8 fps, from 32 transparent frames worked out once per weather |
| 6 | storage bars and rings coming in | about 2.5 s when a NAS/Backups page or tile appears, then removed |

The panel is drawn in a worker thread, and the layout is the landscape one; for a portrait panel
mounted sideways (`rotate: 90/270`) every picture is turned before it goes to mpv. Each overlay is
double-buffered so mpv never reads a half-written file. Animations stop while a notification banner
is on screen, so nothing covers it. `GET /panel` returns the last panel as a PNG.

### Data flow

- **Video:** HA → jukebox → the agent (`/play`, websocket events back) → mpv plays the jukebox's H.264
  stream.
- **Music:** Music Assistant → squeezelite (sound); the agent reads the player for the music layout;
  mvdeck controls it.
- **Alerts and the summary:** lcd_notifier → MQTT `lcd/bar` and `lcd/summary` → the agent (banner,
  notes, home lab/NAS/backups pages).
- **The PC:** PC Monitor on the PC → MQTT → Home Assistant entities → the agent (vitals) and mvdeck
  (volume, media keys, launchers).

## Install

1. Raspberry Pi Imager: *Raspberry Pi OS Lite (32-bit)*, hostname, user, SSH with your public key.
   Ethernet, the screen on HDMI, the USB audio adapter.
2. Copy this folder to the Pi and run `sudo sh install.sh`.
3. Edit `/etc/mvpi/config.yaml` (jukebox address, Home Assistant, the PC sensors) and put a Home
   Assistant long-lived token in `/etc/mvpi/mvpi.env` as `HA_TOKEN=...`.
4. `sudo systemctl restart mvpi`, then pick the Pi in `select.jukebox_player`.
5. Once squeezelite shows up in Music Assistant (and as a `media_player` in Home Assistant), set
   `home_assistant.music_player` to it.

The jukebox side needs the video folders mounted read-only and listed in `pi.path_map`, `/dev/dri`
for the GPU, and `CAPTION_URL` (or `STREAM_URL`) reachable from the Pi: see the main README.

## Checks on the Pi

- Screen mode: `cat /sys/class/drm/card*-HDMI-A-1/modes`. If 1920x462 is missing, add
  `video=HDMI-A-1:1920x462@60` to `/boot/firmware/cmdline.txt`.
- Hardware decoding: `journalctl -u mvpi` shows mpv's warnings; `mpv --hwdec=v4l2m2m-copy -v <url>`
  by hand says which decoder it used.
- Sound: `aplay -l` lists the USB adapter; if it is not the default card, set `--audio-device` in
  `mpv_args` and `SL_SOUNDCARD` in `/etc/default/squeezelite` to it.

## Preview and tests (on a PC)

`python pi-player/tools/preview.py out/` draws the layouts with sample data.
`python -m pytest pi-player/tests` runs the agent against the jukebox's real Pi client (mpv faked).

## Stream Deck + remote (`mvdeck`)

A Stream Deck + plugged into the Pi's USB becomes a Music Assistant remote, one speaker at a time.
No Companion, no PC: `mvdeck.service` talks to Music Assistant directly (its HTTP API, token
`MA_TOKEN` in `/etc/mvpi/mvpi.env`). Settings: the `deck:` section of `/etc/mvpi/config.yaml`.

![Stream Deck screens](../docs/images/deck-preview.png)

| Control | Turn | Push |
|---|---|---|
| Keys, top row | | cover (play/pause), previous, play/pause, next |
| Keys, bottom row | | speaker (opens the speakers page), shuffle, repeat (off/all/one), like |
| Dial 1 | volume (the bar's, or the PC's) | switch between the bar's and the PC's volume (with a PC page; back to the bar after 30 s untouched); **hold** 1 s: mute (the video's sound while one plays) |
| Dial 2 | seek (5 s a step, applied when you stop) | **next page** (on every page); **hold** 1 s: the Sound page, and back to music |
| Dial 3 | scroll the queue | jump to that track |
| Dial 4 | scroll the playlists | play it; **hold** 1 s: add the current track to it |
| Touch strip | | tap above dials 1-2: play/pause; above 3/4: same as pushing that dial; long press above 4: add |

Picking another speaker while music plays moves the queue there. The deck dims after 5 minutes
untouched with nothing playing. Unplugging and replugging is fine: the service finds it again.

Music that plays on the speaker from outside Music Assistant's queue (AirPlay) is shown too: title, cover and
progress, with "Playing from AirPlay" above dial 3. Volume and stop work; pause, next, seek, shuffle, repeat and like say
to use the device that is playing, unless Music Assistant can control that source.

The library is `streamdeck` from PyPI (>= 0.9.5; Debian's 0.9.1 has no Stream Deck + support), using
`libhidapi-libusb0`. `50-streamdeck.rules` lets the `plugdev` group open the deck.

### Pages

The pages go music → PC (`deck.pc`) → your Home Assistant pages (`deck.pages`, in order) → music.
**Push dial 2** for the next page, on any page. Swiping the strip left/right also works, and on the
PC and Home Assistant pages turning dial 4 goes through the pages. The strip shows the page's name
and number.

The strip's last line says what pushing and holding each dial does on the page shown.

Home Assistant pages: up to 8 keys each, with the same key settings as the PC page below.

```yaml
deck:
  pages:
    - name: Lights
      keys:
        - {label: Salon, entity: light.salon}              # toggles; amber while on
        - {label: Film, entity: scene.film}                # scene/script: turn_on
        - {label: Garage, entity: cover.garage, service: cover.toggle}
```

### The Sound page

**Hold dial 2** (about 1 s) on any page to open it, and again to go back to the music page.

The equalizer of the **videos** (music from Music Assistant does not go through it). It is a filter in mpv
(`mvpi/eq.py`), after the jukebox's loudness correction, and changes while the video plays.

- **Keys:** six presets (`deck.eq.presets`), EQ on/off to compare, back to the music page.
- **Dial 1:** the volume, as on the music page. **Dials 2, 3, 4:** bass, mid, treble, ±10 dB; hold dial 3 or 4 for 0 dB.
- A boosted band lowers the whole level by as much, so it does not distort: turn the volume up if needed.
- The settings are kept in `~/.local/state/mvpi/eq.json` of the agent's user. `deck.eq: false` removes the page.
- Icon set pictures: `eq_<preset>` (`eq_bass`), `eq_on`, `eq_off`; without them the name is drawn in the frame.

### The PC page

The PC page, set in `deck.pc`, replaces what the Stream Deck did on the PC with Companion:

- **Keys:** any Home Assistant entity. A button entity is pressed; a light or switch is toggled
  (lit amber while on); `service:` calls another service; `then:` adds steps, such as an HTTP call to
  a WLED preset. A key whose entity is unavailable is greyed out and ignores presses.
- **The PC's app launchers, screenshot, volume and now playing** come from PC Monitor
  (`X:\PC_Monitor`, `controls:`). When the PC is off they are unavailable, so those keys grey out and
  the strip says "PC is off". Lights and switches keep working.
- **Strip:** the PC's cover, song, progress and volume. Tap above dial 1 = previous, 2-3 = play/pause,
  4 = next. **Dial 1:** the PC's volume (push: mute).
- `image: /etc/mvpi/icons/x.png` on a key shows a picture instead of the label.

### Icon sets

`deck.icons: forge` (the default) draws the keys with the pictures in `mvdeck/icons/forge/`; another
folder there, or a path, is another set; `""` keeps the drawn icons. A set's files are named by what
they are for:

| File | Key |
|---|---|
| `media_play`, `media_pause`, `media_next`, `media_previous`, `media_stop`, `media_shuffle`, `media_repeat` | music page |
| `cover_frame` | the album cover is drawn inside it (its place: `cover:` in the set's `set.yaml`) |
| `app_<name>`, `pc_<name>` | PC launchers and actions (`app_claude`, `pc_screenshot`) |
| `light_<name>_on` / `_off`, `switch_<name>_on` / `_off` | switches: one picture per state |

A Home Assistant key finds its picture by its label (`Écrans` → `switch_ecrans_on`/`_off`, `VS Code`
→ `app_vs_code`) or by `icon:`; the kind in front is optional. A switch with a single picture is
darker while off; an unavailable key is greyed. Keys without a picture in the set are drawn as before.
A new set: copy the folder, keep the names. Preview: `python pi-player/tools/deck_preview.py out.png forge`.

Preview without the hardware: `python pi-player/tools/deck_preview.py` → `docs/images/deck-preview.png`.
