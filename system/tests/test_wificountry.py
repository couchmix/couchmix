#!/usr/bin/env python3
"""The Wi-Fi country (wificountry.py): reading what the
access points announce from iw's scan output (recorded on the Pi:
tests/iw/), choosing, and the flow against a pretend radio and root helper
(sim/fake_iw.py): announced, none announced and picked, the helper missing,
a console that has a country never touched, and one that moves. Then the
same over couchmix-system's socket. Standard library only:

  python3 -m unittest tests.test_wificountry      (from system/)

The helper's own steps run in a container: sim/wificountry/.
"""

import os
import struct
import sys
import tempfile
import threading
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "sim"))

import fake_iw  # noqa: E402
from couchmix_system import wificountry as wc  # noqa: E402

# The dev Pi's own, as the Imager left it (2026-10-08).
PI_CMDLINE = ("console=serial0,115200 console=tty1 root=PARTUUID=8b185d7a-02 rootfstype=ext4 fsck.repair=yes rootwait "
              "ds=nocloud;i=rpi-imager-1790992167167 cfg80211.ieee80211_regdom=US cgroup_enable=memory "
              "video=HDMI-A-1:1920x1080@60 quiet")
FRESH_CMDLINE = ("console=serial0,115200 console=tty1 root=PARTUUID=8b185d7a-02 rootfstype=ext4 fsck.repair=yes "
                 "rootwait cgroup_enable=memory video=HDMI-A-1:1920x1080@60 quiet")
ISO = """# ISO 3166 alpha-2 country codes
#country-
#code\tname of country, territory, area, or subdivision
AX\tÅland Islands
CA\tCanada
DE\tGermany
FR\tFrance
GB\tBritain (UK)
JP\tJapan
MX\tMexico
NL\tNetherlands
US\tUnited States
ZA\tSouth Africa
"""


def regdb(codes):
    """A regulatory.db with these countries (and 00), as db2fw.py lays it out."""
    body = b"".join(c.encode() + struct.pack(">H", 0) for c in ["00"] + sorted(codes))
    return b"RGDB" + struct.pack(">I", 20) + body + b"\0\0\0\0"


