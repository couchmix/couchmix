"""The shared, controller-keyed player picker, before and during a game."""

from . import profiles as prof

# Fade the last prompt while the game is still frozen. A change of head,
# Home, or an end-of-game state invalidates the scheduled answer.
FADE_MS = 160
ONLINE_NOTE = "This online game can see the profile names you choose."


def limit(players):
    return min(4, max(2, players)) if type(players) is int else 4


def pad_keys(pads):
    if not isinstance(pads, list):
        return []
    return [p["key"] for p in pads if isinstance(p, dict) and isinstance(p.get("key"), str) and p["key"]]


def session_state(msg):
    """Keep only a complete public session. A hidden game has no picker."""
    if msg.get("gate_new_pads") is not True:
        return {}
    mounted, joined = msg.get("mounted_profiles"), msg.get("session_players")
    if not (isinstance(mounted, list) and all(isinstance(pid, str) for pid in mounted)
            and isinstance(joined, list) and 1 <= len(joined) <= 4):
        return {}
    for p in joined:
        if (not isinstance(p, dict) or type(p.get("slot")) is not int or not 0 <= p["slot"] < 4
                or "profile" not in p or p["profile"] is not None and p["profile"] not in mounted
                or p.get("key") is not None and not isinstance(p["key"], str)):
            return {}
    pending = pad_keys(msg.get("pending_pads"))
    return dict(mounted_profiles=mounted, session_players=joined, max_players=limit(msg.get("max_players")),
                internet=msg.get("internet") is True, pending=pending,
                unassigned=pad_keys(msg.get("unassigned_pads")) or pending,
                overlay=msg.get("pause_reason") == "player_join",
                waiting_for_pads=msg.get("waiting_for_pads") is True)


