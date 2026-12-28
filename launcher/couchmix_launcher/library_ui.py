"""Facts, status and actions shared by the library tiles and the game page."""

import datetime
import math
import time
from urllib.parse import urlsplit

ACTIVE = ("connecting", "downloading", "verifying", "web_runtime", "preparing_shaders")
NOT_PROVIDED = "Not provided"
NOT_KNOWN = "Not known until it's downloaded"

# One sentence per download error kind.
ERRORS = {
    "itch_auth": "Reconnect this profile to itch.io to continue.",
    "itch_changed": "The itch.io project or build changed. Look it up again.",
    "missing_upload": "This build is missing from itch.io. Contact its creator.",
    "rate_limit": "itch.io asked us to wait. Check again later.",
    "denied": "This account cannot download that file.",
    "processing": "The build is still processing on itch.io.",
    "expired_url": "The download expired. Try again.",
    "server": "itch.io is unavailable. Try again later.",
    "offline": "This console isn't connected to the internet.",
    "host_not_found": "Couldn't find that website. Check the address.",
    "publisher_unavailable": "The game's website isn't working. Try again later.",
    "not_found": "There's no game at that address. Check the link.",
    "access_denied": "The website won't let this console download the game.",
    "secure_connection_failed": "Couldn't make a secure connection to the website.",
    "too_many_redirects": "That address redirects too many times.",
    "too_large": "This game is bigger than this console allows.",
    "no_space": "There isn't enough free space. Uninstall a game to make room.",
    "forbidden": "GitHub refused access to this release.",
    "http_error": "GitHub couldn't serve this release.",
    "bad_archive": "The release archive couldn't be installed.",
    "no_release": "This game has no compatible release.",
    "web_runtime_offline": "Connect to the internet to download the web game runtime, then try again.",
    "web_runtime_failed": "The web game runtime could not be installed. Try again.",
    "rate_limited": "GitHub's request limit has been reached. Try again later.",
    "hardware_graphics": "This game can't run on this console's graphics hardware.",
    "hardware_memory": "This game needs more memory than this console has for games.",
}
ERROR_DEFAULT = "The download didn't work."

# Why a game is unplayable: refused at validation (the validator's reason),
# or by the supervisor. The detail line under it gives the specifics.
UNPLAYABLE = {
    "runtime_unsupported": "This game needs a different console runtime.",
    "hardware_graphics": "This game can't run on this console's graphics hardware.",
    "hardware_memory": "This game needs more memory than this console has for games.",
    "bad_exec": "This game doesn't say how to start the game.",
    "bad_env": "This game asks for settings this console doesn't allow.",
    "bad_elf": "This game isn't built for this console.",
    "bad_tree": "This game has files in it that this console doesn't accept.",
    "disk_full": "This game ran out of storage space on the console.",
    "missing_library": "This game needs software this console doesn't have.",
    "jail_failed": "This console couldn't set up the sandbox games run in.",
}
UNPLAYABLE_DEFAULT = "This game can't run on this console."

# Why a command on a game was refused. {busy} is the name of the
# game that's downloading.
COMMAND_ERRORS = {
    "busy": "{busy} is downloading. Wait for it to finish.",
    "running": "Close the game first.",
    "already_installed": "It's already installed.",
    "installed": "It's already installed.",
    "not_installed": "Download the game first.",
    "not_downloading": "It isn't downloading anymore.",
    "downloading": "It's downloading. Wait for it to finish.",
    "no_such_game": "That game isn't in the library anymore.",
    "disk_error": "The console couldn't write to its storage.",
}
COMMAND_DEFAULT = "That didn't work. Try again."

CONFIRM = {
    "clear_data": ("Clear downloaded data for {name}?",
                   "This clears downloaded content for every player. Saved games are kept.", "Clear data"),
    "clear_shared_save": ("Clear shared data for {name}?",
                          "This deletes shared records for everyone. Each profile keeps its own saves.",
                          "Clear shared data"),
    "clear_save": ("Clear the save data for {name}?",
                   "The game will start over the next time you play it.", "Clear save data"),
    "remove": ("Uninstall {name}?", "Saved games are kept. You can install it again later.", "Uninstall"),
}


# ── small formatters ──

