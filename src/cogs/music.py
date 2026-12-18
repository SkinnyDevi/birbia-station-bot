import discord
import asyncio
import os

from discord.ext import commands

from src.core.logger import BirbiaLogger
from src.core.language import BirbiaLanguage
from src.core.music.audiosearchers.audiosearcher import AudioSearcher
from src.core.music.birbia_queue import BirbiaQueue
from src.core.exceptions import (
    UnknownUrlAudioSearcherError,
    InstaPostNotVideoError,
    VideoContentNotFound,
    YoutubeAgeRestrictedVideoRequestError,
    YoutubeSearchEmptyError
)


class MusicCog(commands.Cog):
    # fallback
    DISCONNECT_DELAY = 600  # 300s = 5 min
    CMD_TIMEOUT = 2  # seconds

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.vc: discord.VoiceClient | None = None
        self.allow_cmd = True
        self.loop_current = False
        self.music_queue = BirbiaQueue()
        self.audio_search = AudioSearcher()
        self.__language = BirbiaLanguage.instance()

        self.started_quit_timeout = False
        self.__playback_lock = asyncio.Lock()
        self.__loop: asyncio.AbstractEventLoop | None = None
        self.__quit_task: asyncio.Task | None = None

        MusicCog.DISCONNECT_DELAY = int(
            os.environ.get("DISCONNECT_DELAY", MusicCog.DISCONNECT_DELAY)
        )  # 300s = 5 min
        MusicCog.CMD_TIMEOUT = int(
            os.environ.get("CMD_TIMEOUT", MusicCog.CMD_TIMEOUT)
        )  # seconds

        BirbiaLogger.info("Running Music Cog with following config:")
        BirbiaLogger.info(f" - DISCONNECT DELAY: {MusicCog.DISCONNECT_DELAY}")
        BirbiaLogger.info(f" - CMD TIMEOUT: {MusicCog.CMD_TIMEOUT}")
        BirbiaLogger.info("Initialized Music cog successfully.")

    def cog_unload(self):
        if self.__quit_task is not None and not self.__quit_task.done():
            self.__quit_task.cancel()

    def __is_active_playback(self) -> bool:
        return self.vc is not None and (self.vc.is_playing() or self.vc.is_paused())

    async def __disconnect(self):
        """
        Disconnects the bot from the voice channel by playing an audio file.
        """
        if self.vc is None:
            return

        self.loop_current = False
        self.music_queue.reset()

        if (
            self.vc.is_connected()
            and self.vc.channel is not None
            and len(self.vc.channel.members) > 0
            and not self.vc.is_playing()
            and not self.vc.is_paused()
        ):
            try:
                disconnect_audio = discord.FFmpegPCMAudio(
                    f"{os.getcwd()}/src/audios/vc_disconnect.mp3"
                )

                self.vc.play(disconnect_audio)

                while self.vc.is_playing():
                    await asyncio.sleep(0.75)

            except Exception as error:
                BirbiaLogger.error("Could not play disconnect audio.", error)

        await self.vc.disconnect(force=True)

        self.vc = None
        self.started_quit_timeout = False

    def __start_quit_timeout(self):
        """
        Starts the idle disconnect monitor task if not already running.
        """
        if self.started_quit_timeout:
            return
        
        if self.__quit_task is not None and not self.__quit_task.done():
            return

        self.__quit_task = asyncio.create_task(self.__timeout_quit())

    async def __timeout_quit(self):
        """
        Creates a timer when connected to voicechat

        If it doesn't play anything within the {DISCONNECT_DELAY}, it will automatically
        leave the voicechat.
        """
        if self.started_quit_timeout:
            return

        idle_seconds = 0
        self.started_quit_timeout = True

        try:
            while self.vc is not None:
                if not self.vc.is_connected():
                    await asyncio.sleep(1)
                    if self.vc is None or not self.vc.is_connected():
                        break
                    continue

                await asyncio.sleep(1)
                idle_seconds += 1

                if self.vc is not None and self.vc.is_playing() and not self.vc.is_paused():
                    idle_seconds = 0
                    
                if idle_seconds >= MusicCog.DISCONNECT_DELAY:
                    async with self.__playback_lock:
                        if self.vc is not None and not (
                            self.vc.is_playing() and not self.vc.is_paused()
                        ):
                            await self.__disconnect()
                    break
        finally:
            self.started_quit_timeout = False

    async def __command_timeout(self):
        """
        A timeout of 2 seconds to wait for each command.
        """
        self.allow_cmd = False
        await asyncio.sleep(MusicCog.CMD_TIMEOUT)
        self.allow_cmd = True

    async def __timeout_warn(self, ctx: commands.Context):
        """
        Warns the user if they are still in command timeout.
        """

        await ctx.send(self.__language.timeout_warn)

    @staticmethod
    def __log_playback_future_error(future):
        if future.cancelled():
            return
        exc = future.exception()
        if exc is not None:
            BirbiaLogger.error(f"Failed to advance radio queue: {exc!r}")

    def __queue_next_sync(self):
        if self.vc is None or self.vc.is_playing() or self.vc.is_paused():
            return

        if self.music_queue.now() is not None and self.loop_current:
            next_song = self.music_queue.now()
            from_queue = False
        elif self.music_queue.is_queue_empty():
            self.music_queue.now_to_history()
            return
        else:
            next_song = self.music_queue.up_next()
            from_queue = True

        if not self.vc.is_connected():
            return

        if from_queue:
            next_song = self.music_queue.next()

        next_song.regenerate()
        self.vc.play(next_song.pcm_audio, after=self.__audio_after)

    async def __queue_next(self):
        """
        Queues another audio for playback.
        """

        async with self.__playback_lock:
            if self.vc is None:
                return

            if self.vc.is_playing() or self.vc.is_paused():
                return

            if self.music_queue.now() is not None and self.loop_current:
                next_song = self.music_queue.now()
                from_queue = False
            elif self.music_queue.is_queue_empty():
                self.music_queue.now_to_history()
                return
            else:
                next_song = self.music_queue.up_next()
                from_queue = True

            if not self.vc.is_connected():
                for _ in range(20):
                    if self.vc is None or self.vc.is_connected():
                        break
                    await asyncio.sleep(0.25)

            if self.vc is None or not self.vc.is_connected():
                BirbiaLogger.warn(
                    "Voice client disconnected before starting next queued track."
                )
                return

            if from_queue:
                next_song = self.music_queue.next()

            next_song.regenerate()
            self.vc.play(next_song.pcm_audio, after=self.__audio_after)

    def __audio_after(self, error: Exception | None = None):
        if error is not None:
            BirbiaLogger.error(f"Audio playback thread failed: {error!r}")

        if self.__loop is not None and self.__loop.is_running():
            future = asyncio.run_coroutine_threadsafe(
                self.__queue_next(), self.__loop
            )
            future.add_done_callback(self.__log_playback_future_error)
        else:
            self.__queue_next_sync()

    async def __ensure_voice_client(
        self, ctx: commands.Context, target_channel: discord.VoiceChannel
    ) -> discord.VoiceClient | None:
        guild_vc = (
            ctx.guild.voice_client if ctx.guild is not None else ctx.voice_client
        )
        if guild_vc is not None:
            self.vc = guild_vc
            if not self.vc.is_connected():
                for _ in range(10):
                    if self.vc.is_connected():
                        break
                    await asyncio.sleep(0.25)

            if not self.vc.is_connected():
                try:
                    await self.vc.disconnect(force=True)
                except Exception as error:
                    BirbiaLogger.warn(
                        "Failed to force-disconnect stale voice client:", error
                    )
                self.vc = await target_channel.connect()
            elif target_channel is not None and self.vc.channel != target_channel:
                await self.vc.move_to(target_channel)

            return self.vc

        if self.vc is not None and not self.vc.is_connected():
            self.vc = None

        self.vc = await target_channel.connect()
        return self.vc

    async def __play_audio(self, ctx: commands.Context):
        """
        Plays the next audio from the queue to the voicechat.
        """

        self.__loop = asyncio.get_running_loop()
        up_next = self.music_queue.up_next()
        if up_next is None:
            return

        vc = await self.__ensure_voice_client(ctx, up_next.get_requester_vc())
        if vc is None or not vc.is_connected():
            return await ctx.send(self.__language.cant_enter_vc)

        if vc.is_playing() or vc.is_paused():
            return

        next_song = self.music_queue.next()
        next_song.regenerate()
        vc.play(next_song.pcm_audio, after=self.__audio_after)

    @commands.command(
        name="play", help="Play audio through Birbia's most famous radio station."
    )
    async def play(self, ctx: commands.Context, *args):
        """
        Bot command used to search and play a song/audio/video/short from a supported platform.
        """

        if not self.allow_cmd:
            return await self.__timeout_warn(ctx)

        self.__loop = asyncio.get_running_loop()
        song_query = " ".join(args)

        if not song_query.strip():
            return await ctx.send(self.__language.play_empty_query)

        requester_in_voice = ctx.author.voice

        if requester_in_voice is None:
            await self.__command_timeout()
            return await ctx.send(self.__language.no_vc)

        await ctx.send(self.__language.play_fetching_query)

        try:
            audio_obj = await asyncio.to_thread(self.audio_search.search, song_query)
        except YoutubeAgeRestrictedVideoRequestError as error:
            BirbiaLogger.error(str(error))
            return await ctx.send(self.__language.play_video_age_restricted)
        except YoutubeSearchEmptyError as error:
            BirbiaLogger.error(str(error))
            return await ctx.send(self.__language.play_youtube_search_empty)
        except InstaPostNotVideoError as error:
            BirbiaLogger.error(str(error))
            return await ctx.send(self.__language.play_ig_not_video)
        except NotImplementedError as error:
            BirbiaLogger.error(str(error))
            return await ctx.send(f"***Error*** - Not Implemented: {error}")
        except VideoContentNotFound as error:
            BirbiaLogger.error(str(error))
            return await ctx.send(f"{self.__language.no_content_found} {song_query}")
        except UnknownUrlAudioSearcherError as error:
            BirbiaLogger.error(str(error))
            return await ctx.send(self.__language.play_platform_not_supported)
        except Exception as error:
            BirbiaLogger.error("An error ocurred while searching for the audio:", error)
            return await ctx.send(self.__language.play_failed_error)

        if audio_obj is None:
            return await ctx.send(self.__language.play_failed_query)

        try:
            audio_obj.set_requester_vc(requester_in_voice.channel)

            async with self.__playback_lock:
                self.music_queue.add_to_queue(audio_obj)

                new_audio = discord.Embed(title="Added to radio queue!", color=0xFF5900)
                new_audio.add_field(
                    name=f"{audio_obj.title}",
                    value=f"{audio_obj.url} - {audio_obj.get_duration()}",
                )
                await ctx.send(embed=new_audio)

                if not self.__is_active_playback():
                    await self.__play_audio(ctx)

            self.__start_quit_timeout()
            await self.__command_timeout()
        except Exception as error:
            await ctx.send(self.__language.play_failed_error)
            BirbiaLogger.error(
                f"An error ocurred while trying to play the requested audio: {error!r}"
            )

    @commands.command(name="pause", help="Pause Birbia's radio station.")
    async def pause(self, ctx: commands.Context):
        """
        Pauses the current audio playing.
        """

        if not self.allow_cmd:
            return await self.__timeout_warn(ctx)

        if self.vc is None:
            return await ctx.send(self.__language.no_vc)

        if self.vc.is_playing() and not self.vc.is_paused():
            self.vc.pause()
            await ctx.send(self.__language.action_pause)
            await self.__command_timeout()
        else:
            await ctx.send(self.__language.action_pause_empty)

    @commands.command(
        name="resume", help="Resume the audio frozen in Birbia's radio station."
    )
    async def resume(self, ctx: commands.Context):
        """
        Resumes the paused audio.
        """

        if not self.allow_cmd:
            return await self.__timeout_warn(ctx)

        if self.vc is None:
            return await ctx.send(self.__language.no_vc)

        if self.vc.is_paused():
            self.vc.resume()
            await ctx.send(self.__language.action_resume)
            await self.__command_timeout()
        else:
            await ctx.send(self.__language.action_resume_empty)

    @commands.command(
        name="skip",
        help="Skip that one song you don't like from Birbia's radio station.",
    )
    async def skip(self, ctx: commands.Context):
        """
        Skips the current song onto the next in queue.
        """

        if not self.allow_cmd:
            return await self.__timeout_warn(ctx)

        if self.vc is None:
            self.vc = ctx.voice_client
            
        if self.vc is None:
            return await ctx.send(self.__language.no_vc)

        self.__loop = asyncio.get_running_loop()
        if self.vc is not None and self.vc.is_connected():
            if self.music_queue.queue_length() == 0 and self.music_queue.now() is None:
                return await ctx.send(self.__language.action_skip_empty)

            if self.vc.is_playing() or self.vc.is_paused():
                self.vc.stop()
            elif not self.music_queue.is_queue_empty():
                async with self.__playback_lock:
                    await self.__play_audio(ctx)
            await ctx.send(self.__language.action_skip)
            await self.__command_timeout()

    @commands.command(
        name="queue",
        aliases=["q"],
        help="Display Birbia's radio station pending play requests.",
    )
    async def queue(self, ctx: commands.Context):
        """
        Displays the queue with the pending songs left for playback.
        """

        if not self.allow_cmd:
            return await self.__timeout_warn(ctx)

        if self.vc is None:
            return await ctx.send(self.__language.no_vc)

        q = ""
        counter = 0
        for audio in self.music_queue.get_queue():
            if counter > 15:
                break

            q += f"{counter+1}. [{audio.title}]({audio.url}) - {audio.get_duration()}\n"
            counter += 1

        if self.music_queue.is_queue_empty():
            return await ctx.send(self.__language.queue_empty)

        await ctx.send(
            embed=discord.Embed(
                title=self.__language.queue_title,
                color=0xFF5900,
                description=q,
            )
        )
        await self.__command_timeout()

    @commands.command(name="jump", help="Jump to X position of the queue.")
    async def jump(self, ctx: commands.Context, q_pos: int = -99):
        if not self.allow_cmd:
            return await self.__timeout_warn(ctx)

        if self.vc is None:
            return await ctx.send(self.__language.no_vc)

        if self.music_queue.is_queue_empty():
            return await ctx.send(self.__language.queue_empty)

        success = self.music_queue.jump_to_pos(q_pos)
        if not success:
            return await ctx.send(self.__language.invalid_queue_pos)

        self.__loop = asyncio.get_running_loop()
        if self.vc.is_playing() or self.vc.is_paused():
            self.vc.stop()
        else:
            async with self.__playback_lock:
                await self.__play_audio(ctx)
                
        await ctx.send(f"{self.__language.queue_jumped} {q_pos}")

    @commands.command(name="remove", help="Remove X position of the queue.")
    async def remove(self, ctx: commands.Context, q_pos: int = -99):
        if not self.allow_cmd:
            return await self.__timeout_warn(ctx)

        if self.vc is None:
            return await ctx.send(self.__language.no_vc)

        if self.music_queue.is_queue_empty():
            return await ctx.send(self.__language.queue_empty)

        if not self.music_queue.remove_pos(q_pos):
            return await ctx.send(self.__language.invalid_queue_pos)

        await ctx.send(f"{self.__language.queue_pos_removed} {q_pos}")

    @commands.command(name="now", help="Display the radio's currently playing song.")
    async def now(self, ctx: commands.Context):
        """
        Gets the name and duration of the audio currently playing.
        """

        if not self.allow_cmd:
            return await self.__timeout_warn(ctx)

        if self.vc is None:
            return await ctx.send(self.__language.no_vc)

        now = self.music_queue.now()
        if now is None:
            await self.__command_timeout()
            return await ctx.send(self.__language.now_empty)

        song = f"[{now.title}]({now.url}) - {now.get_duration()}"
        await ctx.send(
            embed=discord.Embed(
                title=self.__language.now_title,
                color=0xFF5900,
                description=song,
            )
        )
        await self.__command_timeout()

    @commands.command(
        name="clear", help="Removes every current request from Birbia's radio station"
    )
    async def clear(self, ctx: commands.Context):
        """
        Clears the queue.
        """

        if not self.allow_cmd:
            return await self.__timeout_warn(ctx)

        if self.vc is None:
            return await ctx.send(self.__language.no_vc)

        self.music_queue.empty_queue()
        await ctx.send(self.__language.action_clear)
        await self.__command_timeout()

    @commands.command(name="loop", help="Loops the current audio playing")
    async def loop(self, ctx: commands.Context):
        if not self.allow_cmd:
            return await self.__timeout_warn(ctx)

        if self.vc is None:
            return await ctx.send(self.__language.no_vc)

        if self.loop_current:
            await self.__command_timeout()
            return await ctx.send(self.__language.play_loop_already_on)

        if self.music_queue.now() is None:
            await self.__command_timeout()
            return await ctx.send(self.__language.now_empty)

        self.loop_current = True

        await ctx.send(self.__language.play_loop_on)
        await self.__command_timeout()

    @commands.command(name="unloop", help="Removes looping the current song")
    async def unloop(self, ctx: commands.Context):
        if not self.allow_cmd:
            return await self.__timeout_warn(ctx)

        if self.vc is None:
            return await ctx.send(self.__language.no_vc)

        if not self.loop_current:
            await self.__command_timeout()
            return await ctx.send(self.__language.play_loop_already_off)

        if self.music_queue.now() is None:
            await self.__command_timeout()
            return await ctx.send(self.__language.now_empty)

        self.loop_current = False

        await ctx.send(self.__language.play_loop_off)
        await self.__command_timeout()

    @commands.command(
        name="leave",
        aliases=["stop"],
        help="Make Birbia's Radio Station stop for the day.",
    )
    async def leave(self, ctx: commands.Context):
        """
        Stops audio playback and leaves the voicechat.
        """

        if not self.allow_cmd:
            return await self.__timeout_warn(ctx)

        if self.vc is None:
            self.vc = ctx.voice_client
            
        if self.vc is None:
            return await ctx.send(self.__language.no_vc)

        async with self.__playback_lock:
            await self.__disconnect()
            
        await ctx.send(self.__language.action_stop)
        await self.__command_timeout()

    @commands.command(name="join", help="Allows Birbia to join your party!")
    async def join(self, ctx: commands.Context):
        """
        Join the bot to the requesting user's voice channel.
        """

        vc = ctx.author.voice

        if vc is None:
            return await ctx.send(self.__language.no_vc)

        self.__loop = asyncio.get_running_loop()
        if self.vc is None and ctx.voice_client is not None:
            self.vc = ctx.voice_client

        if self.vc is not None and self.vc.is_connected() and self.vc.channel != vc.channel:
            await self.vc.move_to(vc.channel)
            self.__start_quit_timeout()
            return

        if self.vc is not None and self.vc.is_connected():
            return await ctx.send(self.__language.already_in_vc)

        async with self.__playback_lock:
            await self.__ensure_voice_client(ctx, vc.channel)
            
        self.__start_quit_timeout()
