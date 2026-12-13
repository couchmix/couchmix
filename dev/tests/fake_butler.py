#!/usr/bin/env python3
"""Simulated Butler 15.32 JSON events, with durable uploads and content comparison."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys

root = Path(os.environ["FAKE_BUTLER"])
state = json.loads((root / "server.json").read_bytes())
assert os.environ.get("BUTLER_API_KEY") == "creator-credential"
assert sys.argv[1] == "--json"
command, *args = sys.argv[2:]
number = str(state["id"])
channels = state.setdefault("channels", {})


def done(value, fail=False):
    (root / "server.json").write_text(json.dumps(state))
    print(json.dumps({"type": "log", "message": os.environ["BUTLER_API_KEY"]}))
    if fail:
        sys.exit("private address?secret=never-print")
    print(json.dumps({"type": "result", "value": value}))


if command == "status":
    assert args == [number]
    rows = list(channels.values())
    if state.get("ambiguous"):
        rows += [{"name": "couchmix-web"}]
    done({"target": number, "channels": rows})
else:
    src = Path(args[0])
    target, channel = args[1].split(":")
    assert target == number
    descriptor = json.loads((src / "couchmix-release.json").read_bytes())
    assert sorted(p.name for p in src.iterdir()) == sorted(["couchmix-release.json", descriptor["archive"]])
    assert hashlib.sha256((src / descriptor["archive"]).read_bytes()).hexdigest() == descriptor["sha256"]
    if command == "push-preview":
        build = channels[channel]["head"]
        old = root / channel
        changed = sum(p.read_bytes() != (old / p.name).read_bytes() for p in src.iterdir())
        done({"channel": channel, "hasParent": True, "parentBuildId": build["id"],
              "comparison": {"new": 0, "modified": changed, "deleted": 0, "same": 2 - changed}})
    else:
        assert command == "push"
        new = channel not in channels
        assert args[2:] == ["--userversion", descriptor["version"]] + (["--hidden"] if new else [])
        pushes = state.setdefault("pushes", [])
        pushes.append([channel, new])
        if state.get("fail") == channel:
            done(None, fail=True)
        build_id = 100 + len(pushes)
        shutil.copytree(src, root / channel, dirs_exist_ok=True)
        channels[channel] = {"name": channel, "uploadId": build_id + 100,
                             "head": {"id": build_id, "state": "completed", "userVersion": args[3]}}
        done({"channel": channel, "buildId": build_id, "dryRun": False, "skipped": False},
             fail=state.get("lost_receipt") == channel)
