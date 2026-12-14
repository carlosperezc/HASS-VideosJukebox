"""Package the Kodi add-on as a zip for "Install from zip file".

    python kodi-addon/build.py                                  # jukebox address left empty
    python kodi-addon/build.py --jukebox http://192.168.1.20:8199  # filled in, nothing to type in Kodi
"""

import argparse
import re
import zipfile
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--jukebox", default="", help="default 'Jukebox address' setting (the jukebox's CAPTION_URL)")
args = parser.parse_args()

here = Path(__file__).parent
src = here / "script.mvjukebox.overlay"
version = re.search(r'<addon [^>]*version="([^"]+)"', (src / "addon.xml").read_text(encoding="utf-8")).group(1)
out = here / f"{src.name}-{version}.zip"
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for f in sorted(src.rglob("*")):
        if not f.is_file() or "__pycache__" in f.parts:
            continue
        name = f"{src.name}/{f.relative_to(src).as_posix()}"
        if f.name == "settings.xml" and args.jukebox:
            text = f.read_text(encoding="utf-8")
            text = re.sub(r'(<setting id="jukebox_url"[^>]*>.*?<default>)(</default>)',
                          lambda m: m.group(1) + args.jukebox.rstrip("/") + m.group(2), text, flags=re.S)
            z.writestr(name, text)
        else:
            z.write(f, name)
print(out)
