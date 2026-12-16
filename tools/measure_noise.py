"""Measure noise attenuation and speech projection using an existing test WAV."""

import argparse
import math
import random
import time
import wave
from array import array

from nvgram.media.denoise import LEVELS, RATE, SAMPLES, NoiseFilter


def power(values):
    return sum(x * x for x in values)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sample", nargs="?", default="/usr/share/sounds/alsa/Front_Center.wav")
    args = parser.parse_args()
    with wave.open(args.sample) as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, RATE):
            parser.error("Supply a mono 48 kHz 16-bit speech WAV")
        speech = array("h", wav.readframes(67200))
    if not power(speech):
        parser.error("Supply a non-silent WAV")
    rng = random.Random(11)
    # Warm up the noise estimate for two seconds, then add speech.
    signal = [0] * (2 * RATE) + list(speech)
    signal.extend([0] * (SAMPLES * 10 - len(signal) % SAMPLES))
    noisy = array("h", (min(32767, max(-32768, s + round(rng.gauss(0, 550)))) for s in signal))
    raw = noisy.tobytes()
    for level in range(1, len(LEVELS)):
        dsp = NoiseFilter(level)
        if not dsp.level:
            parser.error("SpeexDSP unavailable")
        start = time.perf_counter()
        filtered = array("h", dsp.process(raw))
        cost = (time.perf_counter() - start) * 1000 * SAMPLES / len(filtered)
        noise = 10 * math.log10(power(filtered[RATE : 2 * RATE]) / power(noisy[RATE : 2 * RATE]))
        # Speex overlap-add introduces one frame of delay.
        aligned = filtered[2 * RATE + SAMPLES :]
        gain = sum(x * y for x, y in zip(aligned, speech)) / power(speech)
        print(
            f"{LEVELS[level]}   noise {noise:.1f} dB   speech projection {20 * math.log10(gain):.1f} dB   {cost:.3f} ms/frame"
        )


if __name__ == "__main__":
    main()
