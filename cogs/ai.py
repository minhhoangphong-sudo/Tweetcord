import os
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

# Discord messages max out at 2000 characters, so ask the model to stay under that.
DISCORD_NOTE = (
    "\n\n# Platform\n"
    "- You are replying in Discord. Keep each reply under 1800 characters, even when the topic is exciting.\n"
    "- You can see the most recent messages of your conversation with this user in this channel. "
    "You do not keep any other long-term notes, and the user can clear this history with /forget."
)


def load_profile() -> str:
    try:
        return PROFILE_PATH.read_text(encoding="utf-8").strip() + DISCORD_NOTE
    except OSError as e:
        print(f"Couldn't read AI profile at {PROFILE_PATH}: {e}")
        return ""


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
            print(f"Turso error: {e}")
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
            print(f"Memory load error: {e}")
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
            print(f"Memory save error: {e}")

    @app_commands.command(name="forget", description="Clear what the AI remembers about our chat in this channel")
    async def forget(self, itn: discord.Interaction):
        await itn.response.defer(ephemeral=True)
        try:
            await turso("DELETE FROM ai_memory WHERE scope = ?", (f"{itn.channel_id}:{itn.user.id}",))
        except Exception as e:
            print(f"Turso error: {e}")
            await itn.followup.send("Couldn't clear the memory, try again.", ephemeral=True)
            return
        await itn.followup.send("Done, I've forgotten our recent conversation here.", ephemeral=True)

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
        if not prompt:
            return

        scope = self.scope_of(message)
        history = await self.load_memory(scope)
        messages = history + [{"role": "user", "content": prompt}]
        if self.system_prompt:
            messages.insert(0, {"role": "system", "content": self.system_prompt})

        try:
            async with message.channel.typing():
                res = await self.client.chat.completions.create(
                    model=os.getenv("AI_MODEL", "auto"),
                    messages=messages,
                )
            answer = res.choices[0].message.content or "(empty reply)"
            await self.save_memory(scope, prompt, answer)
        except Exception as e:
            print(f"AI error: {e}")
            answer = "The AI is unavailable right now."

        for i in range(0, len(answer), 2000):
            await message.reply(
                answer[i:i + 2000],
                allowed_mentions=discord.AllowedMentions.none(),
            )


async def setup(bot: commands.Bot):
    await bot.add_cog(AI(bot))
