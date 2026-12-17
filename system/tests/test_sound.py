#!/usr/bin/env python3
"""Which sink is the console's, and keeping the player's volume and mute
on it, against a fake Audio; and the real Wpctl's reading of pw-dump and
wpctl output. Standard library only."""

import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from couchmix_system.sound import (TICK, TICK_EVERY_S, TICK_STUCK_S, AudioError, Sink, Sound, Wpctl, clamp,  # noqa: E402
                                   hdmi_port, pick_sink)

# A Pi 5: one ALSA card per HDMI port.
HDMI0 = Sink(57, "alsa_output.platform-107c701400.hdmi.hdmi-stereo", "Built-in Audio Digital Stereo (HDMI)",
             "vc4-hdmi-0")
HDMI1 = Sink(58, "alsa_output.platform-107c706400.hdmi.hdmi-stereo", "Built-in Audio Digital Stereo (HDMI 2)",
             "vc4-hdmi-1")
USB = Sink(70, "alsa_output.usb-C-Media_USB_Audio-00.analog-stereo", "USB Audio Analog Stereo", "USB Audio")
BT = Sink(80, "bluez_output.AC_80_0A_00_00_01.1", "Headphones")


class FakeAudio:
    """PipeWire as Sound sees it. Volumes are percent, as wpctl shows them;
    PipeWire starts a new sink at 40%, as WirePlumber does."""

    def __init__(self, sinks, default=None):
        self.sinks, self.default = list(sinks), default
        self.levels = {s.id: [40, False] for s in self.sinks}
        self.calls = []
        self.down = False
        self.played = []  # (sink name, path) for each sound played
        self.playing = None  # the last one's process: None while it plays, else its exit code
        self.no_player = False

    def play(self, sink_name, path):
        if self.no_player:
            raise AudioError("pw-play isn't installed")
        self.played.append((sink_name, path))
        audio = self

        class Proc:
            killed = False

            def poll(self):
                return audio.playing

            def kill(self):
                self.killed = True
                audio.playing = -9

            def wait(self, timeout=None):
                return audio.playing
        self.playing = None
        self.proc = Proc()
        return self.proc

    def state(self):
        if self.down:
            raise AudioError("pw-dump: failed to connect: Host is down")
        return list(self.sinks), self.default

    def volume(self, sink_id):
        if sink_id not in self.levels:
            raise AudioError(f"Object '{sink_id}' not found")
        return tuple(self.levels[sink_id])

    def set_default(self, sink_id):
        self.calls.append(("default", sink_id))
        self.default = next(s.name for s in self.sinks if s.id == sink_id)

    def set_volume(self, sink_id, volume):
        self.volume(sink_id)
        self.calls.append(("volume", sink_id, volume))
        self.levels[sink_id][0] = volume

    def set_mute(self, sink_id, muted):
        self.calls.append(("mute", sink_id, muted))
        self.levels[sink_id][1] = muted

    def restart(self, new_ids=100):
        """PipeWire restarted: the same sinks under new ids, at 40%."""
        self.sinks = [Sink(s.id + new_ids, s.name, s.description, s.card) for s in self.sinks]
        self.levels = {s.id: [40, False] for s in self.sinks}


class FakeSettings:
    def __init__(self, volume=80, muted=False):
        self.data = {"display": {"overrides": {}}, "sound": {"volume": volume, "muted": muted,
                                                             "bluetooth": {"volume": 50, "muted": False}}}
        self.saves = 0

    def save(self):
        self.saves += 1


