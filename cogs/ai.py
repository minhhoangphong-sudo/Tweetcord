import os

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands
from openai import AsyncOpenAI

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
        self.client = AsyncOpenAI(
            base_url=os.getenv("AI_BASE_URL", "http://localhost:3001/v1"),
            api_key=os.getenv("AI_API_KEY", "missing"),
        )

    async def cog_load(self):
        await turso("CREATE TABLE IF NOT EXISTS ai_disabled (guild_id TEXT PRIMARY KEY)")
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

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot:
            return

        me = self.bot.user.id
        tags = (f"<@{me}>", f"<@!{me}>")

        # In servers: only a typed @mention counts (not reply pings or @everyone)
        if message.guild is not None:
            if message.guild.id in self.disabled:
                return
            if not any(tag in message.content for tag in tags):
                return

        prompt = message.content
        for tag in tags:
            prompt = prompt.replace(tag, "")
        prompt = prompt.strip()
        if not prompt:
            return

        try:
            async with message.channel.typing():
                res = await self.client.chat.completions.create(
                    model=os.getenv("AI_MODEL", "auto"),
                    messages=[{"role": "user", "content": prompt}],
                )
            answer = res.choices[0].message.content or "(empty reply)"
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
