"""Turn local diagnostics into a small, strictly typed public report.

An event name being safe does not make its other fields safe. Never copy a
whole log row, a raw service reply, a command, or a line of game output.
"""
import json
import os
from pathlib import Path
import re
import signal
import stat
import time

from library.registry import canonical_id
from runner.crash import checked_trace

from .recorder import THROTTLE, WINDOW, memory, read


PROC, SYS = Path("/proc"), Path("/sys")
LOG_BYTES = 512 * 1024  # per service, including .1
SOURCES = {
    "supervisor": ("events.jsonl", "supervisor_start"),
    "launcher": ("launcher.jsonl", "launcher_start"),
    "system": ("system.jsonl", "system_start"),
    "input": ("input.jsonl", "input_starting"),
    "bt": ("bt-events.jsonl", "start"),
}
EVENTS = {
    "supervisor": """supervisor_start state launch game_pid launched launch_error window_mapped raise
        raise_failed pause resume cancel close kill terminated rejected home_done pad_lost pads
        display_loss_pause pause_freeze_failed proxy_control_failed hardware_probe_failed
        hardware_probe_recovered gpu_render_error scope_cleanup_failed reap_stale command_crashed
        saved save_scan_failed save_sync_failed cache_scan_failed cache_cleared cache_clear_failed
        library_error catalog_refresh_error update_poll_error""".split(),
    "launcher": """launcher_start first_frame first_content frames slow_swap screen screen_dim screen_off
        screen_power screen_wake state launch_sent launch_shown launch_cancel launch_refused loaded_seen
        pair_open pair_close pair_refused pair_done pair_pad pad_lost_seen no_pad no_pad_pause
        download_seen error_shown system_refused command_refused power_resumed error""".split(),
    "system": """system_start supervisor output_power output_power_read display hotplug sound battery
        network network_error network_join network_reconnect network_probe network_back_ended power
        power_go power_called power_resumed pipewire_monitor_ended nm_monitor_ended command_crashed
        sleep_spurious_wake sleep_battery_wake sleep_timeout_poweroff error""".split(),
    "input": """input_start supervisor pad_added pad_removed pad_silent pad_back slots pads_ready
        game_slot virtual_pad supervisor_refused""".split(),
    "bt": """start stop adapter adapter_error adapter_restored no_adapter bluez bus_lost rssi
        connected disconnected reconnected discovering found paired pairing failed forgotten session_done
        connect_retry pad_setup link_timeout silent_pad no_input input_check_failed discovery_failed
        audio_profile_failed audio_state_failed boot_audio_failed""".split(),
}
REASONS = """crashed oom tasks_max quit_timeout jail_failed web_runtime_failed disk_error repeated_failures
    missing_library bad_elf bad_exec bad_tree malformed exited quit cancelled no_space disk_full
    data_too_large web_runtime_offline hardware_memory hardware_graphics runtime_unsupported bad_env
    format_unsupported unplayable not_installed""".split()
ERRORS = """out_of_range timed_out wrong_password no_internet failed offline host_not_found
    publisher_unavailable not_found access_denied secure_connection_failed too_many_redirects
    too_large no_space forbidden http_error bad_archive no_release web_runtime_offline
    web_runtime_failed rate_limited rate_limit server""".split()
CONNECTIVITY = ("full", "limited", "portal", "none", "unknown")
BOARDS = {"pi5": "Raspberry Pi 5", "rock5c": "Radxa ROCK 5C", "opi5b": "Orange Pi 5B",
          "opi6": "Orange Pi 6", "odin2portal": "AYN Odin 2 Portal", "odin3": "AYN Odin 3", "x86_64": "x86-64 PC"}
VERSION = r"[vV]?[0-9]+(?:\.[0-9]+){0,2}(?:-(?:0\.dev|dev|alpha|beta|rc)\.?[0-9]*)?"
NETWORK_ID = re.compile(r"(?:[0-9]{1,3}\.){3}[0-9]{1,3}|\.local\b", re.I)


def _dict(value):
    return value if isinstance(value, dict) else {}


def _list(value):
    return value[:16] if isinstance(value, list) else []


def _present(**fields):
    return {k: v for k, v in fields.items() if v is not None}


def _enum(value, choices):
    return value if isinstance(value, str) and value in choices else None


def _match(value, pattern):
    if isinstance(value, str) and len(value) <= 128 and re.fullmatch(pattern, value) and not NETWORK_ID.search(value):
        return value


