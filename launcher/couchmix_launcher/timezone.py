"""The time zone, as part of the Console (console.py mixes this in).
Without Qt, so a press's effect is testable
(tests/test_console_timezone.py).

couchmix-system keeps it (its timezone.py): a console from the image looks
its zone up once, the first time it's online, and sets it; a zone someone
chose is never changed by itself. The launcher shows it and asks for the
household's choice:

- Settings > System > Time zone: one row saying the zone in use ("Los Angeles
  United States"), and under it how it came to be (looked up, or to be
  looked up once the console is online, or that it couldn't be: choose it
  here). A opens the regions as tzdata
  has them (Africa, Americas, Antarctica, ...), the one in use ticked, over
  Settings as the TV's modes are; A on a region opens its cities, each
  with its country, seven at a time, LB and RB a letter at a time, the
  zone in use ticked. A on a city sets it; B goes back to the regions,
  and B there back to Settings.
- "Online" here is what couchmix-system looks it up at: connectivity full
  (Ethernet plugged in, with no way out, isn't).
- The top bar's clock is drawn again as soon as the zone changes (the
  header's zone), not at the next minute.
"""

import re

from .netsetup import initial

ZONE = re.compile(r"[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+){0,2}")
ZONES_AGAIN_S = 5.0  # the picker's list, asked again this often until couchmix-system answers
TZ_FAILED = "The console couldn't change its time zone. Try again in a moment."


def clean_tz(d, safe):
    """couchmix-system's time_zone, every field the views read checked."""
    if not isinstance(d, dict):
        return {}
    zone = d.get("zone") if isinstance(d.get("zone"), str) and ZONE.fullmatch(d["zone"]) else None

    def s(v, limit=60):
        return safe(v, limit) if isinstance(v, str) else ""
    return {"zone": zone, "region": s(d.get("region")), "city": s(d.get("city")), "country": s(d.get("country"), 80),
            "auto": d.get("auto") is True, "busy": d.get("busy") if d.get("busy") in ("looking", "setting") else None,
            "how": d.get("how") if d.get("how") in ("looked_up", "chosen") else None,
            "error": s(d.get("error"), 30) or None, "gave_up": d.get("gave_up") is True}


def clean_zones(rows, safe):
    """The picker's list from couchmix-system: [(zone, region, city,
    country)], in its order (by region, then city)."""
    out, seen = [], set()
    for r in rows if isinstance(rows, list) else []:
        if (isinstance(r, list) and len(r) == 4 and all(isinstance(x, str) for x in r) and ZONE.fullmatch(r[0])
                and r[1] and r[2] and r[0] not in seen):
            seen.add(r[0])
            out.append((r[0], safe(r[1], 40), safe(r[2], 60), safe(r[3], 80)))
    return out[:1000] or None


