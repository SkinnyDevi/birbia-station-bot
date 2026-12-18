import subprocess
from pathlib import Path
from random import randint
import time

import discord
import yt_dlp
from mutagen.mp3 import MP3

from src.core.cache import BirbiaCache
from src.core.exceptions import (
    BirbiaCacheNotFoundError,
    InstaPostNotVideoError,
    InvalidBirbiaCacheError,
    VideoContentNotFound,
)
from src.core.logger import BirbiaLogger
from src.core.music.audiosearchers.base import OnlineAudioSearcher
from src.core.music.birbia_queue import BirbiaAudio


class InstagramSeacher(OnlineAudioSearcher):
    def __init__(self):
        super().__init__(
            {
                "headers": {
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
                },
            }
        )

    def __shortcode_extractor(self, url: str):
        """
        Extracts the Instagram short code from a given url.
        """

        splitter = "/reel/" if "/reel/" in url else "/p/"
        return url.split(splitter)[1].split("?")[0].split("/")[0][:11]

    def search(self, query: str) -> BirbiaAudio:
        cache_instance = BirbiaCache()

        BirbiaLogger.info(f"Requesting Instagram query: {query}")
        shortcode = self.__shortcode_extractor(query)

        try:
            cache = cache_instance.retrieve_audio(shortcode)
            BirbiaLogger.info(
                f"Retrieving cached Instagram request for id '{shortcode}'"
            )
            return cache
        except (BirbiaCacheNotFoundError, InvalidBirbiaCacheError) as error:
            if isinstance(error, InvalidBirbiaCacheError):
                BirbiaLogger.error("Cache found incomplete:", error)
                BirbiaLogger.warn("Invalidating incomplete cache")
                cache_instance.invalidate(shortcode)

            time.sleep(randint(1, 4))
            return self.__online_search(query, shortcode, cache_instance)

    def __extract_post(self, query: str) -> dict:
        """
        Extracts the Instagram post metadata and media using yt-dlp.

        Instagram's anonymous HTML is gated behind a login wall and the previous
        third-party downloader (snapins.ai) stopped responding, so yt-dlp is used
        as the extraction backend. It resolves the post anonymously and exposes:
        - a single video post as a flat info dict with downloadable `formats`,
        - a carousel/multiple-video post as a `playlist`,
        - an image-only post as a "no video" extraction error.
        """

        ydl_opts = {
            "quiet": True,
            "no_warnings": True,
            "http_headers": self.config["headers"],
        }

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                # `process=False` returns the raw extraction so a carousel is handed back as a
                # playlist without yt-dlp trying to resolve each child (one child may have no
                # downloadable formats, which would otherwise abort the whole extraction).
                return ydl.extract_info(query, download=False, process=False)
        except yt_dlp.utils.DownloadError as error:
            # yt-dlp raises an expected error when the post holds no video (e.g. a photo post)
            message = str(error)
            if "no video" in message.lower():
                BirbiaLogger.warn("Post is not a video: " + query)
                raise InstaPostNotVideoError("Post is not a video: " + query)
            BirbiaLogger.error("Could not extract Instagram post: " + query)
            raise VideoContentNotFound(
                "No downloadable URL for Instagram post: " + query
            )

    def __resolve_video(self, post: dict) -> tuple[str, str, str]:
        """
        Resolves a single video post into its title, description and media URL.

        Raises `NotImplementedError` for carousel/multiple-video posts, which are
        not supported yet, and `VideoContentNotFound` when no media is available.
        """

        if post.get("_type") == "playlist":
            BirbiaLogger.warn("Multiple download links found (Multiple Posts)")
            raise NotImplementedError("Multiple download links found (Multiple Posts)")

        formats = post.get("formats") or []
        if not formats:
            BirbiaLogger.error("No downloadable URL for Instagram post")
            raise VideoContentNotFound("No downloadable URL for Instagram post")

        # Prefer a progressive format (video + audio muxed) so the downloaded file is playable as-is
        media_url = ""
        for fmt in formats:
            if fmt.get("vcodec") != "none" and fmt.get("acodec") != "none":
                media_url = fmt["url"]
                break
        if not media_url:
            media_url = formats[0]["url"]

        title = post.get("title") or "Instagram post"
        description = post.get("description") or title

        return title, description, media_url

    def __convert_to_mp3(self, shortcode: str, mp4_path: Path, cache: BirbiaCache):
        """
        Converts the downloaded media file to MP3 using FFmpeg.
        """

        new_path = cache.CACHE_DIR.joinpath(shortcode).joinpath("audio.mp3")

        mp3abs = str(new_path.absolute())
        mp4abs = str(mp4_path.absolute())

        subprocess.run(
            f'ffmpeg -y -i "{mp4abs}" "{mp3abs}"',
            shell=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
        )
        BirbiaLogger.info("Converted post to MP3")
        mp4_path.unlink()

        return new_path

    def __online_search(
        self, query: str, shortcode: str, cache_instance: BirbiaCache
    ) -> BirbiaAudio:
        """
        Searches and downloads a video/reel.
        """

        post = self.__extract_post(query)
        title, description, media_url = self.__resolve_video(post)

        audio_cache = cache_instance.cache_audio(shortcode, media_url, ext="mp4")
        audio_cache = self.__convert_to_mp3(shortcode, audio_cache, cache_instance)
        local_file = MP3(str(audio_cache.absolute()))

        audio = BirbiaAudio(
            str(audio_cache.absolute()),
            description[:255],
            query,
            local_file.info.length,
            shortcode,
            pcm_audio=discord.FFmpegPCMAudio(str(audio_cache.absolute())),
        )

        cache_instance.cache_audio_info(audio)

        return audio