def _number(value, low=0, high=2**63 - 1):
    if type(value) in (int, float) and low <= value <= high:
        return value


def _numbers(data, keys):
    return {k: data[k] for k in keys.split() if _number(data.get(k)) is not None}


def _flag(value):
    return value if type(value) is bool else None


def _hardware(device, info, update, latest):
    board = _enum(device.get("board"), BOARDS) or _enum(update.get("board"), BOARDS)
    # DMI strings, device descriptions and CPU model names can contain arbitrary
    # text. Keep profile names, numeric CPU identifiers and known GPU drivers.
    cpu = read(PROC / "cpuinfo", 65536)
    parts = sorted(set(re.findall(r"^CPU part\s*:\s*(0x[a-fA-F0-9]{3})$", cpu, re.M)))
    out = _present(board=board, model=BOARDS.get(board), arch=_enum(device.get("arch"), ("amd64", "arm64")),
                   cores=os.cpu_count(), cpu_parts=parts[:8] or None)
    for field in ("cpu family", "model", "stepping"):
        m = re.search(rf"^{field}\s*:\s*([0-9]{{1,5}})$", cpu, re.M)
        if m:
            out["cpu_" + field.replace("cpu ", "")] = int(m[1])
    out.update(_numbers(latest, "ram_total ram_used ram_available") or memory(PROC))
    try:
        disk = os.statvfs("/data")
        out["disk_free"] = disk.f_bavail * disk.f_frsize
    except OSError:
        pass
    out["watchdog_bootstatus"] = [int(v) for node in (SYS / "class/watchdog").glob("watchdog[0-9]*")
                                  if (v := _match(read(node / "bootstatus"), r"[0-9]{1,10}"))][:8]
    drivers = ("amdgpu", "i915", "xe", "v3d", "vc4", "panthor", "panfrost", "msm", "msm_dpu",
               "rockchip-drm", "radeon", "nouveau", "nvidia", "virtio_gpu", "simple-framebuffer")
    out["gpus"] = [_present(driver=_enum(gpu.get("driver"), drivers),
                            vendor=_match(gpu.get("vendor"), r"0x[0-9a-f]{4}"),
                            device=_match(gpu.get("device"), r"0x[0-9a-f]{4}"))
                   for gpu in _list(device.get("gpus")) if isinstance(gpu, dict)]
    warnings = ("nvidia_unsupported", "legacy_amd_radeon", "no_hardware_gpu",
                "not_uefi", "no_acpi", "device_firmware_missing")
    out["warnings"] = [code for w in _list(device.get("hardware_warnings"))
                       if (code := _enum(_dict(w).get("code"), warnings))]
    probe = _dict(info.get("hardware"))
    graphics = _dict(probe.get("graphics"))
    out["graphics"] = {k: v for k in ("gl", "gles", "vulkan")
                       if (v := _match(graphics.get(k), r"[0-9]+\.[0-9]+"))}
    out.update(_numbers(probe, "memory_max_mb"))
    flags = _dict(latest.get("throttle")) or _dict(info.get("throttled"))
    if flags:
        out["throttle"] = {key: [flag for flag in THROTTLE if flag in _list(flags.get(key))]
                           for key in ("now", "since_boot")}
        out["throttled"] = bool(out["throttle"]["now"])
    elif _flag(latest.get("thermal_capped")) is not None:
        out["throttled"] = latest["thermal_capped"]
    return out


def _versions(info, update):
    versions = _dict(info.get("versions"))
    out = _present(version=_match(update.get("current_version"), VERSION),
                   channel=_enum(update.get("channel"), ("stable", "beta", "dev")),
                   slot=_enum(update.get("active_slot"), ("A", "B")),
                   os=_match(versions.get("os"), r"Debian GNU/Linux [0-9]+(?: \([a-z]+\))?"),
                   kernel=_match(versions.get("kernel"), r"[0-9]+\.[0-9]+(?:\.[0-9]+)?(?:[-+][0-9A-Za-z._+-]+)?"),
                   labwc=_match(versions.get("labwc"), VERSION))
    for component in ("launcher", "runner", "console", "system"):
        if revision := _match(versions.get(component), r"[a-f0-9]{7,64}(?:-dirty)?"):
            out[component] = revision
    return out


