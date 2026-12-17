"""Runs 22-23 review: the Google Trends link, photo licences and photo cards, the comment card,
repeated titles, the hook photo query, and beat changes that never overlap two cards."""
import subprocess
import wave
from pathlib import Path
from types import SimpleNamespace

import imageio_ffmpeg
import pytest
from PIL import Image

from reelforge import decisions, htmlvideo, icons, media, visuals
from reelforge.stages import trends, video

ICONS = icons.available()


# ---------------------------------------------------------------- trends and source page

class _Entry(dict):  # feedparser entries allow e["x"], e.get("x") and e.title
    title = property(lambda self: self["title"])


def test_google_trends_links_to_the_news_article(monkeypatch):
    entry = _Entry({"title": "mumbai temperature", "ht_approx_traffic": "2000+",
                    "link": "https://trends.google.com/trending/rss?geo=IN",
                    "ht_news_item_url": "https://news.example/mumbai-cold-morning",
                    "ht_news_item_title": "Mumbai records its coldest December morning"})
    monkeypatch.setattr(trends.feedparser, "parse", lambda url: SimpleNamespace(entries=[entry]))
    item = trends._google_trends("IN")[0]
    assert item["url"] == "https://news.example/mumbai-cold-morning"
    assert "coldest December morning" in item["extra"]


def test_a_feed_is_never_screenshotted():
    # (screenshot_page itself is replaced by an offline stub in conftest; it refuses FEED_URL first)
    for url in ("https://trends.google.com/trending/rss?geo=IN", "https://site.example/feed/",
                "https://site.example/news.xml", "https://site.example/atom"):
        assert media.FEED_URL.search(url), url
    for url in ("https://blog.google/innovation-and-ai/gemini-titanium/", "https://news.example/rss-reader-review",
                "https://www.livehindustan.com/international/bangladeshi-leaders-201797430665412.html"):
        assert not media.FEED_URL.search(url), url


# ---------------------------------------------------------------- photo licences

def _meta(code, name):
    return {"License": {"value": code}, "LicenseShortName": {"value": name}}


def test_commons_licences():
    assert media.commons_licence(_meta("cc-by-4.0", "CC BY 4.0")) == ("by", "CC BY 4.0")
    assert media.commons_licence(_meta("pd", "Public domain"))[0] == "pdm"
    assert media.commons_licence(_meta("cc0", "CC0"))[0] == "pdm"
    assert media.commons_licence(_meta("cc-by-sa-4.0", "CC BY-SA 4.0")) is None   # conditions on the reel
    assert media.commons_licence(_meta("cc-by-nc-2.0", "CC BY-NC 2.0")) is None
    media.ALLOW_CREDIT[0] = False
    try:
        assert media.commons_licence(_meta("cc-by-4.0", "CC BY 4.0")) is None   # credit_photos off
    finally:
        media.ALLOW_CREDIT[0] = True


def test_only_cc_by_photos_get_a_caption_credit():
    by = {"licence": "BY", "licence_name": "CC BY 2.0", "title": "Mumbai Skyline", "creator": "A. Sarda",
          "page": "https://flickr.example/1"}
    assert media.credit_line(by) == "Photo: Mumbai Skyline by A. Sarda, CC BY 2.0 (https://flickr.example/1)"
    assert media.credit_line({"licence": "CC0", "title": "x"}) == ""
    assert media.credit_line({"licence": "PDM"}) == ""
    assert media.credit_line({"licence": "NASA (public domain)"}) == ""


def test_a_percentage_is_labelled_by_the_comparison_after_it():
    from reelforge import factcheck
    n = factcheck.best_number("Titanium improves over other Gemini models with 16% fewer tool calls than Neon.")
    assert (n["value"], n["unit"], n["label"]) == ("16", "%", "fewer tool calls")
    assert factcheck.best_number("81.4% had at least one major error")["label"] == "major error"


