"""
cogs/message.py - /message send (server admins only) posts a message as the bot.

Everyone else only sees a normal bot message: the command's reply is ephemeral
(visible only to you), so the "<you> used /message" line isn't shown to anyone else.

    /message send message:Hello everyone!\nSecond line
    /message send message:Thanks! reply_to:<message ID or link>   (replies to that message)
    /message send message:Thanks! reply_to:<message ID or link> ping:True   (replies and pings the author)

Discord's command box can't hold line breaks, so type \n where you want a new line.
@everyone and @here are not pinged; user and role mentions are.
"""

import re

import discord
from discord import app_commands
from discord.ext import commands

from core.classes import Cog_Extension
from src.log import setup_logger
from src.permission import ADMINISTRATOR
from src.role_check import admin_only

log = setup_logger(__name__)

MAX_MESSAGE_LENGTH = 2000  # Discord's limit for a normal message
ALLOWED_MENTIONS = discord.AllowedMentions(everyone=False, users=True, roles=True)
# A bare message ID, or a full message link (only the trailing ID is used)
MESSAGE_LINK = re.compile(r'(?:discord(?:app)?\.com/channels/\d+/\d+/)?(\d{15,25})/?$')


class Message(Cog_Extension):
    # default_permissions hides the command from non-admins in Discord's UI;
    # the admin_only() check below enforces it even if a server owner changes
    # the command permissions in Server Settings.
    message_group = app_commands.Group(
        name='message',
        description='Send messages as the bot (admins only)',
        guild_only=True,
        default_permissions=ADMINISTRATOR,
    )

    @message_group.command(name='send', description='Send a message as the bot in this channel (admins only)')
    @admin_only()
    @app_commands.describe(
        message='The text to send. Type \\n for a new line.',
        reply_to='Optional: ID or link of a message in this channel to reply to.',
        ping='When replying, also ping the author of that message (default: no).',
    )
    async def send(
        self,
        itn: discord.Interaction,
        message: str,
        reply_to: str | None = None,
        ping: bool = False,
    ) -> None:
        text = message.replace('\\n', '\n').strip()

        if not text:
            await itn.response.send_message('The message is empty.', ephemeral=True)
            return
        if len(text) > MAX_MESSAGE_LENGTH:
            await itn.response.send_message(
                f'The message is {len(text)} characters long; Discord allows at most {MAX_MESSAGE_LENGTH}.',
                ephemeral=True,
            )
            return

        channel = itn.channel
        if channel is None:
            await itn.response.send_message("Can't send messages here.", ephemeral=True)
            return

        reference = None
        if reply_to:
            m = MESSAGE_LINK.search(reply_to.strip())
            if not m:
                await itn.response.send_message("That isn't a valid message ID or link.", ephemeral=True)
                return
            reference = channel.get_partial_message(int(m.group(1)))

        # only you see this reply, so nobody else sees who used the command
        await itn.response.defer(ephemeral=True)

        try:
            await channel.send(
                text,
                reference=reference,  # None sends a normal message
                mention_author=ping,  # only pings the replied-to author when ping:True
                allowed_mentions=ALLOWED_MENTIONS,
            )
        except discord.NotFound:
            await itn.followup.send("I can't find that message in this channel.", ephemeral=True)
            return
        except discord.Forbidden:
            await itn.followup.send("I don't have permission to send messages in this channel.", ephemeral=True)
            return
        except discord.HTTPException as e:
            log.warning(f'/message send failed in {channel.id}: {e}')
            await itn.followup.send(f'Discord rejected the message: {e.text or e}', ephemeral=True)
            return

        log.info(f'/message send: {itn.user} sent a message in {channel.id}')
        await itn.followup.send('Message sent.', ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(Message(bot))
