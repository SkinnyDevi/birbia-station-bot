import asyncio
import threading
import time
from types import SimpleNamespace

import discord

from src.cogs.music import MusicCog
from src.core.music.birbia_queue import BirbiaAudio


def _setup_env(monkeypatch):
    monkeypatch.setenv("ENV_IS_DEV", "True")
    monkeypatch.setenv("PREFIX", "birbia")
    monkeypatch.setenv("DEV_PREFIX", "bbirbia")
    monkeypatch.setenv("DISCONNECT_DELAY", "600")
    monkeypatch.setenv("CMD_TIMEOUT", "0")


def _fake_ffmpeg_factory(calls):
    def _factory(source, **kwargs):
        calls.append((source, kwargs))
        return SimpleNamespace(source=source, kwargs=kwargs)

    return _factory


def _make_audio(audio_id: str, title: str, url: str):
    return BirbiaAudio(
        source_url=url,
        title=title,
        url=url,
        length=42,
        audio_id=audio_id,
    )


def _make_fake_vc(channel, connected: bool = True):
    vc = SimpleNamespace()
    vc.channel = channel
    vc._connected = connected
    vc._playing = False
    vc._paused = False
    vc.played = []
    vc.after_callbacks = []
    vc.moved_to = []
    vc.disconnect_calls = []

    def is_connected():
        return vc._connected

    def is_playing():
        return vc._playing

    def is_paused():
        return vc._paused

    def play(source, *, after=None):
        if not vc._connected:
            raise discord.ClientException("Not connected to voice.")
        if vc._playing:
            raise discord.ClientException("Already playing audio.")
        vc._playing = True
        vc._paused = False
        vc.played.append(source)
        vc.after_callbacks.append(after)

    def stop():
        vc._playing = False
        vc._paused = False

    async def move_to(target):
        vc.moved_to.append(target)
        vc.channel = target

    async def disconnect(*, force=False):
        vc.disconnect_calls.append(force)
        vc._connected = False
        vc._playing = False
        vc._paused = False

    vc.is_connected = is_connected
    vc.is_playing = is_playing
    vc.is_paused = is_paused
    vc.play = play
    vc.stop = stop
    vc.move_to = move_to
    vc.disconnect = disconnect
    return vc


def _make_ctx(channel, guild):
    sent = []

    async def send(content=None, *, embed=None):
        sent.append((content, embed))

    ctx = SimpleNamespace(
        author=SimpleNamespace(voice=SimpleNamespace(channel=channel)),
        guild=guild,
        voice_client=guild.voice_client,
        send=send,
    )
    return ctx, sent


def test_birbia_audio_lazy_pcm_and_regenerate(monkeypatch):
    calls = []
    monkeypatch.setattr(discord, "FFmpegPCMAudio", _fake_ffmpeg_factory(calls))

    audio = _make_audio("abc123", "Test Song", "https://example.com/audio.mp3")
    assert calls == []

    pcm = audio.pcm_audio
    assert pcm.source == "https://example.com/audio.mp3"
    assert pcm.kwargs == BirbiaAudio.FFMPEG_CFG
    assert len(calls) == 1

    local_audio = _make_audio("loc123", "Local Song", "/tmp/audio.mp3")
    local_pcm = local_audio.pcm_audio
    assert local_pcm.source == "/tmp/audio.mp3"
    assert local_pcm.kwargs == {}
    assert len(calls) == 2

    local_audio.regenerate()
    assert len(calls) == 3


def test_play_does_not_block_event_loop(monkeypatch):
    _setup_env(monkeypatch)
    calls = []
    monkeypatch.setattr(discord, "FFmpegPCMAudio", _fake_ffmpeg_factory(calls))

    async def scenario():
        cog = MusicCog(SimpleNamespace())
        guild = SimpleNamespace(voice_client=None)
        channel = SimpleNamespace(members=[1])

        async def connect():
            vc = _make_fake_vc(channel, connected=True)
            guild.voice_client = vc
            return vc

        channel.connect = connect

        def slow_search(query: str):
            time.sleep(0.25)
            return _make_audio("yt1", "Slow Track", "https://example.com/yt1.mp3")

        cog.audio_search = SimpleNamespace(search=slow_search)
        ctx, _ = _make_ctx(channel, guild)

        ticks = 0

        async def heartbeat():
            nonlocal ticks
            for _ in range(5):
                await asyncio.sleep(0.03)
                ticks += 1

        await asyncio.gather(
            cog.play.callback(cog, ctx, "https://youtube.com/watch?v=12345678901"),
            heartbeat(),
        )
        cog.cog_unload()

        assert ticks == 5
        assert len(cog.vc.played) == 1

    asyncio.run(scenario())