def test_the_hook_photo_must_be_about_the_reel_not_only_share_its_name(tmp_path, monkeypatch):
    ball = {"provider": "openverse", "url": "https://x/ball.jpg", "title": "Oregon Space Ball from the Gemini "
            "spacecraft equipment module", "tags": ["titanium", "nasa"], "width": 2000, "height": 2000,
            "licence": "CC0", "page": "p1", "creator": "NASA"}
    lab = {**ball, "url": "https://x/lab.jpg", "title": "Gemini Titanium AI model security lab",
           "tags": ["cybersecurity"], "page": "p2"}
    monkeypatch.setattr(media, "search_openverse", lambda q, limit=12: [ball, lab])
    monkeypatch.setattr(media, "download_photo", lambda item, path, seconds=25.0: path.write_bytes(b"x"))
    ctx = SimpleNamespace(decisions=decisions.Decisions(), log=lambda *a, **k: None)
    topic = {"topic": "Gemini Titanium: Google's new cybersecurity AI model", "source_trend": "Gemini Titanium"}
    got = media.find_photo(ctx, video.hook_query(topic), "scene 0", tmp_path, context=video.hook_context(topic))
    assert got is not None and got.name.startswith("free_")
    assert ctx.decisions.records[-1]["chosen"][0].startswith("openverse: Gemini Titanium AI model")
    monkeypatch.setattr(media, "search_openverse", lambda q, limit=12: [ball])
    assert media.find_photo(ctx, "gemini titanium", "scene 0", tmp_path / "n", context=video.hook_context(topic)) is None


def test_hook_photo_searches_the_trend_name_not_the_headline():
    topic = {"topic": "The Architecture of 'Gemini Titanium' and the Future of Multimodal Models",
             "source_trend": "Gemini Titanium"}
    assert video.hook_query(topic) == "gemini titanium"
    long = {"topic": "Mumbai heat islands", "source_trend": "Why Mumbai is getting hotter every single year now"}
    assert video.hook_query(long) == video.photo_query("Mumbai heat islands")


# ---------------------------------------------------------------- repeated titles and photo cards

def test_a_headline_that_repeats_the_title_is_not_beat_two():
    number = {"kind": "number_card", "data": {"value": "5", "unit": "x", "label": "verified vulnerabilities"}}
    echo = {"kind": "headline", "data": {"text": "5X ZYADA VULNERABILITIES"}}
    assert visuals.repeats_title(echo, "5x zyada vulnerabilities", number)
    assert visuals.repeats_title({"kind": "headline", "data": {"text": "1962: 7.4°C RECORD"}}, "1962: 7.4°C RECORD")
    assert not visuals.repeats_title({"kind": "headline", "data": {"text": "Chromium mein 140 flaws"}},
                                     "5x zyada vulnerabilities", number)


def _card():
    return {"kind": "photo", "data": {"src": "file:///x.jpg"}, "photo": True}


def test_a_photo_card_goes_before_words_and_after_numbers():
    head = {"kind": "headline", "data": {"text": "URBAN HEAT ISLAND"}, "scene_index": 4, "options": [1],
            "alternates": [{"kind": "headline", "data": {"text": "buildings garmi"}, "beat_card": True}]}
    assert video.place_photo_card(head, _card(), 3, "Mumbai heat")
    assert [p["kind"] for p in [head] + head["alternates"]] == ["photo", "headline", "headline"]
    assert head["scene_index"] == 4 and head["options"] == [1]
    # The same words as the title above the photo: the echo goes when the beats are covered.
    echo = {"kind": "headline", "data": {"text": "URBAN HEAT ISLAND"}, "scene_index": 4,
            "alternates": [{"kind": "headline", "data": {"text": "buildings garmi"}, "beat_card": True}]}
    assert video.place_photo_card(echo, _card(), 2, "URBAN HEAT ISLAND")
    assert [p["data"]["text"] if p["kind"] == "headline" else "photo" for p in [echo] + echo["alternates"]] == \
        ["photo", "buildings garmi"]
    number = {"kind": "number_card", "data": {"value": "7.4"}, "scene_index": 2,
              "alternates": [{"kind": "headline", "data": {"text": "a"}, "beat_card": True},
                             {"kind": "headline", "data": {"text": "b"}, "beat_card": True}]}
    assert not video.place_photo_card(dict(number), _card(), 1)          # one beat: the number stays alone
    assert video.place_photo_card(number, _card(), 3)
    assert [p["kind"] for p in [number] + number["alternates"]] == ["number_card", "photo", "headline"]


@pytest.mark.skipif(not ICONS, reason="icon library not fetched")
def test_record_is_a_trophy_not_a_voicemail_tape():
    assert icons.match("record")["name"] == "trophy"
    assert icons.named("heart")["svg"]


