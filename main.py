#!/usr/bin/python3

import asyncio
from os import environ

import discord
from discord.ext import commands
from dotenv import load_dotenv

from src.cogs.franksai import FranksAICog
from src.cogs.help import HelpCog
from src.cogs.music import MusicCog
from src.cogs.utility import UtilityCog
from src.cogs.xcog import XCog
from src.constants.version import __version__
from src.core.logger import BirbiaLogger

load_dotenv()

dev_prefix = environ.get("DEV_PREFIX")
prefix = environ.get("PREFIX")

is_dev = environ.get("ENV_IS_DEV") == "True"
bot_prefix = dev_prefix if is_dev else prefix
bot = commands.Bot(command_prefix=f"{bot_prefix} ", intents=discord.Intents.all())


@bot.event
async def on_ready():
    BirbiaLogger.info("Running Cache module with the following config:")
    BirbiaLogger.info(f" - MAX CACHE ENTRIES: {environ.get('MAX_CACHE_ENTRIES')}")

    if is_dev:
        BirbiaLogger.debug("Running bot in development mode")

    BirbiaLogger.info(f"Birbia's Radio Station ({__version__}) is Live!")

    if is_dev:
        BirbiaLogger.__LOG_LEVEL = BirbiaLogger.LogLevel.DEBUG
    else:
        env_loglevel = environ.get("LOG_LEVEL")
        if env_loglevel:
            BirbiaLogger.set_level(BirbiaLogger.LogLevel[str(env_loglevel).upper()])
        else:
            BirbiaLogger.set_level(BirbiaLogger.LogLevel.INFO)


cogs = [MusicCog(bot), UtilityCog(bot), XCog(bot), HelpCog(bot)]
if environ.get("AI_MODEL_AUTH_TOKEN") is not None:
    cogs.append(FranksAICog(bot))


async def main():
    bot.remove_command("help")

    await asyncio.gather(*[bot.add_cog(c) for c in cogs])


def start_bot():
    asyncio.run(main())

    try:
        token = environ.get("BOT_DEV_TOKEN" if is_dev else "BOT_TOKEN")
        if not token:
            raise ValueError("No token was recognized!")

        bot.run(token)
    except discord.errors.HTTPException:
        BirbiaLogger.error("BLOCKED BY RATE LIMITS")


if __name__ == "__main__":
    start_bot()