def to_epoch(v):
    """Seconds since the epoch as a float, or None if v isn't a number."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    return None


def fmt_size(n):
    if isinstance(n, bool) or not isinstance(n, (int, float)) or not 0 <= n < float("inf"):
        return None
    if n < 1000:
        return f"{int(n)} bytes"
    if n < 1000 ** 2:
        return f"{n / 1000:.0f} KB"
    if n < 1000 ** 3:
        return f"{n / 1000 ** 2:.1f} MB"
    return f"{n / 1000 ** 3:.1f} GB"


def fmt_ago(t, now=None):
    now = time.time() if now is None else now
    d = max(0, now - t)
    if d < 60:
        return "just now"
    if d < 3600:
        m = int(d // 60)
        return f"{m} minute{'s' if m != 1 else ''} ago"
    if d < 86400:
        h = int(d // 3600)
        return f"{h} hour{'s' if h != 1 else ''} ago"
    if d < 2 * 86400:
        return "yesterday"
    if d < 7 * 86400:
        return f"{int(d // 86400)} days ago"
    try:
        lt = time.localtime(t)
    except (OverflowError, OSError, ValueError):
        return "a long time ago"
    return f"on {time.strftime('%b', lt)} {lt.tm_mday}"


def plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def playtime_text(rec):
    """Game info's Played: the supervisor's playtime_s, the
    time the game has been in front, in hours and minutes ("3 h 20 min");
    None for a game never played, and the fact is left out."""
    s = rec.get("playtime_s")
    if isinstance(s, bool) or not isinstance(s, (int, float)) or not 0 < s < float("inf"):
        return None
    m = int(s // 60)
    if m < 1:
        return "Less than a minute"
    h, m = divmod(m, 60)
    return f"{h} h {m} min" if h and m else f"{h} h" if h else f"{m} min"


def last_played_text(rec, now=None):
    """Game info's Last played: Today, Yesterday, or the date ("Oct 3", with
    the year if it isn't this one). None if it's never been started."""
    t = to_epoch(rec.get("last_played"))
    if t is None or t <= 0:
        return None
    now = time.time() if now is None else now
    try:
        then, today = datetime.date.fromtimestamp(t), datetime.date.fromtimestamp(now)
    except (OverflowError, OSError, ValueError):
        return None
    days = (today - then).days
    if days <= 0:
        return "Today"
    if days == 1:
        return "Yesterday"
    text = f"{then.strftime('%b')} {then.day}"
    return text if then.year == today.year else f"{text}, {then.year}"


# ── a game's facts ──

def known(rec):
    """Has the manifest been read? Before its first download nothing from the
    manifest is known, which isn't the same as the manifest leaving it out.
    The store's records carry version and players as None from the moment
    a game is added, so it's a value, or a validation result, that counts,
    not the key."""
    if isinstance(rec.get("validation"), dict):
        return True
    return any(rec.get(k) is not None for k in ("version", "players"))


def display_name(rec):
    for key in ("title", "name", "repo", "id"):
        value = rec.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "Untitled game"


def version_text(rec):
    v = rec.get("version")
    if isinstance(v, (str, int, float)) and not isinstance(v, bool) and str(v).strip():
        return str(v).strip()
    return NOT_PROVIDED if known(rec) else NOT_KNOWN


def players_text(rec):
    if not known(rec):
        return NOT_KNOWN
    # The supervisor's reading: absent already became 1, and None means
    # the manifest omitted it or supplied an unsupported count.
    p = rec.get("players")
    if isinstance(p, bool) or not isinstance(p, int) or not 1 <= p <= 8:
        return NOT_PROVIDED
    return "1 player" if p == 1 else f"Up to {p} players"


def size_text(rec, dl=None):
    s = fmt_size(rec.get("size") or rec.get("download_total"))
    if s:
        return s
    if dl and fmt_size(dl.get("total")):
        return fmt_size(dl["total"])
    return NOT_KNOWN


def save_state(rec):
    """(none | saved | cleared, when it was saved or None). A summary has
    has_save and last_saved outside "save"."""
    s = rec.get("save")
    if isinstance(s, dict):
        state = s.get("state")
        when = to_epoch(s.get("last_saved"))
    else:
        state = None
        when = to_epoch(rec.get("last_saved"))
    if state not in ("none", "saved", "cleared"):
        state = "saved" if rec.get("has_save") else "none"
    return state, when


def save_fact(rec, now=None):
    """Game info's Save data: when it was last written, or Cleared; None
    when there's none, and the fact is left out."""
    state, when = save_state(rec)
    if state == "saved":
        return f"Last written {fmt_ago(when, now)}" if when else "On this console"
    return "Cleared" if state == "cleared" else None


