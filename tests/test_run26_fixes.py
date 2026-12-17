"""Runs 24-26 review: IPv6 waits, parallel trend sources, word timing after "v2.6.0", the Edge TTS
retry, Stop, numbers that match the voice, number labels, 3D model words, text pictures, credits."""
import socket
import subprocess
import time
from types import SimpleNamespace

import imageio_ffmpeg
import pytest

from reelforge import factcheck, htmlvideo, media, net, orchestrator, qa, visuals
from reelforge.stages import trends, video


# ---------------------------------------------------------------- network: IPv4 when IPv6 is dead

def test_ipv6_addresses_are_skipped_when_ipv6_does_not_work(monkeypatch):
    v6 = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:db8::1", 443, 0, 0))
    v4 = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.1", 443))
    monkeypatch.setattr(net, "_original", lambda *a, **k: [v6, v6, v4])
    monkeypatch.setattr(net, "_probe", lambda: False)
    net._state.update(ipv6=None, checked=0.0)
    assert net._getaddrinfo("generativelanguage.googleapis.com", 443) == [v4]
    monkeypatch.setattr(net, "_probe", lambda: True)
    net._state.update(ipv6=None, checked=0.0)
    assert net._getaddrinfo("x", 443) == [v6, v6, v4]                  # IPv6 works: nothing changes
    monkeypatch.setattr(net, "_original", lambda *a, **k: [v6])
    net._state.update(ipv6=False, checked=time.time())
    assert net._getaddrinfo("v6-only.example", 443) == [v6]            # no IPv4 address: keep IPv6
    net._state.update(ipv6=None, checked=0.0)


def test_trend_sources_are_fetched_at_the_same_time(monkeypatch):
    def slow(name):
        def fn(*a):
            time.sleep(0.6)
            return [{"source": name, "title": f"{name} story", "score": 50, "url": ""}]
        return fn
    monkeypatch.setattr(trends, "SOURCES", {n: slow(n) for n in ("google_trends", "reddit", "hackernews",
                                                                  "wikipedia")})
    monkeypatch.setattr(trends.db, "q", lambda *a, **k: [])
    monkeypatch.setattr(trends.db, "insert", lambda *a, **k: None)
    monkeypatch.setattr(trends.llm, "ask_json", lambda **k: (k["fallback"](), "offline"))
    logs = []
    ctx = SimpleNamespace(cfg={"trends": {"sources": ["google_trends", "reddit", "hackernews", "wikipedia"],
                                          "geo": "IN", "topics_per_run": 3, "max_candidates": 5},
                               "channel": {"niche": "tech", "audience": "x"}},
                          run_id=1, step=lambda *a, **k: None, log=lambda m, *a, **k: logs.append(m),
                          decisions=None)
    started = time.time()
    try:
        trends.run(ctx)
    except Exception:
        pass  # what happens after the sources does not matter here
    assert any(m.startswith("Trend sources: 4 signals from 4 sources") for m in logs)
    assert time.time() - started < 2.0                                   # 4 x 0.6 s one after another = 2.4 s


# ---------------------------------------------------------------- word timing

def test_words_stay_in_sync_after_a_version_number():
    words = "Rune changelog v2.6.0 ke mutabik Rust par shift hone se apps fast hue hain".split()
    spoken = ["Rune", "changelog", "v2", ".", "6", ".", "0", "ke", "mutabik", "Rust", "par", "shift", "hone",
              "se", "apps", "fast", "hue", "hain"]
    marks = [{"text": w, "start": 0.4 * k, "end": 0.4 * k + 0.3} for k, w in enumerate(spoken)]
    times = video.align_words(words, marks, 8.0)
    assert times[3][0] == pytest.approx(0.4 * 7)                        # "ke" is the 8th mark
    assert times[-1][0] == pytest.approx(0.4 * 17)                      # the last word keeps its own time
    assert 0.8 <= times[2][0] < times[3][0]                             # v2.6.0 spans its five marks
    assert all(times[i][0] <= times[i + 1][0] for i in range(len(times) - 1))


