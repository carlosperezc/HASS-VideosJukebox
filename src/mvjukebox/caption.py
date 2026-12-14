"""MTV-style song caption drawn with a font file of your own (OTF/TTF), served to Kodi over HTTP.

Kodi labels can only use the fonts of the current skin, so the caption is rendered here as a
transparent PNG (white text with a soft shadow) and the Kodi add-on shows it over the video.
"""

from __future__ import annotations

import asyncio
import io
import itertools
import logging
import time
from collections import OrderedDict
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

log = logging.getLogger(__name__)

# (size in pixels on a 1080-line screen) for artist, "title", year
SIZES = (54, 54, 44)
LINE_GAP = 6
SHADOW = (4, 4)      # offset
PAD = 16             # room for the shadow blur


def render(font_path: str | Path, artist: str, title: str, year: str = "", blur: float = 0.8) -> bytes:
    """The caption as a transparent PNG, sized for a 1920x1080 screen. blur softens the text a little
    (0 = sharp), like an old TV picture."""
    lines = [(t, s) for t, s in zip((artist, f'"{title}"' if title else "", year), SIZES) if t]
    fonts = [ImageFont.truetype(str(font_path), size) for _, size in lines]
    probe = ImageDraw.Draw(Image.new("L", (1, 1)))
    boxes = [probe.textbbox((0, 0), text, font=f) for (text, _), f in zip(lines, fonts)]
    width = max(b[2] for b in boxes) + 2 * PAD + SHADOW[0]
    heights = [size + LINE_GAP for _, size in lines]
    height = sum(heights) + 2 * PAD + SHADOW[1]

    mask = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(mask)
    y = PAD
    for (text, size), font in zip(lines, fonts):
        draw.text((PAD, y), text, font=font, fill=255)
        y += size + LINE_GAP

    if blur > 0:
        mask = mask.filter(ImageFilter.GaussianBlur(blur))
    shadow = Image.new("L", (width, height), 0)
    shadow.paste(mask, SHADOW)
    shadow = shadow.filter(ImageFilter.GaussianBlur(3)).point(lambda a: int(a * 0.8))
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    img.paste((0, 0, 0, 255), (0, 0), shadow)
    img.paste((255, 255, 255, 255), (0, 0), mask)
    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    return out.getvalue()


class CaptionServer:
    """Keeps the last few captions and serves them at /caption/<n>.png for Kodi to download."""

    def __init__(self, font_path: str, public_url: str, port: int, blur: float = 0.8):
        self.font_path = font_path
        self.blur = blur
        self.public_url = public_url.rstrip("/")
        self.port = port
        self._images: OrderedDict[str, bytes] = OrderedDict()
        self._ids = itertools.count(1)

    @property
    def usable(self) -> bool:
        return bool(self.font_path and self.public_url and Path(self.font_path).is_file())

    def make(self, artist: str, title: str, year: str = "") -> tuple[str, int, int] | None:
        """Render a caption; returns (url, width, height), or None without a usable font."""
        if not self.usable:
            return None
        try:
            png = render(self.font_path, artist, title, year, self.blur)
        except OSError as err:
            log.warning("Cannot draw the caption with %s: %s", self.font_path, err)
            return None
        # unique across restarts too: Kodi caches pictures by URL
        name = f"{int(time.time())}-{next(self._ids)}.png"
        self._images[name] = png
        while len(self._images) > 5:
            self._images.popitem(last=False)
        with Image.open(io.BytesIO(png)) as im:
            w, h = im.size
        return f"{self.public_url}/caption/{name}", w, h

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request = (await asyncio.wait_for(reader.readline(), 10)).decode("latin-1").split()
            while (await asyncio.wait_for(reader.readline(), 10)) not in (b"\r\n", b"\n", b""):
                pass
            path = request[1] if len(request) > 1 else ""
            png = self._images.get(path.removeprefix("/caption/")) if path.startswith("/caption/") else None
            if png is None:
                writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            else:
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nCache-Control: no-store\r\n"
                             b"Content-Length: %d\r\nConnection: close\r\n\r\n" % len(png))
                if request[0] != "HEAD":
                    writer.write(png)
            await writer.drain()
        except (asyncio.TimeoutError, ConnectionError, IndexError):
            pass
        finally:
            writer.close()

    async def run(self) -> None:
        if not self.usable:
            log.info("Song info uses the skin font (no caption font file found at %r)", self.font_path)
            return
        server = await asyncio.start_server(self._handle, "0.0.0.0", self.port)
        log.info("Captions drawn with %s, served at %s", Path(self.font_path).name, self.public_url)
        async with server:
            await server.serve_forever()