class Picking(unittest.TestCase):
    def test_the_port_the_display_is_on(self):
        self.assertEqual(pick_sink([HDMI0, HDMI1], "HDMI-A-1", default=HDMI1.name), HDMI0)
        self.assertEqual(pick_sink([HDMI0, HDMI1], "HDMI-A-2", default=HDMI0.name), HDMI1)

    def test_without_a_display_the_default_then_the_first(self):
        self.assertEqual(pick_sink([HDMI0, HDMI1], None, default=HDMI1.name), HDMI1)
        self.assertEqual(pick_sink([HDMI1, HDMI0], None, default=USB.name), HDMI0)

    def test_hdmi_over_usb_and_bluetooth(self):
        self.assertEqual(pick_sink([USB, BT, HDMI1], "HDMI-A-1", default=BT.name), HDMI1)

    def test_display_first_bluetooth_opt_in_keeps_hdmi_fallback(self):
        self.assertEqual(pick_sink([USB, BT, HDMI1], "HDMI-A-1", default=HDMI1.name, allow_bluetooth=True), BT)
        self.assertEqual(pick_sink([USB, HDMI1], "HDMI-A-1", default=USB.name, allow_bluetooth=True), HDMI1)
        self.assertIsNone(pick_sink([USB], "HDMI-A-1", allow_bluetooth=True))
        self.assertEqual(USB.output_kind, "usb")
        self.assertEqual(Sink(11, "bluez_output.device", "HDMI USB").output_kind, "bluetooth")

    def test_displayport_over_hdmi_even_if_hdmi_is_default(self):
        dp1 = Sink(21, "alsa_output.pci-gpu.DP-1", "USB-C Dock")
        dp2 = Sink(22, "alsa_output.pci-gpu.DP-2", "USB-C Dock")
        self.assertEqual(pick_sink([HDMI0, dp1, dp2], "DP-2", default=HDMI0.name), dp2)
        self.assertEqual(pick_sink([HDMI0, dp1, dp2], "HDMI-A-1", default=dp1.name), HDMI0)
        self.assertEqual(pick_sink([dp1, dp2], None, default=dp2.name), dp2)

    def test_unknown_connector_prefers_hdmi_and_dac_model_is_not_a_port(self):
        dp = Sink(2, "alsa_output.pci-card.DP-1")
        dac = Sink(1, "alsa_output.usb-DP-100.analog-stereo", "DAC DP-100", "USB DP-100")
        self.assertEqual(pick_sink([dp, HDMI1], None, default=dp.name), HDMI1)
        self.assertIsNone(pick_sink([dac], "DP-1"))
        self.assertIsNone(pick_sink([Sink(3, "bluez_output.remote", "DisplayPort Headset")]))

    def test_usb_c_display_without_known_port_and_bluetooth_a2dp(self):
        dock = Sink(15, "alsa_output.usb-dock", "USB-C DisplayPort Audio")
        bt = Sink(1, "bluez_output.a2dp-sink", "Headphones")
        self.assertEqual(pick_sink([HDMI1, dock, bt], "DP-1", default=HDMI1.name), dock)
        self.assertIsNone(pick_sink([USB, bt], "DP-1", default=bt.name))

    def test_no_hdmi_no_change(self):
        self.assertIsNone(pick_sink([USB, BT], "HDMI-A-1", default=USB.name))
        self.assertIsNone(pick_sink([], "HDMI-A-1"))

    def test_a_pc_gpus_hdmi(self):
        gpu = Sink(90, "alsa_output.pci-0000_01_00.1.hdmi-stereo", "TU106 High Definition Audio Controller "
                   "Digital Stereo (HDMI)", "HDA NVidia")
        self.assertTrue(gpu.hdmi)
        self.assertIsNone(gpu.port)
        self.assertEqual(pick_sink([USB, gpu], "HDMI-A-1"), gpu)

    def test_ports(self):
        self.assertEqual((hdmi_port("HDMI-A-1"), hdmi_port("HDMI-A-2"), hdmi_port("DP-1"), hdmi_port(None)),
                         (0, 1, None, None))
        self.assertEqual((HDMI0.port, HDMI1.port, USB.port), (0, 1, None))

    def test_rock5c_hdmi_over_es8316_headphone_jack(self):
        """ROCK 5C exposes HDMI0 audio alongside the onboard ES8316 3.5mm
        codec; card names across vendor/mainline kernels include
        rockchiphdmi0, rockchip-hdmi0, and hdmi0-sound."""
        es8316 = Sink(51, "alsa_output.platform-es8316-sound.stereo-fallback",
                      "Built-in Audio Stereo", "rk3588-es8316")
        for card in ("rockchiphdmi0", "rockchip-hdmi0", "hdmi0-sound", "ROCKCHIP-HDMI0"):
            rk_hdmi0 = Sink(52, "alsa_output.platform-hdmi0-sound.stereo-fallback",
                            "Built-in Audio Stereo", card)
            self.assertFalse(es8316.hdmi)
            self.assertTrue(rk_hdmi0.hdmi, card)
            self.assertEqual(rk_hdmi0.port, 0, card)
            self.assertEqual(pick_sink([es8316, USB, BT, rk_hdmi0], "HDMI-A-1", default=es8316.name), rk_hdmi0, card)

    def test_volume_steps(self):
        self.assertEqual([clamp(v) for v in (-5, 0, 3, 52, 97.6, 104, 200)], [0, 0, 5, 50, 100, 100, 100])