class Parsing(unittest.TestCase):
    def test_the_pis_scan(self):
        """`iw dev wlan0 scan dump` on the Pi, after NetworkManager's scan:
        a mesh of four access points, each with a guest network, all
        announcing US (names and addresses changed: as changed, two
        routers' worth, 02:00:00:00:01:0x and :02:0x)."""
        aps = wc.parse_scan(fake_iw.recorded("pi5-scan-dump.txt"))
        self.assertEqual(len(aps), 8)
        self.assertEqual([a["country"] for a in aps], ["US"] * 8)
        self.assertEqual({a["ssid"] for a in aps}, {"Home", "Home-guest"})
        self.assertEqual((aps[0]["associated"], aps[0]["signal"], aps[0]["freq"]), (True, -55.0, 2462.0))
        self.assertEqual(sum(a["associated"] for a in aps), 1)
        self.assertEqual(sorted({a["freq"] for a in aps}), [2412.0, 2462.0, 5745.0])
        t = wc.tally(aps)
        self.assertEqual(t, {"US": {"aps": 2, "best": -55.0}}, "routers, not each network they send")
        self.assertEqual(wc.winner(t), "US")

    def test_iw_reg_get_and_iw_dev(self):
        self.assertEqual(wc.reg_get_country(fake_iw.recorded("pi5-reg-get-us.txt")), "US")
        self.assertEqual(wc.reg_get_country(fake_iw.recorded("world-reg-get.txt")), "00",
                         "the global domain's, not brcmfmac's phy#0 99")
        self.assertIsNone(wc.reg_get_country("phy#0\ncountry 99: DFS-UNSET\n"))
        self.assertEqual(wc.first_interface(fake_iw.recorded("pi5-iw-dev.txt")), "wlan0")
        self.assertIsNone(wc.first_interface("phy#0\n\tUnnamed/non-netdev interface\n"))

    def test_the_cmdline(self):
        self.assertEqual(wc.bootargs.country("pi-cmdline", PI_CMDLINE), "US")
        self.assertIsNone(wc.bootargs.country("pi-cmdline", FRESH_CMDLINE))
        self.assertEqual(wc.bootargs.country("pi-cmdline", "a cfg80211.ieee80211_regdom=GB b cfg80211.ieee80211_regdom=FR"), "FR",
                         "the last, as the kernel takes it")
        self.assertIsNone(wc.bootargs.country("pi-cmdline", "xcfg80211.ieee80211_regdom=GB"))

    def test_armbian_and_proc_cmdline_fallbacks(self):
        armbian = "verbosity=1\nextraargs=cgroup_enable=memory video=HDMI-A-1:1920x1080@60 cfg80211.ieee80211_regdom=DE quiet\n"
        self.assertEqual(wc.bootargs.country("armbian-env", armbian), "DE")
        self.assertIsNone(wc.bootargs.country("armbian-env", "verbosity=1\nextraargs=cgroup_enable=memory quiet\n"))
        self.assertIsNone(wc.bootargs.country("armbian-env", "verbosity=1\n# extraargs=cfg80211.ieee80211_regdom=DE\n"))
        with tempfile.TemporaryDirectory() as tmp:
            env_path = os.path.join(tmp, "armbianEnv.txt")
            proc_path = os.path.join(tmp, "proc-cmdline")
            with open(proc_path, "w") as f:
                f.write("root=/dev/mmcblk1p1 cfg80211.ieee80211_regdom=CA quiet\n")
            # No boot config files -> falls back to /proc/cmdline.
            self.assertEqual(wc.boot_regdom("armbian-env", env_path, proc_path), "CA")
            with open(env_path, "w") as f:
                f.write(armbian)
            self.assertEqual(wc.boot_regdom("armbian-env", env_path, proc_path), "DE")

    def test_persisted_grub_country_ignores_comments(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "couchmix-slot.cfg")
            with open(path, "w") as f:
                f.write("# cfg80211.ieee80211_regdom=DE\n"
                        "linux /vmlinuz root=PARTLABEL=ROOT_A cfg80211.ieee80211_regdom=CA\n"
                        "initrd /initrd.img\n")
            self.assertEqual(wc.boot_regdom("grub", path), "CA")

    def test_root_helper_writes_armbian_env(self):
        import importlib.machinery
        import importlib.util
        helper_path = os.path.join(os.path.dirname(HERE), "root", "couchmix-wifi-country")
        loader = importlib.machinery.SourceFileLoader("couchmix_wifi_country_helper", helper_path)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        mod = importlib.util.module_from_spec(spec)
        from unittest.mock import patch
        from couchmix_system import bootargs, device
        with patch.dict(sys.modules, bootargs=bootargs, device=device):
            loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as tmp:
            mod.PROFILE = os.path.join(tmp, "absent-profile")
            mod.RELEASE = mod.Path(tmp, "couchmix-release")
            mod.CMDLINE = os.path.join(tmp, "no-cmdline.txt")
            mod.ARMBIAN_ENV = os.path.join(tmp, "armbianEnv.txt")
            # 1) armbianEnv.txt without extraargs= adds unquoted extraargs= line.
            with open(mod.ARMBIAN_ENV, "w") as f:
                f.write("verbosity=1\nbootlogo=false\n")
            mod.did.clear()
            mod.failed.clear()
            mod.write_cmdline("US")
            self.assertEqual((mod.did, mod.failed), (["armbianEnv.txt"], []))
            with open(mod.ARMBIAN_ENV) as f:
                self.assertEqual(f.read(), "verbosity=1\nbootlogo=false\nextraargs=cfg80211.ieee80211_regdom=US\n")
            self.assertEqual(mod.boot_country(), ("armbianEnv.txt", "US"))
            # 2) armbianEnv.txt with existing extraargs= replaces regdom cleanly and preserves other args.
            with open(mod.ARMBIAN_ENV, "w") as f:
                f.write("verbosity=1\nextraargs=cgroup_enable=memory cfg80211.ieee80211_regdom=US video=HDMI-A-1:1920x1080@60 quiet\n")
            mod.did.clear()
            mod.write_cmdline("GB")
            with open(mod.ARMBIAN_ENV) as f:
                self.assertEqual(
                    f.read(),
                    "verbosity=1\nextraargs=cgroup_enable=memory video=HDMI-A-1:1920x1080@60 quiet cfg80211.ieee80211_regdom=GB\n")
            # Repeating same country is a no-op.
            mod.did.clear()
            mod.write_cmdline("GB")
            self.assertEqual(mod.did, ["armbianEnv.txt: as it was"])
            # Later extraargs= without regdom or with regdom=00 resets earlier country.
            with open(mod.ARMBIAN_ENV, "w") as f:
                f.write("extraargs=cfg80211.ieee80211_regdom=US\nextraargs=quiet\n")
            self.assertEqual(mod.boot_country(), ("armbianEnv.txt", None))
            self.assertIsNone(wc.bootargs.country("armbian-env", "extraargs=cfg80211.ieee80211_regdom=US\nextraargs=quiet\n"))
            with open(mod.ARMBIAN_ENV, "w") as f:
                f.write("extraargs=cfg80211.ieee80211_regdom=US\nextraargs=cfg80211.ieee80211_regdom=00 quiet\n")
            self.assertEqual(mod.boot_country(), ("armbianEnv.txt", None))
            self.assertIsNone(wc.bootargs.country("armbian-env",
                "extraargs=cfg80211.ieee80211_regdom=US\nextraargs=cfg80211.ieee80211_regdom=00 quiet\n"))
            # Trailing newline preserved when present, and not added when absent.
            with open(mod.ARMBIAN_ENV, "w") as f:
                f.write("verbosity=1")
            mod.did.clear()
            mod.write_cmdline("CA")
            with open(mod.ARMBIAN_ENV) as f:
                self.assertEqual(f.read(), "verbosity=1\nextraargs=cfg80211.ieee80211_regdom=CA")
            # Unit file allows writing both /boot/firmware and /boot optionally.
            unit_path = os.path.join(os.path.dirname(HERE), "root", "couchmix-wifi-country@.service")
            with open(unit_path) as f:
                unit_text = f.read()
            self.assertIn("-/boot/firmware", unit_text)
            self.assertIn("-/boot", unit_text)

    def test_root_helper_uses_explicit_efi_backend(self):
        import runpy
        from pathlib import Path
        from unittest.mock import patch
        from couchmix_system import bootargs, device
        with patch.dict(sys.modules, bootargs=bootargs, device=device):
            helper = runpy.run_path(os.path.join(os.path.dirname(HERE), "root", "couchmix-wifi-country"))
        with tempfile.TemporaryDirectory() as tmp:
            pi = Path(tmp) / "cmdline.txt"
            pi.write_text("root=untouched\n")
            for backend, filename, statement in (("grub", "GRUB", "linux /vmlinuz root=PARTLABEL=ROOT_A ro"),
                                                 ("systemd-boot", "SYSTEMD_BOOT", "options root=PARTLABEL=ROOT_A ro")):
                cfg = Path(tmp) / filename
                cfg.write_text("# boot\n" + statement + " cfg80211.ieee80211_regdom=US\n")
                installed = {"boot": {"karg_backend": backend}}
                with patch.dict(helper["boot_config"].__globals__, RELEASE=Path(tmp, "couchmix-release"), PROFILE=str(pi), CMDLINE=str(pi),
                                load_profile=lambda: installed, **{filename: str(cfg)}):
                    helper["write_cmdline"]("GB")
                    self.assertEqual(helper["boot_country"](), (filename, "GB"))
                    self.assertEqual(cfg.read_text(), "# boot\n" + statement + " cfg80211.ieee80211_regdom=GB\n")
                    self.assertEqual(pi.read_text(), "root=untouched\n")
                    Path(tmp, "couchmix-release").write_text("LAYOUT=live_usb\n")
                    cfg.unlink()
                    helper["write_cmdline"]("CA")
                    self.assertFalse(cfg.exists())
                    self.assertEqual(helper["failed"], [])
                    Path(tmp, "couchmix-release").unlink()

    def test_live_usb_saves_country_only_on_mounted_data(self):
        import runpy
        from pathlib import Path
        from unittest.mock import Mock, patch
        from couchmix_system import bootargs, device
        with patch.dict(sys.modules, bootargs=bootargs, device=device):
            helper = runpy.run_path(os.path.join(os.path.dirname(HERE), "root", "couchmix-wifi-country"))
        with tempfile.TemporaryDirectory() as tmp:
            release = Path(tmp, "release")
            release.write_text("LAYOUT=live_usb\n")
            data = Path(tmp, "data")
            (data / "system").mkdir(parents=True)
            country = data / "system/wifi-country"
            mount = Mock(return_value=(32, ""))
            with patch.dict(helper["main"].__globals__, RELEASE=release, DATA=data, run=mount,
                            known=lambda code: True, step=Mock(), unblock=Mock(), keep_unblocked=Mock()):
                self.assertEqual(helper["main"](["helper", "CA"]), 0)
                self.assertFalse(country.exists())
                mount.assert_called_once_with(["/usr/bin/mountpoint", "-q", "--", str(data)])
                mount.return_value = (0, "")
                self.assertEqual(helper["main"](["helper", "CA"]), 0)
                self.assertEqual(country.read_text(), "CA\n")

    def test_what_a_beacon_can_say(self):
        """A beacon is anyone's to send: only two capitals of a country the
        console knows count, each access point once."""
        aps = [fake_iw.ap(1, "a", -40, country="\x00\x00"), fake_iw.ap(2, "b", -41, country="us"),
               fake_iw.ap(3, "c", -42, country="ZZ"), fake_iw.ap(4, "d", -43, country="X"),
               fake_iw.ap(5, "e", -70, country="CA"), fake_iw.ap(6, "f", -44, country=None)]
        text = fake_iw.dump(aps) + fake_iw.dump([fake_iw.ap(5, "e", -70, country="CA")])  # 5 twice
        got = wc.parse_scan(text)
        self.assertEqual([a["country"] for a in got], ["\x00\x00", "us", "ZZ", "X\t", "CA", None, "CA"])
        known = wc.iso3166(ISO)
        self.assertEqual(wc.tally(got, known), {"CA": {"aps": 1, "best": -70.0}})

    def test_most_access_points_then_the_strongest(self):
        aps = [fake_iw.ap(1, "a", -80, country="FR"), fake_iw.ap(2, "b", -82, country="FR"),
               fake_iw.ap(3, "c", -40, country="DE")]
        self.assertEqual(wc.winner(wc.tally(aps)), "FR")
        aps.append(fake_iw.ap(4, "d", -85, country="DE"))
        self.assertEqual(wc.winner(wc.tally(aps)), "DE", "a tie: the strongest's")
        self.assertIsNone(wc.winner(wc.tally([fake_iw.ap(1, "a", -50, country=None)])))

    def test_a_router_counts_once(self):
        """Its guest network and its other band aren't more votes: BSSIDs
        that differ in the first octet (locally administered) or the last
        octet's lowest bits are one router."""
        home = [{"bssid": "a4:2b:b0:11:22:30", "country": "US", "signal": -50.0},
                {"bssid": "a4:2b:b0:11:22:31", "country": "US", "signal": -52.0},  # 5 GHz
                {"bssid": "a6:2b:b0:11:22:30", "country": "US", "signal": -51.0},  # guest, locally administered
                {"bssid": "a4:2b:b0:11:22:37", "country": "US", "signal": -60.0}]
        self.assertEqual(wc.tally(home), {"US": {"aps": 1, "best": -50.0}})
        self.assertEqual(len({wc.router(a["bssid"]) for a in home}), 1)
        others = [{"bssid": "a4:2b:b0:11:22:38", "country": "US", "signal": -70.0},  # the next block: another
                  {"bssid": "a4:2b:b0:11:23:30", "country": "US", "signal": -70.0},
                  {"bssid": "b8:27:eb:11:22:30", "country": "US", "signal": -70.0}]
        self.assertEqual(wc.tally(home + others)["US"]["aps"], 4)
        self.assertEqual(wc.router("not a bssid"), "not a bssid")

    def test_moved_needs_a_clear_majority(self):
        t = wc.tally([fake_iw.ap(1, "a", -50, country="CA"), fake_iw.ap(2, "b", -60, country="CA"),
                      fake_iw.ap(3, "c", -40, country="US")])
        self.assertEqual(wc.moved_to(t, "US"), "CA")
        self.assertIsNone(wc.moved_to(t, "CA"))
        self.assertIsNone(wc.moved_to(wc.tally([fake_iw.ap(1, "a", -50, country="CA")]), "US"), "one isn't enough")
        one = wc.tally([fake_iw.ap(1, "a", -50, country="CA"), fake_iw.ap(1, "a-guest", -51, country="CA", bss=1),
                        fake_iw.ap(1, "a-5G", -55, country="CA", bss=2)])
        self.assertIsNone(wc.moved_to(one, "US"), "nor one router's three networks")
        even = wc.tally([fake_iw.ap(i, "x", -50, country=c) for i, c in enumerate(["CA", "CA", "US", "US"])])
        self.assertIsNone(wc.moved_to(even, "US"))

    def test_the_picker_order(self):
        """The United States first, then by name, accents aside; Britain as
        the United Kingdom, where people look for it."""
        known = wc.iso3166(ISO)
        with tempfile.TemporaryDirectory() as tmp:
            iso, db = os.path.join(tmp, "iso3166.tab"), os.path.join(tmp, "regulatory.db")
            with open(iso, "w") as f:
                f.write(ISO)
            with open(db, "wb") as f:
                f.write(regdb([c for c in known if c != "MX"]))
            got = wc.countries(iso, db)
            self.assertNotIn("MX", got, "not in the regulatory database: the kernel couldn't set it")
            self.assertEqual(wc.countries(iso, os.path.join(tmp, "none")).keys(), known.keys())
        order = wc.picker_order(got)
        self.assertEqual([c for c, _ in order], ["US", "AX", "CA", "FR", "DE", "JP", "NL", "ZA", "GB"])
        self.assertEqual(dict(order)["GB"], "United Kingdom")
        self.assertEqual(wc.regdb_countries(regdb(["US", "CA"])), {"00", "US", "CA"})
        self.assertIsNone(wc.regdb_countries(b"not one"))


