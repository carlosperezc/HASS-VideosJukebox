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


def test_cover_id_prefers_the_track_thumb_then_the_album():
    from mvjukebox.ma import cover_id
    track = {"metadata": {"images": [{"type": "fanart", "proxy_id": "f"}, {"type": "thumb", "proxy_id": "t"}]}}
    assert cover_id(track) == "t"
    assert cover_id({"album": {"image": {"type": "thumb", "proxy_id": "a"}}}) == "a"
    assert cover_id({"name": "x"}) == ""


def test_audio_filter_normalizes_and_adds_tone():
    from mvjukebox.config import PiSettings
    from mvjukebox.transcode import audio_filter, ffmpeg_args
    s = PiSettings()
    assert audio_filter(s) == "loudnorm=I=-16:TP=-1.5:LRA=11"
    m = {"input_i": -9.5, "input_tp": 0.2, "input_lra": 6.1, "input_thresh": -19.8, "target_offset": -0.3}
    f = audio_filter(s, m)
    assert "measured_I=-9.5" in f and f.endswith("linear=true")
    s.audio_filter = "bass=g=3"
    assert audio_filter(s).startswith("bass=g=3,loudnorm=")
    args = ffmpeg_args(s, "/v/a.mkv")
    assert args[args.index("-af") + 1].startswith("bass=g=3,")
    s.loudness, s.audio_filter = 0, ""
    assert "-af" not in ffmpeg_args(s, "/v/a.mkv")