class TimeZoneScreens:
    """Mixed into Console: Settings > System > Time zone and its two pickers."""

    def init_tz(self):
        self.tz = {}  # couchmix-system's time_zone, cleaned
        self.tz_zones = None  # the picker's list, once couchmix-system has sent it
        self.tz_asked = None  # when it was last asked for
        self.tz_open = False  # A on the row before the list came: the regions open when it does
        self.tz_picked = None  # the household's choice, until couchmix-system has set it (or failed)

    # ── couchmix-system's news ──
    def on_tz_state(self, d):
        was = self.tz
        self.tz = clean_tz(d, self.safe_text)
        now = self.tz
        if (was.get("zone"), was.get("auto"), was.get("how")) != (now.get("zone"), now.get("auto"), now.get("how")):
            self.log("time_zone", zone=now.get("zone"), auto=now.get("auto"), how=now.get("how"),
                     error=now.get("error"))
        p = self.tz_picked
        if p and not now.get("busy") and (now.get("zone") == p or now.get("error")):
            self.tz_picked = None
            if now.get("zone") != p:
                self.log("time_zone_pick_failed", zone=p, error=now.get("error"))
                self.say(TZ_FAILED)

    def on_tz_reply(self, msg):
        if "zones" in msg:
            got = clean_zones(msg.get("zones"), self.safe_text)
            if got and self.tz_zones is None:
                self.log("time_zones", n=len(got))
            self.tz_zones = got or self.tz_zones
            if self.tz_open and self.tz_zones:
                self.tz_open = False
                if (self.screen == "settings" and self.section() == "system"
                        and self.pane and self.pane_key == ("tz",) and not self.picker):
                    self.open_tz()
            return
        if not msg.get("ok"):
            self.log("system_refused", cmd="time_zone", error=msg.get("error"))
            if self.tz_picked:
                self.tz_picked = None
                self.say(TZ_FAILED)

    def ask_zones(self):
        """The picker's list, once; asked again while it hasn't come."""
        if self.tz_zones is not None:
            return
        now = self.clock()
        if self.tz_asked is not None and now - self.tz_asked < ZONES_AGAIN_S:
            return
        self.tz_asked = now
        self.log("time_zones_ask", sent=self.system.send(cmd="time_zone"))

    # ── Settings > System > Time zone ──
    def tz_groups(self):
        R, G = self.setting_row, self.setting_group
        if not self.system.up:
            return [G(note=self.NO_SYSTEM, tone="bad")]
        t = self.tz
        if not t.get("zone"):
            return [G(note="Waiting for time zone…")]
        location = ", ".join(filter(None, [t.get("city") or t["zone"], t.get("country") or t.get("region")]))
        row = R("picker", "Time zone", location, ("tz",))
        if self.tz_looking():
            return [G(rows=[row], note="Detecting time zone…")]
        if t.get("auto") and t.get("gave_up"):
            return [G(rows=[row], note="Couldn't detect your time zone. Choose one here.", tone="bad")]
        if t.get("auto") and t.get("error"):
            return [G(rows=[row], note="Couldn't detect your time zone. We'll try again later.", tone="bad")]
        if t.get("auto"):
            row["hint"] = "Choose a time zone or go online to set it automatically."
        elif t.get("how") == "looked_up":
            row["hint"] = "Detected from your internet connection."
        return [G(rows=[row])]

    def tz_online(self):
        """Online as couchmix-system looks the zone up: connectivity full."""
        return (self.net or {}).get("connectivity") == "full"

    def tz_looking(self):
        """A look under way, or about to be: never chosen, online, and
        nothing failed yet."""
        t = self.tz
        return t.get("busy") == "looking" or bool(t.get("auto") and self.tz_online() and not t.get("error")
                                                  and not t.get("gave_up"))

    def open_tz(self):
        """A on the row: the regions, once the list is in."""
        if not self.tz_zones:
            self.tz_open = True
            self.tz_asked = None  # asked now, whenever it last was
            self.ask_zones()
            return
        self.open_picker("tzregion")

    def tz_regions(self):
        out = []
        for _, region, _, _ in self.tz_zones or []:
            if region not in out:
                out.append(region)
        return out

    def tz_items(self, kind, region=None):
        """[(id, name, detail)] for the picker's tz kinds."""
        if kind == "tzregion":
            return [(r, r, "") for r in self.tz_regions()]
        return [(z, city, country) for z, r, city, country in self.tz_zones or [] if r == region]

    def tz_chosen(self, kind):
        return self.tz.get("region") if kind == "tzregion" else self.tz_picked or self.tz.get("zone")

    def tz_letter(self, items, i, step):
        """LB and RB among the cities: to the first of the next or previous
        letter; from within a letter, LB goes to its first."""
        names = [initial(name) for _, name, _ in items]
        starts = [k for k in range(len(items)) if k == 0 or names[k] != names[k - 1]]
        if step > 0:
            return next((k for k in starts if k > i), i)
        return next((k for k in reversed(starts) if k < i), i)

    def tz_back(self, region):
        """B on the cities: the regions again, on the one they're in."""
        self.open_picker("tzregion")
        if self.picker:
            ids = [r for r, _, _ in self.tz_items("tzregion")]
            if region in ids:
                self.picker["idx"] = ids.index(region)

    def choose_tz(self, zone):
        self.log("time_zone_pick", zone=zone)
        if zone == self.tz.get("zone") and not self.tz.get("auto"):
            return  # in use already, and chosen or looked up: nothing to do
        def proceed(**grant):
            if self.system.send(cmd="time_zone", set=zone, **grant):
                self.tz_picked = zone
            else:
                self.say(self.NO_SYSTEM)

        self.authorize("time_zone", zone, "Change the time zone", proceed)
