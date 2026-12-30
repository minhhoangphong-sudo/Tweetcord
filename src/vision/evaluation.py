"""Small provider-neutral harness for comparing vision-capable chat models.

Callers supply their existing OpenAI-compatible client, image bytes and prompts.
The harness returns raw model answers for human review; it does not pretend that
a successful HTTP response is an accurate identification.
"""
import base64


async def evaluate_vision_models(client, cases: list[dict], models: list[str]) -> list[dict]:
    """Run each image/prompt case against each model using the same input.

    Each case requires: name, image_bytes, mime_type, and prompt.
    No image data is written to disk or included in the returned report.
    """
    results = []
    for case in cases:
        encoded = base64.b64encode(case["image_bytes"]).decode("ascii")
        image_url = f"data:{case['mime_type']};base64,{encoded}"
        for model in models:
            entry = {"case": case["name"], "requested_model": model}
            try:
                response = await client.chat.completions.create(
                    model=model,
                    messages=[{
                        "role": "user",
                        "content": [
                            {"type": "text", "text": case["prompt"]},
                            {"type": "image_url", "image_url": {"url": image_url}},
                        ],
                    }],
                )
                entry["reported_model"] = getattr(response, "model", None) or "not reported"
                entry["answer"] = response.choices[0].message.content or ""
                entry["status"] = "success"
            except Exception as exc:
                status = getattr(exc, "status_code", None)
                entry["status"] = f"HTTP {status}" if status else type(exc).__name__
                entry["error"] = str(exc)[:300]
            results.append(entry)
    return results
