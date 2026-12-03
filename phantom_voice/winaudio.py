"""The microphone and speaker through PortAudio (the sounddevice library), standing in for PipeWire's pw-record,
pw-play and pw-dump. Each use is its own short program, as with those tools: stopping it closes the device, and the
list of devices is read fresh every time.

    winaudio.py list              the default microphone and speaker, as JSON
    winaudio.py record RATE       raw 16-bit mono sound from the microphone, to standard output
    winaudio.py play RATE         raw 16-bit mono sound from standard input, to the speaker
"""
import json
import os
import re
import sys
import time

BLOCK = 512  # samples at a time (32 ms at 16 kHz)
# Only these are taken to be worn on the head. Guessing wrong the other way is harmless (you cannot interrupt her);
# guessing wrong this way would let her hear herself and interrupt herself.
HEADSET = re.compile(r"head(?:set|phone)|hands-?free|earbud|earphone|airpods|buds", re.I)


def devices(sd) -> dict:
    out = {}
    for kind, key in (("input", "mic"), ("output", "speaker")):
        try:
            out[key] = str(sd.query_devices(kind=kind)["name"])
        except Exception:  # noqa: BLE001 - none of that kind
            out[key] = None
    return out


def is_headset(found: dict) -> bool:
    """Both the microphone and the speaker are a headset's."""
    return all(found.get(k) and HEADSET.search(found[k]) for k in ("mic", "speaker"))


def record(sd, rate: int, out) -> None:
    with sd.RawInputStream(samplerate=rate, channels=1, dtype="int16", blocksize=BLOCK) as stream:
        while True:
            data, _overflowed = stream.read(BLOCK)
            out.write(bytes(data))
            out.flush()


def play(sd, rate: int, source) -> None:
    with sd.RawOutputStream(samplerate=rate, channels=1, dtype="int16", latency="low") as stream:
        odd = b""
        while True:
            data = os.read(source.fileno(), 4096)
            if not data:
                break
            data = odd + data
            whole = len(data) - len(data) % 2
            odd = data[whole:]
            if whole:
                stream.write(data[:whole])
        # leaving the block stops the stream, which first plays what is still buffered
    time.sleep(0.05)


def main(argv: list[str]) -> int:
    import sounddevice as sd

    try:
        if argv[:1] == ["list"]:
            print(json.dumps(devices(sd)))
        elif argv[:1] == ["record"]:
            record(sd, int(argv[1]), sys.stdout.buffer)
        elif argv[:1] == ["play"]:
            play(sd, int(argv[1]), sys.stdin.buffer)
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    except Exception as e:  # noqa: BLE001
        print(f"sound: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
