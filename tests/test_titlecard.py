"""The artwork shown when Kodi has none for what plays."""
import io

from PIL import Image

from mvjukebox import titlecard


def test_title_card_is_a_jpeg_16_9():
    data = titlecard.render("Mariah Carey", "We Belong Together", 2005)
    img = Image.open(io.BytesIO(data))
    assert img.format == "JPEG" and img.size == (960, 540)


def test_long_names_and_missing_fields():
    assert titlecard.render("A" * 200, "B" * 300, None, "episode")
    assert titlecard.render("", "", None)
