import pytest

from src.vision.routing import VisionFallbackPool


def provider(name, *, failures=0, successes=0, latency=None, cooldown=0.0):
    return {
        "name": name,
        "failures": failures,
        "successes": successes,
        "latency": latency,
        "cooldown_until": cooldown,
    }


def test_success_records_latency_and_updates_moving_average():
    item = provider("fast")
    pool = VisionFallbackPool([item])

    pool.record_success(item, 0.5)
    assert item["latency"] == pytest.approx(0.5)
    assert item["successes"] == 1

    pool.record_success(item, 1.5)
    assert item["latency"] == pytest.approx(0.7)
    assert item["successes"] == 2


def test_failure_records_latency_and_applies_cooldown(monkeypatch):
    monkeypatch.setattr("src.vision.routing.time.monotonic", lambda: 100.0)
    item = provider("unhealthy")
    pool = VisionFallbackPool([item])

    pool.record_failure(item, 2.0)

    assert item["latency"] == pytest.approx(2.0)
    assert item["failures"] == 1
    assert item["cooldown_until"] == pytest.approx(115.0)


def test_ordering_uses_latency_after_health_counters(monkeypatch):
    monkeypatch.setattr("src.vision.routing.time.monotonic", lambda: 100.0)
    slower = provider("slower", successes=3, latency=1.2)
    faster = provider("faster", successes=3, latency=0.3)
    pool = VisionFallbackPool([slower, faster])

    assert [item["name"] for item in pool.ordered()] == ["faster", "slower"]


def test_cooldown_provider_is_ranked_after_healthy_provider(monkeypatch):
    monkeypatch.setattr("src.vision.routing.time.monotonic", lambda: 100.0)
    cooling = provider("cooling", cooldown=110.0)
    healthy = provider("healthy", latency=4.0)
    pool = VisionFallbackPool([cooling, healthy])

    assert [item["name"] for item in pool.ordered()] == ["healthy", "cooling"]


def test_invalid_latency_sample_is_ignored():
    item = provider("provider")
    pool = VisionFallbackPool([item])

    pool.record_success(item, float("nan"))

    assert item["latency"] is None
    assert item["successes"] == 1
