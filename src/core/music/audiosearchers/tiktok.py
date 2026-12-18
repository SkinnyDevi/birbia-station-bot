import subprocess
import time
from pathlib import Path
from random import randint
from urllib import parse

import discord
import requests
import yt_dlp
from bs4 import BeautifulSoup
from mutagen.mp3 import MP3

from src.core.cache import BirbiaCache
from src.core.exceptions import (
    BirbiaCacheNotFoundError,
    InvalidBirbiaCacheError,
    VideoContentNotFound,
)
from src.core.logger import BirbiaLogger
from src.core.music.audiosearchers.base import OnlineAudioSearcher
from src.core.music.birbia_queue import BirbiaAudio


class TikTokSearcher(OnlineAudioSearcher):
    """
    TikTok Audio Searcher that resolves a TikTok URL into a downloadable audio.

    TikTok serves no audio of its own: every video is an MP4 with a muxed AAC track, so the
    media is always downloaded and converted to MP3 with FFmpeg before being cached.
    """

    # ssstik.io is a free tier service: it answers roughly one request per 12 seconds per IP
    # and returns an empty body (with an `ssslimitexceed` trigger header) when exceeded.
    RATE_LIMIT_WAIT = 12
    MAX_EXTRACTION_ATTEMPTS = 3

    def __init__(self):
        super().__init__(
            {
                "headers": {
                    "authority": "ssstik.io",
                    "accept": "*/*",
                    "accept-language": "en-GB,en;q=0.9",
                    "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
                    "hx-current-url": "https://ssstik.io/en",
                    "hx-request": "true",
                    "hx-target": "target",
                    "hx-trigger": "_gcaptcha_pt",
                    "origin": "https://ssstik.io",
                    "referer": "https://ssstik.io/en",
                    "sec-ch-ua": '"Not/A)Brand";v="99", "Brave";v="115", "Chromium";v="115"',
                    "sec-ch-ua-mobile": "?0",
                    "sec-ch-ua-platform": '"Windows"',
                    "sec-fetch-dest": "empty",
                    "sec-fetch-mode": "cors",
                    "sec-fetch-site": "same-origin",
                    "sec-gpc": "1",
                    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/115.0.0.0 Safari/537.36",
                },
                "params": {
                    "url": "dl",
                },
            }
        )

    def __resolve_url(self, query: str) -> str:
        """
        Expands a TikTok short link (`vm.tiktok.com/...`) into its canonical URL.

        The short link carries no video id, so it must be followed before anything can be
        extracted or cached.
        """

        parsed_uri = parse.urlparse(query)
        if parsed_uri.netloc != "vm.tiktok.com":
            return query

        response = requests.get(
            query,
            headers={"User-Agent": self.config["headers"]["user-agent"]},
            allow_redirects=True,
            timeout=30,
        )
        if response.status_code != 200:
            BirbiaLogger.error(f"Could not resolve TikTok short link: {query}")
            raise VideoContentNotFound(f"Could not resolve TikTok short link: {query}")

        return str(response.url)

    def __extract_video_id(self, video_url: str):
        parsed_uri = parse.urlparse(video_url)

        if video_url[-1] == "/":
            video_url = video_url[:-1]

        if "www.tiktok.com" in parsed_uri.hostname:
            return video_url.split("/video/")[1].split("?")[0]

        return video_url.split("/")[-1]

    def search(self, query: str) -> BirbiaAudio:
        """
        Downloads and plays the requested TikTok URL from internet or cache.
        """

        BirbiaLogger.info(f"Requesting TikTok query: {query}")

        birbia_cache = BirbiaCache()
        video_id = self.__extract_video_id(self.__resolve_url(query))

        try:
            cache = birbia_cache.retrieve_audio(video_id)
            BirbiaLogger.info(f"Retriving cached TikTok request for id '{video_id}'")
            return cache
        except (BirbiaCacheNotFoundError, InvalidBirbiaCacheError) as error:
            if isinstance(error, InvalidBirbiaCacheError):
                BirbiaLogger.error("Cache found incomplete:", error)
                BirbiaLogger.warn("Invalidating incomplete cache")
                birbia_cache.invalidate(video_id)

            time.sleep(randint(6, 9))
            # the canonical URL is what the downloader service accepts, the short link is not
            return self.__online_search(birbia_cache, video_id, self.__resolve_url(query))

    def __query_requester(self, query: str):
        """
        Sends a query request to the designated service.
        """

        data = {
            "id": query,
            "locale": "en",
            "tt": "RjU5bWlk",
        }

        return requests.post(
            "https://ssstik.io/abc",
            params=self.config["params"],
            headers=self.config["headers"],
            data=data,
        )

    def __extract_from_html(self, query: str) -> tuple[str, str]:
        """
        Extracts the audio download link and the video description from the received HTML.

        Raises `VideoContentNotFound` when the service stays rate limited or the video has
        no downloadable audio.
        """

        downloadMp3Button = None
        responseSoup = None

        for attempt in range(TikTokSearcher.MAX_EXTRACTION_ATTEMPTS):
            response = self.__query_requester(query)
            responseSoup = BeautifulSoup(response.text, "html.parser")

            downloadMp3Button = responseSoup.select_one("a.music")
            if downloadMp3Button is not None:
                break

            # an empty body means the free tier rate limit was hit, so back off and retry
            BirbiaLogger.warn(
                f"No TikTok audio link on attempt {attempt + 1} "
                f"({response.headers.get('hx-trigger', 'unknown')}), waiting "
                f"{TikTokSearcher.RATE_LIMIT_WAIT}s"
            )
            time.sleep(TikTokSearcher.RATE_LIMIT_WAIT)

        if downloadMp3Button is None:
            raise VideoContentNotFound(f"TikTok video for url not found: {query}")

        downloadMp3BtnLink: str = downloadMp3Button["href"]

        video_description = "unknown video description."
        element_description = responseSoup.select_one("p.ssr-caption")
        if element_description is None:
            BirbiaLogger.warn("Could not get Tiktok video description.")
        else:
            video_description = element_description.get_text(strip=True)

        return (
            video_description,
            downloadMp3BtnLink,
        )

    def __download_audio(self, audio_id: str, audio_url: str, cache: BirbiaCache) -> Path:
        """
        Downloads the media and converts it to MP3 with FFmpeg.

        TikTok audio is always a container (MP4/M4A) rather than an MP3, so the file is
        converted before being cached, exactly like the Instagram searcher does.
        """

        response = requests.get(
            audio_url,
            headers={
                "User-Agent": self.config["headers"]["user-agent"],
                "Referer": "https://ssstik.io/",
            },
            allow_redirects=True,
            timeout=60,
        )
        if response.status_code != 200 or len(response.content) < 1:
            BirbiaLogger.error(f"Could not download TikTok audio for id '{audio_id}'")
            raise VideoContentNotFound(f"No audio downloaded for TikTok video: {audio_id}")

        cache_dir = cache.CACHE_DIR.joinpath(audio_id)
        cache_dir.mkdir(parents=True, exist_ok=True)

        media_path = cache_dir.joinpath("media.m4a")
        media_path.write_bytes(response.content)

        new_path = cache_dir.joinpath("audio.mp3")
        subprocess.run(
            f'ffmpeg -y -i "{media_path.absolute()}" "{new_path.absolute()}"',
            shell=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
        )
        BirbiaLogger.info("Converted TikTok audio to MP3")
        media_path.unlink()

        return new_path

    def __extract_with_ytdlp(self, query: str) -> tuple[str, str, str]:
        """
        Fallback extraction using `yt_dlp`, which resolves TikTok URLs anonymously.

        Returns the video id, the description and the audio-only media URL.
        """

        ydl_opts = {
            "quiet": True,
            "no_warnings": True,
            "http_headers": {"User-Agent": self.config["headers"]["user-agent"]},
        }

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(query, download=False)
        except yt_dlp.utils.DownloadError as error:
            BirbiaLogger.error("Could not extract TikTok video with yt-dlp:", error)
            raise VideoContentNotFound(f"No downloadable URL for TikTok video: {query}")

        if info.get("_type") == "playlist":
            info = info["entries"][0]

        formats = info.get("formats") or []
        # TikTok exposes a dedicated audio-only rendition, otherwise fall back to any media with audio
        media_url = next(
            (
                f["url"]
                for f in formats
                if f.get("vcodec") == "none" and f.get("acodec") != "none"
            ),
            next((f["url"] for f in formats if f.get("acodec") != "none"), None),
        )
        if media_url is None:
            BirbiaLogger.error(f"No downloadable audio for TikTok video: {query}")
            raise VideoContentNotFound(f"No downloadable audio for TikTok video: {query}")

        return info["id"], info.get("title") or "TikTok video", media_url

    def __online_search(
        self,
        birbia_cache: BirbiaCache,
        video_id: str,
        query: str,
    ):
        """
        Downloads and plays the requested TikTok URL from internet or cache.
        """

        try:
            description, audio_url = self.__extract_from_html(query)
        except VideoContentNotFound as error:
            BirbiaLogger.warn(f"Falling back to yt-dlp for TikTok video: {query}")
            video_id, description, audio_url = self.__extract_with_ytdlp(query)

        audio_cache = self.__download_audio(video_id, audio_url, birbia_cache)
        local_file = MP3(str(audio_cache.absolute()))

        audio = BirbiaAudio(
            str(audio_cache.absolute()),
            description[:255],
            query,
            local_file.info.length,
            video_id,
            pcm_audio=discord.FFmpegPCMAudio(str(audio_cache.absolute())),
        )

        birbia_cache.cache_audio_info(audio)

        return audio