class Keeping(unittest.TestCase):
    def setUp(self):
        self.audio = FakeAudio([HDMI0, HDMI1], default=HDMI1.name)
        self.settings = FakeSettings()
        self.logged = []
        self.s = Sound(self.audio, self.settings, lambda kind, **f: self.logged.append(kind))

    def test_hdmi_made_the_default_at_the_players_volume(self):
        self.assertTrue(self.s.sync("HDMI-A-1"))
        self.assertEqual(self.audio.calls, [("volume", 57, 80), ("default", 57)])
        self.assertEqual(self.s.wire(), {"volume": 80, "muted": False, "step": 5,
                                         "output_kind": "display",
                                         "output": "Built-in Audio Digital Stereo (HDMI)", "error": None})
        self.audio.calls.clear()
        self.assertFalse(self.s.sync("HDMI-A-1"))
        self.assertEqual(self.audio.calls, [], "nothing to do the second time")

    def test_put_back_after_pipewire_restarts(self):
        self.s.sync("HDMI-A-1")
        self.s.change(muted=True)
        self.audio.restart()
        self.audio.default = HDMI1.name
        self.audio.calls.clear()
        self.s.sync("HDMI-A-1")
        self.assertEqual(self.audio.calls, [("mute", 157, True), ("volume", 157, 80), ("default", 157)])

    def test_someone_elses_volume_is_put_back(self):
        self.s.sync("HDMI-A-1")
        self.audio.levels[57][0] = 100
        self.s.sync("HDMI-A-1")
        self.assertEqual(self.audio.levels[57], [80, False])

    def test_volume_and_mute(self):
        self.s.sync("HDMI-A-1")
        self.s.change(muted=True)
        self.assertEqual(self.audio.levels[57], [80, True])
        self.audio.calls.clear()
        self.s.change(volume=85)
        self.assertEqual(self.audio.calls, [("volume", 57, 85), ("mute", 57, False)])
        self.assertEqual(self.audio.levels[57], [85, False], "a volume change unmutes")
        self.s.change(volume=103)
        self.assertEqual(self.settings.data["sound"], {"volume": 100, "muted": False,
                                                       "bluetooth": {"volume": 50, "muted": False}})
        self.assertEqual(self.settings.saves, 3)

    def test_changed_while_theres_no_sink(self):
        self.audio.down = True
        self.s.sync("HDMI-A-1")
        self.assertEqual(self.s.wire()["error"], "PipeWire isn't answering.")
        self.s.change(volume=30)
        self.assertEqual(self.audio.calls, [])
        self.audio.down = False
        self.s.sync("HDMI-A-1")
        self.assertEqual(self.audio.levels[57], [30, False])

    def test_the_sink_went_away_between_reads(self):
        self.s.sync("HDMI-A-1")
        self.audio.restart()
        self.s.change(volume=50)  # to the old id: fails, so it looks again
        self.assertEqual(self.audio.levels[157], [50, False])

    def test_no_hdmi(self):
        audio = FakeAudio([USB], default=USB.name)
        s = Sound(audio, self.settings, lambda *a, **k: None)
        s.sync("HDMI-A-1")
        self.assertEqual((s.wire()["output"], s.wire()["error"]), (None, "No TV audio output."))
        self.assertIsNone(s.wire()["output_kind"])
        self.assertEqual(audio.calls, [])


