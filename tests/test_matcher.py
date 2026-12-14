from mvjukebox.ma import Track
from mvjukebox.matcher import Matcher, Video, artist_variants, norm_artist, norm_title


def v(i, artist, title):
    return Video(musicvideoid=i, title=title, artists=(artist,) if isinstance(artist, str) else tuple(artist),
                 year=0, file="")


def test_norm_title():
    assert norm_title("We Didn’t Start the Fire") == norm_title("We Didn't Start The Fire")
    assert norm_title("Jealousy (Remastered)") == "jealousy"
    assert norm_title("Take On Me - 2015 Remaster") == "take on me"
    assert norm_title("Despacito (feat. Daddy Yankee)") == "despacito"
    assert norm_title("Estrechez De Corazón") == "estrechez de corazon"


def test_norm_artist():
    assert norm_artist("The Beatles") == "beatles"
    assert norm_artist("Wham!") == "wham"
    assert norm_artist("Ke$ha") == norm_artist("Kesha")
    assert "daddy yankee" in artist_variants(["Luis Fonsi & Daddy Yankee"])


def test_matching():
    m = Matcher([
        v(1, "Wham!", "Wake Me Up Before You Go-Go"),
        v(2, "Billy Joel", "We Didn't Start The Fire"),
        v(3, "Luis Fonsi & Daddy Yankee", "Despacito"),
        v(4, "Queen", "Another One Bites the Dust"),
        v(5, "Natalie Merchant", "Jealousy (Remastered)"),
        v(6, "a-ha", "Take On Me"),
        v(7, "Huey Lewis & The News", "The Power of Love"),
        v(8, "Murray Head", "One Night in Bangkok"),
    ])
    cases = [
        (Track("Wake Me Up Before You Go-Go", ("Wham",)), 1),
        (Track("We Didn’t Start the Fire", ("Billy Joel",)), 2),
        (Track("Despacito - Remix", ("Luis Fonsi", "Daddy Yankee")), 3),
        (Track("Another One Bites The Dust - Remastered 2011", ("Queen",)), 4),
        (Track("Jealousy", ("Natalie Merchant",)), 5),
        (Track("Take on Me (2016 Remaster)", ("A-ha",)), 6),
        (Track("Power of Love", ("Huey Lewis And The News",)), 7),
        (Track("Bangkok / One Night In Bangkok", ("Murray Head",)), 8),
    ]
    for track, expected in cases:
        r = m.match(track)
        assert r.video and r.video.musicvideoid == expected, (track, r)


def test_no_false_match():
    m = Matcher([v(1, "Queen", "Another One Bites the Dust"), v(2, "Madonna", "Like a Prayer")])
    assert m.match(Track("Like a Virgin", ("Madonna",))).video is None
    assert m.match(Track("Another One Bites the Dust", ("Michael Jackson",))).video is None