@pytest.mark.skipif(not ICONS, reason="icon library not fetched")
def test_the_ending_is_a_comment_card_with_a_recap():
    plan_scenes = [{"i": 0, "kind": "hook", "title": "Hook"},
                   {"i": 1, "kind": "scene", "title": "TROPICAL CLIMATE"},
                   {"i": 2, "kind": "scene", "title": "1962: 7.4°C RECORD"},
                   {"i": 3, "kind": "scene", "title": "URBAN HEAT ISLAND"},
                   {"i": 4, "kind": "scene", "title": "SENSORS MAPPING HEAT"},
                   {"i": 5, "kind": "cta", "title": "COMMENT YOUR AREA"}]
    plan = [None, {"scene_index": 1, "kind": "headline"}, {"scene_index": 2, "kind": "number_card"},
            {"scene_index": 3, "kind": "headline"}, {"scene_index": 4, "kind": "timeline"}, None]
    script = {"cta": "Kya aapka area bhi heat island ban chuka hai? Comments mein batao."}
    entry = video.cta_card_entry(script, plan_scenes, plan, "COMMENT YOUR AREA", 4.2)
    assert entry["kind"] == "cta"
    # data scenes first, then shown in the reel's order
    assert entry["data"]["recap"] == ["TROPICAL CLIMATE", "1962: 7.4°C RECORD", "SENSORS MAPPING HEAT"]
    assert entry["data"]["question"] == "Kya aapka area bhi heat island ban chuka hai?"
    assert all(entry["data"]["icons"][k] for k in ("like", "comment", "share", "save"))


# ---------------------------------------------------------------- the browser draws them

def _silence(path: Path, seconds: float) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes(b"\x00\x00\x00\x00" * int(48000 * seconds))
    return path


def _frame(video_path: Path, t: float, out: Path) -> Image.Image:
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-ss", str(t), "-i",
                    str(video_path), "-frames:v", "1", str(out)], check=True)
    return Image.open(out).convert("RGB")


@pytest.mark.skipif(not htmlvideo.available()[0], reason="browser engine not installed")
def test_photo_and_comment_cards_render(tmp_path):
    photo = tmp_path / "photo.jpg"
    Image.new("RGB", (1200, 800), (220, 40, 40)).save(photo)
    tick = (icons.named("circle-check") or {}).get("svg", "") if ICONS else ""
    grad = {"type": "gradient", "colors": ["#0ea5e9", "#7c3aed", "#ec4899"], "seed": 9}
    comp = {
        "width": 270, "height": 480, "fps": 10, "duration": 4.0, "transition": 0.2,
        "theme": {"colors": ["#7c3aed", "#ec4899", "#0ea5e9"], "accent": "#ffd60a"},
        "show": {"titles": True, "emoji": True, "progress": True, "robot": False},
        "captions": {"mode": "phrase", "spans": []},
        "scenes": [
            {"kind": "scene", "start": 0, "end": 2.0, "title": "A photo", "emoji": "", "bg": grad,
             "beats": [[0, 1.0], [1.0, 2.0]],
             "visual": {"kind": "photo", "label": "Photo", "source_title": "",
                        "data": {"src": photo.resolve().as_uri(), "credit": "Photo: Test · CC BY 2.0"},
                        "alts": [{"kind": "headline", "label": "h", "source_title": "",
                                  "data": {"text": "Second card", "keyword": ""}}]}},
            {"kind": "cta", "start": 2.0, "end": 4.0, "title": "Comment karo", "emoji": "", "bg": grad,
             "beats": [[2.0, 4.0]],
             "visual": {"kind": "cta", "label": "Comment card", "source_title": "",
                        "data": {"text": "Comment karo", "question": "Aapka area?", "recap": ["One", "Two"],
                                 "icons": {"tick": tick, "comment": tick}, "seconds": 2.0}, "alts": []}},
        ],
    }
    wav = _silence(tmp_path / "v.wav", 4.2)
    out = tmp_path / "p.mp4"
    htmlvideo.render(comp, wav=wav, out=out, total=4.0, fps=10)
    shown = _frame(out, 0.8, tmp_path / "a.png")      # photo card open, Ken Burns running
    r, g, b = shown.getpixel((135, 220))
    assert r > 150 and g < 110 and b < 110             # the red photo fills the card's middle
    swap = _frame(out, 1.1, tmp_path / "b.png")        # beat 2: the photo has left, the headline not yet in
    assert sum(swap.getpixel((135, 220))) < sum(shown.getpixel((135, 220)))
    ending = _frame(out, 3.6, tmp_path / "c.png")
    assert ending.getbbox() is not None