def has_save(rec):
    return save_state(rec)[0] == "saved"


def remove_words(rec):
    title, body, yes = CONFIRM["remove"]
    if rec.get("has_data"):
        body = "Downloaded content and sign-ins are cleared for every player. Saved games are kept."
    return title.format(name=display_name(rec)), body, yes


def sentence(s):
    s = s.strip()
    if not s:
        return s
    s = s[0].upper() + s[1:]
    return s if s[-1] in ".!?" else s + "."


def hardware_compat(rec):
    compat = rec.get("hardware_compat")
    return compat if isinstance(compat, dict) else {}


def hardware_incompatible(rec):
    return hardware_compat(rec).get("status") == "incompatible"


SLOW_PERFORMANCE_NOTE = "This game ran slowly last time. Try Performance mode."


def hardware_warnings(rec, *, allow_performance_mode=True):
    compat = hardware_compat(rec)
    out = list(compat.get("warnings", [])) if compat.get("status") in ("warn", "below_min", "below_best") else []
    if (allow_performance_mode and rec.get("state") == "installed"
            and rec.get("suggest_performance_mode")
            and not rec.get("performance_mode") and not hardware_incompatible(rec)):
        out.append(SLOW_PERFORMANCE_NOTE)
    return out


def hardware_tone(rec):
    return "bad" if hardware_compat(rec).get("status") in ("warn", "below_min") else "dim"


def hardware_requirements_fact(rec):
    return "Not specified" if hardware_compat(rec).get("status") == "unknown" else None


def notes(rec, *, include_hardware=True):
    """The notes under the game's facts: the supervisor's own notes, as
    sentences, then any hardware warnings."""
    out = []
    for n in rec.get("notes") if isinstance(rec.get("notes"), list) else []:
        n = str(n) if n else ""
        if n:
            out.append(sentence(n))
    if include_hardware:
        out.extend(hardware_warnings(rec))
    return out


# ── state, progress and errors ──

def state_of(rec, dl=None):
    """The game's state, letting a newer download event win."""
    st = rec.get("state") or "not_installed"
    if dl and dl.get("state") in ACTIVE:
        return "downloading"
    if st == "not_installed" and dl and dl.get("state") in ("failed", "interrupted"):
        return "failed"
    if st == "downloading" and dl:
        return {"installed": "installed", "failed": "failed",
                "interrupted": "failed", "cancelled": "not_installed"}.get(dl.get("state"), st)
    return st


def error_of(rec, dl=None):
    """The error to explain, as {kind, retryable, detail}, or None. For an
    unplayable game, kind is why it can't be played: the store keeps that
    in unplayable {reason, detail}, apart from the last download's error."""
    st = state_of(rec, dl)
    if dl and dl.get("state") in ("failed", "interrupted") and st == "failed":
        e = dl.get("error") or {}
        if dl.get("state") == "interrupted" and not e.get("kind"):
            e = {"kind": "interrupted", "retryable": True, **e}
        return e
    u = rec.get("unplayable")
    if st == "unplayable" and isinstance(u, dict) and u.get("reason"):
        return {"kind": u["reason"], "retryable": False, "detail": u.get("detail")}
    e = rec.get("error")
    return e if isinstance(e, dict) else None


def _codes(e):
    """Return the specific reason followed by its broader error kind."""
    if isinstance(e, dict):
        return [k for k in (e.get("reason"), e.get("kind")) if isinstance(k, str)]
    return [e] if isinstance(e, str) else []


def _space(e):
    """(need, free) as sizes, for a no_space error that says them."""
    if not isinstance(e, dict) or e.get("kind") != "no_space":
        return None
    need, free = fmt_size(e.get("need")), fmt_size(e.get("free"))
    return (need, free) if need and free and e["need"] > e["free"] else None


