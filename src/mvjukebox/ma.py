"""Reads playlists and their tracks from the Music Assistant HTTP API (POST /api, bearer token)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import httpx

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Track:
    title: str
    artists: tuple[str, ...]
    album: str = ""


@dataclass(frozen=True)
class Playlist:
    item_id: str
    name: str
    provider: str


class MAError(Exception):
    pass


class MusicAssistant:
    def __init__(self, url: str, token: str, timeout: float = 60.0):
        self._http = httpx.AsyncClient(
            base_url=url,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            timeout=timeout,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def command(self, command: str, **args: Any) -> Any:
        args = {k: v for k, v in args.items() if v is not None}
        try:
            resp = await self._http.post("/api", json={"command": command, "args": args})
        except httpx.HTTPError as err:
            raise MAError(f"Cannot reach Music Assistant for '{command}': {err!r}") from err
        if resp.status_code in (401, 403):
            raise MAError("Music Assistant rejected the token (check MA_TOKEN).")
        if resp.status_code >= 300:
            raise MAError(f"Music Assistant answered HTTP {resp.status_code} to '{command}': {resp.text[:200]}")
        return resp.json() if resp.content else None

    async def playlists(self) -> list[Playlist]:
        items = await self.command("music/playlists/library_items", limit=1000) or []
        return [
            Playlist(item_id=str(i["item_id"]), name=i.get("name") or "", provider=i.get("provider") or "library")
            for i in items
        ]

    async def playlist_tracks(self, playlist: Playlist) -> list[Track]:
        items = await self.command(
            "music/playlists/playlist_tracks",
            item_id=playlist.item_id,
            provider_instance_id_or_domain=playlist.provider,
        ) or []
        tracks = []
        for t in items:
            artists = tuple(a.get("name") for a in t.get("artists") or [] if a.get("name"))
            album = (t.get("album") or {}).get("name") or ""
            if t.get("name") and artists:
                tracks.append(Track(title=t["name"], artists=artists, album=album))
        return tracks
