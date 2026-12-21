"""Run with py check_media.py to verify Windows media sessions without an ESP32."""
import asyncio
import traceback
from media import choose_session, media_kind, windows_cover

async def main():
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager
    manager = await GlobalSystemMediaTransportControlsSessionManager.request_async()
    sessions = list(manager.get_sessions())
    print(f'Windows media sessions: {len(sessions)}')
    for s in sessions:
        print('  source:', s.source_app_user_model_id)
        print('  playback:', s.get_playback_info().playback_status)
    selected = choose_session(manager)
    if not selected:
        print('NO ACTIVE PLAYING SESSION. Start music and try again.')
        return
    props = await selected.try_get_media_properties_async()
    print('Selected:',selected.source_app_user_model_id)
    print('Title:', props.title, 'Artist:', props.artist)
    data = await windows_cover(props)
    if data:
        from pathlib import Path
        Path('diagnostic_original_artwork.png').write_bytes(data)
        print('Thumbnail:',len(data),'bytes. Saved diagnostic_original_artwork.png')
    else:
        print('Thumbnail: not provided by Windows')

if __name__ == '__main__':
    try: asyncio.run(main())
    except Exception: traceback.print_exc()