class Ticking(unittest.TestCase):
    """A tick at the new level on each step of the volume, on the HDMI sink,
    rate-limited so a held left or right doesn't stack them."""

    def setUp(self):
        self.audio = FakeAudio([HDMI0, HDMI1], default=HDMI1.name)
        self.settings = FakeSettings()
        self.logged = []
        self.t = 100.0
        self.s = Sound(self.audio, self.settings, lambda kind, **f: self.logged.append((kind, f)),
                       clock=lambda: self.t)
        self.s.sync("HDMI-A-1")

    def test_on_the_hdmi_sink(self):
        self.assertTrue(self.s.tick())
        self.assertEqual(self.audio.played, [(HDMI0.name, TICK)])

    def test_the_sound_itself(self):
        """Short and quiet: 40 ms at 48 kHz, stereo, peaking about -10 dBFS."""
        import array
        import wave
        with wave.open(TICK) as w:
            self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate()), (2, 2, 48000))
            self.assertLessEqual(w.getnframes() / w.getframerate(), 0.05)
            frames = array.array("h", w.readframes(w.getnframes()))
        peak = max(abs(x) for x in frames) / 32767
        self.assertTrue(0.2 < peak < 0.4, peak)
        self.assertLess(max(abs(x) for x in frames[-20:]), 400, "it fades out: no click at its end")

    def test_a_held_direction_doesnt_stack_them(self):
        """couchmix-input repeats a held button every 80 ms."""
        played = []
        for i in range(10):
            self.audio.playing = 0  # each has ended by the next step
            played.append(self.s.tick())
            self.t += 0.08
        self.assertEqual(played, [True, False, True, False, True, False, True, False, True, False])
        self.assertGreaterEqual(TICK_EVERY_S, 0.08)

    def test_not_over_one_still_playing(self):
        self.assertTrue(self.s.tick())
        self.t += 0.5
        self.assertFalse(self.s.tick(), "pw-play hasn't finished the last")
        self.audio.playing = 0
        self.assertTrue(self.s.tick())

    def test_a_stuck_pw_play_doesnt_hold_every_tick_back(self):
        """PipeWire not answering, or the sink gone under it: the 40 ms
        tick's pw-play would never end, and no tick would play again."""
        self.assertTrue(self.s.tick())
        stuck = self.audio.proc
        self.t += TICK_STUCK_S - 0.1
        self.assertFalse(self.s.tick())
        self.assertFalse(stuck.killed)
        self.t += 0.2
        self.assertTrue(self.s.tick())
        self.assertTrue(stuck.killed)
        self.assertEqual(len(self.audio.played), 2)
        self.assertEqual([k for k, _ in self.logged if k == "tick_stuck"], ["tick_stuck"])

    def test_not_muted_nor_without_a_sink(self):
        self.s.change(muted=True)
        self.assertFalse(self.s.tick())
        self.s.change(muted=False)
        self.s.sink = None
        self.assertFalse(self.s.tick())
        self.assertEqual(self.audio.played, [])

    def test_without_pw_play_it_says_so_once(self):
        self.audio.no_player = True
        for _ in range(3):
            self.t += 1
            self.assertFalse(self.s.tick())
        self.assertEqual([k for k, _ in self.logged if k == "tick_error"], ["tick_error"])

    def test_pw_play_is_asked_for_the_sink_by_name(self):
        runs = []

        class Popen:
            def __init__(self, args, **kw):
                runs.append(args)
        import couchmix_system.sound as sound
        real, sound.subprocess.Popen = sound.subprocess.Popen, Popen
        try:
            Wpctl().play(HDMI0.name, TICK)
        finally:
            sound.subprocess.Popen = real
        self.assertEqual(runs, [["pw-play", "--target", HDMI0.name, TICK]])