def architecture_status(arches):
    if arches == ["arm64"]:
        return "Available for ARM64 consoles only."
    if arches == ["amd64"]:
        return "Available for x86_64 consoles only."
    return "This release needs a different console architecture."


def error_sentence(e):
    """For a failed download: e is the error, or just its kind."""
    codes = _codes(e)
    space = _space(e)
    if space:
        return f"Not enough free space: it needs {space[0]}, and {space[1]} is free. Delete a game to make room."
    for k in reversed(codes):
        if k == "unsupported_arch":
            return architecture_status(e.get("available_arches") if isinstance(e, dict) else None)
        if k in ERRORS:
            return ERRORS[k]
    return ERROR_DEFAULT


def error_detail(e):
    """The line under the sentence: the error's own words, unless the
    sentence already has what they say (the sizes of a no_space, which
    the worker gives in other units)."""
    if not isinstance(e, dict) or _space(e) or e.get("kind") == "unsupported_arch":
        return None
    return e.get("detail")


def unplayable_sentence(e):
    for k in _codes(e):
        if k in UNPLAYABLE:
            return UNPLAYABLE[k]
    return UNPLAYABLE_DEFAULT


def command_error(msg, name_of=lambda gid: "Another game"):
    """The sentence for a refused command on a game. name_of turns the
    busy game's id into its name."""
    err = msg.get("error")
    if isinstance(err, str) and err in COMMAND_ERRORS:
        return COMMAND_ERRORS[err].format(busy=name_of(msg.get("busy")))
    detail = msg.get("detail")
    return sentence(detail) if isinstance(detail, str) and detail.strip() else COMMAND_DEFAULT


def checked_percent(dl):
    """How far verifying has got, 0 to 100, or None when it doesn't say."""
    done, total = (dl or {}).get("checked"), (dl or {}).get("to_check")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in (done, total)) or not total > 0:
        return None
    return max(0, min(100, int(100 * done / total)))


def update_info(rec):
    u = rec.get("update") if isinstance(rec, dict) else None
    return u if isinstance(u, dict) else {}


def is_updatable(rec):
    return rec.get("source") == "github" or str(rec.get("id", "")).startswith("github:")


# ── release channels and versions ──

CHANNELS = ("stable", "prerelease")
CHANNEL_WORDS = {"stable": "Stable", "prerelease": "Pre-releases"}
PRERELEASE_NOTE = "May have bugs"


def channel_of(rec):
    """The channel this game follows (its own, or the console's), or None
    when the supervisor doesn't say."""
    c = rec.get("channel")
    return c if c in CHANNELS else None


def channel_override(rec):
    c = rec.get("channel_override")
    return c if c in CHANNELS else None


def installed_tag(rec):
    if rec.get("state") != "installed":
        return None
    tag = rec.get("tag")
    return tag if isinstance(tag, str) and tag else None


def releases(rec):
    """The installable releases the supervisor listed, newest first:
    [{tag, prerelease, size}], each tag once."""
    out, seen = [], set()
    for r in rec.get("releases") if isinstance(rec.get("releases"), list) else []:
        tag = r.get("tag") if isinstance(r, dict) else None
        if isinstance(tag, str) and tag.strip() and tag not in seen:
            seen.add(tag)
            size = r.get("size")
            out.append({"tag": tag, "prerelease": r.get("prerelease") is True,
                        "size": size if isinstance(size, int) and not isinstance(size, bool) else None})
    return out


def shows_channel(rec):
    """Whether this game's page offers Release channel: a GitHub game with
    pre-releases, or one already off the plain stable default. A game with
    stable releases only is left as it was."""
    return is_updatable(rec) and (rec.get("has_prereleases") is True or channel_of(rec) == "prerelease"
                                  or channel_override(rec) is not None)


def can_switch_version(rec):
    """Switch version: another release than the installed one to install.
    Before the first install, only once there's a choice (two releases),
    or when Install can't take the only one (a pre-release on Stable)."""
    if not is_updatable(rec):
        return False
    rels = releases(rec)
    mine = installed_tag(rec)
    if rec.get("state") == "installed":
        return any(r["tag"] != mine for r in rels)
    return len(rels) >= 2 or (len(rels) == 1 and not rec.get("installable"))


