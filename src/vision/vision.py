"""Image, GIF, custom emoji and sticker preparation for the AI vision model."""
import asyncio
import base64
import functools
import re
from urllib.parse import urlparse

import aiohttp
import discord

from src.ai.media import MAX_GIF_BYTES, MAX_VISUALS, render_frames

IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp"}
MAX_IMAGES = 3
MAX_IMAGE_BYTES = 5 * 1024 * 1024
CUSTOM_EMOJI = re.compile(r"<(a?):(\w+):(\d+)>")


async def fetch_proxied(url: str) -> bytes:
    """Download from Discord's media proxy only, never from an address a user typed."""
    host = urlparse(url).hostname or ""
    if not host.endswith(".discordapp.net"):
        raise ValueError(f"not a Discord proxy address: {host}")
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
        async with session.get(url, allow_redirects=False) as resp:
            resp.raise_for_status()
            data = bytearray()
            async for chunk in resp.content.iter_chunked(65536):
                data += chunk
                if len(data) > MAX_GIF_BYTES:
                    raise ValueError("file is too large")
    return bytes(data)


async def read_visuals(bot: discord.Client, messages: list[tuple[str, discord.Message]], first_number: int) -> tuple[list[dict], list[str]]:
    """Collect emoji/sticker images and a text note describing each one."""
    items = []
    for where, msg in messages:
        for att in msg.attachments:
            if (att.content_type or "").startswith("image/gif"):
                ok = att.size <= MAX_GIF_BYTES
                items.append((f"GIF file '{att.filename}' in {where}", att.read if ok else None))
        for number, embed in enumerate(msg.embeds, 1):
            if embed.type == "image":
                url = embed.thumbnail.proxy_url or embed.image.proxy_url
                label = f"linked image/GIF #{number} in {where}"
            elif embed.type == "gifv":
                url = embed.thumbnail.proxy_url
                label = f"still preview of linked GIF #{number} in {where}"
            else:
                continue
            if url:
                items.append((label, functools.partial(fetch_proxied, url)))
        for animated, name, emoji_id in CUSTOM_EMOJI.findall(msg.content):
            ext = "gif" if animated else "png"
            asset = discord.PartialEmoji.with_state(bot._connection, name=name, animated=bool(animated), id=int(emoji_id))
            items.append((f"custom {ext.upper()} emoji :{name}: in {where}", asset.read))
        for sticker in msg.stickers:
            lottie = sticker.format is discord.StickerFormatType.lottie
            items.append((f"sticker '{sticker.name}' in {where}", None if lottie else sticker.read))

    blocks, notes, seen = [], [], set()
    for description, read in items:
        if description in seen:
            continue
        seen.add(description)
        if read is None or len(blocks) >= MAX_VISUALS:
            notes.append(f"[There is a {description}; you only know its name.]")
            continue
        try:
            png, frames = await asyncio.to_thread(render_frames, await read())
        except Exception as exc:
            print(f"Couldn't read {description}: {exc}", flush=True)
            notes.append(f"[There is a {description}; you only know its name.]")
            continue
        encoded = base64.b64encode(png).decode()
        blocks.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{encoded}"}})
        motion = f", an animation shown as {frames} frames read left to right, top to bottom" if frames > 1 else ""
        notes.append(f"[Image {first_number + len(blocks) - 1} is the {description}{motion}.]")
    return blocks, notes


async def read_images(message: discord.Message) -> list[dict]:
    """Download image attachments and return them as OpenAI-style image blocks."""
    blocks = []
    for att in message.attachments:
        mime = (att.content_type or "").split(";")[0].strip().lower()
        if mime not in IMAGE_TYPES or att.size > MAX_IMAGE_BYTES:
            continue
        try:
            data = await att.read()
        except Exception as exc:
            print(f"Couldn't download attachment: {exc}", flush=True)
            continue
        encoded = base64.b64encode(data).decode()
        blocks.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}})
        if len(blocks) >= MAX_IMAGES:
            break
    return blocks
