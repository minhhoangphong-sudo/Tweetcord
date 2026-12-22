import base64
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands
from openai import AsyncOpenAI

# The character profile (system prompt). Keep ai_profile.md next to this file,
# or point AI_PROFILE_PATH at another file.
PROFILE_PATH = Path(os.getenv("AI_PROFILE_PATH", Path(__file__).with_name("ai_profile.md")))

# How much conversation the bot remembers per user per channel (1 turn = 1 question + 1 answer).
MEMORY_TURNS = int(os.getenv("AI_MEMORY_TURNS", "10"))
MEMORY_MAX_CHARS = 1500  # each saved message is cut to this length

# Set AI_DEBUG=on in .env to show the real error in the reply (turn it off afterwards).
AI_DEBUG = os.getenv("AI_DEBUG", "off").strip().lower() in ("on", "1", "true", "yes")

# Images the bot can look at (needs a vision-capable model enabled in FreeLLMAPI).
IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
MAX_IMAGES = 3
MAX_IMAGE_BYTES = 5 * 1024 * 1024  # skip anything bigger than 5 MB

# Web search through FreeLLMAPI's /v1/search endpoint (needs a search key added in its dashboard).
# Set AI_WEB_SEARCH=off in .env to turn it off.
WEB_SEARCH = os.getenv("AI_WEB_SEARCH", "on").strip().lower() not in ("off", "0", "false", "no")
SEARCH_MAX_RESULTS = 5
MAX_TOOL_ROUNDS = 3
SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "web_search",
        "description": (
            "Search the web for current or factual information you are not sure about "
            "(news, recent events, prices, versions, anything that may have changed)."
        ),
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "A short search query."}},
            "required": ["query"],
        },
    },
}

# Discord messages max out at 2000 characters, so ask the model to stay under that.
DISCORD_NOTE = (
    "\n\n# Platform\n"
    "- You are replying in Discord. Keep each reply under 1800 characters, even when the topic is exciting.\n"
    "- If you used web search, briefly say where the information came from.\n"
    "- You can see the most recent messages of your conversation with this user in this channel. "
    "You do not keep any other long-term notes, and the user can clear this history with /forget."
)


def load_profile() -> str:
    try:
        return PROFILE_PATH.read_text(encoding="utf-8").strip() + DISCORD_NOTE
    except OSError as e:
        print(f"Couldn't read AI profile at {PROFILE_PATH}: {e}", flush=True)
        return ""


# The model has no clock, so the bot tells it the time on every request.
# AI_UTC_OFFSET is in hours; 7 is Vietnam time.
UTC_OFFSET = float(os.getenv("AI_UTC_OFFSET", "7"))


def time_note() -> str:
    now = datetime.now(timezone(timedelta(hours=UTC_OFFSET)))
    return (
        "# Current date and time\n"
        f"It is {now:%A, %d %B %Y, %H:%M} (UTC{UTC_OFFSET:+g}). "
        "Use this whenever time or date matters and never guess it. "
        "For times in other places, convert from this; if unsure of the time zone, say so."
    )


def split_message(text: str, limit: int = 2000) -> list[str]:
    """Split a long answer into Discord-sized parts without cutting words in half.

    Breaks at a paragraph if possible, then a line, then a sentence, then a space.
    """
    parts = []
    text = text.strip()
    while len(text) > limit:
        window = text[:limit]
        cut = 0
        for sep in ("\n\n", "\n", ". ", "! ", "? ", "。", " "):
            pos = window.rfind(sep)
            # ignore break points so early that the part would be tiny
            if pos >= limit // 2:
                cut = pos + len(sep)
                break
        cut = cut or limit  # one huge unbroken string: hard cut
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip("\n ")
    if text:
        parts.append(text)
    return parts


async def turso(sql: str, args: tuple = ()) -> list:
    """Run one SQL statement through Turso's HTTP API and return the rows."""
    url = os.environ["TURSO_DATABASE_URL"].replace("libsql://", "https://").rstrip("/")
    headers = {"Authorization": f"Bearer {os.environ['TURSO_AUTH_TOKEN']}"}
    stmt = {"sql": sql, "args": [{"type": "text", "value": str(a)} for a in args]}
    body = {"requests": [{"type": "execute", "stmt": stmt}, {"type": "close"}]}

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
        async with session.post(f"{url}/v2/pipeline", json=body, headers=headers) as resp:
            resp.raise_for_status()
            data = await resp.json()

    result = data["results"][0]
    if result["type"] != "ok":
        raise RuntimeError(result["error"]["message"])
    return result["response"]["result"]["rows"]


