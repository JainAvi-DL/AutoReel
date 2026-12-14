from pathlib import Path

from reelforge.stages import video


def test_extract_number_with_unit():
    assert video._extract_number("Satellite clocks gain about 45.8 μs/day.") == ("45.8", "μs/day")
    assert video._extract_number("Satellite clocks gain about 45.8 microseconds per day.") == ("45.8", "")
    assert video._extract_number("Accuracy is about 5 meters horizontally.") == ("5", "meters")
    assert video._extract_number("No numbers here.") is None


def test_make_visual_number_card():
    visual = video.make_visual(
        "GPS",
        "Satellite clocks gain about 45.8 μs/day because of relativity.",
        720,
        1280,
    )

    assert visual["kind"] == "number"
    assert visual["label"] == "number · 45.8μs/day"
    assert visual["image"].size == (720, 1280)
    assert visual["image"].mode == "RGBA"


def test_make_visual_process_and_concept():
    process = video.make_visual(
        "GPS",
        "Receivers use timing signals to calculate position.",
        720,
        1280,
    )
    concept = video.make_visual(
        "Noise cancelling",
        "Headphones create an inverted sound wave.",
        720,
        1280,
    )

    assert process["kind"] == "process"
    assert concept["kind"] == "concept"


def test_build_visuals_only_for_gradient_scenes():
    colors = video.THEMES["ocean"]
    bgs = [video.GradientBG(colors, 720, 1280, seed=i) for i in range(4)]
    script = {
        "scenes": [
            {"narration": "First scene", "visual_keyword": "gps"},
            {"narration": "Second scene", "visual_keyword": "satellite"},
        ],
    }
    topic = {
        "topic": "GPS",
        "research": {"facts": [
            {"text": "GPS satellites broadcast timing signals across orbit."},
            {"text": "Receivers use timing signals to calculate position."},
        ]},
    }

    visuals = video.build_visuals(topic, script, bgs, 720, 1280)

    assert visuals[0] is None  # hook
    assert visuals[1]["kind"] == "concept"
    assert visuals[2]["kind"] == "process"
    assert visuals[3] is None  # CTA


def test_phrase_caption_draws_without_word_karaoke():
    from PIL import Image

    image = Image.new("RGBA", (720, 1280), (0, 0, 0, 0))
    video.draw_phrase_caption(image, "This is a clean phrase caption", 1.0)

    assert image.getbbox() is not None


def test_render_honours_scene_and_render_settings(tmp_path, monkeypatch):
    import wave

    wav_path = tmp_path / "voice.wav"
    with wave.open(str(wav_path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes(b"\x00\x00\x00\x00" * 48000 * 2)

    monkeypatch.setattr(video, "synthesize", lambda ctx, text, wd: (wav_path, 2.0, []))
    monkeypatch.setattr(video, "fetch_pexels_video", lambda *args: None)
    monkeypatch.setattr(video, "fetch_pexels", lambda *args: None)

    class Ctx:
        cfg = {"video": {
            "width": 720, "height": 1280, "fps": 10, "voice": "test", "voice_rate": "+0%",
            "theme": "auto", "caption_mode": "phrase", "use_stock_video": False,
            "music_volume": 0.12, "generated_visuals": True, "robot_host": False,
            "transition_seconds": 0, "show_titles": False, "show_emoji": False,
            "show_progress_bar": False, "caption_words": 4, "crf": 30,
        }}
        workdir = tmp_path
        def step(self, *args, **kwargs): pass
        def log(self, *args, **kwargs): pass
        def progress(self, *args, **kwargs): pass
        def preview(self): pass
        def partial(self, *args, **kwargs): pass

    script = {
        "hook": "A short hook.",
        "hook_on_screen": "HOOK",
        "hook_style": "question",
        "scenes": [
            {"narration": "One useful fact.", "on_screen_text": "Fact", "visual_keyword": "science", "emoji": ""},
            {"narration": "Another useful fact.", "on_screen_text": "Fact two", "visual_keyword": "data", "emoji": ""},
        ],
        "cta": "Follow for more.",
        "loop_line": "",
    }

    result = video.render(Ctx(), {"topic": "Science", "research": {"facts": []}}, script, "Test")

    assert Path(result["video_path"]).exists()
    assert result["fps"] == 10
    assert result["plan"]["caption_mode"] == "phrase"