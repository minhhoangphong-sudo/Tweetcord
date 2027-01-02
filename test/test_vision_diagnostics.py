import base64
import io
from types import SimpleNamespace

from PIL import Image

from src.vision.diagnostics import VisionDiagnostics, inspect_image_blocks


def png_data_url():
    output = io.BytesIO()
    Image.new("RGB", (32, 24), "white").save(output, format="PNG")
    encoded = base64.b64encode(output.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def test_inspect_image_blocks_reports_metadata_without_image_contents():
    messages = [{
        "role": "user",
        "content": [
            {"type": "text", "text": "identify this"},
            {"type": "image_url", "image_url": {"url": png_data_url()}},
        ],
    }]

    info = inspect_image_blocks(messages)

    assert len(info) == 1
    assert info[0]["mime"] == "image/png"
    assert info[0]["dimensions"] == "32x24"
    assert info[0]["bytes"] > 0
    assert "data:" not in str(info)


def test_diagnostics_records_provider_attempts_and_text_only_fallback():
    image_messages = [{
        "role": "user",
        "content": [{"type": "image_url", "image_url": {"url": png_data_url()}}],
    }]
    text_messages = [{"role": "user", "content": "look at the image"}]
    trace = VisionDiagnostics()
    trace.record_input(image_messages)
    trace.record_error("auto", image_messages, type("APIError", (Exception,), {"status_code": 503})("unavailable"))
    trace.fallback_without_images = True
    trace.record_success("auto", "provider/model-fallback", text_messages)

    report = trace.report()

    assert "Images prepared: 1" in report
    assert "HTTP 503" in report
    assert "reported=provider/model-fallback" in report
    assert "images=0" in report
    assert "Text-only fallback: yes" in report



def test_inspect_image_blocks_supports_openai_sdk_message_objects():
    image_block = SimpleNamespace(
        type="image_url",
        image_url=SimpleNamespace(url=png_data_url()),
    )
    message = SimpleNamespace(content=[
        SimpleNamespace(type="text", text="identify this"),
        image_block,
    ])

    info = inspect_image_blocks([message])

    assert len(info) == 1
    assert info[0]["mime"] == "image/png"
    assert info[0]["dimensions"] == "32x24"
    assert info[0]["bytes"] > 0


def test_inspect_image_blocks_supports_mixed_dict_and_sdk_messages():
    sdk_message = SimpleNamespace(content=[
        SimpleNamespace(
            type="image_url",
            image_url=SimpleNamespace(url=png_data_url()),
        )
    ])
    dict_message = {
        "content": [{
            "type": "image_url",
            "image_url": {"url": png_data_url()},
        }]
    }

    info = inspect_image_blocks([sdk_message, dict_message])

    assert len(info) == 2
    assert all(item["mime"] == "image/png" for item in info)