class Radio(unittest.TestCase):
    """WifiCountry against the pretend radio, its thread run by hand."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wfc-")
        self.boot = os.path.join(self.tmp, "cmdline.txt")
        self.iso = os.path.join(self.tmp, "iso3166.tab")
        with open(self.iso, "w") as f:
            f.write(ISO)
        self.logged = []
        self.net = {}
        self.rescanned = 0

    def make(self, cmdline=FRESH_CMDLINE, **world):
        with open(self.boot, "w") as f:
            f.write(cmdline + "\n")
        self.radio = fake_iw.Fake(self.boot, world)
        nm = lambda *a, **kw: self.radio.run(["nmcli", *a])  # noqa: E731
        self.c = wc.WifiCountry(self.radio.run, lambda kind, **f: self.logged.append({"kind": kind, **f}),
                                nm=nm, net_state=lambda: self.net, scanned=self.scanned, boot_cmdline=self.boot,
                                iso_path=self.iso, regdb_path=os.path.join(self.tmp, "no-regdb"), scan_wait=0,
                                sleep=lambda s: None)
        self.c.running = True
        return self.c

    def scanned(self):
        self.rescanned += 1

    def jobs(self):
        """Run what's queued, as the thread would."""
        while not self.c.jobs.empty():
            kind, kw = self.c.jobs.get()
            getattr(self.c, "do_" + kind)(**kw)

    def cmdline(self):
        with open(self.boot) as f:
            return f.read()

    def test_a_console_with_a_country_is_never_touched(self):
        """The dev Pi: the Imager's US on cmdline.txt. Nothing is started,
        nothing scanned, whatever the access points say."""
        c = self.make(PI_CMDLINE, reg="US", blocked=False, aps=[fake_iw.ap(1, "x", -40, country="CA")])
        c.do_start()
        self.assertEqual({k: c.wire()[k] for k in ("state", "country", "name", "how")},
                         {"state": "set", "country": "US", "name": "United States", "how": None})
        self.assertEqual((self.radio.helper_runs, self.radio.rescans), ([], 0))
        self.assertEqual(self.cmdline(), PI_CMDLINE + "\n")
        self.assertEqual(c.pick("CA"), (False, "set_already"))
        # Online (the dev Pi always is): a scan's country is never taken.
        self.net = {"wifi": {"connected": True}, "networks": [], "saved": ["Home"]}
        c.after_scan()
        self.jobs()
        self.assertEqual((self.radio.helper_runs, c.wire()["country"]), ([], "US"))

    def test_a_country_the_kernel_has_counts_too(self):
        """A netplan regulatory-domain, or a country set by hand: set,
        though cmdline.txt doesn't say."""
        c = self.make(reg="GB", blocked=False)
        c.do_start()
        self.assertEqual((c.wire()["state"], c.wire()["country"], c.wire()["name"]), ("set", "GB", "United Kingdom"))
        self.assertEqual(self.radio.helper_runs, [])

    def test_announced(self):
        """A fresh image: world, unblocked, scanned, and the country the
        access points announce set for good."""
        aps = [fake_iw.ap(1, "Home", -50, country="CA"), fake_iw.ap(1, "Home-guest", -51, country="CA", bss=1),
               fake_iw.ap(2, "Cafe", -70, country="CA"), fake_iw.ap(3, "Neighbour", -80, country="US")]
        c = self.make(aps=aps)
        c.do_start()
        st = c.wire()
        self.assertEqual((st["state"], st["country"], st["how"], st["error"]), ("set", "CA", "announced", None))
        self.assertEqual(st["announced"], {"CA": {"aps": 2, "best": -50.0}, "US": {"aps": 1, "best": -80.0}})
        self.assertEqual(self.radio.helper_runs, ["world", "CA"])
        self.assertEqual(self.radio.rescans, wc.FIND_SCANS, "NetworkManager asked to scan, every look")
        self.assertTrue(self.cmdline().endswith(" cfg80211.ieee80211_regdom=CA\n"))
        self.assertEqual(self.rescanned, 1, "the networks read again with it")
        self.assertEqual([r["state"] for r in self.logged if r["kind"] == "wifi_country"],
                         ["unset", "finding", "setting", "set"])

    def test_none_announced_then_picked(self):
        c = self.make(aps=[fake_iw.ap(1, "Old router", -60, country=None)])
        c.do_start()
        st = c.wire()
        self.assertEqual((st["state"], st["country"], st["aps"], st["announced"]), ("pick", None, 1, {}))
        self.assertEqual(self.radio.rescans, wc.FIND_SCANS)
        self.assertEqual(c.list()[0], ("US", "United States"))
        self.assertEqual(c.pick("XX"), (False, "unknown_country"))
        self.assertEqual(c.pick(None), (False, "unknown_country"))
        self.assertEqual(c.pick("JP"), (True, None))
        self.jobs()
        st = c.wire()
        self.assertEqual((st["state"], st["country"], st["how"]), ("set", "JP", "picked"))
        self.assertEqual(self.radio.helper_runs, ["world", "JP"])

    def test_heard_later(self):
        """Asking (pick), a scan of the launcher's hears a country: taken."""
        c = self.make(aps=[fake_iw.ap(1, "Old router", -60, country=None)])
        c.do_start()
        self.assertEqual(c.wire()["state"], "pick")
        self.radio.w["aps"] = [fake_iw.ap(1, "Cafe", -70, country="FR")]
        c.after_scan()
        self.jobs()
        self.assertEqual((c.wire()["state"], c.wire()["country"], c.wire()["how"]), ("set", "FR", "announced"))

    def test_heard_nothing_isnt_asked_yet(self):
        """A radio that heard nothing in its looks (slow to come up, say)
        doesn't put the picker up: unset, and the launcher's scans look
        again, asking only once something's heard with no country."""
        c = self.make(aps=[])
        c.do_start()
        self.assertEqual((c.wire()["state"], c.wire()["aps"]), ("unset", 0))
        self.radio.w["aps"] = [fake_iw.ap(1, "Old router", -60, country=None)]
        c.after_scan()
        self.jobs()
        self.assertEqual((c.wire()["state"], c.wire()["aps"]), ("pick", 1))
        self.assertEqual(self.radio.helper_runs, ["world"])

    def test_every_look_counts(self):
        """Not the first look that hears a country: all of them. The first
        heard one router announcing US; the next ones, the household's two."""
        c = self.make(aps=[fake_iw.ap(9, "Imported", -45, country="US")])
        real = self.radio.run

        def run(args, **kw):
            r = real(args, **kw)
            if args[:4] == ["nmcli", "dev", "wifi", "rescan"] and self.radio.rescans == 2:
                self.radio.w["aps"] = [fake_iw.ap(1, "Thuis", -60, country="NL"),
                                       fake_iw.ap(2, "Buren", -75, country="NL")]
            return r
        c.run = run
        c.nm = lambda *a, **kw: run(["nmcli", *a])
        c.do_start()
        st = c.wire()
        self.assertEqual((st["state"], st["country"]), ("set", "NL"))
        self.assertEqual(st["announced"], {"NL": {"aps": 2, "best": -60.0}, "US": {"aps": 1, "best": -45.0}})

    def test_one_router_doesnt_outvote_the_household(self):
        """A European home whose router is on channel 13, beside an imported
        router announcing US on three networks: one router each, and the
        stronger, the household's own, wins. (US would have turned channel 13
        off, and the home network would never be heard again.)"""
        aps = [fake_iw.ap(1, "Zuhause", -48, freq=2472.0, country="DE"),
               fake_iw.ap(2, "Imported", -70, country="US"), fake_iw.ap(2, "Imported-guest", -71, country="US", bss=1),
               fake_iw.ap(2, "Imported-5G", -74, freq=5180.0, country="US", bss=2)]
        c = self.make(aps=aps)
        c.do_start()
        self.assertEqual((c.wire()["country"], c.wire()["announced"]),
                         ("DE", {"DE": {"aps": 1, "best": -48.0}, "US": {"aps": 1, "best": -70.0}}))

    def test_a_pick_can_be_changed_while_the_setup_runs(self):
        """One A that landed on the United States mustn't be for good: while
        the first-time setup runs, another pick takes its place."""
        setup = [True]
        c = self.make(aps=[fake_iw.ap(1, "Old router", -60, country=None)])
        c.setup_running = lambda: setup[0]
        c.do_start()
        self.assertEqual(c.pick("US"), (True, None))
        self.jobs()
        self.assertEqual((c.wire()["state"], c.wire()["country"], c.wire()["how"]), ("set", "US", "picked"))
        self.assertEqual(c.pick("GB"), (True, None))
        self.jobs()
        self.assertEqual((c.wire()["country"], c.wire()["how"]), ("GB", "picked"))
        self.assertIn("cfg80211.ieee80211_regdom=GB", self.cmdline())
        self.assertNotIn("regdom=US", self.cmdline())
        setup[0] = False
        self.assertEqual(c.pick("FR"), (False, "set_already"), "the setup's over: for good")
        self.assertEqual(self.radio.helper_runs, ["world", "US", "GB"])

    def test_an_announced_country_isnt_picked_over(self):
        c = self.make(aps=[fake_iw.ap(1, "Home", -50, country="CA")])
        c.setup_running = lambda: True
        c.do_start()
        self.assertEqual(c.pick("US"), (False, "set_already"))

    def test_a_passing_failure_tries_again(self):
        """The world helper failed for a passing reason (a busy boot's
        timeout, D-Bus): Wi-Fi stays blocked, so nothing else would mend
        it. The launcher's scans try it again, FIND_AGAIN_S apart."""
        c = self.make(aps=[fake_iw.ap(1, "Home", -50, country="FR")])
        self.radio.w["helper"] = "fail_once"
        c.do_start()
        self.assertEqual((c.wire()["state"], c.wire()["error"]), ("failed", "failed"))
        c.after_scan()
        self.jobs()
        self.assertEqual(self.radio.helper_runs, ["world"], "not at every scan")
        c.failed_at -= wc.FIND_AGAIN_S
        c.after_scan()
        self.jobs()
        self.assertEqual((c.wire()["state"], c.wire()["country"]), ("set", "FR"))
        self.assertEqual(self.radio.helper_runs, ["world", "world", "FR"])

    def test_no_helper(self):
        """A console without system/root/install.sh: Wi-Fi stays blocked and
        nothing can be set, so it's failed at once (the launcher says so and
        shows the networks), not asked for."""
        c = self.make(helper="missing", aps=[fake_iw.ap(1, "Home", -50, country="US")])
        c.do_start()
        st = c.wire()
        self.assertEqual((st["state"], st["country"], st["error"]), ("failed", None, "no_helper"))
        self.assertEqual((self.radio.helper_runs, self.radio.rescans), (["world"], 0))
        # Not tried again at every scan meanwhile.
        self.radio.w["blocked"] = False  # unblocked by hand, say
        c.after_scan()
        self.jobs()
        self.assertEqual(self.radio.helper_runs, ["world"])
        # A while on, an announced country is tried again.
        c.failed_at -= wc.FAILED_AGAIN_S
        c.after_scan()
        self.jobs()
        self.assertEqual((self.radio.helper_runs, c.wire()["state"]), (["world", "US"], "failed"))

    def test_denied(self):
        c = self.make(helper="denied", aps=[fake_iw.ap(1, "Home", -50, country="US")])
        c.do_start()
        st = c.wire()
        self.assertEqual((st["state"], st["error"]), ("failed", "denied"))
        log = [r for r in self.logged if r["kind"] == "wifi_country_helper"]
        self.assertEqual([(r["arg"], r["ok"], r["error"]) for r in log], [("world", False, "denied")])
        self.assertEqual(c.pick("US"), (True, None), "a pick is still taken, and fails the same")
        self.jobs()
        self.assertEqual((c.wire()["state"], self.radio.helper_runs), ("failed", ["world", "US"]))

    def test_set_meanwhile(self):
        """Something else sets a country as world starts (the helper refuses
        then): set, and nothing more."""
        c = self.make(aps=[fake_iw.ap(1, "Home", -50, country="FR")])

        def imager():
            with open(self.boot, "w") as f:
                f.write(FRESH_CMDLINE + " cfg80211.ieee80211_regdom=GB\n")
        self.radio.before_world = imager
        c.do_start()
        self.assertEqual((c.wire()["state"], c.wire()["country"]), ("set", "GB"))
        self.assertEqual((self.radio.helper_runs, self.radio.rescans), (["world"], 0))

    def test_no_iw_or_no_wifi(self):
        """The sims, a Pi without Wi-Fi: unknown, and the launcher doesn't
        wait for it."""
        c = self.make(iw=False)
        c.do_start()
        self.assertEqual(c.wire()["state"], "unknown")
        c = self.make(device=None)
        c.do_start()
        self.assertEqual(c.wire()["state"], "unknown")
        self.assertEqual(self.radio.helper_runs, [])
        # The driver came up late: the next scan's look finds it.
        self.radio.w.update(device="wlan0", blocked=False, aps=[fake_iw.ap(1, "Home", -50, country="NL")])
        c.after_scan()
        self.jobs()
        self.assertEqual((c.wire()["state"], c.wire()["country"]), ("set", "NL"))

    def test_moved(self):
        """Set to US, then offline among access points announcing Canada,
        none of its own networks nearby: Canada."""
        canada = [fake_iw.ap(1, "Chalet", -50, country="CA"),
                  fake_iw.ap(1, "Chalet-guest", -51, country="CA", bss=1),
                  fake_iw.ap(3, "Voisin", -75, country="CA")]
        c = self.make("console=tty1 cfg80211.ieee80211_regdom=US quiet", reg="US", blocked=False, aps=canada)
        c.do_start()
        self.net = {"wifi": {"connected": False}, "ethernet": None, "saved": ["Home"],
                    "networks": [{"ssid": "Chalet"}, {"ssid": "Chalet-guest"}, {"ssid": "Voisin"}]}
        # Online by cable: never.
        self.net["ethernet"] = {"connected": True}
        c.after_scan()
        self.jobs()
        self.assertEqual(c.wire()["country"], "US")
        # Its own network in range (the router's down, say): it hasn't moved.
        self.net["ethernet"] = None
        self.net["networks"].append({"ssid": "Home"})
        c.after_scan()
        self.jobs()
        self.assertEqual((c.wire()["country"], self.radio.helper_runs), ("US", []))
        self.net["networks"].pop()
        c.after_scan()
        self.jobs()
        st = c.wire()
        self.assertEqual((st["state"], st["country"], st["how"]), ("set", "CA", "moved"))
        self.assertIn("cfg80211.ieee80211_regdom=CA", self.cmdline())
        self.assertNotIn("regdom=US", self.cmdline())

    def test_a_stop_ends_its_waits(self):
        c = self.make(device=None)
        c.sleep = c.stopping.wait
        c.start()
        time.sleep(0.05)
        t0 = time.monotonic()
        c.stop()
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertFalse(c.thread.is_alive())


