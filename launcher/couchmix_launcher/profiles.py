"""Player avatars and controller navigation for the profile form."""

import secrets

from . import osk

GRID_COLUMNS = 4
MAX = 8  # profiles at most (the supervisor's PROFILE_MAX)
# The player with no profile, whose games keep nothing. The supervisor calls it
# None, which here means that it hasn't said who's playing. No profile ID has an @.
GUEST = "@guest"
GUEST_PLAYER = {"id": GUEST, "name": "Guest"}


# Persisted indices. Append new artwork at the end.
AVATARS = ("Fox", "Cat", "Dog", "Panda", "Tiger", "Koala", "Frog", "Otter",
           "Owl", "Penguin", "Whale", "Octopus", "Turtle", "Shark", "Butterfly", "Dinosaur",
           "Dragon", "Unicorn", "Ghost", "Robot", "Alien", "Invader", "Wizard", "Genie",
           "Rocket", "Saturn", "Comet", "Satellite", "Joystick", "Dice", "Gem", "Crown")
AVATAR_COLUMNS = 8


def avatar_index(p):
    index = p.get("avatar")
    if type(index) is int and 0 <= index < len(AVATARS):
        return index
    return 0


def random_avatar(profiles):
    used = {avatar_index(p) for p in profiles}
    return secrets.choice([i for i in range(len(AVATARS)) if i not in used] or range(len(AVATARS)))


def avatar(p):
    """The player badge shared by the header, profile menu and switcher."""
    if p.get("id") == GUEST:
        return {"name": p["name"], "art": "", "guest": True}
    return {"name": p.get("name") or "", "art": AVATARS[avatar_index(p)]}


def supervisor_id(pid):
    return None if pid == GUEST else pid


class Form:
    """Edit a name and avatar using the controller."""

    def __init__(self, pid=None, name="", *, avatar=None):
        self.avatar = random_avatar([]) if avatar is None else avatar
        self.avatar_cursor = self.avatar
        self.picked_avatar = False
        self.pid = pid
        self.kb = osk.Keyboard(name, names=True)
        self.area = "keys"
        self.error = None
        self.pending = None  # when add_profile or edit_profile was sent
        self.setup = False  # the first-time setup's Who's playing: Next

    def focus(self):
        """Where the focus is, for the log: [area, place]."""
        if self.area == "avatars":
            return ["avatars", self.avatar_cursor]
        if self.area == "avatar":
            return ["avatar"]
        if self.area == "field":
            return ["field", self.kb.cursor]
        return ["keys", self.kb.row, self.kb.goal]

    def move(self, dx, dy):
        kb, last = self.kb, len(self.kb.layout) - 1
        if self.area == "avatars":
            row, col = divmod(self.avatar_cursor, AVATAR_COLUMNS)
            row = max(0, min((len(AVATARS) - 1) // AVATAR_COLUMNS, row + dy))
            col = max(0, min(AVATAR_COLUMNS - 1, col + dx))
            self.avatar_cursor = min(len(AVATARS) - 1, row * AVATAR_COLUMNS + col)
        elif self.area == "avatar":
            if dx < 0:
                self.area = "field"
                kb.focus_field()
                kb.cursor = len(kb.text)
                kb.goal = osk.RAIL_COL - 1
            elif dy:
                self.area = "keys"
                kb.row = 0 if dy > 0 else last
                kb.goal = osk.RAIL_COL
        elif self.area == "field":
            if dx > 0 and kb.cursor >= len(kb.text):
                self.area = "avatar"
                kb.goal = osk.RAIL_COL
            elif dx:
                kb.move(dx, 0)
            elif dy:
                self.area = "keys"
                kb.row = 0 if dy > 0 else last
                kb.goal = min(kb.goal, osk.RAIL_COL - 1)
        elif dy < 0 and kb.focused().row == 0:
            if kb.goal >= osk.RAIL_COL:
                self.area = "avatar"
            else:
                self.area = "field"
                kb.focus_field()
        elif dy > 0 and kb.focused().row + kb.focused().rowspan - 1 == last:
            if kb.goal >= osk.RAIL_COL:
                self.area = "avatar"
            else:
                self.area = "field"
                kb.focus_field()
        else:
            kb.move(dx, dy)

    def press(self):
        """A: "submit" (the field, or Done), or None (a key typed, an
        avatar chosen)."""
        if self.area == "avatars":
            self.avatar = self.avatar_cursor
            self.picked_avatar = True
            self.area = "avatar"
            return None
        if self.area == "field":
            return "submit"
        if self.area == "avatar":
            self.avatar_cursor = self.avatar
            self.area = "avatars"
            return None
        return self.kb.press()
