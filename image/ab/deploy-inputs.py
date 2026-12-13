#!/usr/bin/python3
"""Compare deployed OS build inputs with the sources used for the running slot."""
import argparse
import hashlib
import json
from pathlib import Path
import stat
import sys


INPUTS = (
    "console/setup/boot/*", "console/setup/labwc/*", "console/setup/pipewire/*",
    "console/setup/udev/*", "console/setup/wireplumber/*", "console/setup/steps/*.sh",
    "console/setup/couchmix-hw-check", "console/bt/couchmix_lsto.c",
    "console/updater/artifacts.py", "console/updater/slots.py", "console/updater/healthcheck.py",
    "launcher/packages.txt",
    "system/devmode/*", "system/root/*", "system/updater/*",
    "system/couchmix_system/profiles/*.json", "system/couchmix_system/device.py",
    "system/couchmix_system/bootargs.py", "system/couchmix_system/bootdisk.py",
    "system/couchmix_system/devhelper.py", "system/couchmix_system/installer.py",
)
BASELINE = Path("/usr/local/share/couchmix/image-inputs.json")


def snapshot(app, component):
    values = {}
    for pattern in INPUTS:
        if component != "console" and not pattern.startswith(component + "/"):
            continue
        for path in app.glob(pattern):
            name = path.relative_to(app).as_posix()
            if name == "console/setup/steps/runner.sh":
                continue  # refresh console builds the native runner helpers directly
            mode = path.lstat().st_mode
            if stat.S_ISREG(mode):
                values[name] = hashlib.sha256(path.read_bytes()).hexdigest()
            elif stat.S_ISLNK(mode):
                values[name] = "link " + str(path.readlink())
    return values


def changed(app, baseline, component):
    saved = json.loads(baseline.read_text())
    current = snapshot(app, component)
    return sorted(name for name in saved.keys() | current.keys()
                  if (component == "console" or name.startswith(component + "/"))
                  and current.get(name) != saved.get(name))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("command", choices=("record", "check"))
    cli.add_argument("component", choices=("console", "launcher", "system"))
    args = cli.parse_args()
    app = Path("/opt/couchmix")
    if args.command == "record":
        print(json.dumps(snapshot(app, args.component), sort_keys=True))
    else:
        differences = changed(app, BASELINE, args.component)
        if differences:
            print("These changes need a new OS image to update the installed system files:", file=sys.stderr)
            for name in differences:
                print("  " + name, file=sys.stderr)