def test_play_queues_and_advances_via_after_callback(monkeypatch):
    _setup_env(monkeypatch)
    calls = []
    monkeypatch.setattr(discord, "FFmpegPCMAudio", _fake_ffmpeg_factory(calls))

    async def scenario():
        cog = MusicCog(SimpleNamespace())
        guild = SimpleNamespace(voice_client=None)
        channel = SimpleNamespace(members=[1])

        async def connect():
            vc = _make_fake_vc(channel, connected=True)
            guild.voice_client = vc
            return vc

        channel.connect = connect

        tracks = {
            "first": _make_audio("id1", "First Track", "/tmp/first.mp3"),
            "second": _make_audio("id2", "Second Track", "/tmp/second.mp3"),
        }
        cog.audio_search = SimpleNamespace(search=lambda q: tracks[q])

        ctx1, _ = _make_ctx(channel, guild)
        ctx2, _ = _make_ctx(channel, guild)

        await cog.play.callback(cog, ctx1, "first")
        assert len(cog.vc.played) == 1
        assert cog.vc.played[0].source == "/tmp/first.mp3"
        assert cog.music_queue.now().audio_id == "id1"

        await cog.play.callback(cog, ctx2, "second")
        assert len(cog.vc.played) == 1
        assert cog.music_queue.queue_length() == 1

        # Simulate AudioPlayer finishing track 1 on a background thread
        cog.vc._playing = False
        after_cb = cog.vc.after_callbacks[0]
        thread = threading.Thread(target=after_cb, args=(None,))
        thread.start()
        thread.join()

        for _ in range(20):
            if len(cog.vc.played) == 2:
                break
            await asyncio.sleep(0.02)

        cog.cog_unload()

        assert len(cog.vc.played) == 2
        assert cog.vc.played[1].source == "/tmp/second.mp3"
        assert cog.music_queue.now().audio_id == "id2"
        assert cog.music_queue.is_queue_empty()

    asyncio.run(scenario())


def test_play_reuses_reconnecting_voice_client(monkeypatch):
    _setup_env(monkeypatch)
    calls = []
    monkeypatch.setattr(discord, "FFmpegPCMAudio", _fake_ffmpeg_factory(calls))

    async def scenario():
        cog = MusicCog(SimpleNamespace())
        channel = SimpleNamespace(members=[1])
        reconnecting_vc = _make_fake_vc(channel, connected=False)
        guild = SimpleNamespace(voice_client=reconnecting_vc)
        cog.vc = reconnecting_vc

        connect_attempts = 0

        async def connect():
            nonlocal connect_attempts
            connect_attempts += 1
            raise discord.ClientException("Already connected to a voice channel.")

        channel.connect = connect
        cog.audio_search = SimpleNamespace(
            search=lambda q: _make_audio("yt2", "YT Track", "/tmp/yt2.mp3")
        )
        ctx, sent = _make_ctx(channel, guild)

        async def finish_reconnect():
            await asyncio.sleep(0.1)
            reconnecting_vc._connected = True

        await asyncio.gather(
            cog.play.callback(cog, ctx, "yt"),
            finish_reconnect(),
        )
        cog.cog_unload()

        assert connect_attempts == 0
        assert len(reconnecting_vc.played) == 1
        assert reconnecting_vc.played[0].source == "/tmp/yt2.mp3"
        assert all(msg != cog._MusicCog__language.play_failed_error for msg, _ in sent)

    asyncio.run(scenario())


def test_play_replaces_stale_disconnected_voice_client(monkeypatch):
    _setup_env(monkeypatch)
    calls = []
    monkeypatch.setattr(discord, "FFmpegPCMAudio", _fake_ffmpeg_factory(calls))

    async def scenario():
        cog = MusicCog(SimpleNamespace())
        channel = SimpleNamespace(members=[1])
        stale_vc = _make_fake_vc(channel, connected=False)
        fresh_vc = _make_fake_vc(channel, connected=True)
        guild = SimpleNamespace(voice_client=stale_vc)
        cog.vc = stale_vc

        async def connect():
            assert stale_vc.disconnect_calls == [True]
            guild.voice_client = fresh_vc
            return fresh_vc

        channel.connect = connect
        cog.audio_search = SimpleNamespace(
            search=lambda q: _make_audio("yt3", "YT Track", "/tmp/yt3.mp3")
        )
        ctx, _ = _make_ctx(channel, guild)

        await cog.play.callback(cog, ctx, "yt")
        cog.cog_unload()

        assert cog.vc is fresh_vc
        assert len(fresh_vc.played) == 1
        assert fresh_vc.played[0].source == "/tmp/yt3.mp3"

    asyncio.run(scenario())


def test_play_while_paused_queues_without_overwriting(monkeypatch):
    _setup_env(monkeypatch)
    calls = []
    monkeypatch.setattr(discord, "FFmpegPCMAudio", _fake_ffmpeg_factory(calls))

    async def scenario():
        cog = MusicCog(SimpleNamespace())
        channel = SimpleNamespace(members=[1])
        vc = _make_fake_vc(channel, connected=True)
        guild = SimpleNamespace(voice_client=vc)
        cog.vc = vc

        # Simulate track 1 currently paused
        vc._playing = False
        vc._paused = True

        cog.audio_search = SimpleNamespace(
            search=lambda q: _make_audio("q1", "Queued Track", "/tmp/q1.mp3")
        )
        ctx, _ = _make_ctx(channel, guild)

        await cog.play.callback(cog, ctx, "q1")
        cog.cog_unload()

        assert len(vc.played) == 0
        assert cog.music_queue.queue_length() == 1

    asyncio.run(scenario())


def test_queue_next_preserves_track_if_vc_stays_disconnected(monkeypatch):
    _setup_env(monkeypatch)
    calls = []
    monkeypatch.setattr(discord, "FFmpegPCMAudio", _fake_ffmpeg_factory(calls))

    async def scenario():
        cog = MusicCog(SimpleNamespace())
        channel = SimpleNamespace(members=[1])
        vc = _make_fake_vc(channel, connected=False)
        cog.vc = vc

        queued = _make_audio("q2", "Queued Track", "/tmp/q2.mp3")
        cog.music_queue.add_to_queue(queued)

        await cog._MusicCog__queue_next()

        assert cog.music_queue.queue_length() == 1
        assert cog.music_queue.up_next() is queued
        assert len(vc.played) == 0

    asyncio.run(scenario())
