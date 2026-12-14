"""The console's user units start their services with arguments those
services still accept.

A unit that passes a flag the service's parser no longer knows makes
argparse exit 2 before the service binds its socket or tells systemd it's
ready: the unit crash-loops into OnFailure= (the reboot) and the console has
no supervisor. This parses each unit's ExecStart= with the service's own
parser, so removing an option without updating the unit fails here.
"""

import contextlib
import importlib
import io
import os
import shlex
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CONSOLE = os.path.dirname(HERE)
REPO = os.path.dirname(CONSOLE)
sys.path.insert(0, CONSOLE)
sys.path.insert(0, os.path.join(REPO, "launcher"))

# unit file -> (script or -m module ExecStart runs, module holding its
# parser, parser fn). couchmix-system's parser lives inside its main(), so
# it isn't covered here.
UNITS = {
    "console/setup/systemd/couchmix-reporter.service":
        ("reporter", "reporter.__main__", "arg_parser"),
    "console/setup/systemd/couchmix-supervisor.service":
        ("couchmix_supervisor.py", "supervisor.couchmix_supervisor", "arg_parser"),
    "console/setup/systemd/couchmix-input.service":
        ("couchmix_input.py", "input.couchmix_input", "parse_args"),
    "console/setup/systemd/couchmix-bt.service":
        ("couchmix_bt.py", "bt.couchmix_bt", "parse_args"),
    "launcher/systemd/couchmix-launcher.service":
        ("couchmix_launcher", "couchmix_launcher.app", "parse_args"),
}


def exec_start(path):
    """ExecStart='s words, with continuation lines joined and %h expanded."""
    with open(path) as f:
        text = f.read().replace("\\\n", " ")
    for line in text.splitlines():
        if line.startswith("ExecStart="):
            return shlex.split(line[len("ExecStart="):].replace("%h", "/home/couchmix"))
    raise AssertionError(f"{path} has no ExecStart=")


def script_args(path, script):
    words = exec_start(path)
    for i, w in enumerate(words):
        if os.path.basename(w) == script or (w == script and words[i - 1] == "-m"):
            return words[i + 1:]
    raise AssertionError(f"{path}'s ExecStart= doesn't run {script}: {words}")


def parse(module, fn, argv):
    mod = importlib.import_module(module)
    if fn == "arg_parser":
        return getattr(mod, fn)().parse_args(argv)
    if fn == "parse_args":
        try:
            return mod.parse_args(argv, environ={})
        except TypeError:
            return mod.parse_args(argv)
    raise AssertionError(fn)


class UnitArguments(unittest.TestCase):
    def test_every_unit_parses(self):
        for unit, (script, module, fn) in UNITS.items():
            with self.subTest(unit=unit):
                argv = script_args(os.path.join(REPO, unit), script)
                try:
                    importlib.import_module(module)
                except ImportError as e:
                    self.skipTest(f"{module} doesn't import here: {e}")
                err = io.StringIO()
                try:
                    with contextlib.redirect_stderr(err):
                        parse(module, fn, argv)
                except SystemExit as e:
                    self.fail(f"{unit}: {module} rejects {argv} (exit {e.code}): {err.getvalue()}")



if __name__ == "__main__":
    unittest.main()
