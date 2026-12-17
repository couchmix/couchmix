"""Settings > Sound. The picker owns discovery. An explicit selection can
finish after the player leaves, without reopening the screen or scanning."""

ROWS = 5
RSSI_RESORT_DB = 10


class BluetoothAudio:
    def init_bt_audio(self):
        self.bt_audio = []
        self.audio_scan = None
        self.audio_starts = []  # ordered replies can outlive a quick Back and reopen
        self.audio_job = None   # one explicit selection, independent of discovery
        self.audio_replies = {"pair_device": [], "connect": []}
        self.audio_found = {}
        self.audio_focus = None
        self.audio_note = ""

    def audio_supported(self):
        return self.sys.get("device", {}).get("bluetooth_audio") is True

    def audio_ready(self):
        return self.system.up and self.audio_supported() and self.bt.up and self.bt_adapter_present is not False

    def audio_groups(self):
        R, G = self.setting_row, self.setting_group
        if not self.audio_supported():
            return []
        title = "Bluetooth audio"
        if not self.bt.up:
            return [G(title, note=self.NO_BT, tone="bad")]
        if self.bt_adapter_present is False:
            return [G(title, note="No Bluetooth adapter found.")]
        groups = [G(title, [R("action", "Pair headphones or speaker", act=("audiopair",), icon="add")])]
        rows = []
        for d in sorted(self.bt_audio, key=lambda d: (d.get("connected") is not True,
                                                      self.bt_name(d["address"]).casefold())):
            address = d["address"]
            battery = d.get("battery")
            if self.audio_job and self.audio_job["address"] == address:
                status = "Connecting..."
            elif d.get("connected") is not True:
                status = "Not connected"
            elif type(battery) is int and 0 <= battery <= 100:
                status = f"Battery {battery}%"
            else:
                status = "Connected"
            rows.append(R("action", self.bt_name(address), status, ("btaudio", address), icon="headphones"))
        if rows:
            groups.append(G("Saved devices", rows, window=3))
        return groups

    def audio_picker_items(self, address):
        d = next((d for d in self.bt_audio if d["address"] == address), None)
        if not d or not self.audio_ready():
            return []
        action = "disconnect" if d.get("connected") is True else "connect"
        return [(action, action.capitalize(), ""), ("forget", "Forget", "")]

    def open_audiopair(self):
        if self.audio_job:
            self.say("Wait for the current connection to finish.")
            return
        self.audio_found.clear()
        self.audio_focus = None
        self.audio_note = ""
        self.set_screen("audiopair")

    def sync_audio_scan(self):
        if (self.picker or {}).get("kind") == "btaudio" and not self.picker_items():
            self.picker = None
        want = (self.screen == "audiopair" and self.at_screens() and not self.resume_pending
                and self.sleep == "awake" and not self.powering and self.audio_ready() and not self.audio_job)
        if not want:
            if self.audio_scan is not None:
                self.audio_scan = None
                self.bt.send(cmd="audio_scan_stop")
            self.audio_note = ""
            if not self.audio_job or not self.audio_ready():
                self.audio_found.clear()
        elif self.audio_scan is None and not self.audio_note:
            if self.bt.send(cmd="audio_scan_start", transport="bredr", rssi_min=-85):
                self.audio_scan = {"id": None}
                self.audio_starts.append(self.audio_scan)

    def audio_lost(self):
        self.bt_audio = []
        self.audio_starts.clear()
        for queue in self.audio_replies.values():
            queue.clear()
        self.audio_scan = None
        self.audio_note = ""
        self.audio_found.clear()
        if self.audio_job:
            self.say("Bluetooth connection interrupted.")
            self.audio_job = None
        if (self.picker or {}).get("kind") == "btaudio":
            self.picker = None

    def on_audio_bt(self, msg):
        rt, ev = msg.get("reply_to"), msg.get("event")
        address = msg.get("address")
        if rt == "audio_scan_start":
            pending = self.audio_starts.pop(0) if self.audio_starts else None
            if pending and pending is self.audio_scan:
                s = msg.get("session")
                if msg.get("ok") and isinstance(s, dict) and type(s.get("id")) is int:
                    pending["id"] = s["id"]
                else:
                    self.audio_scan = None
                    self.audio_note = "Can't search right now. Go back and try again."
            return
        if rt in ("disconnect", "forget") and not msg.get("ok"):
            self.say("Couldn't disconnect the device." if rt == "disconnect" else "Couldn't forget the device.")
        if rt == "disconnect":
            self.bt.send(cmd="list")
        scan = self.audio_scan
        if ev == "forgotten" and isinstance(address, str) and address in self.audio_found:
            self.audio_found[address]["paired"] = False
        if scan and ev == "connected" and isinstance(address, str):
            self.audio_found.pop(address, None)
        if scan and scan["id"] is not None and scan["id"] == msg.get("session"):
            if ev == "found" and isinstance(address, str) and address:
                if msg.get("verdict") == "audio_candidate" and msg.get("kind") == "audio":
                    old = self.audio_found.get(address, {})
                    raw = msg.get("rssi")
                    rssi = raw if type(raw) is int and -127 <= raw <= 20 else -127
                    sort_rssi = old.get("sort_rssi")
                    if sort_rssi is None or abs(rssi - sort_rssi) >= RSSI_RESORT_DB:
                        sort_rssi = rssi
                    self.audio_found[address] = dict(
                        address=address, name=self.safe_text(msg.get("name") or address, 60),
                        rssi=rssi, sort_rssi=sort_rssi,
                        paired=msg.get("paired") is True,
                        state="", error=old.get("error", ""))
                else:
                    self.audio_found.pop(address, None)
            elif ev == "failed" and msg.get("reason") == "discovery_failed":
                self.audio_note = "Can't search right now. Trying again..."
            elif ev == "discovering" and msg.get("on"):
                self.audio_note = ""
            elif ev == "session_done":
                self.audio_scan = None
                self.audio_found.clear()
                self.audio_note = "Search stopped. Go back and try again."
            return

        job = self.audio_job
        if rt in ("connect", "pair_device"):
            # A connected event or Forget can finish the job before its
            # reply arrives. Error replies don't carry the target address.
            queue = self.audio_replies[rt]
            pending = queue.pop(0) if queue else None
            if job is None or pending is not job:
                return
            if not msg.get("ok"):
                self.audio_finished(False)
            elif msg.get("connected"):
                self.audio_finished(True)
                self.bt.send(cmd="list")
            elif isinstance(msg.get("session"), dict):
                job["id"] = msg["session"].get("id")
            return
        if not job:
            return
        if ev == "session_done" and job.get("id") is not None and msg.get("session") == job["id"]:
            self.audio_finished(msg.get("result") == "connected")
        elif address == job["address"]:
            if ev == "paired" and msg.get("session") == job.get("id"):
                job["state"] = "connecting"
                if address in self.audio_found:
                    self.audio_found[address]["paired"] = True
            elif ev == "connected":
                self.audio_finished(True)
            elif ev == "failed" and msg.get("session") == job.get("id"):
                self.audio_finished(False)
            elif ev == "forgotten" and msg.get("reason") == "forget":
                self.audio_job = None
                self.sync_audio_scan()

    def audio_action(self, cmd, address):
        if self.audio_job:
            self.say("Wait for the current connection to finish.")
            return
        if cmd == "disconnect":
            if not self.bt.send(cmd=cmd, address=address):
                self.say(self.NO_BT)
            return
        row = self.audio_found.get(address) if self.screen == "audiopair" else None
        if row:
            row["error"] = ""
        self.audio_job = dict(cmd=cmd, address=address, name=row["name"] if row else self.bt_name(address),
                              state="pairing" if cmd == "pair_device" else "connecting")
        self.sync_audio_scan()  # finish inquiry before paging
        if self.bt.send(cmd=cmd, address=address):
            self.audio_replies[cmd].append(self.audio_job)
        else:
            self.audio_finished(False)

    def audio_finished(self, ok):
        job, self.audio_job = self.audio_job, None
        # on_bt refreshes saved devices on connected and session_done.
        if ok:
            self.say(f"Connected to {job['name']}")
            if self.screen == "audiopair":
                self.set_screen("settings")
            return
        if self.screen == "audiopair" and job["address"] in self.audio_found:
            row = self.audio_found[job["address"]]
            row["error"] = "Couldn't pair." if job["state"] == "pairing" else "Couldn't connect."
            # Discovery stopped during the attempt; keep only the failed row so
            # restarted discovery repopulates whatever is still around.
            self.audio_found = {job["address"]: row}
        else:
            self.audio_found.clear()
            verb = "pair with" if job["state"] == "pairing" else "connect to"
            self.say(f"Couldn't {verb} {job['name']}.")
        self.sync_audio_scan()

    def audio_rows(self):
        if not self.audio_ready():
            return [], 0
        rows = sorted(self.audio_found.values(),
                      key=lambda d: (-d.get("sort_rssi", d["rssi"]), d["name"].casefold()))
        index = next((i for i, d in enumerate(rows) if d["address"] == self.audio_focus), 0)
        return rows, index

    def press_audiopair(self, action):
        if action == "back":
            return self.set_screen("settings")
        rows, i = self.audio_rows()
        if self.audio_job or not rows:
            return
        if action in ("up", "down"):
            i = max(0, min(len(rows) - 1, i + (1 if action == "down" else -1)))
            self.audio_focus = rows[i]["address"]
        elif action == "confirm":
            row = rows[i]
            self.audio_focus = row["address"]
            self.audio_action("connect" if row["paired"] else "pair_device", self.audio_focus)

    def audiopair_view(self):
        if self.screen != "audiopair":
            return {}
        rows, i = self.audio_rows()
        first = max(0, min(i - ROWS // 2, len(rows) - ROWS))
        visible = [{k: v for k, v in row.items() if k != "sort_rssi"} for row in rows[first:first + ROWS]]
        if visible:
            if not self.audio_job:
                self.audio_focus = rows[i]["address"]
            else:
                for item in visible:
                    if item["address"] == self.audio_job["address"]:
                        item["state"] = self.audio_job["state"]
        note = self.audio_note
        if not self.system.up:
            note = self.NO_SYSTEM
        elif not self.bt.up:
            note = self.NO_BT
        elif self.bt_adapter_present is False:
            note = "No Bluetooth adapter found."
        return dict(rows=visible, index=i - first, offset=first, total=len(rows),
                    scanning=self.audio_scan is not None,
                    busy=bool(self.audio_job), note=note, confirm=self.glyph("A"), back=self.glyph("B"))