def _display(data):
    outputs = []
    for item in _list(data.get("outputs")):
        mode = _dict(_dict(item).get("mode"))
        name = _match(_dict(item).get("name"), r"(?:HDMI-[AB]|DP|eDP|DSI|DVI-[DI]|VGA|LVDS)(?:-[0-9]+)+")
        outputs.append(_present(connector=re.split(r"-[0-9]", name, maxsplit=1)[0] if name else None,
                                **_numbers(mode, "width height hz")))
    return _present(outputs=outputs, power=_enum(_dict(data.get("screen")).get("power"), ("on", "off")))


def _sound(data):
    output = data.get("output")
    kind = _enum(data.get("output_kind"), ("hdmi", "displayport", "display", "bluetooth", "builtin",
                                           "usb", "speaker", "analog", "headphone", "other"))
    if kind is None and isinstance(output, str):
        kind = next((x for x in ("hdmi", "displayport", "bluetooth", "usb", "speaker", "analog", "headphone")
                     if x in output.lower()), "other")
    return _present(kind=kind, volume=_number(data.get("volume"), 0, 100), muted=_flag(data.get("muted")))


def _network(data):
    wifi, eth = _dict(data.get("wifi")), _dict(data.get("ethernet"))
    if eth.get("connected") is True:
        kind = "ethernet"
    elif wifi.get("connected") is True:
        kind = "wifi"
    else:
        kind = "offline" if data else "unknown"
    out = _present(kind=kind, connectivity=_enum(data.get("connectivity"), CONNECTIVITY),
                   error=_enum(_dict(data.get("job")).get("error"), ERRORS))
    if wifi.get("connected") is True:
        # NetworkManager's SIGNAL is a percentage. Report dBm only when the
        # kernel exposes a reading for the active radio.
        out.update(_present(signal_pct=_number(wifi.get("signal"), 0, 100)))
        for line in read(PROC / "net/wireless", 4096).splitlines():
            name, _, fields = line.partition(":")
            cols = fields.split()
            if name.strip() == wifi.get("device") and len(cols) >= 3 and re.fullmatch(r"-[0-9]{1,3}\.?", cols[2]):
                out["signal_dbm"] = int(cols[2].rstrip("."))
    return out


def _controller(row):
    key = row.get("key")
    transport = None
    if isinstance(key, str):
        if key.startswith("usb-"):
            transport = "usb"
        elif re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", key, re.I):
            transport = "bluetooth"
    # SDL's fixed controller type is safe. The Bluetooth alias/USB name is not.
    models = {1: "xbox360", 2: "xboxone", 3: "ps3", 4: "ps4", 5: "switch_pro", 7: "ps5",
              11: "joycon_left", 12: "joycon_right", 13: "joycon_pair"}
    return _present(vendor=_match(row.get("vendor"), r"[0-9a-f]{4}"),
                    product=_match(row.get("product"), r"[0-9a-f]{4}"),
                    model=models.get(_number(row.get("type"))),
                    layout=_enum(row.get("layout"), ("xbox", "playstation", "nintendo", "generic")),
                    transport=transport)


def _event(service, row):
    kind = row.get("kind")
    if service == "bt" and kind == "event":
        kind = row.get("event")
    if not _enum(kind, EVENTS[service]) or _number(row.get("t")) is None:
        return None
    data = _present(service=service, kind=kind, t=row["t"], ok=_flag(row.get("ok")),
                    state=_enum(row.get("state"), ("idle", "launching", "running", "paused", "quitting",
                               "connecting", "downloading", "verifying", "web_runtime", "failed", "interrupted",
                               "installed", "cancelled")),
                    reason=_enum(row.get("reason"), REASONS), error=_enum(row.get("error"), ERRORS))
    if service == "bt":
        data.update(_present(rssi=_number(row.get("rssi"), -127, 20), up=_flag(row.get("up")),
                             **_numbers(row, "after_s nudges first_event_after_s attempt")))
    elif service == "input" and kind == "pad_added":
        data.update(_controller(row))
    elif service == "launcher" and kind == "screen":
        data.update(_present(screen=_enum(row.get("screen"), ("home", "shelves", "all", "settings", "game",
                                                              "pairing", "audiopair", "search", "order", "padtest"))))
    elif service == "system" and kind.startswith("network"):
        data.update(_present(connectivity=_enum(row.get("connectivity"), CONNECTIVITY),
                             signal_pct=_number(row.get("signal"), 0, 100)))
    elif kind == "frames":
        data.update(_numbers(row, "n p50_ms p95_ms p99_ms max_ms dropped hitches ui_p95_ms ui_dropped"))
    elif kind == "kill":
        # Per-thread names and free-form wait channels belong to the game.
        sample = _dict(row.get("diagnostics"))
        thread_counts = _dict(_dict(sample.get("threads")).get("states"))
        data.update(_present(sig=_enum(row.get("sig"), ("SIGKILL", "SIGTERM", "close")),
                             sample_status=_enum(sample.get("sample_status"),
                                                 ("ready", "cached", "incomplete", "truncated", "stale")),
                             thread_counts=_numbers(thread_counts, "R S D T Z I") or None))
    return data