def channel_text(rec):
    """Game info's Release channel: Stable or Pre-releases, and whether
    that's the console's default. None when it's not worth saying."""
    c = channel_of(rec)
    if c is None or not shows_channel(rec):
        return None
    return CHANNEL_WORDS[c] + ("" if channel_override(rec) else " (console default)")


def prerelease_available(rec):
    """Game info's Pre-release available: a newer pre-release a game on
    Stable could have (the supervisor names it only on Stable)."""
    tag = rec.get("latest_prerelease_tag")
    if not isinstance(tag, str) or not tag or channel_of(rec) == "prerelease":
        return None
    return tag if tag != installed_tag(rec) else None


def release_actions(rec):
    out = []
    if shows_channel(rec):
        out.append(("Release channel", "channel"))
    if can_switch_version(rec):
        out.append(("Switch version", "version"))
    return out


def is_updating(dl):
    return bool(dl and dl.get("updating"))


def failed_update(dl):
    return is_updating(dl) and dl.get("state") in ("failed", "interrupted")


def progress(dl):
    """(fraction or None, text) for a download in progress."""
    st = (dl or {}).get("state")
    got, total = (dl or {}).get("got") or 0, (dl or {}).get("total")
    if st == "web_runtime":
        if not total:
            return None, "Preparing the web game runtime…"
        if got >= total:
            return 1.0, "Installing the web game runtime…"
        return max(0.0, got / total), f"Downloading the web game runtime… {fmt_size(got)} of {fmt_size(total)}"
    if st == "preparing_shaders":
        if isinstance(total, (int, float)) and not isinstance(total, bool) and total > 0:
            done = got if isinstance(got, (int, float)) and not isinstance(got, bool) else 0
            pct = max(0, min(100, int(100 * done / total)))
            return max(0.0, min(1.0, done / total)), f"Preparing shaders… {pct}%"
        return None, "Preparing shaders…"
    if is_updating(dl):
        if st == "connecting":
            return None, "Connecting..."
        if st == "verifying":
            pct = checked_percent(dl)
            if pct is None:
                return 1.0, "Checking the update..."
            return pct / 100, f"Checking the update... {pct}%"
        if st == "downloading":
            if total:
                return max(0.0, min(1.0, got / total)), f"Updating {fmt_size(got)} of {fmt_size(total)}"
            return None, f"Updating {fmt_size(got)}"
        return None, "Starting the update..."
    if st == "connecting":
        return None, "Connecting..."
    if st == "verifying":
        pct = checked_percent(dl)
        if pct is None:
            return 1.0, "Checking the release..."
        return pct / 100, f"Checking the release... {pct}%"
    if st == "downloading":
        if total:
            return max(0.0, min(1.0, got / total)), f"Downloading {fmt_size(got)} of {fmt_size(total)}"
        return None, f"Downloading {fmt_size(got)}"
    return None, "Starting the download..."


def transfer_detail(dl):
    rate = dl.get("rate")
    speed = fmt_size(rate)
    if speed is None:
        return "Measuring download speed…"
    if not rate:
        return "0 bytes/s  ·  Waiting for data"
    detail = f"{speed}/s"
    total = dl.get("total")
    if not total or not fmt_size(total):
        return detail
    seconds = math.ceil(max(0, total - (dl.get("got") or 0)) / rate)
    if seconds >= 3600:
        hours, minutes = divmod(math.ceil(seconds / 60), 60)
        eta = f"{hours} hr {minutes} min" if minutes else f"{hours} hr"
    elif seconds >= 60:
        eta = f"{math.ceil(seconds / 60)} min"
    else:
        eta = f"{seconds} sec"
    return f"{detail}  ·  About {eta} left"


def row_status(dl):
    """A downloading game's tile badge: how far its download has got."""
    d = dl or {}
    upd = is_updating(d)
    if d.get("state") == "web_runtime":
        return "Web runtime"
    if d.get("state") == "preparing_shaders":
        total = d.get("total")
        if isinstance(total, (int, float)) and not isinstance(total, bool) and total > 0:
            done = d.get("got")
            done = done if isinstance(done, (int, float)) and not isinstance(done, bool) else 0
            pct = max(0, min(100, int(100 * done / total)))
            return f"Shaders {pct}%"
        return "Shaders…"
    if d.get("state") == "downloading" and d.get("total"):
        pct = max(0, min(100, int(100 * (d.get("got") or 0) / d["total"])))
        return f"Updating {pct}%" if upd else f"Downloading {pct}%"
    if d.get("state") == "verifying":
        pct = checked_percent(d)
        return "Checking..." if pct is None else f"Checking {pct}%"
    if d.get("state") == "connecting":
        return "Connecting..."
    return "Updating" if upd else "Downloading"


