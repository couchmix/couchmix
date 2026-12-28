"""One launch's controller assignments. Only the supervisor mutates these, under its lock."""
import secrets

from library.avatars import avatar_slug


class InvalidPlayers(ValueError):
    def __init__(self, detail, error="bad_request"):
        super().__init__(detail)
        self.error = error


def resolve_names(request, profiles):
    """Resolve playtest names locally. A development SSH connection never gets the roster."""
    if not isinstance(request, list) or not 1 <= len(request) <= 4:
        raise InvalidPlayers("Choose one to four players.")
    names = {p["name"].casefold(): p["id"] for p in profiles}
    ids = set(names.values())
    result = []
    for player in request:
        if not isinstance(player, dict) or "profile" not in player:
            raise InvalidPlayers("Invalid player.")
        pid = player["profile"]
        if pid is not None:
            if not isinstance(pid, str) or pid not in ids and pid.casefold() not in names:
                raise InvalidPlayers("Unknown player. Check the profile name or ID.")
            if pid not in ids:
                pid = names[pid.casefold()]
        result.append({"slot": player.get("slot"), "profile": pid})
    return result


def assignments(request, slots, profiles, active, limit, *, require_keys=False, compact=False):
    connected = {s: slots[str(s)]["key"] for s in range(4)
                 if slots.get(str(s), {}).get("connected", False)}
    explicit = request is not None
    if request is None:
        request = [{"slot": s, "profile": active if i == 0 else None}
                   for i, s in enumerate(list(connected)[:limit])] or [{"slot": 0, "profile": active}]
    if not isinstance(request, list) or not 1 <= len(request) <= limit:
        raise InvalidPlayers(f"Choose between 1 and {limit} players.")
    result = []
    for entry in request:
        if not isinstance(entry, dict) or "profile" not in entry:
            raise InvalidPlayers("Every player needs a slot and a profile or Guest.")
        slot, pid = entry.get("slot"), entry["profile"]
        if type(slot) is not int or not 0 <= slot < 4 or any(p["slot"] == slot for p in result):
            raise InvalidPlayers("Choose distinct slots from 0 to 3.")
        if pid is not None and (not isinstance(pid, str) or pid not in profiles
                                or any(p["profile"] == pid for p in result)):
            raise InvalidPlayers("Choose an available profile.")
        key = connected.get(slot)
        # Keyboard-only confirmation must not silently take a newly connected pad.
        if (("key" in entry and (not key or entry["key"] != key))
                or require_keys and key and "key" not in entry
                or key and any(p["key"] == key for p in result)):
            raise InvalidPlayers("Check the controllers and try again.", "pads_changed")
        result.append(dict(slot=slot, key=key, profile=pid))
    result.sort(key=lambda p: p["slot"])
    if compact and result and (explicit or result[0]["slot"] != 0):
        for i, player in enumerate(result):
            player["slot"] = i
    return result


