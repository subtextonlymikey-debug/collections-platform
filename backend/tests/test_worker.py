from __future__ import annotations

import os
import time

from app.worker import heartbeat_is_fresh


def test_missing_heartbeat_is_unhealthy(tmp_path):
    assert heartbeat_is_fresh(tmp_path / "nope") is False


def test_fresh_heartbeat_is_healthy(tmp_path):
    beat = tmp_path / "beat"
    beat.touch()
    assert heartbeat_is_fresh(beat, max_age=60) is True


def test_stale_heartbeat_is_unhealthy(tmp_path):
    beat = tmp_path / "beat"
    beat.touch()
    old = time.time() - 600
    os.utime(beat, (old, old))
    assert heartbeat_is_fresh(beat, max_age=60) is False