def status(rec, dl=None):
    """Game info's state: (tone, sentence, detail or None, progress).
    Progress is None unless downloading, then a fraction, or -1 when the
    size isn't known yet."""
    st = state_of(rec, dl)
    ready = "Ready to play"
    if st == "downloading":
        frac, text = progress(dl)
        detail = transfer_detail(dl) if dl and dl.get("state") == "downloading" else None
        return "busy", text, detail, frac if frac is not None else -1.0
    if st == "installed":
        if failed_update(dl):
            error = dl.get("error") or {}
            return "bad", f"Update failed: {error_sentence(error)}", error_detail(error), None
        upd = update_info(rec)
        ust = upd.get("state")
        if ust == "checking":
            return "busy", "Checking for updates...", None, -1.0
        if hardware_incompatible(rec):
            compat = hardware_compat(rec)
            detail = compat.get("detail")
            if ust == "available":
                ver = upd.get("version")
                note = f"Update available ({ver})." if ver else "Update available."
                detail = f"{detail} {note}" if detail else note
            return "bad", unplayable_sentence({"reason": compat.get("reason")}), detail, None
        if ust == "available":
            ver = upd.get("version")
            older = downgrade_words(rec, upd)
            if older:
                return "accent", older[0], older[1], None
            if ver and upd.get("prerelease"):
                sentence = f"Update available ({ver} · Pre-release)."
            else:
                sentence = f"Update available ({ver})." if ver else "Update available."
            return "accent", sentence, fmt_size(upd.get("size")), None
        if ust == "up_to_date":
            return "ok", f"{ready}. Up to date.", None, None
        if ust == "unknown":
            return "ok", f"{ready}.", "This server doesn't report updates.", None
        if ust == "failed":
            err = upd.get("error") or {}
            return "bad", f"Update failed: {error_sentence(err)}", error_detail(err), None
        return "ok", f"{ready}.", None, None
    if st == "failed":
        e = error_of(rec, dl) or {}
        return "bad", error_sentence(e), error_detail(e), None
    if st == "unplayable":
        e = error_of(rec, dl) or {}
        return "bad", unplayable_sentence(e), e.get("detail"), None
    if hardware_incompatible(rec):
        compat = hardware_compat(rec)
        return "bad", unplayable_sentence({"reason": compat.get("reason")}), compat.get("detail"), None
    e = error_of(rec, dl)
    if e and e.get("kind"):
        # Not installed, with a reason: the store files a game added while
        # offline here rather than under failed.
        return "bad", error_sentence(e), error_detail(e), None
    if rec.get("preview_error"):
        return "bad", "Couldn't load game details.", rec["preview_error"], None
    if rec.get("installable") is False:
        if rec.get("release_status") == "unsupported_arch":
            return "dim", architecture_status(rec.get("available_arches")), None, None
        tag = rec.get("latest_prerelease_tag")
        if isinstance(tag, str) and tag:
            return ("dim", f"Only a pre-release ({tag}) is available.",
                    "Choose Release channel or Switch version to install it.", None)
        return "dim", "No compatible release.", None, None
    if has_save(rec):
        return "dim", "Not installed. Its save data is kept.", None, None
    return "dim", "Not installed.", None, None


def downgrade_words(rec, update):
    """(sentence, detail, button) when the release on offer is older than the
    installed one, else None."""
    ver = update.get("version")
    if not (update.get("downgrade") and ver):
        return None
    if rec.get("prerelease") and not update.get("prerelease"):
        return (f"Stable release {ver} is available.", "It's older than the installed pre-release.",
                "Install stable release")
    return f"Release {ver} is available.", "It's older than the installed release.", "Install older release"


