"""Icon sets for the deck: whole-key pictures in a folder of mvdeck/icons (deck.icons in the config).

A set is a folder of PNGs (any size, square; scaled to the 120 px keys), named by what they are for:
  media_play, media_pause, media_next, media_previous, media_stop,  the music page's keys
  media_shuffle, media_repeat, ...
  cover_frame                                     the album cover is drawn inside it (see set.yaml)
  app_<name>, pc_<name>                           PC launchers and actions
  light_<name>_on / light_<name>_off              switches: one picture per state
  switch_<name>_on / switch_<name>_off

A key finds its picture by name with or without the kind in front: "play" finds media_play, the
Home Assistant key labelled "Écrans" finds switch_ecrans_on/_off. A switch with a single picture is
shown darker while off. A key without a picture in the set is drawn as before.

set.yaml in the folder (optional):
  cover: [0.145, 0.152, 0.862, 0.866]   # the cover's place in cover_frame (fractions: left, top, right, bottom)
  cover_radius: 0.04                    # its rounded corners (fraction of the key)
"""
from __future__ import annotations

import io
import logging
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

import yaml
from PIL import Image, ImageDraw, ImageEnhance

log = logging.getLogger("mvdeck.icons")

ICONS_DIR = Path(__file__).resolve().parent / "icons"
KINDS = ("media", "volume", "app", "pc", "light", "switch", "ha")
STATES = ("on", "off")


def slug(text: str) -> str:
    """"Écrans" -> "ecrans", "VS Code" -> "vs_code"."""
    t = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", t.lower()).strip("_")


class IconSet:
    def __init__(self, folder: Path, size: int = 120):
        self.folder = Path(folder)
        self.size = size
        self.files: dict[tuple[str, str | None], Path] = {}     # (name, "on"/"off"/None) -> file
        for f in sorted(self.folder.glob("*.png")):
            stem = f.stem.lower()
            state = None
            for st in STATES:
                if stem.endswith("_" + st):
                    stem, state = stem[:-len(st) - 1], st
            self.files[(stem, state)] = f
            kind, _, rest = stem.partition("_")
            if kind in KINDS and rest:
                self.files.setdefault((rest, state), f)        # "play" finds media_play too
        self.meta: dict = {}
        try:
            with open(self.folder / "set.yaml", encoding="utf-8") as fh:
                self.meta = yaml.safe_load(fh) or {}
        except OSError:
            pass
        except yaml.YAMLError as e:
            log.warning("%s: %s", self.folder / "set.yaml", e)

    @classmethod
    def load(cls, name: str | None, size: int = 120) -> "IconSet | None":
        """A set by name (a folder of mvdeck/icons) or path; None for none ("" / "none") or not found."""
        if not name or str(name).lower() in ("none", "drawn", "off"):
            return None
        p = Path(name)
        folder = p if p.is_absolute() or p.is_dir() else ICONS_DIR / name
        if not folder.is_dir():
            log.warning("icon set %s not found (%s): drawn icons instead", name, folder)
            return None
        s = cls(folder, size)
        log.info("icon set %s: %d pictures", folder.name, len({f for f in s.files.values()}))
        return s

    def __bool__(self):
        return bool(self.files)

    def has(self, name: str) -> bool:
        n = slug(name)
        return any((n, st) in self.files for st in (None,) + STATES)

    # ---------------------------------------------------------------- pictures
    def key(self, name: str, on: bool | None = None, dim: bool = False) -> Image.Image | None:
        """The key picture for `name`; on: None for a plain key, True/False for a switch.
        dim: unavailable (greyed). None if the set has no picture for it."""
        return self._key(slug(name), on, dim)

    @lru_cache(maxsize=128)
    def _key(self, name: str, on: bool | None, dim: bool) -> Image.Image | None:
        darker = False
        if on is None:
            f = self.files.get((name, None)) or self.files.get((name, "on")) or self.files.get((name, "off"))
        else:
            want = "on" if on else "off"
            f = self.files.get((name, want))
            if not f:
                f = self.files.get((name, None)) or (self.files.get((name, "on")) if not on else None)
                darker = f is not None and not on            # one picture for both: darker while off
        if not f:
            return None
        img = self._read(f)
        if img is None:
            return None
        if darker:
            img = ImageEnhance.Brightness(ImageEnhance.Color(img).enhance(0.35)).enhance(0.55)
        if dim:
            img = ImageEnhance.Brightness(ImageEnhance.Color(img).enhance(0.1)).enhance(0.4)
        return img

    @lru_cache(maxsize=64)
    def _read(self, f: Path) -> Image.Image | None:
        try:
            img = Image.open(f).convert("RGBA")
        except OSError as e:
            log.warning("%s: %s", f, e)
            return None
        bg = Image.new("RGBA", img.size, (0, 0, 0, 255))
        img = Image.alpha_composite(bg, img).convert("RGB")
        if img.size != (self.size, self.size):
            img = img.resize((self.size, self.size), Image.LANCZOS)
        return img

    def cover(self, art: bytes | None) -> Image.Image | None:
        """The album cover inside cover_frame; the empty frame without a cover. None: no frame in the set."""
        frame = self._key("cover_frame", None, False)
        if frame is None:
            return None
        img = frame.copy()
        if not art:
            return img
        x0, y0, x1, y1 = (int(round(v * self.size)) for v in (self.meta.get("cover") or (0.15, 0.15, 0.85, 0.85)))
        try:
            pic = Image.open(io.BytesIO(art)).convert("RGB")
        except OSError:
            return img
        w, h = x1 - x0, y1 - y0
        s = max(w / pic.width, h / pic.height)                 # fill the window, crop what is over
        pic = pic.resize((max(w, round(pic.width * s)), max(h, round(pic.height * s))), Image.LANCZOS)
        l, t = (pic.width - w) // 2, (pic.height - h) // 2
        pic = pic.crop((l, t, l + w, t + h))
        mask = Image.new("L", (w, h), 0)
        r = int(float(self.meta.get("cover_radius", 0.04)) * self.size)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), r, fill=255)
        img.paste(pic, (x0, y0), mask)
        return img
