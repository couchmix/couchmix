#!/usr/bin/env python3
"""In-memory game library, GitHub releases and console lifecycle for RoomGlass tests."""

import argparse
import json
import os
import re
import secrets
import selectors
import socket
import threading
import time

RETRYABLE = {"offline", "interrupted"}
DETAILS = {"offline": "No network route", "interrupted": "Connection closed early"}
SPEED = 2_000_000


# Repositories with GitHub pre-releases: their releases newest first, as
# (tag, pre-release, size). The rest have one stable release, "1.0".
RELEASES = {
    "example/comet": [("v1.1.0-beta.1", True, 5_200_000), ("v1.0.0", False, 5_000_000),
                      ("v0.9.0", False, 4_800_000)],
    "example/sprout": [("v0.1.0-alpha.1", True, 3_000_000)],
}
CHANNELS = ("stable", "prerelease")


def releases_for(repo):
    now = time.time()
    return [{"tag": tag, "prerelease": pre, "size": size, "published_at": now - 86400 * (i + 1)}
            for i, (tag, pre, size) in enumerate(RELEASES.get(repo, ()))]


def tile(target, state="not_installed"):
    owner, name, *slugs = target.split("/")
    repo = f"{owner}/{name}"
    slug = slugs[0] if slugs else name
    g = {"id": f"github:{repo}/{slug}", "source": "github", "repo": repo, "url": "https://github.com/" + repo,
         "name": slug.replace("-", " ").title(), "version": "1.0", "latest_tag": "1.0",
         "players": 1, "installable": True, "state": state}
    if repo in RELEASES:
        g["_releases"] = releases_for(repo)
    return g


# The design-seed test library, recently played first. A game's id is its
# name, lowercased and dashed, so its cover is the same every run.
DESIGN = [
    ("Breakout", 1),
    ("Planetoid", 1),
    ("Snowline", 1),
    ("Mansion", 1),
    ("Pathfinder", 1),
    ("Exolon", 1),
    ("Pixelcrypt", 1),
    ("Sub Strike", 1),
    ("Unit 4", 2),
    ("Blocks4", 2),
    ("Columns", 2),
]


def design_seed(now):
    """Every game installed but Snowline, which stays at 35% downloaded."""
    out = {}
    for i, (name, players) in enumerate(DESIGN):
        gid = re.sub(r"\s+", "-", name.lower())
        url = f"https://github.com/design/{gid}"
        g = dict(id=gid, url=url, repo=f"design/{gid}", source="github", installable=True, name=name, version="1.0", size=4_000_000,
                 players=players, state="installed",
                 added=now - 30 * 86400, last_played=now - 60 * (i + 1))
        if name == "Snowline":
            g.update(state="downloading",
                     _plan={"speed": 0, "total": 20_000_000, "got": 7_000_000})
        out[gid] = g
    return out


def seed(kind):
    now = time.time()
    if kind == "design":
        return design_seed(now)
    if kind not in ("demo", "channels"):
        return {}
    # "channels": the demo games and two with GitHub pre-releases.
    extra = [("comet", "Comet Dash", "installed"), ("sprout", "Sprout", "not_installed")] if kind == "channels" else []
    out = {}
    descriptions = {
        "probe": ("Pilot a tiny probe through a maze of planets. Use their gravity to slingshot past "
                  "hazards and bring your samples home."),
        "blocks": ("Build the tallest tower on the couch. Pass blocks to your teammates or race to "
                   "knock down their towers before the buzzer."),
        "comet": ("Race the sunrise across a crumbling comet. Chain jumps, skim the ice and find a "
                  "faster route back to your ship."),
        "lantern-keep": ("Light the lanterns of a sleeping castle. Each one reveals a secret passage, "
                         "a hidden room or a ghost with a story to tell."),
    }
    for i, (slug, name, state) in enumerate([
        ("probe", "Probe", "installed"), ("blocks", "Blocks Party", "installed"),
        ("hello-gl", "Hello GL", "installed"), ("starfield", "Starfield Racer", "downloading"),
        ("missing", "Missing", "failed"), ("lantern-keep", "Lantern Keep", "not_installed"),
        ("neon", "Neon Drift", "unplayable"),
        ("knights", "The Extraordinarily Long-Named Adventure of the Couch Potato Knights", "installed"),
        ("savehog", "Save Hog", "installed"),
    ] + extra):  # comet: a stable release with a newer beta; sprout: only an alpha
        g = tile("example/" + slug, state)
        g.update(name=name, size=(i+1)*1_000_000, added=now-86400*(i+1),
                 players=4 if slug == "blocks" else 1)
        if slug in descriptions:
            g["description"] = descriptions[slug]
        if slug in ("probe", "hello-gl", "lantern-keep"):
            g.update(last_played=now-(i+1)*3600, playtime_s=12030)
            g["save"] = {"state": "saved", "last_saved": now-1200, "bytes": 4096}
        if slug == "probe":
            g["internet"] = True
        if slug == "starfield":
            g["_plan"] = {"speed": 250_000, "total": 48_000_000, "got": 16_800_000}
        if slug == "savehog":
            g["_launch"] = "disk_full"
        if slug == "comet":
            g.update(version="v1.0.0", tag="v1.0.0", latest_tag="v1.0.0", prerelease=False)
        out[g["id"]] = g
    return out


