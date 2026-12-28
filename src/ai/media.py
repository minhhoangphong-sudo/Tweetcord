import io

from PIL import Image

MAX_VISUALS = 5     # GIFs, emoji and stickers looked at per request
MAX_GIF_BYTES = 15 * 1024 * 1024
MAX_FRAMES = 8      # frames sampled from an animation
TILE_SIZE = 256


def render_frames(data: bytes) -> tuple[bytes, int]:
    """Turn an image or animation into one PNG. Returns (png, number of frames shown)."""
    with Image.open(io.BytesIO(data)) as img:
        total = getattr(img, "n_frames", 1)
        count = min(total, MAX_FRAMES)
        picks = [round(i * (total - 1) / max(count - 1, 1)) for i in range(count)]
        frames = []
        for index in picks:
            img.seek(index)
            frame = img.convert("RGBA")
            frame.thumbnail((TILE_SIZE, TILE_SIZE))
            frames.append(frame)

    width, height = frames[0].size
    cols = min(len(frames), 4)
    rows = (len(frames) + cols - 1) // cols
    gap = 4
    sheet = Image.new("RGB", (cols * (width + gap) - gap, rows * (height + gap) - gap), "gray")
    for i, frame in enumerate(frames):
        tile = Image.new("RGBA", frame.size, "white")
        tile.alpha_composite(frame)
        sheet.paste(tile, ((i % cols) * (width + gap), (i // cols) * (height + gap)))
    out = io.BytesIO()
    sheet.save(out, format="PNG")
    return out.getvalue(), len(frames)