def _tail(path, budget):
    """Read only complete JSON lines. Ignore races with rotation and non-files."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as f:
            meta = os.fstat(fd)
            if stat.S_ISREG(meta.st_mode):
                offset = max(meta.st_size - budget, 0)
                f.seek(offset)
                raw = f.read(budget)
                if offset:
                    raw = raw.partition(b"\n")[2]
                return raw.rpartition(b"\n")[0], meta.st_mtime
    except OSError:
        pass
    return b"", 0


def _log_tail(results, service, previous):
    filename = SOURCES[service][0]
    current, modified = _tail(results / filename, LOG_BYTES)
    older, modified_older = _tail(results / (filename + ".1"), LOG_BYTES - len(current))
    uptime = time.clock_gettime(time.CLOCK_BOOTTIME) if hasattr(time, "CLOCK_BOOTTIME") else time.monotonic()
    started = time.time() - uptime
    if not previous and modified_older < started:
        older = b""
    return older + b"\n" + current, modified >= started


def _rows(data):
    for raw in data.splitlines():
        if not raw or len(raw) > 65536:
            continue
        try:
            row = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        if isinstance(row, dict):
            yield row


def _trial_boot(data, attempt, current):
    """Use only positive evidence from the supervisor, never log recency."""
    if (not _match(current, r"[0-9a-f]{32}")
            or not _match(attempt, r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")):
        return None
    boot = None
    for row in _rows(data):
        if row.get("kind") in ("supervisor_start", "log_boot") and row.get("trial_attempt") == attempt:
            marker = _match(row.get("boot_id"), r"[0-9a-f]{32}")
            if not marker or marker == current or (boot and boot != marker):
                return None
            boot = marker
    return boot


def _records(tail, service, previous, boot):
    data, fresh = tail
    start = SOURCES[service][1]
    rows = []
    last_start = None
    for row in _rows(data):
        if row.get("kind") in (start, "log_boot"):
            marker = _match(row.get("boot_id"), r"[0-9a-f]{32}")
            # Adjacent sessions on the same boot can include a service
            # restart. A missing marker on an older image ends the session.
            if (last_start or row.get("kind") == start) and (not last_start or marker != last_start):
                rows.clear()
            last_start = marker
        if _number(row.get("t")) is None:
            continue
        if not previous:
            rows.append(row)
        elif last_start == boot:
            yield row
    # A rotated tail or an older image may have no start marker. Do not
    # mistake an untouched file from a previous boot for a current session.
    if not previous and (last_start == boot if last_start else fresh):
        yield from rows


def _failure(incident):
    trigger = _enum(incident.get("trigger"), ("manual", "boot_fault", "rollback", "game_failure"))
    out = _present(trigger=trigger)
    if trigger == "boot_fault":
        return _present(**out, unit=_enum(incident.get("unit"),
                                          ("couchmix-launcher.service", "couchmix-supervisor.service")))
    if trigger == "rollback":
        return _present(**out, failed_version=_match(incident.get("failed_version"), VERSION))
    try:
        game = canonical_id(incident.get("game"))
    except ValueError:
        game = None
    if game and not game.startswith("dev:") and not NETWORK_ID.search(game):
        out["game_id"] = game
        version = incident.get("game_version")
        if isinstance(version, str):
            version = version.removeprefix(game.rpartition("/")[2] + "/")
        out.update(_present(game_version=_match(version, VERSION),
                            game_runtime=_enum(incident.get("game_runtime"), ("native", "web")),
                            game_channel=_match(incident.get("game_channel"),
                                                r"(?:stable|prerelease|couchmix-(?:web|linux-(?:arm64|amd64))(?:-demo)?)")))
        # The supervisor's run name contains the game label. Only accept an
        # exact match to the already validated public game and numeric suffixes.
        launch_id = incident.get("launch_id")
        label = game.replace(":", "-").replace("/", "-")[:220]
        if isinstance(launch_id, str) and re.fullmatch(rf"[0-9]{{6,12}}-{re.escape(label)}-[0-9]{{1,20}}", launch_id):
            out["launch_id"] = launch_id
    if trigger == "game_failure":
        out.update(_numbers(incident, "ran_s memory_peak tasks_peak tasks_refused consecutive_failures"))
        out.update(_present(reason=_enum(incident.get("reason"), REASONS)))
        if out.get("game_runtime") == "native" and out.get("reason") == "crashed":
            out.update(checked_trace(incident))
        rc = incident.get("rc")
        if type(rc) is int and -64 <= rc <= 255:
            out["rc"] = rc
            sig = -rc if rc < 0 else rc - 128 if 128 < rc <= 192 else None
            if sig:
                try:
                    out["signal"] = signal.Signals(sig).name
                except ValueError:
                    out["signal"] = sig
        # detail can contain paths, DNS names and arbitrary game text. Keep
        # only the known complete protocol messages, never a captured tail.
        detail = _enum(incident.get("detail"), ("unknown exit status", "killed by the kernel OOM killer",
                                               "a new thread was refused by the cgroup task limit"))
        if detail:
            out["detail"] = detail
    return out


def build(results, metrics, system, info, update, incident):
    """Return only allowlisted context, timeline and failure for serialization."""
    previous = incident.get("trigger") in ("boot_fault", "rollback")
    boot = read(PROC / "sys/kernel/random/boot_id").replace("-", "")
    supervisor_tail = None
    if incident.get("trigger") == "rollback":
        supervisor_tail = _log_tail(results, "supervisor", previous=True)
        boot = _trial_boot(supervisor_tail[0], incident.get("trial_attempt"), boot)
    elif previous:
        boot = _match(incident.get("previous_boot_id"), r"[a-f0-9]{32}")
    end = _number(incident.get("t"))
    if end is None:
        end = time.monotonic()
    # The reporter may have missed a broadcast while reconnecting. Match the
    # exact launch before filtering services so a late report still captures
    # the window ending at the failure rather than when the prompt was pressed.
    if (not previous and incident.get("trigger") == "game_failure"
            and "rc" not in incident and incident.get("launch_id")):
        supervisor_tail = _log_tail(results, "supervisor", previous=False)
        for row in _records(supervisor_tail, "supervisor", False, boot):
            if (row["t"] <= end and row.get("kind") == "terminated"
                    and all(row.get(k) == incident.get(k) for k in ("game", "reason", "launch_id"))):
                incident = {**row, **incident, "t": row["t"]}
                end = row["t"]
    timeline, pads = [], {}
    if boot or not previous:
        for service in SOURCES:
            tail = supervisor_tail if service == "supervisor" else None
            for row in _records(tail or _log_tail(results, service, previous), service, previous, boot):
                if not previous and row["t"] > end:
                    continue
                if service == "input":
                    key = row.get("key")
                    if row.get("kind") == "input_starting":
                        pads.clear()
                    elif isinstance(key, str) and row.get("kind") == "pad_added":
                        pads[key] = _controller(row)
                    elif isinstance(key, str) and row.get("kind") == "pad_removed":
                        pads.pop(key, None)
                if (previous or row["t"] > end - WINDOW) and (event := _event(service, row)):
                    timeline.append(event)
    timeline.sort(key=lambda r: r["t"])
    if previous and timeline:
        cutoff = timeline[-1]["t"] - WINDOW
        timeline = [row for row in timeline if row["t"] > cutoff]
    latest = _dict(metrics[-1]) if metrics and not previous else {}
    device = _dict(system.get("device")) or _dict(info.get("device"))
    context = {"hardware": _hardware(device, info, update, latest), "os": _versions(info, update)}
    if not previous:
        context.update(display=_display(_dict(system.get("display"))), sound=_sound(_dict(system.get("sound"))),
                       network=_network(_dict(system.get("network"))))
    if pads or not previous:
        slots = _dict(info.get("slots")) if not previous else {}
        count = len(pads) or sum(_dict(v).get("connected") is True for v in slots.values())
        context["controllers"] = {"count": count, "devices": list(pads.values())[:16]}
    return context, timeline, _failure(incident)