class OverTheSocket(unittest.TestCase):
    """couchmix-system with the pretend radio: the state says it, and the
    setup's pick goes through."""

    def setUp(self):
        from test_service import Lines
        from couchmix_system.service import Service
        from test_display import FakeRandr
        from test_sound import HDMI0, HDMI1, FakeAudio
        self.tmp = tempfile.mkdtemp(prefix="wfc-svc-")
        boot = os.path.join(self.tmp, "cmdline.txt")
        with open(boot, "w") as f:
            f.write(FRESH_CMDLINE + "\n")
        iso = os.path.join(self.tmp, "iso3166.tab")
        with open(iso, "w") as f:
            f.write(ISO)
        self.radio = fake_iw.Fake(boot, {"aps": [fake_iw.ap(1, "Old router", -60, country=None)]})
        args = types.SimpleNamespace(
            listen=os.path.join(self.tmp, "system.sock"), socket=os.path.join(self.tmp, "sup.sock"),
            results=self.tmp, settings=os.path.join(self.tmp, "settings.json"), wlr_randr="wlr-randr",
            wlopm="wlopm", drm=os.path.join(self.tmp, "drm"), kernel_cmdline=os.path.join(self.tmp, "none"),
            power_dry_run=True, launcher_dir=self.tmp, console_dir=self.tmp, runner_stamp=os.path.join(self.tmp, "s"),
            devmode_keys=os.path.join(self.tmp, "authorized_keys"), devmode_groups=[],
            nmcli="nmcli", boot_cmdline=boot, iso3166=iso, regdb=os.path.join(self.tmp, "no-regdb"))
        self.svc = Service(args, randr=FakeRandr("samsung-4k30"), audio=FakeAudio([HDMI0, HDMI1]),
                           run=self.radio.run)
        self.svc.country.scan_wait = 0
        self.svc.start()
        threading.Thread(target=self.loop, daemon=True).start()
        self.c = Lines(args.listen)
        self.addCleanup(self.close)

    def loop(self):
        while self.svc.running:
            self.svc.step(0.02)

    def close(self):
        self.c.close()
        self.svc.running = False
        time.sleep(0.05)
        self.svc.close()

    def test_none_announced_then_the_setup_picks(self):
        c = self.c
        st = c.wait(lambda m: m.get("event") == "system" and m["wifi_country"]["state"] == "pick", timeout=10)
        self.assertIsNotNone(st, "asks: no access point announces a country")
        r = c.call("wifi_country")
        self.assertEqual(r["countries"][0], ["US", "United States"])
        self.assertEqual(len(r["countries"]), 10)
        self.assertEqual(c.call("wifi_country", set="ZZ"), {"reply_to": "wifi_country", "ok": False,
                                                            "error": "unknown_country"})
        self.assertTrue(c.call("wifi_country", set="DE")["ok"])
        st = c.state(lambda m: m["wifi_country"]["state"] == "set", timeout=5)
        self.assertEqual((st["wifi_country"]["country"], st["wifi_country"]["name"], st["wifi_country"]["how"]),
                         ("DE", "Germany", "picked"))
        self.assertEqual(c.call("wifi_country", set="FR")["error"], "set_already")
        self.assertEqual(self.radio.helper_runs, ["world", "DE"])


if __name__ == "__main__":
    unittest.main()