class AI(commands.Cog):
    ai = app_commands.Group(
        name="ai",
        description="AI chat settings",
        guild_only=True,
        default_permissions=discord.Permissions(administrator=True),
    )

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.disabled: set[int] = set()
        self.system_prompt = load_profile()
        self.client = AsyncOpenAI(
            base_url=os.getenv("AI_BASE_URL", "http://localhost:3001/v1"),
            api_key=os.getenv("AI_API_KEY", "missing"),
        )

    async def cog_load(self):
        await turso("CREATE TABLE IF NOT EXISTS ai_disabled (guild_id TEXT PRIMARY KEY)")
        await turso(
            "CREATE TABLE IF NOT EXISTS ai_memory ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL, "
            "role TEXT NOT NULL, content TEXT NOT NULL)"
        )
        await turso("CREATE INDEX IF NOT EXISTS idx_ai_memory_scope ON ai_memory (scope, id)")
        rows = await turso("SELECT guild_id FROM ai_disabled")
        self.disabled = {int(row[0]["value"]) for row in rows}

    @ai.command(name="toggle", description="Turn AI replies on or off in this server")
    @app_commands.choices(state=[
        app_commands.Choice(name="on", value="on"),
        app_commands.Choice(name="off", value="off"),
    ])
    async def toggle(self, itn: discord.Interaction, state: app_commands.Choice[str]):
        if not itn.permissions.administrator:
            await itn.response.send_message("Admins only.", ephemeral=True)
            return

        await itn.response.defer(ephemeral=True)
        try:
            if state.value == "on":
                await turso("DELETE FROM ai_disabled WHERE guild_id = ?", (itn.guild_id,))
                self.disabled.discard(itn.guild_id)
            else:
                await turso("INSERT OR IGNORE INTO ai_disabled (guild_id) VALUES (?)", (itn.guild_id,))
                self.disabled.add(itn.guild_id)
        except Exception as e:
            print(f"Turso error: {e}", flush=True)
            await itn.followup.send("Couldn't save the setting, try again.", ephemeral=True)
            return

        await itn.followup.send(f"AI replies are now **{state.value}**.", ephemeral=True)

    # ---- memory -------------------------------------------------------------
    @staticmethod
    def scope_of(message: discord.Message) -> str:
        """One memory per user per channel (in a DM, that is simply per user)."""
        return f"{message.channel.id}:{message.author.id}"

    async def load_memory(self, scope: str) -> list[dict]:
        try:
            limit = MEMORY_TURNS * 2
            rows = await turso(
                f"SELECT role, content FROM ai_memory WHERE scope = ? ORDER BY id DESC LIMIT {limit}",
                (scope,),
            )
        except Exception as e:
            print(f"Memory load error: {e}", flush=True)
            return []
        history = [{"role": row[0]["value"], "content": row[1]["value"]} for row in rows]
        history.reverse()
        return history

    async def save_memory(self, scope: str, prompt: str, answer: str) -> None:
        keep = MEMORY_TURNS * 2
        try:
            await turso(
                "INSERT INTO ai_memory (scope, role, content) VALUES (?, 'user', ?)",
                (scope, prompt[:MEMORY_MAX_CHARS]),
            )
            await turso(
                "INSERT INTO ai_memory (scope, role, content) VALUES (?, 'assistant', ?)",
                (scope, answer[:MEMORY_MAX_CHARS]),
            )
            await turso(
                "DELETE FROM ai_memory WHERE scope = ? AND id NOT IN "
                f"(SELECT id FROM ai_memory WHERE scope = ? ORDER BY id DESC LIMIT {keep})",
                (scope, scope),
            )
        except Exception as e:
            print(f"Memory save error: {e}", flush=True)

    @app_commands.command(name="forget", description="Clear what the AI remembers about our chat in this channel")
    async def forget(self, itn: discord.Interaction):
        await itn.response.defer(ephemeral=True)
        try:
            await turso("DELETE FROM ai_memory WHERE scope = ?", (f"{itn.channel_id}:{itn.user.id}",))
        except Exception as e:
            print(f"Turso error: {e}", flush=True)
            await itn.followup.send("Couldn't clear the memory, try again.", ephemeral=True)
            return
        await itn.followup.send("Done, I've forgotten our recent conversation here.", ephemeral=True)

    # ---- images -------------------------------------------------------------
    @staticmethod
    async def read_images(message: discord.Message) -> list[dict]:
        """Download image attachments and return them as OpenAI-style image blocks."""
        blocks = []
        for att in message.attachments:
            mime = (att.content_type or "").split(";")[0].strip().lower()
            if mime not in IMAGE_TYPES or att.size > MAX_IMAGE_BYTES:
                continue
            try:
                data = await att.read()
            except Exception as e:
                print(f"Couldn't download attachment: {e}", flush=True)
                continue
            b64 = base64.b64encode(data).decode()
            blocks.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
            if len(blocks) >= MAX_IMAGES:
                break
        return blocks

    # ---- web search ---------------------------------------------------------
    async def search_web(self, query: str) -> str:
        base = os.getenv("AI_BASE_URL", "http://localhost:3001/v1").rstrip("/")
        headers = {"Authorization": f"Bearer {os.getenv('AI_API_KEY', 'missing')}"}
        body = {"query": query, "max_results": SEARCH_MAX_RESULTS}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as session:
                async with session.post(f"{base}/search", json=body, headers=headers) as resp:
                    resp.raise_for_status()
                    data = await resp.json()
        except Exception as e:
            print(f"Search error: {e}", flush=True)
            return "Web search failed. Answer from what you already know and say the search was unavailable."

        results = data.get("results") or []
        if not results:
            return "The search returned no results."
        lines = []
        for r in results[:SEARCH_MAX_RESULTS]:
            snippet = (r.get("content") or r.get("snippet") or "")[:400]
            lines.append(f"- {r.get('title', '')} ({r.get('url', '')}): {snippet}")
        return "\n".join(lines)

    async def ask(self, messages: list[dict]) -> str:
        """Ask the model, letting it call web_search a few times if it wants to."""
        model = os.getenv("AI_MODEL", "auto")
        if not WEB_SEARCH:
            res = await self.client.chat.completions.create(model=model, messages=messages)
            return res.choices[0].message.content or "(empty reply)"

        messages = list(messages)
        for _ in range(MAX_TOOL_ROUNDS):
            try:
                res = await self.client.chat.completions.create(
                    model=model, messages=messages, tools=[SEARCH_TOOL]
                )
            except Exception as e:
                # Some routed models reject tools: fall back to a plain answer.
                print(f"AI error with search tool, retrying without it: {e}", flush=True)
                break
            msg = res.choices[0].message
            if not msg.tool_calls:
                return msg.content or "(empty reply)"

            messages.append(msg)
            for call in msg.tool_calls:
                try:
                    query = json.loads(call.function.arguments or "{}").get("query", "")
                except (json.JSONDecodeError, AttributeError):
                    query = ""
                result = await self.search_web(query) if query else "No search query was given."
                messages.append({"role": "tool", "tool_call_id": call.id, "content": result})

        res = await self.client.chat.completions.create(model=model, messages=messages)
        return res.choices[0].message.content or "(empty reply)"

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot:
            return

        me = self.bot.user.id
        tags = (f"<@{me}>", f"<@!{me}>")

        # In servers: reply when the bot itself is pinged, either by a typed @mention
        # or by replying to one of its messages with the reply ping on.
        # Role pings, @everyone and @here never appear in message.mentions, so they are ignored.
        if message.guild is not None:
            if message.guild.id in self.disabled:
                return
            if self.bot.user not in message.mentions:
                return

        prompt = message.content
        for tag in tags:
            prompt = prompt.replace(tag, "")
        prompt = prompt.strip()

        images = await self.read_images(message)
        if not prompt and not images:
            return
        if not prompt:
            prompt = "Please look at the attached image."

        scope = self.scope_of(message)
        history = await self.load_memory(scope)
        # Memory keeps only the text, never the image data.
        saved_prompt = f"{prompt} [attached {len(images)} image(s)]" if images else prompt

        def build(with_images: bool) -> list[dict]:
            if with_images:
                content = [{"type": "text", "text": prompt}] + images
            elif images:
                content = prompt + "\n\n(The user attached an image, but you cannot view images right now. Say so.)"
            else:
                content = prompt
            msgs = history + [{"role": "user", "content": content}]
            system = f"{self.system_prompt}\n\n{time_note()}".strip()
            msgs.insert(0, {"role": "system", "content": system})
            return msgs

        try:
            async with message.channel.typing():
                try:
                    answer = await self.ask(build(with_images=bool(images)))
                except Exception as e:
                    if not images:
                        raise
                    # Usually "no vision model enabled": answer without the images.
                    print(f"AI error with images, retrying without them: {e}", flush=True)
                    answer = await self.ask(build(with_images=False))
            await self.save_memory(scope, saved_prompt, answer)
        except Exception as e:
            print(f"AI error: {type(e).__name__}: {e}", flush=True)
            answer = "The AI is unavailable right now."
            if AI_DEBUG:
                answer += f"\n```{type(e).__name__}: {str(e)[:300]}```"

        # The first part replies to the user; the rest follow as normal messages.
        for n, part in enumerate(split_message(answer)):
            send = message.reply if n == 0 else message.channel.send
            await send(part, allowed_mentions=discord.AllowedMentions.none())


async def setup(bot: commands.Bot):
    await bot.add_cog(AI(bot))
