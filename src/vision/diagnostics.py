"""Provider-agnostic diagnostics for image requests sent through the AI gateway.

Only metadata is retained: image bytes and message contents are never logged.
"""
import base64
import io
from dataclasses import dataclass, field

from PIL import Image


def _field(value, name, default=None):
    """Read a field from either a dict payload or an OpenAI SDK model."""
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def inspect_image_blocks(messages: list[dict]) -> list[dict]:
    """Describe image data URLs in dict or OpenAI SDK message payloads."""
    found = []
    for message in messages:
        content = _field(message, "content")
        if not isinstance(content, list):
            continue
        for block in content:
            if _field(block, "type") != "image_url":
                continue
            image_url = _field(_field(block, "image_url") or {}, "url", "")
            info = {"mime": "unknown", "bytes": 0, "dimensions": "unknown"}
            if isinstance(image_url, str) and image_url.startswith("data:") and "," in image_url:
                header, encoded = image_url.split(",", 1)
                info["mime"] = header[5:].split(";", 1)[0] or "unknown"
                try:
                    raw = base64.b64decode(encoded, validate=True)
                    info["bytes"] = len(raw)
                    with Image.open(io.BytesIO(raw)) as image:
                        info["dimensions"] = f"{image.width}x{image.height}"
                except Exception:
                    info["decode_error"] = True
            elif isinstance(image_url, str) and image_url.startswith(("https://", "http://")):
                info["mime"] = "remote URL"
            else:
                info["decode_error"] = True
            found.append(info)
    return found


@dataclass
class VisionDiagnostics:
    """One-request trace spanning preprocessing, retries and provider responses."""
    images: list[dict] = field(default_factory=list)
    attempts: list[dict] = field(default_factory=list)
    fallback_without_images: bool = False

    def record_input(self, messages: list[dict]) -> None:
        self.images = inspect_image_blocks(messages)

    def record_success(self, requested_model: str, response_model: str | None, messages: list[dict]) -> None:
        self.attempts.append({
            "requested_model": requested_model,
            "response_model": response_model or "not reported",
            "image_count": len(inspect_image_blocks(messages)),
            "status": "success",
        })

    def record_error(self, requested_model: str, messages: list[dict], error: Exception) -> None:
        status = getattr(error, "status_code", None)
        self.attempts.append({
            "requested_model": requested_model,
            "response_model": "none",
            "image_count": len(inspect_image_blocks(messages)),
            "status": f"HTTP {status}" if status else type(error).__name__,
        })

    def report(self) -> str:
        lines = [
            f"Images prepared: {len(self.images)}",
            "Image metadata: " + (
                "; ".join(
                    f"{item['mime']} {item['dimensions']} ({item['bytes']} bytes)"
                    + (" [decode error]" if item.get("decode_error") else "")
                    for item in self.images
                ) if self.images else "none"
            ),
        ]
        if self.fallback_without_images:
            lines.append("Text-only fallback: yes (image request failed)")
        if not self.attempts:
            lines.append("Provider requests: no completed request recorded")
        else:
            lines.append("Provider request attempts:")
            for index, attempt in enumerate(self.attempts, 1):
                lines.append(
                    f"{index}. requested={attempt['requested_model']}; "
                    f"reported={attempt['response_model']}; "
                    f"images={attempt['image_count']}; status={attempt['status']}"
                )
        lines.append(
            "Note: this records requests visible to Tweetcord. If the configured gateway "
            "performs internal retries or provider switches, only its final response model "
            "or surfaced error is visible unless the gateway exposes its routing trace."
        )
        return "\n".join(lines)
