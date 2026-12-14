"""Caption drawn with a font file and served over HTTP."""

import asyncio
import io
from pathlib import Path

import pytest
from PIL import Image

from mvjukebox.caption import CaptionServer, render

FONT = next((p for p in (Path("C:/Windows/Fonts/arial.ttf"), Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"))
             if p.is_file()), None)
pytestmark = pytest.mark.skipif(FONT is None, reason="no test font on this machine")


def test_render():
    png = render(FONT, "a-ha", "Take On Me", "1985")
    im = Image.open(io.BytesIO(png))
    assert im.mode == "RGBA" and 300 < im.width < 1000 and 150 < im.height < 250
    assert im.getpixel((0, 0))[3] == 0                     # transparent around the text


def test_server(tmp_path):
    async def run():
        cs = CaptionServer(str(FONT), "http://jukebox:18099", 18099)
        assert CaptionServer(str(tmp_path / "none.otf"), "http://x", 1).make("a", "b") is None
        task = asyncio.create_task(cs.run())
        await asyncio.sleep(0.2)
        url, w, h = cs.make("a-ha", "Take On Me", "1985")
        assert url.startswith("http://jukebox:18099/caption/") and w > 0 and h > 0
        reader, writer = await asyncio.open_connection("127.0.0.1", 18099)
        writer.write(f"GET {url.split(':18099')[1]} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        data = await reader.read()
        assert data.startswith(b"HTTP/1.1 200") and b"\x89PNG" in data
        reader, writer = await asyncio.open_connection("127.0.0.1", 18099)
        writer.write(b"GET /caption/999.png HTTP/1.1\r\n\r\n")
        assert (await reader.read()).startswith(b"HTTP/1.1 404")
        task.cancel()
    asyncio.run(run())