class SessionPlayers:
    """Pure picker state. Cursors follow physical keys. Only locked choices
    can start the game, and a pad changing slots must confirm again.
    A keyboard can stand in for the first cursor, including with no pads.
    """

    def __init__(self, mode, capacity, online, back="home", command=None):
        self.mode, self.capacity, self.online = mode, limit(capacity), online
        self.back, self.command = back, command
        self.slots = {}
        self.cursors = {}
        self.locked = set()
        self.sending = None
        self.fading = False

    def update(self, profiles, slots, defaults, active, joined=(), waiting=0):
        self.profiles = profiles
        self.tiles = [p["id"] for p in profiles] + [None]  # Guest
        self.columns = min(5, len(self.tiles))
        self.joined = joined
        self.waiting = waiting
        self.cursors = {k: pid for k, pid in self.cursors.items() if k in slots and pid in self.tiles}
        self.locked = {k for k in self.locked if k in self.cursors and slots[k] == self.slots[k]}
        if self.mode == "launch" and len(slots) <= 1:
            self.locked.clear()
        self.slots = slots

        # Prefer remembered players over a spare pad's automatic default.
        used = {p["profile"] for p in joined} | set(self.cursors.values())
        for key in slots:
            pid = defaults.get(key)
            if key not in self.cursors and pid and pid in self.tiles and pid not in used:
                self.cursors[key] = pid
                used.add(pid)
        for key in slots:
            if key not in self.cursors:
                # Any number can be Guests: a Guest's spares start there, not on the owner.
                pid = next(p for p in [active, *self.tiles] if p is None or p in self.tiles and p not in used)
                self.cursors[key] = pid
                used.add(pid)

    @property
    def ready(self):
        return bool(self.locked) and len(self.locked) == min(len(self.slots), self.capacity)

    def players(self):
        return [dict(slot=slot, profile=self.cursors[k], **({"key": k} if k else {}))
                for k, slot in self.slots.items() if k in self.locked]

    def press(self, key, action):
        if self.sending:
            return
        if key is None:
            key = next(iter(self.slots), None)
        if action == "back":
            if key in self.locked:
                self.locked.remove(key)
            elif self.mode == "overlay":
                if self.slots and (key in self.slots or any(p.get("key") == key for p in self.joined)):
                    return {"cmd": "dismiss_pad_join", "key": next(iter(self.slots))}
            else:
                return "cancel"
            return
        if key not in self.cursors:
            return
        if action == "start" and self.locked:
            return "launch"
        if key in self.locked:
            if action == "confirm" and self.ready:
                return "launch"
            return

        pid = self.cursors[key]
        if action == "confirm":
            if len(self.joined) + len(self.locked) >= self.capacity:
                return f"Full ({self.capacity}/{self.capacity} players)"
            if pid and (any(p["profile"] == pid for p in self.joined)
                        or any(self.cursors[k] == pid for k in self.locked)):
                return "Someone already chose this profile."
            if self.mode != "launch":
                return {"cmd": "assign_player", "key": key, "profile": pid}
            self.locked.add(key)
            if len(self.slots) == 1:
                return "launch"
            return

        i = self.tiles.index(pid)
        if action == "left" and i % self.columns:
            i -= 1
        elif action == "right" and i % self.columns < self.columns - 1:
            i += 1
        elif action == "up" and i >= self.columns:
            i -= self.columns
        elif action == "down" and (i // self.columns + 1) * self.columns < len(self.tiles):
            i += self.columns
        self.cursors[key] = self.tiles[min(i, len(self.tiles) - 1)]

    def view(self, confirm, back, start):
        cards = [prof.avatar(p) for p in [*self.profiles, prof.GUEST_PLAYER]]
        for card in cards:
            card["badges"] = []
        for p in self.joined:
            if p["profile"] in self.tiles:
                cards[self.tiles.index(p["profile"])]["badges"].append(dict(slot=p["slot"], locked=True))
        for key, slot in self.slots.items():
            cards[self.tiles.index(self.cursors[key])]["badges"].append(dict(slot=slot, locked=key in self.locked))
        single = len(self.slots) == 1
        if self.mode == "launch":
            controls = (f"{confirm}  Play     {back}  Cancel" if single else
                        f"{back}  Undo" if self.ready else f"{confirm}  Join     {back}  Undo or cancel")
            hint = "Press a button on another controller to join" if len(self.slots) < 4 else ""
        elif self.mode == "overlay":
            controls = f"{confirm}  Join      {back}  Not now"
            hint = f"{self.waiting} more waiting" if self.waiting else ""
        else:
            # Home offers one player number to whichever controller confirms first.
            controls = f"{back}  Done"
            if self.slots:
                controls = f"{confirm}  Join as P{min(self.slots.values()) + 1}      {controls}"
            hint = ("All players are in" if len(self.joined) >= self.capacity else
                    "Connect another controller to join" if not self.slots else "")
        return dict(mode=self.mode, cards=cards, columns=self.columns, controls=controls, hint=hint,
                    slots=list(self.slots.values()), count=len(self.joined) + len(self.locked),
                    capacity=self.capacity, ready=self.ready, start=f"{confirm if self.ready else start}  Start",
                    fading=self.fading, fadeMs=FADE_MS,
                    disclosure=ONLINE_NOTE + " Pick Guest to keep yours private." if self.online else "")


class SessionScreens:
    """Bridge the picker to launcher navigation and supervisor commands."""

    def init_sessions(self):
        self.session_grid = None
        self.session_state = {}
        self.session_guests = []  # for each player, whether they're a Guest; kept when a lock hides them
        self.pad_profiles = {}

    def launch_player_mode(self, rec):
        if not rec.get("multi_profile") or len(self.profiles) < 2:
            return "default"
        if len(self.pads) != 1:
            return "picker"  # Includes keyboard-only play.
        # Leave assignment to the supervisor if the pad has no player number yet.
        slot = self.pads[0].get("slot")
        return "solo" if type(slot) is int and 0 <= slot < 4 else "default"

    def choose_players(self, cmd, rec, *, lead_key=None):
        mode = self.launch_player_mode(rec)
        key = lead_key if lead_key is not None else self.press_key
        if mode == "solo":
            # A second pad that wakes during launch still gets a join prompt.
            pad = self.pads[0]
            player = dict(slot=pad["slot"], key=pad["key"],
                          profile=prof.supervisor_id(self.profile_sent or self.profile))
            return self.play(dict(cmd, players=[player], spare_keys=[]))
        if mode == "default":
            if key and "players" not in cmd:
                pad = self.pad_by_key(key)
                if pad and pad.get("slot") != 0:
                    cmd = {**cmd, "lead_key": pad["key"]}
            return self.play(cmd)
        online = rec.get("child_internet") if self.restricted else rec.get("internet", rec.get("default_internet"))
        self.session_grid = SessionPlayers("launch", rec.get("players"), online and not cmd.get("token"),
                                           self.screen, cmd)
        if self.profile == prof.GUEST:
            # Offer Guest again, not the profile this controller last chose.
            self.session_grid.cursors[key] = None
        self.set_screen("session_players")
        self.refresh_players()

    def leave_players(self):
        grid, self.session_grid = self.session_grid, None
        if grid and grid.command and grid.command.get("token"):
            self.sup.send(cmd="parental_end", token=grid.command["token"])

    def refresh_players(self, preferred=None):
        grid = self.session_grid
        if not grid:
            return
        if grid.mode == "launch":
            slots = {p["key"]: p["slot"] for p in self.numbered() if p["slot"] < 4}
            grid.update(self.profiles, slots or {None: 0}, self.pad_profiles, prof.supervisor_id(self.profile))
            return

        state = self.session_state
        profiles = [p for p in self.profiles if p["id"] in state["mounted_profiles"]]
        joined = state["session_players"]
        pending = state["pending"]
        keys = pending[:1] if grid.mode == "overlay" else list(dict.fromkeys(pending + state["unassigned"]))
        # Joining takes the lowest free slot. Show only unassigned pads,
        # including previously dismissed ones in the Home picker.
        free = [i for i in range(4) if all(p["slot"] != i for p in joined)]
        if preferred in keys and preferred not in keys[:len(free)]:
            # More controllers than free slots. A press on any spare lets
            # that controller take the cursor from an idle spare.
            keys.remove(preferred)
            keys.insert(0, preferred)
        slots = dict(zip(keys, free)) if profiles and len(joined) < grid.capacity else {}
        if grid.sending not in slots:
            grid.sending, grid.fading = None, False
        grid.update(profiles, slots, self.pad_profiles, prof.supervisor_id(self.profile), joined,
                    max(0, len(pending) - 1))

    def open_players(self, mode="home"):
        state = self.session_state
        if not state or self.resume_locked:
            return
        if not self.session_grid or self.session_grid.mode != mode:
            self.session_grid = SessionPlayers(mode, state["max_players"], state["internet"], self.screen)
            self.set_screen("session_players")
        self.refresh_players()

    def session_changed(self, msg):
        # State events are complete snapshots, including on a paused-to-paused
        # change (another pad waiting, a cancelled join, or Resume from Home).
        session = session_state(msg)
        state = {} if self.resume_locked else session
        if self.state in ("running", "paused"):
            for player in state.get("session_players", ()):
                if player.get("key") and player.get("profile"):
                    self.pad_profiles[player["key"]] = player["profile"]
        prev = self.session_state
        waiting = state.get("waiting_for_pads")
        if ((prev.get("waiting_for_pads") or prev.get("overlay"))
                and not waiting and not state.get("overlay")):
            self.resume_pending = False
        self.session_state = state if self.state == "paused" else {}
        if self.game != "restricted":  # hidden by the lock, players and all
            self.session_guests = [p["profile"] is None for p in session.get("session_players", ())]
        grid = self.session_grid
        if grid and grid.mode == "launch" and self.state != "idle":
            # The supervisor owns the Play once authorization from here.
            grid.command = None
            self.set_screen(grid.back)
        if self.session_state.get("overlay") and state["pending"]:
            self.resume_pending = False
            if not grid or grid.mode != "overlay":
                self.suspended()
            self.open_players("overlay")
        elif grid and grid.mode != "launch":
            if grid.mode == "home" and self.session_state:
                self.refresh_players()
            else:
                self.to_home()

    def press_session(self, action):
        grid = self.session_grid
        if (grid.mode == "home" and not grid.sending and self.press_key not in grid.slots
                and self.press_key in self.session_state["unassigned"]):
            self.refresh_players(preferred=self.press_key)
            if action == "confirm":
                return  # Let the player see their cursor before confirming a profile.
        result = grid.press(self.press_key, action)
        if result == "cancel":
            self.set_screen(grid.back)
        elif result == "launch":
            # Capture the spares now. A pad that wakes while the launcher
            # clears its window still needs to get a join prompt.
            spares = [k for k in grid.slots if k and k not in grid.locked]
            self.play(dict(grid.command, players=grid.players(), spare_keys=spares))
            if len(grid.slots) == 1:
                grid.locked.clear()
        elif isinstance(result, str):
            self.say(result)
        elif result:
            grid.sending = result["key"]

            def send():
                if self.session_grid is grid and grid.sending == result["key"]:
                    if not self.sup.send(**result):
                        grid.sending, grid.fading = None, False
                        self.say("Lost contact with the console.")

            if grid.mode == "overlay" and (not grid.waiting or (
                    result["cmd"] == "assign_player" and len(grid.joined) + 1 == grid.capacity)):
                grid.fading = True
                self.timer(FADE_MS / 1000 + 0.04, send)
            else:
                send()

    def session_view(self):
        if not self.session_grid:
            return {}
        return self.session_grid.view(self.glyph("A"), self.glyph("B"), self.control_names()[0])
