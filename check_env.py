"""Verify that every ViralForge dependency imports and report versions."""
import importlib.metadata
import sys

print("python", sys.version.split()[0])
try:
    import yt_dlp
    print("yt-dlp", yt_dlp.version.__version__)
except Exception as exc:  # noqa: BLE001
    print("yt-dlp FAIL:", exc)
try:
    import faster_whisper
    print("faster-whisper", faster_whisper.__version__)
except Exception as exc:  # noqa: BLE001
    print("faster-whisper FAIL:", exc)
try:
    import edge_tts
    print("edge-tts", importlib.metadata.version("edge-tts"))
except Exception as exc:  # noqa: BLE001
    print("edge-tts FAIL:", exc)
try:
    import numpy
    print("numpy", numpy.__version__)
except Exception as exc:  # noqa: BLE001
    print("numpy FAIL:", exc)
