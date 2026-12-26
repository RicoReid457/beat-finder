"""Asks Windows for the title of whatever is playing, as shown by the volume controls. No screen, no sound."""
import asyncio

PLAYING = 4


async def _titles():
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Manager
    found = []
    for session in (await Manager.request_async()).get_sessions():
        try:
            if int(session.get_playback_info().playback_status) == PLAYING:
                info = await session.try_get_media_properties_async()
                if info.title:
                    found.append({"title": info.title, "artist": info.artist or ""})
        except OSError:
            continue  # that player closed while we were asking
    return found


def now_playing():
    return asyncio.run(_titles())
