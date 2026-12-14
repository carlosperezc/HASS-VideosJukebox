# Setting up MV Jukebox: instructions for an AI agent

You are setting up MV Jukebox for a user, from this repository. Work out everything you can on
your own; ask the user only for what you cannot find or decide yourself (addresses you cannot
discover, secrets, choices of taste). Ask one short group of questions at a time, as each phase
needs them, not a long questionnaire up front. After each phase, run its checks and tell the user,
in one or two lines, what now works.

Read `README.md` first: it explains what each part does. This file says in what order to set it
up, what to ask, and how to check each step.

## Ground rules

- **Secrets.** The Music Assistant token, the MQTT password and any Kodi password go only into the
  container's environment (a `.env` file with mode 600, or the variables of a Portainer stack).
  Never print them, never put them in `config.yaml`, the compose file or the repository, never pass
  them in a URL. If you cannot write the file yourself, tell the user exactly where to paste them.
- **Ask before you stop, restart or recreate** any service or container that already exists on the
  user's machines (Home Assistant, Kodi, the MQTT broker, other containers). Say what stops, for
  how long and why. Creating the jukebox's own container for the first time needs no extra ask.
- **Ask before changing settings** in an existing Kodi, Home Assistant or MQTT broker. Read-only
  checks need no permission.
- **No fonts from the internet.** A caption font is the user's own file (most are commercial).
- Do not commit anything with the user's addresses, names or secrets to this repository.

## What it needs

| Part | Needed | Notes |
|---|---|---|
| Docker host | yes | any Linux machine on the LAN that can reach Kodi, Music Assistant and the MQTT broker |
| Kodi with a music video library | yes | Kodi 20 or later (tested on 22). Web server and remote control turned on |
| Music Assistant | yes | its playlists choose the songs; the jukebox reads them over its HTTP API |
| Home Assistant with the MQTT integration | yes | and the MQTT broker it uses |
| A second, always-on Kodi on the same MySQL/MariaDB library | optional | `KODI_LIBRARY_HOST`: keeps the library readable while the playback Kodi is off |
| TV shows in the Kodi library | optional | for the TV page |
| A folder of short "bumper" clips | optional | TV bumpers between videos |
| A caption font (`.otf`/`.ttf`) | optional | MTV-style captions in that font; without it Kodi's skin font is used |
| A video scraper script on another host | optional | the "Run video scraper" button; see Phase 8 |

## Phase 1: find out what you can reach

Ask the user:

1. Which machine should run the jukebox container, and how do you reach it (SSH user and host)?
   Is Docker managed there by Portainer or by `docker compose`?
2. What is the address of the Kodi that will play the videos (IP or host name)? What should it be
   called in Home Assistant (e.g. "Living room TV")?
3. What is the Music Assistant address (e.g. `http://192.168.1.20:8095`)?
4. Do you have access to Home Assistant from here (an API or MCP tool)? If not, you will give the
   user steps to click through.

Then check, read-only:

```sh
# Docker on the host
ssh <user>@<host> 'docker version --format "{{.Server.Version}}"'

# Kodi answers (from the Docker host: that is where the container will run)
curl -s -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"JSONRPC.Ping"}' http://<kodi>:8080/jsonrpc      # "pong"
curl -s -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"VideoLibrary.GetMusicVideos","params":{"limits":{"end":1}}}' \
  http://<kodi>:8080/jsonrpc                                                            # "total" > 0
nc -z <kodi> 9090 && echo "notifications port open"

# Music Assistant answers (401 is fine here: it means the server is there)
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://<music-assistant>/api
```

If Kodi does not answer, ask the user to turn on, in Kodi: Settings > Services > Control >
**Allow remote control via HTTP** (port 8080, no password unless they want one) and **Allow remote
control from applications on other systems**. If Kodi asks for a login, ask for the user name and
password (they become `KODI_USER` / `KODI_PASS`). If the music video count is 0, the user must add
their music videos to Kodi's library first (a source with content type "Music videos").

Ask also: is there a second Kodi that shares the same library database and stays on (a headless
Kodi, a server)? If yes, ask for its address and web port, check it the same way: that becomes
`KODI_LIBRARY_HOST` / `KODI_LIBRARY_PORT`.

## Phase 2: secrets and the broker

Ask the user to create, and give you or paste directly into the env file:

1. A **Music Assistant long-lived token**: Music Assistant > Settings > Profile > Long-lived access
   tokens. Check it without printing it:
   ```sh
   curl -s -o /dev/null -w '%{http_code}\n' -X POST http://<music-assistant>/api \
     -H "Authorization: Bearer $MA_TOKEN" -H 'Content-Type: application/json' \
     -d '{"command":"music/playlists/library_items","args":{"limit":1}}'          # 200
   ```
2. The **MQTT broker** Home Assistant uses: host, port (1883), and a user and password for the
   jukebox. Find the broker yourself if you can (Home Assistant: Settings > Devices & services >
   MQTT > Configure). A dedicated MQTT user for the jukebox is better than reusing another one;
   creating it is the user's call. Check with `mosquitto_sub`/`mosquitto_pub` if available.

## Phase 3: the container

1. Copy the repository to the Docker host (e.g. `~/mv-jukebox`) and build the image there:
   `docker build -t mv-jukebox:latest ~/mv-jukebox`.
2. Make a data folder, owned by UID 1000 (the container runs as 1000:1000):
   `mkdir -p /srv/mv-jukebox/fonts && sudo chown -R 1000:1000 /srv/mv-jukebox` (ask the user where
   they keep container data; adapt the path).
3. Copy `config.example.yaml` to `<data>/config.yaml` and edit it (Phase 4).
4. Copy `docker-compose.yml` and adapt it: the volume paths, and the defaults in `${VAR:-default}`
   (they are placeholders: replace them, or set every variable in the env file).
5. Write `<data>/../mv-jukebox.env` (or the Portainer stack variables) with mode 600:

   | Variable | Value |
   |---|---|
   | `MA_URL` | Music Assistant address, no trailing slash |
   | `MA_TOKEN` | the token (secret) |
   | `KODI_HOST`, `KODI_PORT`, `KODI_WS_PORT` | playback Kodi, 8080, 9090 |
   | `KODI_NAME` | its name in Home Assistant's Player list |
   | `KODI_USER`, `KODI_PASS` | only if Kodi's web server has a login (secret) |
   | `KODI_LIBRARY_HOST`, `KODI_LIBRARY_PORT` | the always-on library Kodi, or leave empty |
   | `MQTT_HOST`, `MQTT_PORT`, `MQTT_USER`, `MQTT_PASS` | the broker (password is secret) |
   | `CAPTION_URL` | `http://<docker host IP>:8199`: how every Kodi reaches the jukebox |
   | `TZ` | the user's time zone, e.g. `America/Toronto` |

   Port 8199 must be free on the Docker host (`ss -ltn | grep 8199`); if not, pick another and set
   both `CAPTION_PORT`, the published port and `CAPTION_URL`.
6. Start it: `docker compose -p mv-jukebox -f docker-compose.yml --env-file mv-jukebox.env up -d`,
   or "Deploy the stack" in Portainer.
7. Check `docker logs mv-jukebox`: you want `Library ready: N videos, M mixes`,
   `Connected to MQTT`, `Connected to Kodi notifications`. Report N and M to the user.

## Phase 4: config.yaml (the user's taste)

List the Music Assistant playlists first, so the user picks from real names (run inside the
container, where the token already is):

```sh
docker exec mv-jukebox python -c "
import asyncio, os
from mvjukebox.ma import MusicAssistant
async def main():
    ma = MusicAssistant(os.environ['MA_URL'], os.environ['MA_TOKEN'])
    for p in await ma.playlists(): print(p.name)
    await ma.aclose()
asyncio.run(main())"
```

Ask the user:

1. **Mixes**: which playlists to combine under which names (e.g. "80s + 90s" = two playlists).
   Offer a starting set from the list above. `expose_all_playlists: true` also offers every other
   playlist as its own mix; `exclude_playlists` hides the noisy ones (radio, "Random" lists).
2. Keep the default **Kodi mixes** (new, most played, never played, by decade)? They need no
   Music Assistant playlist.
3. **Song captions**: on by default? Do they have a font file for them (Phase 6)?
4. **TV bumpers**: do they have a folder of short clips? Then you need it twice: mounted in the
   container (`/bumpers`, read-only, for listing) and as Kodi reaches it (`bumpers.kodi_dir`, e.g.
   `smb://nas/Videos/Bumpers/`; check with `Files.GetDirectory` on Kodi).
5. **New videos**: the Kodi path of the music video source (`scan_directory`): read it from Kodi
   (`Files.GetSources` with `media: "video"`) rather than asking.
6. **TV**: if their TV show folders are split by language (`.../TVShowsES/...`), which language is
   the main one (`tv.main_language`)?

