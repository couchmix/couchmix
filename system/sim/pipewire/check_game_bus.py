"""Measure Home-menu ramps and switch a playing game's PipeWire output."""
import array
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
import wave

sys.path.insert(0, "/repo/console")
sys.path.insert(0, "/system")
from couchmix_system.settings import Settings
from couchmix_system.sound import Sound, Wpctl
from runner.audio_fader import GameAudioFader


def measure(samples, rate):
    """Measure the 95%-to-5% fall and rise, excluding stream startup/shutdown."""
    peak = max(samples)
    assert peak > 1000, "Pulse stream did not reach the HDMI monitor"
    lo, hi = peak * .05, peak * .95
    start = next(i for i, x in enumerate(samples) if x >= hi)
    low = next(i for i in range(start, len(samples)) if samples[i] <= lo)
    down = max(i for i in range(start, low) if samples[i] >= hi)
    high = next(i for i in range(low, len(samples)) if samples[i] >= hi)
    up = max(i for i in range(low, high) if samples[i] <= lo)
    assert up - low >= rate * .075, "game bus did not stay silent"
    assert max(abs(x) for x in samples[low+rate//50:up-rate//50]) < 3, "audio leaked while muted"
    for a, b in ((down, low), (up, high)):
        ms = (b - a) * 1000 / rate
        jump = max(abs(samples[i] - samples[i-1]) for i in range(a, b+1))
        print(f"game bus ramp {ms:.1f} ms (5–95%), largest step {jump/peak:.1%}")
        assert 25 <= ms <= 70 and jump < peak * .06, "discontinuous or missing audio ramp"


def check_routing():
    streams = json.loads(subprocess.check_output(["pactl", "--format=json", "list", "sink-inputs"]))
    bus = next(s for s in streams if s["properties"].get("node.name") == "couchmix-game-bus-out")
    game = next(s for s in streams if s["properties"].get("media.name") == "game-bus-test")
    for command in (["set-sink-input-mute", str(bus["index"]), "1"],
                    ["move-sink-input", str(game["index"]), "usb-c-dock"]):
        result = subprocess.run(["pactl", *command], capture_output=True, text=True, timeout=5)
        assert result.returncode and "Access denied" in result.stderr, (command, result)
    print("ok   Pulse cannot mute the game bus or move game playback off it")


def wait_for_game_output(target):
    """WirePlumber must relink the running loopback, even if the old sink vanishes."""
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        objects = json.loads(subprocess.check_output(["pw-dump"]))
        nodes = {o["id"]: o["info"]["props"].get("node.name") for o in objects
                 if o["type"] == "PipeWire:Interface:Node"}
        links = (o["info"] for o in objects if o["type"] == "PipeWire:Interface:Link")
        outputs = {nodes.get(link["input-node-id"]) for link in links
                   if link["state"] == "active" and nodes.get(link["output-node-id"]) == "couchmix-game-bus-out"}
        if outputs == {target}:
            return
        time.sleep(.05)
    raise AssertionError(f"game bus outputs {outputs}, expected {target}")


def check_bluetooth(settings_path, hdmi):
    # BlueZ's remote endpoint is simulated. PipeWire, WirePlumber and the
    # running Pulse game stream are real, including the default-sink policy.
    audio = Wpctl()
    settings = Settings(str(settings_path), lambda event, **fields: print(event, fields))
    sound = Sound(audio, settings, lambda *a, **kw: None, bluetooth=True)
    sound.sync("HDMI-A-1")
    wait_for_game_output(hdmi)
    name = "bluez_output.AA_BB_CC_DD_EE_FF.1"
    subprocess.run(["pw-cli", "create-node", "adapter",
                    f"{{ factory.name=support.null-audio-sink node.name={name} media.class=Audio/Sink "
                    "object.linger=true audio.position=[FL FR] }"], check=True)
    time.sleep(.3)
    subprocess.run(["pw-play", "--target", name, "/tmp/tone.wav"], check=True, timeout=5)
    sound.sync("HDMI-A-1")
    wait_for_game_output(name)
    assert sound.sink.name == name and audio.volume(sound.sink.id) == (50, False)
    subprocess.run(["pw-cli", "destroy", str(sound.sink.id)], check=True)
    sound.sync("HDMI-A-1")
    wait_for_game_output(hdmi)
    assert sound.sink.name == hdmi and audio.volume(sound.sink.id) == (80, False)
    print("ok   running game bus switched HDMI → simulated Bluetooth → HDMI at independent volumes")


def main():
    with tempfile.TemporaryDirectory() as d:
        src, dst = Path(d) / "steady.wav", Path(d) / "monitor.wav"
        with wave.open(str(src), "wb") as wav:
            wav.setparams((2, 2, 48000, 0, "NONE", ""))
            wav.writeframes(struct.pack("<hh", 16384, 16384) * (48000 * 10))
        fader = GameAudioFader(os.environ["COUCHMIX_TEST_FADER"])
        fader.reset_open()
        # Even an explicitly selected hardware sink must go through the bus.
        target = "alsa_output.platform-107c701400.hdmi.hdmi-stereo"
        game = subprocess.Popen(["paplay", "--stream-name=game-bus-test", "--device", target, str(src)])
        try:
            time.sleep(.4)
            check_routing()
            record = subprocess.Popen(["pw-record", "-P", "{ stream.capture.sink=true }",
                                       "--target", target, "--rate", "48000", "--channels", "2",
                                       "--format", "s16", str(dst)])
            try:
                time.sleep(.4)
                fader.fade_out()
                time.sleep(.25)
                fader.fade_in()
                time.sleep(.25)
            finally:
                record.terminate()
                record.wait(timeout=5)
            check_bluetooth(Path(d) / "settings.json", target)
            assert game.poll() is None, "game stream ended during sink switch"
        finally:
            game.terminate()
            game.wait(timeout=5)
            fader.close()
        with wave.open(str(dst)) as wav:
            samples = array.array("h", wav.readframes(wav.getnframes()))[::wav.getnchannels()]
            measure(samples, wav.getframerate())


if __name__ == "__main__":
    main()
