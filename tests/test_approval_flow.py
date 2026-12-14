from types import SimpleNamespace

from reelforge import orchestrator


class FakeCtx:
    def __init__(self, *args, **kwargs):
        self.steps = []

    def step(self, *args, **kwargs):
        self.steps.append((args, kwargs))


def _patch_common(monkeypatch, reel, updates):
    monkeypatch.setattr(orchestrator.db, "q1", lambda sql, args=(): reel)
    monkeypatch.setattr(orchestrator.db, "update",
                        lambda table, where, **fields: updates.append((table, where, fields)))
    monkeypatch.setattr(orchestrator, "config", SimpleNamespace(load=lambda: {"upload": {}}))
    monkeypatch.setattr(orchestrator, "Ctx", FakeCtx)
    monkeypatch.setattr(orchestrator.events, "publish", lambda *args, **kwargs: None)


def test_approve_moves_to_ready_without_starting_upload(monkeypatch):
    updates = []
    reel = {
        "id": 1,
        "run_id": 10,
        "status": "awaiting_approval",
        "video_path": "E:/tmp/reel.mp4",
        "caption": "old caption",
        "hashtags": "#old",
    }
    _patch_common(monkeypatch, reel, updates)
    monkeypatch.setattr(
        orchestrator.threading,
        "Thread",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("upload must not start")),
    )

    assert orchestrator.approve(1, "new caption", "#new") is True

    assert ("reels", {"id": 1}, {"caption": "new caption"}) in updates
    assert ("reels", {"id": 1}, {"hashtags": "#new"}) in updates
    assert ("reels", {"id": 1}, {"status": "ready_for_upload"}) in updates
    assert ("runs", {"id": 10}, {"status": "ready_for_upload"}) in updates


def test_approve_rejects_reel_that_is_not_awaiting_approval(monkeypatch):
    updates = []
    reel = {"id": 1, "run_id": 10, "status": "published", "video_path": "E:/tmp/reel.mp4"}
    _patch_common(monkeypatch, reel, updates)

    assert orchestrator.approve(1) is False
    assert updates == []


def test_publish_starts_upload_only_from_ready_or_failed(monkeypatch):
    updates = []
    started = []
    reel = {
        "id": 2,
        "run_id": 20,
        "status": "ready_for_upload",
        "video_path": "E:/tmp/reel.mp4",
        "caption": "old caption",
        "hashtags": "#old",
    }
    _patch_common(monkeypatch, reel, updates)

    class FakeThread:
        def __init__(self, target, args, daemon):
            self.target, self.args = target, args

        def start(self):
            started.append((self.target, self.args))

    monkeypatch.setattr(orchestrator.threading, "Thread", FakeThread)

    assert orchestrator.publish(2, "publish caption", "#publish") is True
    assert len(started) == 1
    assert started[0][0] is orchestrator._do_upload
    assert ("reels", {"id": 2}, {"caption": "publish caption"}) in updates
    assert ("reels", {"id": 2}, {"hashtags": "#publish"}) in updates


def test_publish_does_not_start_for_unapproved_reel(monkeypatch):
    updates = []
    reel = {"id": 3, "run_id": 30, "status": "awaiting_approval", "video_path": "E:/tmp/reel.mp4"}
    _patch_common(monkeypatch, reel, updates)
    monkeypatch.setattr(
        orchestrator.threading,
        "Thread",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("upload must not start")),
    )

    assert orchestrator.publish(3) is False