def support_destination(value):
    """Only the supervisor's validated sidecar can supply a QR. Check that
    the full domain displayed by the TV agrees with what the phone opens."""
    if not isinstance(value, dict) or type(value.get("expires_at")) is not int:
        return None
    url = value.get("url")
    if not isinstance(url, str) or not url.isprintable() or "\\" in url or any(c.isspace() for c in url):
        return None
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or not parsed.hostname or not parsed.netloc.isascii()
                or parsed.username is not None or parsed.port == 0
                or len(url.encode("utf-8")) > 458):
            return None
        host = parsed.hostname
        if ":" in host:
            host = f"[{host}]"
        if parsed.port not in (None, 443):
            host += f":{parsed.port}"
    except ValueError:
        return None
    if value.get("host") == host:
        return {"host": host, "url": url, "expires_at": value["expires_at"]}
    return None


def itch_actions(rec):
    """A page can offer only the operations verified by the supervisor."""
    offered = rec.get("itch_actions")
    if not isinstance(offered, list):
        return []
    installed = rec.get("state") == "installed"
    full = installed and rec.get("edition") == "full"
    incompat = not installed and hardware_incompatible(rec)
    actions = []
    if installed and "update" in offered:
        actions.append(("Update", "itch_update"))
    if not installed and not incompat and "demo" in offered:
        actions.append(("Install demo", "itch_demo"))
    if not full and not incompat:
        if "install" in offered:
            actions.append(("Install full game", "itch_install"))
        elif "buy" in offered:
            actions.append(("Buy & install on itch.io", "itch_buy"))
    if "connect" in offered:
        label = "Already own it? Connect account" if "buy" in offered else "Connect itch.io account"
        actions.append((label, "itch_connect"))
    if "reload" in offered:
        actions.append(("Check again", "itch_reload"))
    elif "recheck" in offered:
        actions.append(("Check again", "itch_recheck"))
    if installed and "update" not in offered:
        actions.append(("Check for update", "check_update"))
    return actions


def actions(rec, dl=None, *, support=False):
    state = state_of(rec, dl)
    if state == "downloading":
        if dl and dl.get("state") == "preparing_shaders":
            return [("Skip shader preparation", "skip_prepare")]
        return []
    is_itch = str(rec.get("id", "")).startswith("itch:")
    if state == "installed":
        out = []
        if not hardware_incompatible(rec):
            out.append(("Play demo" if is_itch and rec.get("edition") == "demo" else "Play", "play"))
        if is_itch:
            out.extend(itch_actions(rec))
        if support and not is_itch:
            out.append(("Support developer", "support"))
        if is_updatable(rec):
            update = update_info(rec)
            if failed_update(dl) or rec.get("update_needed") or update.get("state") == "available":
                older = None if failed_update(dl) else downgrade_words(rec, update)
                out.append((older[2] if older else "Update", "update"))
            else:
                out.append(("Check for update", "check_update"))
            out += release_actions(rec)
        if isinstance(rec.get("internet"), bool):
            out.append(("Block internet" if rec["internet"] else "Allow internet", "set_internet"))
        if isinstance(rec.get("performance_mode"), bool):
            out.append(("Turn off Performance mode" if rec["performance_mode"] else "Turn on Performance mode",
                        "set_performance_mode"))
        if has_save(rec):
            out.append(("Clear save data", "clear_save"))
        if rec.get("has_shared_save"):
            out.append(("Clear shared data", "clear_shared_save"))
        if rec.get("has_data") or rec.get("data_bytes"):
            out.append(("Clear downloaded data", "clear_data"))
        return out + [("Uninstall", "remove")]
    if state == "unplayable":
        return [("Uninstall", "remove")]
    if is_itch:
        return itch_actions(rec)
    out = []
    if (is_updatable(rec) and not hardware_incompatible(rec)
            and (rec.get("installable") or state == "failed" and rec.get("installable") is not False)):
        out.append(("Install", "download"))
    if is_updatable(rec) and support and not is_itch:
        if (rec.get("installable") or state == "failed" and rec.get("installable") is not False):
            out.append(("Support developer", "support"))
    return out + release_actions(rec)


def sort_games(games):
    """Recently played first, then the most recently added, then by name."""
    return sorted(games, key=lambda g: (-(to_epoch(g.get("last_played")) or 0),
                                        -(to_epoch(g.get("added")) or 0),
                                        display_name(g).lower()))
