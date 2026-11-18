"""Generate a royalty-free, built-in 'Deep Storyteller' cinematic background bed.

Layers (all synthesized on the fly - no copyright, no external downloads):
  - low sub drone (49 Hz) with slow swell
  - warm minor pad (A1 root + fifth + octave) with tremolo
  - soft heartbeat kick pulse (every 1.5 s)
  - subtle noise hats + end riser for tension
Written as 44.1 kHz 16-bit stereo WAV.
"""
import math
import random
import struct
import wave
from pathlib import Path

SR = 44100


def _write_wav(path, left, right):
    path = Path(path)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        frames = bytearray()
        for l, r in zip(left, right):
            frames += struct.pack("<hh", max(-32767, min(32767, int(l * 32767))),
                                  max(-32767, min(32767, int(r * 32767))))
        wf.writeframes(bytes(frames))


def generate(duration, path, intensity=1.0):
    """Generate a duration-second music bed at path."""
    duration = max(2.0, float(duration))
    n = int(SR * duration)
    try:
        import numpy as np
    except ImportError:
        _generate_std(duration, path, intensity, n)
        return
    rng = np.random.default_rng(1234)
    t = np.arange(n) / SR

    sub = 0.26 * np.sin(2 * np.pi * 49.0 * t) * (0.55 + 0.45 * np.sin(2 * np.pi * 0.07 * t))
    pad = (0.10 * np.sin(2 * np.pi * 110.0 * t)
           + 0.075 * np.sin(2 * np.pi * 164.81 * t)
           + 0.055 * np.sin(2 * np.pi * 220.0 * t))
    pad *= 0.55 + 0.45 * np.sin(2 * np.pi * 0.13 * t + 1.0)

    kick_phase = np.mod(t, 1.5)
    kick = 0.42 * np.sin(2 * np.pi * 52.0 * t) * np.exp(-kick_phase * 6.0)

    noise = rng.normal(0.0, 1.0, n)
    hat_phase = np.mod(t, 0.75)
    hats = 0.028 * noise * np.exp(-hat_phase * 28.0)

    riser = np.zeros(n)
    riser_len = min(int(4.0 * SR), n // 3)
    ramp = np.linspace(0.0, 1.0, riser_len) ** 2
    riser[-riser_len:] = 0.05 * noise[-riser_len:] * ramp

    mix = intensity * (sub + pad + kick + hats + riser)
    # gentle fade in / fade out
    fi = min(int(1.0 * SR), n // 4)
    fo = min(int(2.0 * SR), n // 3)
    env = np.ones(n)
    env[:fi] = np.linspace(0, 1, fi)
    env[-fo:] = np.linspace(1, 0, fo)
    mix *= env
    peak = float(np.max(np.abs(mix))) or 1.0
    mix = mix / peak * 0.82

    delay = int(0.012 * SR)
    left = mix
    right = np.concatenate([np.zeros(delay), mix[:-delay]]) if delay < n else mix
    _write_wav(path, left, right)


def _generate_std(duration, path, intensity, n):
    """Pure-python fallback (slower but dependency-free)."""
    rng = random.Random(1234)
    left = [0.0] * n
    right = [0.0] * n
    delay = int(0.012 * SR)
    two_pi = 2.0 * math.pi
    for i in range(n):
        t = i / SR
        v = 0.26 * math.sin(two_pi * 49.0 * t) * (0.55 + 0.45 * math.sin(two_pi * 0.07 * t))
        v += (0.10 * math.sin(two_pi * 110.0 * t)
              + 0.075 * math.sin(two_pi * 164.81 * t)
              + 0.055 * math.sin(two_pi * 220.0 * t)) * (0.55 + 0.45 * math.sin(two_pi * 0.13 * t + 1.0))
        kp = t % 1.5
        v += 0.42 * math.sin(two_pi * 52.0 * t) * math.exp(-kp * 6.0)
        hp = t % 0.75
        v += 0.028 * rng.gauss(0.0, 1.0) * math.exp(-hp * 28.0)
        riser_len = min(int(4.0 * SR), n // 3)
        if i >= n - riser_len:
            prog = (i - (n - riser_len)) / riser_len
            v += 0.05 * rng.gauss(0.0, 1.0) * (prog ** 2)
        fi = min(int(1.0 * SR), n // 4)
        fo = min(int(2.0 * SR), n // 3)
        if i < fi:
            v *= i / fi
        if i >= n - fo:
            v *= (n - i) / fo
        left[i] = v * intensity
        if i >= delay:
            right[i] = left[i - delay]
        else:
            right[i] = v * intensity
    peak = max(1e-9, max(abs(x) for x in left))
    g = 0.82 / peak
    left = [x * g for x in left]
    right = [x * g for x in right]
    _write_wav(path, left, right)