class Session:
    def __init__(self, request, slots, profiles, active, limit, *, spare_keys=None):
        if spare_keys is not None and (
                request is None or not isinstance(spare_keys, list) or len(spare_keys) > 4
                or not all(isinstance(k, str) and 1 <= len(k) <= 256 for k in spare_keys)):
            raise InvalidPlayers("Invalid spare controllers.")
        self.profiles = {p["id"]: p for p in profiles}  # names and avatars frozen at launch
        self.limit = min(4, limit)
        self.players = assignments(request, slots, self.profiles, active, self.limit,
                                   require_keys=spare_keys is not None, compact=True)
        self.primary = next(iter(self.participants), None)
        self.generation = 1
        self.pending = []  # FIFO of keys; unassigned also includes spares and dismissed pads
        self.unassigned = {}
        self.dismissed = set()
        # Unlike launch_id this correlation token reveals no title or repo.
        self.pad_session = secrets.token_hex(16)
        self.resume_requested = False
        self.deferred = {}  # synthetic pads waiting to attach to preselected slots
        self.accepting = set()  # wait for udev before thawing
        for s in range(4):
            pad = slots.get(str(s))
            if not pad or not pad["connected"] or pad["key"] in self.assigned.values() or self.full:
                continue
            # Only suppress pads the picker actually showed at confirmation.
            # Older clients and CLI launches use the current slot snapshot.
            if spare_keys is None or pad["key"] in spare_keys:
                self.unassigned[pad["key"]] = {"key": pad["key"]}
                self.dismissed.add(pad["key"])

    @property
    def participants(self):
        return [p["profile"] for p in self.players if p["profile"] is not None]

    @property
    def assigned(self):
        return {str(p["slot"]): p["key"] for p in self.players}

    @property
    def full(self):
        return len(self.players) >= self.limit

    @property
    def overlay(self):
        return self.resume_requested and bool(self.pending) and len(self.profiles) > 1

    def routing(self):
        return dict(gate_new_pads=True, max_players=self.limit, pad_session=self.pad_session,
                    assigned_slots=self.assigned, waiting_keys=[*self.unassigned, *self.deferred])

    def state(self):
        queue = [self.unassigned[key] for key in self.pending]
        return dict(multi_profile=True, **self.routing(), mounted_profiles=list(self.profiles),
                    waiting_for_pads=self.resume_requested and not self.overlay,
                    session_players=self.players, pending_pads=queue,
                    pending_pad=queue[0] if self.overlay and queue else None,
                    pause_reason="player_join" if self.overlay else None,
                    unassigned_pads=list(self.unassigned.values()))

    def player_data(self, player):
        slot, pid = player["slot"], player["profile"]
        profile = self.profiles.get(pid)
        index = profile["avatar"] if profile else None
        slug = avatar_slug(index) if profile else None
        return dict(slot=slot, device=f"/dev/input/event{slot}", id=pid,
                    kind="profile" if profile else "guest", name=profile["name"] if profile else "Guest",
                    avatar=slug, avatar_index=index,
                    avatar_path=f"/run/couchmix/avatars/{slug}.png" if slug else None,
                    save_dir=f"/saves/{pid}" if profile else None)

    def snapshot(self, addition=None):
        players = self.players + ([addition] if addition else [])
        return dict(version=1, generation=self.generation + int(addition is not None),
                    primary_profile=self.primary, shared_save_dir="/shared",
                    players=[self.player_data(p) for p in sorted(players, key=lambda p: p["slot"])])

    def drop(self, key):
        self.deferred.pop(key, None)
        self.unassigned.pop(key, None)
        if key in self.pending:
            self.pending.remove(key)

    def replace_key(self, slot, key, *, keep_old=None, old_suppressed=False):
        """Rebind an existing session slot to a newly resuming or taking-over
        physical pad. If key currently occupies a Guest slot, swap the two
        keys so slot 0 keeps its profile and the absent pad moves to the Guest
        slot. When keep_old is a dict (e.g. a still-connected controller
        displaced by an undocked built-in pad), keep the displaced key as a
        silently dismissed unassigned spare."""
        if not isinstance(key, str) or not key:
            return False
        target = next((p for p in self.players if p["slot"] == slot), None)
        if target is None:
            return False
        existing = next((p for p in self.players if p.get("key") == key), None)
        if existing is not None:
            if existing["slot"] == slot or existing.get("profile") is not None:
                return False
            existing["key"], target["key"] = target.get("key"), key
            return True
        old_key = target.get("key")
        target["key"] = key
        self.drop(key)
        self.dismissed.discard(key)
        if isinstance(keep_old, dict) and isinstance(old_key, str) and old_key and old_key != key and not self.full:
            self.unassigned[old_key] = {"key": old_key, **{k: v for k, v in keep_old.items() if k != "key"}}
            self.dismissed.add(old_key)
        elif old_suppressed and isinstance(old_key, str) and old_key and old_key != key:
            self.drop(old_key)
            self.dismissed.discard(old_key)
        return True

    def join(self, key, pid, jail):
        if (self.full or key not in self.unassigned
                or self.overlay and self.pending[:1] != [key]
                or pid is not None and (not isinstance(pid, str) or pid not in self.profiles
                                       or pid in self.participants)):
            raise InvalidPlayers("Choose an available player and controller.")
        slot = next(s for s in range(4) if str(s) not in self.assigned)
        addition = dict(slot=slot, key=key, profile=pid)
        # Commit to disk first. On a write failure the cursor can retry the same pick.
        jail.write_session(self.snapshot(addition))
        self.generation += 1
        self.players.append(addition)
        self.players.sort(key=lambda p: p["slot"])
        self.drop(key)
        self.dismissed.discard(key)
        if self.full:
            self.pending.clear()
            self.unassigned.clear()
        return addition
