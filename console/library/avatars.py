"""Stock artwork in persisted profile index order. Append new artwork at the end."""

AVATAR_SLUGS = (
    "fox", "cat", "dog", "panda", "tiger", "koala", "frog", "otter",
    "owl", "penguin", "whale", "octopus", "turtle", "shark", "butterfly", "dinosaur",
    "dragon", "unicorn", "ghost", "robot", "alien", "invader", "wizard", "genie",
    "rocket", "saturn", "comet", "satellite", "joystick", "dice", "gem", "crown",
)


def avatar_slug(index):
    if type(index) is int and 0 <= index < len(AVATAR_SLUGS):
        return AVATAR_SLUGS[index]
    return AVATAR_SLUGS[0]
