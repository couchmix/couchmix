"""Measure game downloads and delete retired game data in the background."""

import logging
import os
import secrets
import shutil
import threading
import time
from collections import OrderedDict

from runner.saves import DataUsage, chmod_dirs_nofollow, data_usage


def remove_tree(path):
    try:
        shutil.rmtree(path)
    except PermissionError:
        chmod_dirs_nofollow(path)
        shutil.rmtree(path)


EMPTY = DataUsage(0, 0, 0, False)


class GameData:
    def __init__(self, root):
        self.root = root
        self.sizes = {}
        self.jobs = OrderedDict()
        self.worker = None
        self.lock = threading.Lock()
        self.on_change = None

    def _start_worker(self):
        if self.worker is None:
            self.worker = threading.Thread(target=self._work, name="game downloads", daemon=True)
            self.worker.start()

    def usage(self, path, *, priority=False):
        with self.lock:
            if path in self.sizes:
                return self.sizes[path]
            if not os.path.lexists(path):
                return EMPTY
            self.jobs.setdefault(path, object())
            if priority:
                self.jobs.move_to_end(path, last=False)
            self._start_worker()
        return None

    def publish(self, path, usage):
        with self.lock:
            self.jobs.pop(path, None)
            self.sizes[path] = usage

    def invalidate(self, path):
        with self.lock:
            self.jobs.pop(path, None)
            self.sizes.pop(path, None)

    def retire(self, path):
        """Rename before deletion so another launch can immediately create a fresh tree."""
        with self.lock:
            self.sizes.pop(path, None)
            # Drop queued work for path and any subtrees (such as legacy mesa/
            # dirs) before moving the parent out of the way.
            for queued in [p for p in self.jobs if p == path or p.is_relative_to(path)]:
                self.jobs.pop(queued, None)
            # Keep the same parent. A game may have made /data read-only,
            # which would prevent changing its ".." entry across directories.
            trash = path.with_name(".trash-" + secrets.token_hex(12))
            try:
                path.rename(trash)
            except FileNotFoundError:
                return False
            self.jobs[trash] = None
            self._start_worker()
        return True

    def reconcile(self, games, *, saves, caches=None, profile_caches=()):
        if self.root.is_dir():
            for gid in games:
                source, slug = gid.split(":", 1)
                self.usage(self.root / source / slug)
        retired = list(self.root.glob("dev/.trash-*"))
        retired.extend(self.root.glob("github/*/*/.trash-*"))
        retired.extend(self.root.glob("itch/.trash-*"))
        # Only the reserved names at game boundaries. The legacy
        # <slug>.cleared-<time> form is itself a valid game slug.
        retired.extend(saves.glob("*/dev/.trash-*"))
        retired.extend(saves.glob("*/github/*/*/.trash-*"))
        retired.extend(saves.glob("*/itch/.trash-*"))
        if caches is not None:
            retired.extend(caches.glob(".trash-*"))
            retired.extend(caches.glob("*/dev/.trash-*"))
            retired.extend(caches.glob("*/github/*/*/.trash-*"))
            retired.extend(caches.glob("*/itch/.trash-*"))
        # Older jails let games write arbitrary files to each profile's mesa/.
        # Discard those trees in the background without sharing their contents.
        for root in profile_caches:
            if not root.is_dir() or root.is_symlink():
                continue
            base = root.resolve()
            for pattern in ("dev/*/mesa", "github/*/*/*/mesa", "itch/*/mesa"):
                # glob can follow a directory link into an unrelated tree.
                retired.extend(path for path in root.glob(pattern)
                               if path.parent.resolve() == base / path.parent.relative_to(root))
        with self.lock:
            for trash in retired:
                self.jobs[trash] = None
            if self.jobs:
                self._start_worker()

    def _work(self):
        notified = 0.0
        while True:
            with self.lock:
                if not self.jobs:
                    self.worker = None
                    return
                path, ticket = next(iter(self.jobs.items()))
            if ticket is None:
                try:
                    if path.is_dir() and not path.is_symlink():
                        remove_tree(path)
                    else:
                        path.unlink(missing_ok=True)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    logging.warning("Could not retire game data at %s: %s", path, exc)
                with self.lock:
                    self.jobs.pop(path, None)
                continue
            usage = data_usage(path)
            with self.lock:
                if self.jobs.get(path) is not ticket:
                    continue
                self.jobs.pop(path)
                self.sizes[path] = usage
                now = time.monotonic()
                notify = self.on_change if not self.jobs or now - notified >= 1 else None
                if notify:
                    notified = now
            if notify:
                notify()
