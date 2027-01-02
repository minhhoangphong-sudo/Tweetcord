"""Configurable, health-ranked OpenAI-compatible vision fallback providers."""
import json
import os
import time
from openai import AsyncOpenAI

class VisionFallbackPool:
    """Rank configured vision endpoints by recent request health."""
    def __init__(self, providers):
        self.providers = providers

    @classmethod
    def from_env(cls):
        raw = os.getenv("AI_VISION_FALLBACKS", "").strip()
        if not raw:
            return cls([])
        try:
            config = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RuntimeError("AI_VISION_FALLBACKS must contain valid JSON") from exc
        if not isinstance(config, list):
            raise RuntimeError("AI_VISION_FALLBACKS must be a JSON array")
        providers = []
        for index, item in enumerate(config):
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or f"vision-fallback-{index + 1}")
            base_url, model, key_env = item.get("base_url"), item.get("model"), item.get("api_key_env")
            if not all(isinstance(v, str) and v.strip() for v in (base_url, model, key_env)):
                raise RuntimeError(f"Vision fallback {name!r} requires base_url, model, and api_key_env")
            api_key = os.getenv(key_env)
            if not api_key:
                print(f"Vision fallback {name} skipped: {key_env} is unset", flush=True)
                continue
            providers.append({
                "name": name, "model": model,
                "client": AsyncOpenAI(base_url=base_url, api_key=api_key),
                "failures": 0, "successes": 0, "cooldown_until": 0.0, "latency": None,
            })
        return cls(providers)

    def ordered(self):
        """Move cooling-down and repeatedly failing models behind healthier ones."""
        now = time.monotonic()
        return sorted(self.providers, key=lambda p: (
            p["cooldown_until"] > now, p["failures"], -p["successes"],
            p["latency"] if p["latency"] is not None else float("inf"),
        ))

    @staticmethod
    def _record_latency(provider, latency_seconds):
        """Maintain an exponential moving average of request duration."""
        if latency_seconds is None:
            return
        try:
            sample = float(latency_seconds)
        except (TypeError, ValueError):
            return
        if not (0 <= sample < float("inf")):
            return
        previous = provider.get("latency")
        provider["latency"] = sample if previous is None else (0.8 * previous + 0.2 * sample)

    def record_failure(self, provider, latency_seconds=None):
        self._record_latency(provider, latency_seconds)
        provider["failures"] += 1
        delay = min(300, 15 * (2 ** min(provider["failures"] - 1, 4)))
        provider["cooldown_until"] = time.monotonic() + delay

    def record_success(self, provider, latency_seconds=None):
        self._record_latency(provider, latency_seconds)
        provider["successes"] += 1
        provider["failures"] = max(0, provider["failures"] - 1)
        provider["cooldown_until"] = 0.0
