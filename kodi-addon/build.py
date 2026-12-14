"""Package the Kodi add-on as a zip for "Install from zip file": python kodi-addon/build.py"""

import re
import zipfile
from pathlib import Path

here = Path(__file__).parent
src = here / "script.mvjukebox.overlay"
version = re.search(r'<addon [^>]*version="([^"]+)"', (src / "addon.xml").read_text(encoding="utf-8")).group(1)
out = here / f"{src.name}-{version}.zip"
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for f in sorted(src.rglob("*")):
        if f.is_file() and "__pycache__" not in f.parts:
            z.write(f, f"{src.name}/{f.relative_to(src).as_posix()}")
print(out)