def test_sync_check_finds_timings_that_run_ahead_of_the_voice():
    good = [(0.35 * k, 0.35 * k + 0.3) for k in range(100)]
    assert qa.sync_check(qa.sync_stats(good, 35.3))["ok"]
    squeezed = [(0.1 * k, 0.1 * k + 0.08) for k in range(60)] + [(6 + 1.5 * k, 7 + 1.5 * k) for k in range(10)]
    assert not qa.sync_check(qa.sync_stats(squeezed, 21.0))["ok"]      # 10 words/s, then slow


# ---------------------------------------------------------------- voice

def _mp3(path):
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    "sine=frequency=220:duration=1", "-ac", "1", str(path)], check=True)


def test_edge_tts_is_retried_before_the_windows_voice(tmp_path, monkeypatch):
    calls = []

    async def flaky(text, voice, rate, pitch, mp3):
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionError("ConnectionClosedBeforeAudio")
        _mp3(mp3)
        return [{"text": "Namaste", "start": 0.1, "end": 0.5}]
    monkeypatch.setattr(video, "_edge_tts", flaky)
    monkeypatch.setattr(video, "TTS_RETRY_WAITS", (0, 0, 0))
    monkeypatch.setattr(video, "_sapi_tts", lambda *a: pytest.fail("the Windows voice must not be used"))
    logs = []
    ctx = SimpleNamespace(cfg={"video": {"voice": "hi-IN-MadhurNeural"}}, log=lambda m, *a, **k: logs.append(m))
    wav, dur, marks = video.synthesize(ctx, "Namaste", tmp_path)
    assert len(calls) == 3 and ctx.voice_engine == "edge" and marks and dur > 0.5
    assert any("after 2 retry" in m for m in logs)


def test_the_windows_voice_is_flagged_for_review():
    flags = orchestrator.quality_flags({"topic": "x", "research": {"facts": [], "quality": {"level": "good"}}},
                                       {"voice_engine": "sapi"}, "gemini", {"research": {"enabled": False}})
    assert any(f.startswith("Voice: Edge TTS failed") for f in flags)


# ---------------------------------------------------------------- stop

def test_stop_ends_the_run_at_its_next_step(monkeypatch):
    assert not orchestrator.stop_run(123)                                # nothing is running
    monkeypatch.setattr(orchestrator, "_run_lock", SimpleNamespace(locked=lambda: True))
    monkeypatch.setattr(orchestrator.events, "publish", lambda *a, **k: None)
    orchestrator._current["run_id"] = 7
    try:
        assert not orchestrator.stop_run(8)                              # another run
        assert orchestrator.stop_run(7)
        with pytest.raises(orchestrator.RunStopped):
            orchestrator.check_stop()
        assert not issubclass(orchestrator.RunStopped, Exception)        # stages' fallbacks cannot swallow it
    finally:
        orchestrator._STOP.clear()
        orchestrator._current["run_id"] = None


class _Stop(BaseException):
    pass