# What pw-dump prints on a Pi 5 under PipeWire 1.4, cut down to the objects
# and properties that matter here.
PW_DUMP = [
    {"id": 0, "type": "PipeWire:Interface:Core", "version": 4,
     "info": {"name": "pipewire-0", "props": {"core.name": "pipewire-0"}}},
    {"id": 41, "type": "PipeWire:Interface:Metadata", "version": 3,
     "props": {"metadata.name": "default"},
     "metadata": [{"subject": 0, "key": "default.configured.audio.sink", "type": "Spa:String:JSON",
                   "value": {"name": HDMI1.name}},
                  {"subject": 0, "key": "default.audio.sink", "type": "Spa:String:JSON",
                   "value": {"name": HDMI1.name}}]},
    {"id": 57, "type": "PipeWire:Interface:Node", "version": 3,
     "info": {"max-input-ports": 8, "state": "suspended",
              "props": {"alsa.card_name": "vc4-hdmi-0", "api.alsa.path": "hdmi:0", "device.api": "alsa",
                        "media.class": "Audio/Sink", "node.description": HDMI0.description,
                        "node.name": HDMI0.name, "node.nick": "MAI PCM i2s-hifi-0", "object.id": 57}}},
    {"id": 58, "type": "PipeWire:Interface:Node", "version": 3,
     "info": {"state": "idle",
              "props": {"alsa.card_name": "vc4-hdmi-1", "media.class": "Audio/Sink",
                        "node.description": HDMI1.description, "node.name": HDMI1.name}}},
    {"id": 90, "type": "PipeWire:Interface:Node", "version": 3,
     "info": {"props": {"media.class": "Stream/Output/Audio", "node.name": "couchmix-game",
                        "application.name": "couchmix-game"}}},
]


class RealWpctl(unittest.TestCase):
    def runner(self, replies):
        calls = []

        def run(args, **kw):
            calls.append(args)
            out = replies.get(tuple(args), (0, "", ""))
            if isinstance(out, Exception):
                raise out
            return subprocess.CompletedProcess(args, out[0], out[1], out[2])
        return run, calls

    def test_reads_sinks_and_the_default_from_pw_dump(self):
        run, _ = self.runner({("pw-dump",): (0, json.dumps(PW_DUMP), "")})
        sinks, default = Wpctl(run).state()
        self.assertEqual(sinks, [HDMI0, HDMI1])
        self.assertEqual(default, HDMI1.name)

    def test_displayport_only_identified_by_device_profile(self):
        props = {"media.class": "Audio/Sink", "node.name": "alsa_output.pci-0000_04_00.1.pro-output-3",
                 "device.profile.name": "HiFi", "device.profile.description": "USB-C DP-2"}
        obj = {"type": "PipeWire:Interface:Node", "id": 100, "info": {"props": props}}
        run, _ = self.runner({("pw-dump",): (0, json.dumps([obj]), "")})
        sinks, _ = Wpctl(run).state()
        self.assertEqual(pick_sink([*sinks, HDMI1], "DP-2", HDMI1.name).id, 100)

    def test_volume(self):
        run, _ = self.runner({("wpctl", "get-volume", "57"): (0, "Volume: 0.40\n", ""),
                              ("wpctl", "get-volume", "58"): (0, "Volume: 0.85 [MUTED]\n", "")})
        w = Wpctl(run)
        self.assertEqual(w.volume(57), (40, False))
        self.assertEqual(w.volume(58), (85, True))

    def test_changes(self):
        run, calls = self.runner({})
        w = Wpctl(run)
        w.set_default(57)
        w.set_volume(57, 55)
        w.set_mute(57, True)
        w.set_mute(57, False)
        self.assertEqual(calls, [["wpctl", "set-default", "57"], ["wpctl", "set-volume", "57", "0.55"],
                                 ["wpctl", "set-mute", "57", "1"], ["wpctl", "set-mute", "57", "0"]])

    def test_no_pipewire(self):
        run, _ = self.runner({("pw-dump",): (1, "", "pw-dump: can't connect: Host is down\n"),
                              ("wpctl", "get-volume", "57"): FileNotFoundError()})
        w = Wpctl(run)
        with self.assertRaisesRegex(AudioError, "Host is down"):
            w.state()
        with self.assertRaisesRegex(AudioError, "isn't installed"):
            w.volume(57)