Check the matching without restarting the service:
`docker exec mv-jukebox mv-jukebox --report --missing 10`. Show the user the coverage per playlist;
songs without a video are listed in `<data>/missing/`. Then restart the jukebox container (it is
the jukebox's own container: no extra ask needed, but say you are doing it).

## Phase 5: Home Assistant

1. The device **Music Video Jukebox** appears by MQTT discovery. Check that `sensor.jukebox_state`,
   `select.jukebox_mix` and `select.jukebox_player` exist. If not: wrong broker, or the MQTT
   integration's discovery prefix is not `homeassistant` (then set `HA_DISCOVERY_PREFIX`).
2. Create the script and the dashboard from `docs/homeassistant/` (steps in README, "Home
   Assistant dashboard"). Replace the Quick start buttons' mix names with the user's mixes from
   Phase 4; drop the "Explore all of Kodi" ones if they turned Kodi mixes off, and the scraper
   cards if there is no scraper. With an HA API or MCP tool, create them yourself; otherwise give
   the user the edited YAML and the clicks.
3. Test: pick a mix and press Play; the video starts on Kodi and Now playing fills in.

## Phase 6: the Kodi add-on (captions and player registration)

1. Build it with the jukebox address filled in:
   `python kodi-addon/build.py --jukebox http://<docker host IP>:8199`.
2. Put the zip where Kodi can browse it (a shared folder), or tell the user where it is.
3. The user installs it on each Kodi: Settings > System > Add-ons > **Unknown sources** on, then
   Add-ons > **Install from zip file**. You cannot do this for them over JSON-RPC.
4. Check, on each Kodi:
   ```sh
   curl -s -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","id":1,"method":"XBMC.GetInfoLabels",
     "params":{"labels":["System.AddonVersion(script.mvjukebox.overlay)","Window(Home).Property(mvjukebox.register)"]}}' \
     http://<kodi>:8080/jsonrpc
   ```
   The second label should read `registered as <name>`. That Kodi now appears in
   `select.jukebox_player`. To name it, the user sets **Player name** in the add-on's settings.
5. Font: if the user has one, copy it into `<data>/fonts/` and restart the jukebox container. The
   log then says `Captions drawn with <font>`. Play a video: the caption slides in after 2 s.

## Phase 7: more Kodis (optional)

Any other Kodi on the LAN becomes a player by installing the same add-on (with remote control on,
as in Phase 1). The user switches with the Player select; playback restarts on the chosen Kodi.

## Phase 8: video scraper button (optional)

Only if the user has a script on another host that downloads and files new music videos. The
jukebox runs it over SSH with a key that can do nothing else:

1. Make a key pair in `<data>/ssh/` (`ssh-keygen -t ed25519 -N "" -f <data>/ssh/scraper_ed25519`,
   owned by UID 1000).
2. On the scraper host, add the public key to the user's `~/.ssh/authorized_keys` with a forced
   command, e.g. `command="flock -n /tmp/scraper.lock /path/to/script.sh || exit 75",no-pty,no-port-forwarding,no-agent-forwarding,no-X11-forwarding ssh-ed25519 AAAA...`
   (exit code 75 means "already running"). Ask the user before editing that file.
3. Set `SCRAPER_SSH=<user>@<host>` and restart the jukebox container.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Device unavailable in Home Assistant | The playback Kodi is off or unreachable: start it, or pick another player |
| `Music Assistant rejected the token` | Wrong or expired `MA_TOKEN` |
| A mix plays nothing / `Invalid params` from Playlist.Add | Kodi's library changed (videos re-filed get new ids). The jukebox skips them and refreshes by itself; press Refresh library to do it now |
| Caption never appears | Add-on not installed (a plain Kodi notification shows instead), or Kodi cannot reach `CAPTION_URL` (test it in a browser on that network; a 404 for `/` is fine) |
| Kodi not in the Player list | Add-on setting "Jukebox address" empty or wrong; read `Window(Home).Property(mvjukebox.register)` on that Kodi |
| Songs missing from a mix | Names differ too much between Music Assistant and Kodi; see `<data>/missing/` and `<data>/overrides.yaml` (format at the top of `src/mvjukebox/matcher.py`) |
| TV show listed twice | Two folders of the same show in Kodi's library; the user merges them, then clean and rescan the library |

## Done

Tell the user, briefly: which Kodis are players, how many mixes and videos, whether captions use
their font, where the config lives (`<data>/config.yaml`) and where the secrets are (the env file
or the stack variables, without their values).