class Fake:
    def __init__(self, args):
        self.args = args
        self.lock = threading.RLock()
        self.clients = []
        self.done = threading.Event()
        self.server_thread = None
        self.workers = []
        self.games = seed(args.seed)
        self.catalog_generation = int(time.time())
        self.support = {}  # game id to support sidecar, never part of the library
        self.kept_saves = {}  # id -> save, for games removed from the library
        self.cancels = {}  # id -> Event, for downloads in progress
        self.progress = {}  # id -> the last download event
        self.state = "idle"
        self.pause_fields = {}
        self.running = None  # (game ID, deadline)
        self.loaded = False  # said "loaded" for the game launching
        self.launches = []  # game IDs, for tests
        self.slots = {}
        self.raise_hold = False  # hold_raise for the game launching
        self.raise_pending = False  # first frame out, waiting for "cleared"
        self.raises = []  # how each game was raised: "first_frame" or "cleared"
        self.refocused = []  # the state at each "refocus"
        self.quit_seconds = 0.0  # how long a quit takes to end the game (the fake op)
        self.front_since = None  # when the game in front began running (playtime)
        self.quit_at = None  # when the quit under way ends it
        # Profiles, as the real one keeps them: the first is
        # the seed's (its games' last_played, playtime_s and save); another
        # profile's are in each game's "_by", so its recent order and saves
        # are its own.
        self.profiles = [{"id": "default", "name": "Player 1", "avatar": secrets.randbelow(32)}]
        # Release channels, as the store keeps them: the library's default,
        # and each game's own choice (by id, installed or not).
        self.default_channel = "stable"
        self.channels = {}
        self.active = "default"
        self.profile_seq = 0
        for gid, g in self.games.items():
            if g["state"] == "downloading":
                self.start_download(gid)
        self.ticker_thread = threading.Thread(target=self.ticker, daemon=True)
        self.ticker_thread.start()

    # ── client I/O ──
    def broadcast(self, msg):
        line = (json.dumps(msg) + "\n").encode()
        with self.lock:
            for c in list(self.clients):
                try:
                    c.sendall(line)
                except OSError:
                    self.clients.remove(c)

    def changed(self):
        self.broadcast({"event": "library_changed"})

    # ── records ──
    def mine(self, g):
        """The active profile's last_played, playtime_s and save for g:
        the record's own for the first profile, else its "_by" entry.
        Nothing is kept for Guest (None)."""
        if self.active == "default":
            return g
        if self.active is None:
            return {}
        return g.setdefault("_by", {}).setdefault(self.active, {})

    def summary(self, g):
        keep = ("id", "url", "repo", "source", "installable", "name", "version", "state", "size", "added", "players", "error", "unplayable",
                "partial", "update_needed", "cover_file", "description")
        out = {k: g[k] for k in keep if k in g}
        out.update({k: v for k, v in self.channel_fields(g).items() if k not in ("update", "releases")})
        p = self.mine(g)
        out.update({k: p[k] for k in ("last_played", "playtime_s") if k in p})
        out["has_save"] = (p.get("save") or {}).get("state") == "saved"
        if g["id"] in self.progress and (g["state"] == "downloading" or self.progress[g["id"]].get("updating")):
            out["download"] = self.progress[g["id"]]
        return out

    def full(self, g):
        out = {k: v for k, v in g.items() if not k.startswith("_")}
        out.update(self.channel_fields(g))
        p = self.mine(g)
        for k in ("last_played", "playtime_s", "save"):
            out.pop(k, None)
            if k in p:
                out[k] = p[k]
        out["has_save"] = (p.get("save") or {}).get("state") == "saved"
        out.setdefault("save", {"state": "none", "last_saved": None})
        out.setdefault("internet", False)
        out.setdefault("data_bytes", 0)
        out.setdefault("has_data", out["data_bytes"] > 0)
        # A directory, the game's /save. Guest has none.
        out["save_path"] = self.active and f"/home/couch/couchmix/saves/{self.active}/{g['id']}"
        if g["id"] in self.progress and (g["state"] == "downloading" or self.progress[g["id"]].get("updating")):
            out["download"] = self.progress[g["id"]]
        return out

    # ── release channels ──
    def channel_of(self, gid):
        return self.channels.get(gid) or self.default_channel

    @staticmethod
    def pick(g, channel, tag=None):
        """The release the store would install: tag's, or the newest on the
        channel (Pre-releases takes stable releases too). None if none."""
        rels = g.get("_releases") or []
        if tag is not None:
            return next((r for r in rels if r["tag"] == tag), None)
        return next((r for r in rels if channel == "prerelease" or not r["prerelease"]), None)

    def channel_fields(self, g):
        """What the store adds to a GitHub game's record for its channel:
        the channel, the releases, and for an installed game its update."""
        if g.get("source") != "github":
            return {}
        override = self.channels.get(g["id"])
        channel = override or self.default_channel
        out = {"channel": channel, "channel_override": override, "default_channel": self.default_channel}
        rels = g.get("_releases")
        if rels is None:
            return {**out, "has_prereleases": False}
        pick = self.pick(g, channel)
        pre = next((r for r in rels if r["prerelease"]), None)
        newer = channel == "stable" and pre and (pick is None or rels.index(pre) < rels.index(pick))
        out.update(has_prereleases=pre is not None, releases=[dict(r) for r in rels],
                   latest_tag=pick["tag"] if pick else None, latest_prerelease=bool(pick and pick["prerelease"]),
                   latest_prerelease_tag=pre["tag"] if newer else None,
                   download_total=pick["size"] if pick else 0)
        if g["state"] != "installed":
            out["installable"] = pick is not None
            return out
        upd = g.get("update")
        if isinstance(upd, dict) and upd.get("state") not in ("available", "up_to_date"):
            return out  # an update under way, or failed: its own
        mine = g.get("tag")
        tags = [r["tag"] for r in rels]
        if pick and pick["tag"] != mine:
            downgrade = mine in tags and tags.index(pick["tag"]) > tags.index(mine)
            out["update"] = {"state": "available", "version": pick["tag"], "prerelease": pick["prerelease"],
                             "downgrade": downgrade, "size": pick["size"]}
        else:
            out["update"] = {"state": "up_to_date", "version": mine, "prerelease": bool(g.get("prerelease")),
                             "downgrade": False}
        out["update_needed"] = out["update"]["state"] == "available"
        return out

    def want(self, gid, g, tag):
        """Before a download or update of a game with releases: the release
        it installs, or an error reply. An explicit pre-release moves a game
        on Stable to Pre-releases, as the store does."""
        if tag is not None and (not isinstance(tag, str) or not tag.strip()):
            return {"ok": False, "error": "bad_request", "detail": "tag must be a release tag."}
        if g.get("_releases") is None:
            if tag is not None and tag != g.get("latest_tag"):
                return {"ok": False, "error": "not_found", "detail": "That release isn't on GitHub."}
            return None
        r = self.pick(g, self.channel_of(gid), tag)
        if r is None:
            if tag is not None:
                return {"ok": False, "error": "not_found", "detail": "That release isn't on GitHub."}
            return {"ok": False, "error": "no_release",
                    "detail": "No release on this channel has a Linux ARM64 build."}
        if tag is not None and r["prerelease"] and self.channel_of(gid) == "stable":
            self.channels[gid] = "prerelease"
        g["_want"] = r
        return None

    def set_channel(self, gid, channel):
        if channel is not None and channel not in CHANNELS:
            return {"ok": False, "error": "bad_request", "detail": "channel must be stable, prerelease or null."}
        if not isinstance(gid, str) or not (gid.startswith("github:") or (self.games.get(gid) or {}).get("source") == "github"):
            return {"ok": False, "error": "library_error", "detail": "Only GitHub games have release channels."}
        if channel is None:
            self.channels.pop(gid, None)
        else:
            self.channels[gid] = channel
        self.changed()
        return {"ok": True, "id": gid, "channel": self.channel_of(gid), "channel_override": self.channels.get(gid),
                "default_channel": self.default_channel}

    def set_default_channel(self, channel):
        if channel not in CHANNELS:
            return {"ok": False, "error": "bad_request", "detail": "channel must be stable or prerelease."}
        self.default_channel = channel
        self.changed()
        return {"ok": True, "default_channel": channel}

    # ── downloads ──
    def plan(self, g, updating=False):
        p = {"speed": SPEED, "total": 2_000_000, "got": 0, "fail": None}
        p.update(g.get("_plan") or {})
        got_key = "_upd_got" if updating else "_got"
        p["got"] = max(p["got"], g.get(got_key, 0))  # resume after an interruption
        return p

    def emit(self, gid, state, got=0, total=None, rate=None, error=None, updating=False, **more):
        ev = {"event": "download", "id": gid, "state": state, "got": got, "total": total,
              "rate": rate, "error": error, "updating": bool(updating), **more}
        with self.lock:
            self.progress[gid] = ev
        self.broadcast(ev)

    def start_download(self, gid):
        cancel = threading.Event()
        self.cancels[gid] = cancel
        self.games[gid]["state"] = "downloading"
        self.games[gid].pop("error", None)
        self.games[gid].pop("unplayable", None)
        self.run_download(gid, cancel, False)

    def start_update(self, gid):
        cancel = threading.Event()
        self.cancels[gid] = cancel
        prev = self.games[gid].get("update") if isinstance(self.games[gid].get("update"), dict) else {}
        self.games[gid]["update"] = {**prev, "state": "downloading", "phase": "download", "error": None}
        self.run_download(gid, cancel, True)

    def run_download(self, gid, cancel, updating):
        self.workers = [(worker, stop) for worker, stop in self.workers if worker.is_alive()]
        worker = threading.Thread(target=self.download, args=(gid, cancel, updating), daemon=True)
        self.workers.append((worker, cancel))
        worker.start()

    def download(self, gid, cancel, updating=False):
        g = self.games[gid]
        p = self.plan(g, updating=updating)
        total = p["total"]
        self.emit(gid, "connecting", updating=updating)
        if cancel.wait(0.8):
            return self.finish(gid, "cancelled", updating=updating)
        fail = p["fail"]
        if fail and fail not in ("no_space", "interrupted", "invalid_cart", "too_large"):
            return self.finish(gid, "failed", fail, updating=updating)
        if fail == "too_large":
            return self.finish(gid, "failed", fail, updating=updating)
        got = p["got"]
        size = total or 6_500_000
        stop_at = size * 0.6 if fail in ("no_space", "interrupted") else None
        while got < size:
            if cancel.wait(0.25):
                self.keep_part(g, got, total, updating=updating)  # as the store does: Resume picks it up
                return self.finish(gid, "cancelled", updating=updating)
            got = min(size, got + p["speed"] // 4)
            self.emit(gid, "downloading", got, total, p["speed"], updating=updating)
            if stop_at and got >= stop_at:
                if fail == "interrupted":
                    self.keep_part(g, got, total, updating=updating)
                else:
                    g["_upd_got" if updating else "_got"] = 0
                return self.finish(
                    gid,
                    "interrupted" if fail == "interrupted" else "failed",
                    fail,
                    updating=updating,
                )
        # The check reads the whole file: checked of to_check, as the
        # worker says it.
        for checked in (0, got // 2, got):
            self.emit(gid, "verifying", got, total, checked=checked, to_check=got, updating=updating)
            if cancel.wait(0.27):
                self.keep_part(g, got, total, updating=updating)
                return self.finish(gid, "cancelled", updating=updating)
        g.update(state="installed", size=got)
        want = g.pop("_want", None)
        if updating:
            upd = g.get("update") if isinstance(g.get("update"), dict) else {}
            next_ver = (want or {}).get("tag") or upd.get("version") or self._next_version(g.get("version"))
            g["version"] = next_ver
            g["update"] = None
            g.pop("_upd_got", None)
        elif want:
            g["version"] = want["tag"]
        else:
            g.setdefault("version", "1.0.0")
        g["prerelease"] = bool(want and want["prerelease"])
        g["tag"] = g["latest_tag"] = g["version"]
        g["update_needed"] = False
        g.setdefault("players", 1)
        g.pop("_got", None)
        g["partial"] = None
        self.finish(gid, "installed", total=got, updating=updating)

    @staticmethod
    def _next_version(cur):
        if isinstance(cur, str) and cur.strip():
            parts = cur.strip().split(".")
            if parts[-1].isdigit():
                parts[-1] = str(int(parts[-1]) + 1)
                return ".".join(parts)
            return cur.strip() + ".1"
        return "1.0.1"

    @staticmethod
    def keep_part(g, got, total, updating=False):
        """What a stopped download kept, to resume (the store's partial)."""
        if updating:
            g["_upd_got"] = got
            prev = g.get("update") if isinstance(g.get("update"), dict) else {}
            g["update"] = {**prev, "partial": {"got": got, "total": total}}
        else:
            g["_got"] = got
            g["partial"] = {"got": got, "total": total}

    def finish(self, gid, state, kind=None, keep_state=False, total=None, error=None, updating=False):
        g = self.games.get(gid)
        self.cancels.pop(gid, None)
        if kind and not error:
            error = {"kind": kind, "retryable": kind in RETRYABLE, "detail": DETAILS.get(kind)}
            if kind == "no_space":  # what the worker adds: bytes still to come plus the reserve, and free
                error.update(need=2_840_000_000, free=2_040_000_000)
        if g and updating:
            g["state"] = "installed"
            prev = g.get("update") if isinstance(g.get("update"), dict) else {}
            partial = prev.get("partial")
            if state in ("failed", "interrupted"):
                g["update"] = {**prev, "state": "failed", "phase": "download", "error": error,
                               "partial": partial, "checked_at": time.time()}
            elif state == "cancelled":
                if partial:
                    g["update"] = {**prev, "state": "paused", "phase": "download", "error": None,
                                   "partial": partial}
                elif prev.get("version"):
                    g["update"] = {**prev, "state": "available", "phase": "download", "error": None,
                                   "partial": None}
                else:
                    g["update"] = None
        elif g and not keep_state:
            if state in ("failed", "interrupted"):
                g["state"] = "failed"
                g["error"] = error
            elif state == "cancelled":
                g["state"] = "not_installed"
        self.emit(gid, state, total or 0, total, None, error, updating=updating)
        with self.lock:
            self.progress.pop(gid, None)
        self.changed()

    # ── the pretend game ──
    def set_state(self, state, **pause_fields):
        if state != "launching":
            self.raise_hold = False
        self.add_playtime(state)
        self.state = state
        self.pause_fields = pause_fields
        gid, _ = self.running or (None, 0)
        self.broadcast({"event": "state", "state": state, "game": gid, **pause_fields})

    def ticker(self):
        while not self.done.wait(0.1):
            with self.lock:
                if not self.running:
                    continue
                gid, deadline = self.running
                start = deadline - self.args.play_seconds
                if self.quit_at is not None:
                    if time.monotonic() > self.quit_at:
                        self.end_game("quit")
                    continue
                if self.state == "launching" and not self.loaded and time.monotonic() > start - 0.05:
                    self.loaded = True  # the shim's I line, just before its first frame
                    self.broadcast({"event": "loaded", "game": gid})
                if self.state == "launching" and time.monotonic() > start:
                    self.raise_pending = self.raise_hold
                    if not self.raise_pending:
                        self.raises.append("first_frame")
                    self.set_state("running")
                elif self.state == "paused":
                    self.running = (gid, deadline + 0.1)
                elif self.state == "running" and time.monotonic() > deadline:
                    self.end_game("exited")

    def add_playtime(self, state):
        """A library game's time in front, as the real
        supervisor keeps it: running, not launching or paused."""
        now = time.monotonic()
        gid = (self.running or (None,))[0]
        if self.state == "running" and state != "running" and gid in self.games and self.front_since:
            g = self.mine(self.games[gid])
            g["playtime_s"] = round((g.get("playtime_s") or 0) + now - self.front_since, 1)
        self.front_since = now if state == "running" else None

    def end_game(self, reason):
        gid, _ = self.running
        g = self.games.get(gid) if gid else None
        self.add_playtime("idle")
        if reason == "cancelled":
            g = None  # never played: no save, and last played as it was
        if g:
            self.mine(g)["last_played"] = time.time()
            self.mine(g)["save"] = {"state": "saved", "last_saved": time.time(), "bytes": 4096}
            self.broadcast({"event": "saved", "game": gid})
        detail = None
        if g and g.get("_launch") == "disk_full":
            reason = "disk_full"
            detail = "its saves grew with less than 256.0 MiB free"
        self.broadcast({"event": "terminated", "game": gid,
                        "reason": reason, "detail": detail})
        self.running = None
        self.quit_at = None
        self.set_state("idle")
        self.changed()

    def launch(self, msg):
        if self.running:
            return {"ok": False, "error": "a game is already running"}
        gid = msg.get("game")
        if gid:
            g = self.games.get(gid)
            if not g:
                return {"ok": False, "id": gid, "error": "no_such_game", "detail": "That game isn't in the library."}
            if g["state"] != "installed":
                self.broadcast({"event": "rejected", "game": gid, "reason": "not_installed", "detail": None})
                return {"ok": False, "reason": "not_installed", "detail": "The game isn't installed."}
        else:
            return {"ok": False, "error": "A game ID is required."}
        self.launches.append(gid)
        delay = getattr(self.args, "launch_seconds", 0.5) if not (gid and self.games[gid].get("_launch")) else 0.2
        self.running = (gid, time.monotonic() + delay + self.args.play_seconds)
        self.loaded = False
        self.set_state("launching")
        return {"ok": True, "pid": 0}

    def handle(self, msg):
        cmd = msg.get("cmd")
        gid = msg.get("id")
        g = self.games.get(gid)
        if cmd == "github_search":
            query = msg.get("query", "").strip()
            term = query.lower()
            if "/" in query:
                rows = [tile(term)] if re.fullmatch(r"[a-z0-9-]+/[a-z0-9_.-]+(?:/[a-z0-9_.-]+)?", term) else []
            else:
                rows = [row for row in seed("demo").values() if term in row["name"].lower()]
            return {"ok": True, "query": query, "catalog_generation": self.catalog_generation,
                    "games": [self.summary(self.games.get(r["id"]) or r) for r in rows]}
        if not g and cmd in ("game", "download") and isinstance(gid, str) and gid.startswith("github:"):
            g = tile(gid[7:])
            if cmd == "download":
                self.games[gid] = g
        if cmd == "status":
            r = self.running or (None, 0)
            return {"ok": True, "state": self.state, "game": r[0], "pid": None,
                    "slots": self.slots, "profile": self.active, **self.pause_fields}
        if cmd in ("profiles", "add_profile", "edit_profile", "set_profile", "delete_profile"):
            return self.profile_cmd(cmd, msg)
        if cmd == "set_pads":
            self.slots = {str(k): {"key": v, "connected": True} for k, v in (msg.get("pads") or {}).items()}
            return {"ok": True}
        # This fixture represents a console with parental controls off.
        if cmd in ("reset_failures", "sync_log", "parental_authorize_system", "parental_lock"):
            return {"ok": True}
        if cmd == "pads_ready":
            # couchmix-input's, as a game launches: a fake game needs no
            # pads, and nothing here waits for them.
            return {"ok": True, "waited": False}
        if cmd == "library":
            return {"ok": True, "games": [self.summary(x) for x in self.games.values()],
                    "default_channel": self.default_channel}
        if cmd == "set_default_channel":
            return self.set_default_channel(msg.get("channel"))
        if cmd == "set_channel":
            if "channel" not in msg:
                return {"ok": False, "error": "bad_request", "detail": "channel is required."}
            return self.set_channel(gid, msg.get("channel"))
        if cmd == "storage":
            # The real one's fields (library/store.py's cmd_storage).
            used = sum(x.get("size") or 0 for x in self.games.values() if x["state"] == "installed")
            return {"ok": True, "free": 41_200_000_000, "total": 63_000_000_000, "reserve": 256 << 20,
                    "games_bytes": used, "saves_bytes": 3 * 4096, "downloads_bytes": 0,
                    "caches_bytes": 0, "data_bytes": sum(x.get("data_bytes", 0) for x in self.games.values()),
                    "games": len(self.games)}
        if cmd in ("game", "download", "check_update",
                   "update", "remove", "clear_save", "set_internet", "clear_data") and not g:
            return {"ok": False, "id": gid, "error": "no_such_game", "detail": "That game isn't in the library."}
        busy = self.running and self.running[0] == gid
        if cmd == "game":
            return {"ok": True, "game": self.full(g), "request_id": msg.get("request_id"),
                    "catalog_generation": self.catalog_generation, "support": self.support.get(gid)}
        if cmd == "download":
            if gid in self.cancels:
                return {"ok": True, "already": True}
            if g["state"] == "installed":
                return {"ok": False, "error": "already_installed"}
            refused = self.want(gid, g, msg.get("tag"))
            if refused:
                return refused
            self.start_download(gid)
            self.changed()
            return {"ok": True}
        if cmd == "check_update":
            if g["state"] != "installed":
                return {"ok": False, "error": "not_installed", "detail": "Download the game first."}
            if gid in self.cancels:
                return {"ok": False, "error": "downloading", "detail": "This game is currently downloading."}
            if g.get("_releases") is not None:
                g["update"] = None
                rec = self.full(g)
                self.broadcast({"event": "update_check", "id": gid, "state": rec["update"]["state"],
                                "update": rec["update"]})
                self.changed()
                return {"ok": True, "id": gid, "game": rec}
            prev_partial = (g.get("update") or {}).get("partial") if isinstance(g.get("update"), dict) else None
            if g.get("_up_to_date"):
                g["update"] = {"state": "up_to_date", "checked_at": time.time(), "error": None, "partial": None}
            else:
                next_ver = self._next_version(g.get("version"))
                g["update"] = {"state": "available", "version": next_ver,
                               "size": g.get("size") or 2_000_000, "checked_at": time.time(),
                               "error": None, "partial": prev_partial}
            g["latest_tag"] = g["update"].get("version", g.get("version"))
            g["update_needed"] = g["update"]["state"] == "available"
            self.broadcast({"event": "update_check", "id": gid, "state": g["update"]["state"],
                            "update": g["update"]})
            self.changed()
            return {"ok": True, "id": gid, "game": self.full(g)}
        if cmd == "update":
            if busy:
                return {"ok": False, "error": "running", "detail": "Quit the game first."}
            if g["state"] != "installed":
                return {"ok": False, "error": "not_installed", "detail": "Download the game first."}
            if gid in self.cancels:
                return {"ok": True, "already": True}
            refused = self.want(gid, g, msg.get("tag"))
            if refused:
                return refused
            self.start_update(gid)
            self.changed()
            return {"ok": True}
        if cmd in ("clear_save", "remove", "set_internet", "clear_data") and busy:
            return {"ok": False, "error": "running", "detail": "Quit the game first."}
        if cmd == "set_internet":
            if type(msg.get("enabled")) is not bool:
                return {"ok": False, "error": "bad_request"}
            g["internet"] = msg["enabled"]
            self.changed()
            return {"ok": True, "internet": g["internet"]}
        if cmd == "clear_data":
            g.update(data_bytes=0, has_data=False)
            self.changed()
            return {"ok": True}
        if cmd == "remove":
            if gid in self.cancels:
                self.cancels[gid].set()
            saved = (g.get("save") or {}).get("state") == "saved"
            if saved:
                self.kept_saves[gid] = g["save"]
            del self.games[gid]
            self.channels.pop(gid, None)
            self.changed()
            return {"ok": True, "save_kept": saved}
        if cmd == "clear_save":
            self.mine(g)["save"] = {"state": "cleared"}
            self.changed()
            return {"ok": True}
        if cmd == "launch":
            return self.launch(msg)
        if cmd == "hold_raise":
            if self.state != "launching":
                return {"ok": False, "error": f"no game launching (state {self.state})"}
            self.raise_hold = True
            return {"ok": True}
        if cmd == "cleared":
            if self.raise_pending:
                self.raise_pending = False
                self.raises.append("cleared")
            return {"ok": True}
        if cmd == "refocus":
            self.refocused.append(self.state)
            return {"ok": True, "focused": self.state == "running" and not self.raise_pending}
        if cmd == "home":
            if self.state != "running" and not self.pause_fields:
                return {"ok": False, "error": f"no running game (state {self.state})"}
            self.set_state("paused", **({"pause_reason": "pad_lost", "lost_pad": {}}
                                        if msg.get("pause_reason") == "pad_lost" else {}))
            return {"ok": True}
        if cmd == "resume":
            if self.state != "paused":
                return {"ok": False, "error": f"no paused game (state {self.state})"}
            if self.quit_at is not None:
                return {"ok": False, "error": "the game is closing (quit)"}  # as the real one
            self.set_state("running")
            return {"ok": True}
        if cmd == "pad_lost":
            # couchmix-input's: a pad playing the game dropped, so it pauses.
            slot = msg.get("slot")
            if slot is None:
                slot = next((int(s) for s, v in self.slots.items() if v.get("key") == msg.get("key")), None)
            if self.state != "running":
                return {"ok": True, "paused": False}
            lost = {"key": msg.get("key"), "slot": slot, "why": msg.get("why")}
            self.set_state("paused", pause_reason="pad_lost", lost_pad=lost)
            self.broadcast({"event": "pad_lost", **lost})
            return {"ok": True, "paused": True}
        if cmd == "quit":
            if not self.running:
                return {"ok": False, "error": "no game"}
            if self.state == "launching" and not self.raise_pending:
                # Before its first frame: B on the starting screen, as the
                # real supervisor's cancel.
                self.end_game("cancelled")
                return {"ok": True}
            if self.quit_seconds > 0:
                # The game saves on its way out, for a while (the fake op).
                if self.quit_at is None:
                    self.quit_at = time.monotonic() + self.quit_seconds
                return {"ok": True}
            self.end_game("quit")
            return {"ok": True}
        if cmd == "fake":
            if msg.get("op") == "event":
                self.broadcast(msg.get("event") or {})
            elif msg.get("op") == "seed":
                for ev in list(self.cancels.values()):
                    ev.set()
                self.games = seed(msg.get("seed") or "demo")
                self.channels.clear()
                for x in list(self.games):
                    if self.games[x]["state"] == "downloading":
                        self.start_download(x)
                self.changed()
            elif msg.get("op") == "launch_seconds":
                self.args.launch_seconds = float(msg.get("seconds") or 0.5)
            elif msg.get("op") == "quit_seconds":
                self.quit_seconds = float(msg.get("seconds") or 0)
            elif msg.get("op") == "cover" and msg.get("id") in self.games:
                self.games[msg["id"]]["cover_file"] = msg.get("file")
                self.changed()
            elif msg.get("op") == "profiles":
                # Profiles as given ({"profiles": [...], "active": id}), all
                # at once, as after a reboot: no event.
                self.profiles = [dict(p) for p in msg.get("profiles") or self.profiles[:1]]
                self.active = msg.get("active") or self.profiles[0]["id"]
            return {"ok": True}
        return {"ok": False, "error": f"unknown command {cmd!r}"}

    def profiles_said(self):
        return {"profiles": [dict(p) for p in self.profiles], "active": self.active, "max": 8}

    def profile_cmd(self, cmd, msg):
        """The real supervisor's profile commands, in memory."""
        if cmd == "profiles":
            return {"ok": True, **self.profiles_said()}
        pid = msg.get("id")
        p = next((x for x in self.profiles if x["id"] == pid), None)
        guest = cmd == "set_profile" and "id" in msg and pid is None
        if cmd != "add_profile" and not p and not guest:
            return {"ok": False, "error": "no_such_profile", "detail": "no such profile"}
        name = msg.get("name")
        if cmd in ("add_profile", "edit_profile"):
            if "avatar" in msg and (type(msg["avatar"]) is not int or not 0 <= msg["avatar"] < 32):
                return {"ok": False, "error": "bad_avatar"}
            if name is not None or cmd == "add_profile":
                name = name.strip() if isinstance(name, str) else ""
                if not 1 <= len(name) <= 16 or not name.isprintable():
                    return {"ok": False, "error": "bad_name", "detail": "1 to 16 characters"}
                if any(x["name"].lower() == name.lower() and x is not p for x in self.profiles):
                    return {"ok": False, "error": "name_taken", "detail": "another profile has it"}
        if cmd == "add_profile":
            if len(self.profiles) >= 8:
                return {"ok": False, "error": "too_many", "detail": "8 at most"}
            self.profile_seq += 1
            p = {"id": f"p{self.profile_seq:08x}", "name": name}
            p["avatar"] = msg["avatar"] if "avatar" in msg else secrets.randbelow(32)
            self.profiles.append(p)
            out = {"ok": True, "id": p["id"]}
        elif cmd == "edit_profile":
            if "avatar" in msg:
                p["avatar"] = msg["avatar"]
            if name is not None:
                p["name"] = name
            out = {"ok": True}
        elif cmd == "set_profile":
            if pid == self.active:
                return {"ok": True, "active": pid, "changed": False}
            if self.running:
                return {"ok": False, "error": "game", "detail": "close the game first"}
            self.active = pid
            out = {"ok": True, "active": pid, "changed": True}
        else:
            if len(self.profiles) == 1:
                return {"ok": False, "error": "last_profile", "detail": "the last profile"}
            if self.running and pid == self.active:
                return {"ok": False, "error": "game", "detail": "close the game first"}
            self.profiles.remove(p)
            for g in self.games.values():
                (g.get("_by") or {}).pop(pid, None)
            if pid == self.active:
                self.active = self.profiles[0]["id"]
            out = {"ok": True, "active": self.active, "saves_removed": True}
        self.broadcast({"event": "profiles", **self.profiles_said()})
        if cmd in ("set_profile", "delete_profile"):
            self.changed()
        return out

    def start(self):
        self.server_thread = threading.Thread(target=self.serve, daemon=True)
        self.server_thread.start()

    def close(self):
        self.done.set()
        if self.server_thread:
            self.server_thread.join()
        for worker, cancel in self.workers:
            cancel.set()
        for worker, _ in self.workers:
            worker.join()
        self.ticker_thread.join()

    def serve(self):
        path = self.args.socket
        if os.path.exists(path):
            os.remove(path)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(path)
        srv.listen(8)
        sel = selectors.DefaultSelector()
        sel.register(srv, selectors.EVENT_READ)
        bufs = {}
        print(f"fake-library-supervisor: listening on {path}", flush=True)
        while not self.done.is_set():
            for key, _ in sel.select(timeout=0.05):
                if key.fileobj is srv:
                    conn, _ = srv.accept()
                    sel.register(conn, selectors.EVENT_READ)
                    bufs[conn] = b""
                    with self.lock:
                        self.clients.append(conn)
                    continue
                conn = key.fileobj
                try:
                    data = conn.recv(65536)
                except OSError:
                    data = b""
                if not data:
                    sel.unregister(conn)
                    bufs.pop(conn, None)
                    with self.lock:
                        if conn in self.clients:
                            self.clients.remove(conn)
                    conn.close()
                    continue
                bufs[conn] += data
                while b"\n" in bufs[conn]:
                    line, bufs[conn] = bufs[conn].split(b"\n", 1)
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    with self.lock:
                        resp = self.handle(msg)
                        resp["reply_to"] = msg.get("cmd")
                        if "id" in msg:
                            resp.setdefault("id", msg["id"])
                        try:
                            conn.sendall((json.dumps(resp) + "\n").encode())
                        except OSError:
                            pass


        with self.lock:
            self.clients.clear()
        for conn in bufs:
            conn.close()
        srv.close()
        sel.close()
        os.unlink(path)


def main():
    rt = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--socket", default=os.path.join(rt, "couchmix.sock"))
    p.add_argument("--seed", choices=["demo", "channels", "empty", "design"], default="demo")
    p.add_argument("--play-seconds", type=float, default=2.0)
    p.add_argument("--launch-seconds", type=float, default=0.5, help="from launch to the first frame")
    Fake(p.parse_args()).serve()


if __name__ == "__main__":
    main()