class HandheldPolicy(unittest.TestCase):
    def setUp(self):
        self.game_bus = Sink(10, "couchmix-game-sink", "Couchmix Game Audio")
        self.speaker = Sink(20, "alsa_output.platform-sound.HiFi__Speaker__sink", "AYN-Odin2 Speaker", "AYN-Odin2", "HiFi")
        self.headphones = Sink(21, "alsa_output.platform-sound.HiFi__Headphones__sink", "AYN-Odin2 Headphones", "AYN-Odin2", "HiFi")
        self.dp = Sink(22, "alsa_output.platform-sound.HiFi__DisplayPort__sink", "AYN-Odin2 DisplayPort", "AYN-Odin2", "HiFi")
        self.bt = Sink(30, "bluez_output.AA_BB_CC_DD_EE_FF.1", "AirPods")

    def test_undocked_prefers_bluetooth_then_headphones_then_speaker_ignoring_game_bus(self):
        self.assertEqual(pick_sink([self.game_bus, self.dp, self.speaker], "DSI-1", policy="handheld"), self.speaker)
        # When both Speaker and Headphones nodes exist (ALSA UCM keeps both),
        # default to Speaker unless WirePlumber's jack detection made Headphones default.
        self.assertEqual(pick_sink([self.game_bus, self.dp, self.speaker, self.headphones], "DSI-1",
                                   default=self.speaker.name, policy="handheld"), self.speaker)
        self.assertEqual(pick_sink([self.game_bus, self.dp, self.speaker, self.headphones], "DSI-1",
                                   default=self.headphones.name, policy="handheld"), self.headphones)
        self.assertEqual(pick_sink([self.game_bus, self.dp, self.speaker, self.headphones], "DSI-1",
                                   policy="handheld"), self.speaker)
        self.assertEqual(pick_sink([self.game_bus, self.dp, self.speaker, self.headphones, self.bt], "DSI-1",
                                   default=self.speaker.name, policy="handheld", allow_bluetooth=True), self.bt)
        self.assertIsNone(pick_sink([self.game_bus, Sink(11, "auto_null", "Dummy Output")], "DSI-1", policy="handheld"))

    def test_docked_prefers_displayport_and_falls_back_when_monitor_has_no_audio(self):
        self.assertEqual(pick_sink([self.game_bus, self.speaker, self.headphones, self.dp], "DP-1", policy="handheld"),
                         self.dp)
        self.assertEqual(pick_sink([self.game_bus, self.speaker, self.headphones], "DP-1",
                                   default=self.headphones.name, policy="handheld"), self.headphones)
        self.assertEqual(pick_sink([self.game_bus, self.speaker, self.headphones], "DP-1",
                                   default=self.speaker.name, policy="handheld"), self.speaker)

    def test_bluetooth_off_ignores_even_a_default_bluetooth_sink(self):
        self.assertEqual(pick_sink([self.bt, self.speaker], "DSI-1", default=self.bt.name,
                                   policy="handheld", allow_bluetooth=False), self.speaker)
        self.assertIsNone(pick_sink([self.bt], "DSI-1", policy="handheld", allow_bluetooth=False))

    def test_disconnect_during_a_write_rebases_the_press_and_saves_only_the_fallback(self):
        audio = FakeAudio([self.speaker, self.bt], default=self.bt.name)
        settings = FakeSettings(volume=90)
        s = Sound(audio, settings, lambda *a, **kw: None, policy="handheld", bluetooth=True)
        s.sync("DSI-1")
        write = audio.set_volume

        def disappearing(sink_id, volume):
            if sink_id == self.bt.id:
                audio.sinks.remove(self.bt)
                del audio.levels[self.bt.id]
            write(sink_id, volume)

        audio.set_volume = disappearing
        audio.calls.clear()
        self.assertTrue(s.change(step=-1))
        self.assertEqual(audio.calls, [("volume", self.speaker.id, 85), ("default", self.speaker.id)])
        self.assertEqual(settings.data["sound"]["bluetooth"], {"volume": 50, "muted": False})
        self.assertEqual(settings.saves, 1)
        self.assertEqual(s.wire()["volume"], 85)

    def test_docked_bluetooth_switch_restores_independent_levels_before_rerouting(self):
        audio = FakeAudio([self.speaker, self.dp], default=self.dp.name)
        settings = FakeSettings(volume=100, muted=True)
        s = Sound(audio, settings, lambda *a, **kw: None, policy="handheld", bluetooth=True)
        s.sync("DP-1")
        audio.sinks.append(self.bt)
        audio.levels[self.bt.id] = [100, False]
        audio.calls.clear()
        self.assertTrue(s.sync("DP-1"))
        self.assertEqual(audio.calls, [("volume", self.bt.id, 50), ("default", self.bt.id)])
        self.assertEqual(s.wire()["output_kind"], "bluetooth")
        s.change(volume=32)
        s.change(muted=True)
        self.assertEqual(audio.levels[self.bt.id], [30, True])
        audio.sinks.remove(self.bt)
        audio.levels[self.dp.id] = [40, False]
        self.assertTrue(s.sync("DP-1"))
        self.assertEqual(audio.default, self.dp.name)
        self.assertEqual(audio.levels[self.dp.id], [100, True])
        s.change(volume=90)
        audio.sinks.append(self.bt)
        audio.levels[self.bt.id] = [40, False]
        audio.default = self.bt.name
        self.assertTrue(s.sync("DP-1"))
        self.assertEqual(audio.levels[self.bt.id], [30, True])
        self.assertEqual(audio.levels[self.dp.id], [90, False])

    def test_sound_sync_accepts_handheld_policy(self):
        audio = FakeAudio([self.game_bus, self.speaker, self.dp], default=self.game_bus.name)
        settings = FakeSettings(volume=70, muted=False)
        events = []
        s = Sound(audio, settings, lambda kind, **f: events.append((kind, f)), policy="handheld")
        self.assertTrue(s.sync("DSI-1"))
        self.assertEqual(s.sink, self.speaker)
        self.assertIsNone(s.error)
        self.assertTrue(s.sync("DP-1"))
        self.assertEqual(s.sink, self.dp)

    def test_bluetooth_bucket_defaults_when_missing_from_settings(self):
        audio = FakeAudio([self.speaker, self.bt], default=self.speaker.name)
        settings = FakeSettings(volume=80, muted=False)
        del settings.data["sound"]["bluetooth"]
        s = Sound(audio, settings, lambda *a, **kw: None, policy="handheld", bluetooth=True)
        self.assertTrue(s.sync("DSI-1"))
        self.assertEqual(s.sink, self.bt)
        self.assertEqual(audio.levels[self.bt.id], [50, False])
        self.assertEqual(settings.data["sound"]["bluetooth"], {"volume": 50, "muted": False})


if __name__ == "__main__":
    unittest.main()