@pytest.mark.skipif(not htmlvideo.available()[0], reason="browser engine not installed")
def test_a_stopped_render_closes_its_browsers_and_leaves_no_parts(tmp_path):
    import wave
    with wave.open(str(tmp_path / "v.wav"), "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(48000); w.writeframes(b"\0\0\0\0" * 48000 * 8)
    grad = {"type": "gradient", "colors": ["#0ea5e9", "#7c3aed", "#ec4899"], "seed": 9}
    comp = {"width": 270, "height": 480, "fps": 10, "duration": 8.0, "transition": 0.2,
            "theme": {"colors": ["#7c3aed", "#ec4899", "#0ea5e9"], "accent": "#ffd60a"},
            "show": {"titles": True, "emoji": True, "progress": True, "robot": False},
            "captions": {"mode": "phrase", "spans": []},
            "scenes": [{"kind": "hook", "start": 0, "end": 8.0, "title": "Stop me", "emoji": "", "bg": grad,
                        "beats": [[0, 8.0]], "visual": None}]}

    def progress(pct, done, total):
        if pct >= 10:
            raise _Stop()
    out = tmp_path / "s.mp4"
    with pytest.raises(_Stop):
        htmlvideo.render(comp, wav=tmp_path / "v.wav", out=out, total=8.0, fps=10, workers=2, on_progress=progress)
    time.sleep(1.0)
    assert not out.exists()
    assert not list(tmp_path.glob("s_part*.mp4"))


# ---------------------------------------------------------------- visuals

def test_the_number_card_shows_the_number_the_voice_says():
    fact = ("In December 2025, Anna's Archive reportedly scraped almost 300 terabytes of data from Spotify, "
            "publishing 256 million rows of track metadata.")
    scene = {"narration": "Pichhle December 2025 mein unhone Spotify se 300 terabytes data scrape kiya.",
             "on_screen_text": "300 terabytes data scraped"}
    assert visuals.scene_number(fact, scene)["value"] == "300"
    assert visuals.scene_errors({"kind": "number_card", "data": {"value": "256"}}, scene, match=0.9)
    assert not visuals.scene_errors({"kind": "number_card", "data": {"value": "300"}}, scene, match=0.9)
    # same value, other unit: "40 MB CPU" is not "40% smaller installers"
    fact2 = "Up to 100x faster, as low as 40 MB CPU / 90 MB GPU, and up to 40% smaller installers."
    mb = {"narration": "Rune ab sirf 40 MB CPU aur 90 MB GPU usage par run karta hai.",
          "on_screen_text": "40MB CPU, 90MB GPU"}
    assert visuals.scene_number(fact2, mb)["unit"] != "%"
    assert visuals.scene_errors({"kind": "number_card", "data": {"value": "40", "unit": "%"}}, mb, match=0.9)


def test_number_labels_skip_prepositions_and_pronouns():
    n = factcheck.best_number("It sought over $5 million in total damages and an injunction.")
    assert n["label"] == "total damages"
    assert factcheck.best_number("17,458 labelled keystrokes over two weeks")["label"] == "labelled keystrokes"
    labels = {(n["value"], n["unit"]): n["label"] for n in factcheck.numbers(
        "Up to 100x faster, as low as 40 MB CPU / 90 MB GPU in Windows Task Manager")}
    assert labels[("40", "MB")] == "CPU" and labels[("90", "MB")] == "GPU"   # was "as low" / "low as MB CPU"


def test_a_word_with_many_meanings_does_not_bring_a_3d_model():
    chess = {"name": "chess", "words": ["chess", "game", "strategy", "board"]}
    assert visuals.match_model({"narration": "Ye internet par censorship ke khilaf ek cat and mouse game hai.",
                                "on_screen_text": "Censorship aur cat-mouse game"}, [chess]) is None
    assert visuals.match_model({"narration": "AI ne chess mein world champion ko haraya.",
                                "on_screen_text": "Chess AI"}, [chess])


def test_pictures_of_text_are_not_used():
    assert media.is_text_image({"title": "Type of Cyberbullying - Constantly Contacting a Child's Internet"})
    assert media.is_text_image({"title": "Cyber security infographic"})
    assert not media.is_text_image({"title": "NYC local thermal anomalies Jan-Apr 2017"})


def test_screenshots_adult_words_and_children_are_never_used():
    assert media.is_text_image({"title": "9K iOS web browser protection", "tags": []})   # software = a screenshot
    assert media.is_text_image({"title": "Some page", "tags": ["screenshot", "k9"]})
    assert not media.is_text_image({"title": "Server room with racks of computers", "tags": ["datacenter"]})
    assert media.is_unsafe({"title": "9K iOS web browser protection", "tags": ["porn filter", "parental"]})
    assert media.is_unsafe({"title": "Fast Motion Smiles", "tags": ["kids", "playground"]})
    assert not media.is_unsafe({"title": "Fugro Discovery crew member monitoring system performance",
                                "tags": ["ship", "computer"]})


def test_abstract_scene_words_do_not_search_photos():
    assert video.photo_query("efficiency speed icon") == ""
    assert video.photo_query("futuristic digital shield") == "shield"
    assert video.photo_query("100x faster speed") == ""


def test_photo_credits_in_the_caption_are_not_unverified_names():
    topic = {"topic": "PHP", "research": {"facts": [{"text": "PHP fixed escapeshellarg."}], "sources": []},
             "source_trend": "PHP"}
    sc = {"hook": "PHP", "scenes": [], "cta": ""}
    credit = "Photo: Server room by KevinD, CC BY 2.0 (https://www.flickr.com/photos/12836528@N00/6990136589)"
    meta = {"title": "PHP bug", "caption": "PHP ka bug.\n\n" + credit, "credits": [credit]}
    assert orchestrator.unverified_names(topic, sc, meta) == []
