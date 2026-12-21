"""Supervisor orchestration for install-time and fallback shader preparation."""

from collections import deque
from dataclasses import dataclass, field
import os
from pathlib import Path
import signal
import subprocess
import threading
import time

from library import web_runtime
from library.store import MissingGame
from runner import hardware, jail as cartjail, manifest as cartmanifest, shader_prepare as proto
from runner.saves import PRESSURE_SCAN_INTERVAL, below_reserve, cache_over, cache_usage, growth_over_reserve

DEFAULT_PREPARE_TIMEOUT_S = 120.0
TERMINATE_GRACE_S = 1.0
MAX_LOG_BYTES = 64 * 1024
READ_CHUNK_BYTES = 8192
MAX_PROGRESS_LINE_BYTES = 128
PROGRESS_THROTTLE_S = 0.15


@dataclass
class PrepareJob:
    gid: str
    trigger: str  # "install" | "launch" | "dev"
    game: object | None = None
    proc: subprocess.Popen | None = None
    jail: object | None = None
    unit: str | None = None
    cancel_reason: str | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)
    started: float = field(default_factory=time.monotonic)


def _terminate_proc(proc, unit=None):
    """Gracefully SIGTERM the prepare process group, then SIGKILL after grace."""
    if proc is None or proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except OSError:
        try:
            proc.terminate()
        except OSError:
            pass
    deadline = time.monotonic() + TERMINATE_GRACE_S
    while proc.poll() is None and time.monotonic() < deadline:
        time.sleep(0.02)
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
    if unit:
        try:
            subprocess.run(["systemctl", "--user", "stop", unit + ".scope"],
                           capture_output=True, timeout=3.0)
        except (OSError, subprocess.SubprocessError):
            pass


def _tail_reader(stream, on_progress):
    """Drain stdout/stderr in bounded chunks, parsing COUCHMIX_PROGRESS and keeping the tail."""
    chunks = deque()
    kept = 0
    truncated = False
    line_buf = bytearray()
    line_overflow = False
    last_emit = 0.0

    def handle_line():
        nonlocal last_emit
        if line_overflow or not line_buf or on_progress is None:
            return
        parsed = proto.parse_progress(line_buf.decode("utf-8", "replace"))
        if parsed is None:
            return
        done, total = parsed
        now = time.monotonic()
        if done >= total or last_emit == 0.0 or now - last_emit >= PROGRESS_THROTTLE_S:
            last_emit = now
            try:
                on_progress("preparing_shaders", done, total)
            except Exception:  # noqa: BLE001
                pass

    read_chunk = getattr(stream, "read1", stream.read)
    try:
        while True:
            chunk = read_chunk(READ_CHUNK_BYTES)
            if not chunk:
                break
            if on_progress is not None:
                start = 0
                while True:
                    nl = chunk.find(b"\n", start)
                    if nl == -1:
                        rem = chunk[start:]
                        if not line_overflow:
                            if len(line_buf) + len(rem) <= MAX_PROGRESS_LINE_BYTES:
                                line_buf.extend(rem)
                            else:
                                line_buf.clear()
                                line_overflow = True
                        break
                    seg = chunk[start:nl]
                    if not line_overflow:
                        if len(line_buf) + len(seg) <= MAX_PROGRESS_LINE_BYTES:
                            line_buf.extend(seg)
                            handle_line()
                    line_buf.clear()
                    line_overflow = False
                    start = nl + 1
            chunks.append(chunk)
            kept += len(chunk)
            while kept > MAX_LOG_BYTES and chunks:
                excess = kept - MAX_LOG_BYTES
                head = chunks[0]
                if len(head) <= excess:
                    chunks.popleft()
                    kept -= len(head)
                else:
                    chunks[0] = head[excess:]
                    kept -= excess
                truncated = True
        if line_buf and not line_overflow:
            handle_line()
    except (OSError, ValueError):
        pass
    finally:
        try:
            stream.close()
        except OSError:
            pass
    tail = b"".join(chunks).decode("utf-8", "replace")
    prefix = "... (earlier output truncated)\n" if truncated else ""
    return prefix + tail


def _set_oom_score_adj(pid, score, proc_root="/proc"):
    try:
        with open(os.path.join(proc_root, str(pid), "oom_score_adj"), "w") as f:
            f.write(f"{score}\n")
    except OSError:
        pass


def _safe_write_stamp(sup, gid, shared_cache, **kwargs):
    try:
        proto.write_stamp(shared_cache, **kwargs)
    except (OSError, ValueError) as exc:
        sup.events.write("prepare_stamp_failed", game=gid, error=str(exc))


def cancel_prepare(sup, *, reason, gid=None, game=None):
    """Request cancellation of the active prepare job under sup.lock. Returns the job or None."""
    with sup.lock:
        job = sup.preparing
        if job is None:
            return None
        if gid is not None and job.gid != gid:
            return None
        if game is not None and job.game is not game:
            return None
        if job.cancel_reason is None:
            job.cancel_reason = reason
            job.cancel_event.set()
        return job


def _cache_label(jail, path):
    if path == jail.web_cache_dir:
        return "web shader cache"
    if path == jail.shader_cache_dir:
        return "engine shader cache"
    return "shader cache"


def run_prepare(sup, gid, *, trigger, progress=None, game=None, man=None, rec=None,
                shared_cache_dir=None, web_runtime_path=None, show_stats=False, force=False,
                cancelled=None, oom_kills_fn=None):
    """Run a game's opt-in prepare_shaders command inside an isolated prepare jail.

    Always non-fatal for install/launch: writes prepared.json (best-effort) and
    returns a summary dict describing status, duration, reason, and log tail.
    """
    store = sup.library.store
    publication = directory_fd = None
    job = None
    jail = None
    proc = None
    unit = None
    reader = None
    log_holder = [""]
    started = time.monotonic()
    opened_store = False

    try:
        if trigger != "launch":
            opened_store = True
            try:
                publication, directory_fd = store.hold_launch(gid)
            except (MissingGame, ValueError, BlockingIOError, OSError) as exc:
                return {"status": "deferred", "ran": False, "reason": "unavailable", "detail": str(exc), "log": ""}

        if rec is None:
            opened_store = True
            try:
                rec = store.game(gid)
            except (MissingGame, ValueError) as exc:
                return {"status": "failed", "ran": False, "reason": "not_installed", "detail": str(exc), "log": ""}

        if man is None:
            try:
                man = cartmanifest.load_tree(rec["install_dir"], title=rec["title"])
            except (cartmanifest.Refused, OSError) as exc:
                return {"status": "failed", "ran": False, "reason": "bad_manifest", "detail": str(exc), "log": ""}

        if man.prepare_exec() is None:
            return {"status": "not_declared", "ran": False, "reason": None, "log": ""}

        compat = hardware.evaluate(man.hardware, sup.hardware_profile)
        if compat["status"] == "incompatible":
            return {"status": "incompatible", "ran": False, "reason": compat["reason"],
                    "detail": compat["detail"], "log": ""}

        if man.arch == "web":
            if web_runtime_path is None:
                opened_store = True
                rt = store.web_runtime()
            else:
                rt = Path(web_runtime_path)
            if not rt or not web_runtime.supports_prepare(rt):
                sup.events.write("prepare_skipped_runtime", game=gid, trigger=trigger)
                return {"status": "unsupported_runtime", "ran": False, "reason": "web_runtime_outdated", "log": ""}
            web_runtime_id = rt.name
            web_runtime_str = str(rt)
        else:
            web_runtime_id = None
            web_runtime_str = None

        asset_id = rec.get("asset_id") or rec.get("install_dir")
        mesa_id = sup.mesa_fingerprint
        shared_cache = str(shared_cache_dir or store.shared_cache_dir(gid))
        existing = proto.read_stamp(shared_cache)
        check_trigger = "install" if (trigger == "dev" and not force) else trigger
        if not force and not proto.should_prepare(existing, asset_id=asset_id, mesa_id=mesa_id,
                                                  web_runtime_id=web_runtime_id, trigger=check_trigger):
            return {"status": existing["status"] if existing else "ready", "ran": False, "reason": None, "log": ""}

        try:
            os.makedirs(shared_cache, exist_ok=True)
        except OSError as exc:
            return {"status": "failed", "ran": False, "reason": "cache_error", "detail": str(exc), "log": ""}

        if below_reserve(shared_cache):
            _safe_write_stamp(sup, gid, shared_cache, asset_id=asset_id, mesa_id=mesa_id,
                              web_runtime_id=web_runtime_id, status="deferred", reason="disk_full")
            sup.events.write("prepare_deferred", game=gid, trigger=trigger, reason="disk_full")
            return {"status": "deferred", "ran": False, "reason": "disk_full", "log": ""}

        defer_reason = None
        busy_result = None
        with sup.lock:
            if sup.stopping:
                defer_reason = "shutdown"
            elif cancelled is not None and cancelled():
                defer_reason = "cancelled"
            elif trigger != "dev" and getattr(sup, "updates", None) and sup.updates.blocked():
                defer_reason = "system_update"
            elif trigger == "install":
                if sup.game is not None:
                    defer_reason = "game_running"
                elif getattr(sup, "bench_running", False):
                    defer_reason = "benchmark"
                elif sup.preparing is not None:
                    defer_reason = "busy"
            elif trigger == "launch":
                if game is None or game.kill_reason or sup.game is not game:
                    return {"status": "deferred", "ran": False, "reason": "cancelled", "log": ""}
                if getattr(sup, "bench_running", False):
                    return {"status": "deferred", "ran": False, "reason": "benchmark", "log": ""}
                if sup.preparing is not None:
                    return {"status": "deferred", "ran": False, "reason": "busy", "log": ""}
            elif trigger == "dev":
                if getattr(sup, "bench_running", False):
                    busy_result = {
                        "status": "busy", "ran": False, "reason": "busy",
                        "detail": "Wait for the performance test to finish.", "log": "",
                    }
                elif sup.game is not None or sup.preparing is not None:
                    busy_result = {
                        "status": "busy", "ran": False, "reason": "busy",
                        "detail": "Close the current game or wait for shader preparation to finish.", "log": "",
                    }
            else:
                raise ValueError(f"Unknown prepare trigger: {trigger!r}")
            if defer_reason is None and busy_result is None:
                job = PrepareJob(gid=gid, trigger=trigger, game=game, started=started)
                sup.preparing = job

        if busy_result is not None:
            return busy_result
        if defer_reason is not None:
            _safe_write_stamp(sup, gid, shared_cache, asset_id=asset_id, mesa_id=mesa_id,
                              web_runtime_id=web_runtime_id, status="deferred", reason=defer_reason)
            if defer_reason != "shutdown":
                sup.events.write("prepare_deferred", game=gid, trigger=trigger, reason=defer_reason)
            return {"status": "deferred", "ran": False, "reason": defer_reason, "log": ""}

        env = dict(os.environ)
        if sup.args.video_driver:
            env["SDL_VIDEODRIVER"] = sup.args.video_driver
        extra_env = {}
        for kv in sup.args.game_env:
            k, _, v = kv.partition("=")
            extra_env[k] = v
        extra_env.pop("COUCHMIX_DEV_TRACE", None)
        extra_env.pop("COUCHMIX_CRASH_TRACE", None)
        vram_budget = getattr(sup, "vram_budget", 0)
        if "COUCHMIX_VRAM_BUDGET" in extra_env:
            try:
                parsed_vram = int(extra_env["COUCHMIX_VRAM_BUDGET"])
                effective_vram_budget = parsed_vram if parsed_vram > 0 else 0
            except ValueError:
                effective_vram_budget = vram_budget
        else:
            effective_vram_budget = vram_budget
            if vram_budget <= 0:
                env.pop("COUCHMIX_VRAM_BUDGET", None)
        if effective_vram_budget > 0:
            extra_env["COUCHMIX_VRAM_BUDGET"] = str(effective_vram_budget)
        else:
            extra_env.pop("COUCHMIX_VRAM_BUDGET", None)
            env.pop("COUCHMIX_VRAM_BUDGET", None)
        advertised_mem_max = sup.mem_max
        if "COUCHMIX_MEMORY_MAX" in extra_env:
            try:
                parsed_mem = int(extra_env["COUCHMIX_MEMORY_MAX"])
                if parsed_mem >= 0:
                    advertised_mem_max = parsed_mem
            except ValueError:
                pass
        effective_profile = dict(sup.hardware_profile or {})
        for env_key, prof_key in (("COUCHMIX_GPU_TIER", "gpu_tier"), ("COUCHMIX_CPU_TIER", "cpu_tier")):
            if env_key in extra_env:
                try:
                    parsed_tier = int(extra_env[env_key])
                    if parsed_tier >= 1:
                        effective_profile[prof_key] = parsed_tier
                except ValueError:
                    pass
        if extra_env.get("COUCHMIX_PREFERRED_GRAPHICS") in ("gles", "vulkan"):
            effective_profile["preferred_graphics"] = extra_env["COUCHMIX_PREFERRED_GRAPHICS"]
        hardware_mode = "performance" if extra_env.get("COUCHMIX_HARDWARE_MODE") == "performance" else "default"
        form_factor = hardware.resolve_form_factor(sup.device, drm_root=sup.args.drm, environ=env)
        hardware_snapshot = hardware.game_snapshot(
            effective_profile,
            memory_max_bytes=advertised_mem_max,
            vram_budget_bytes=effective_vram_budget,
            form_factor=form_factor,
            mode=hardware_mode,
        )
        extra_env["COUCHMIX_GPU_TIER"] = str(hardware_snapshot["gpu_tier"])
        extra_env["COUCHMIX_CPU_TIER"] = str(hardware_snapshot["cpu_tier"])
        extra_env["COUCHMIX_HARDWARE_MODE"] = hardware_snapshot["mode"]
        extra_env["COUCHMIX_PREFERRED_GRAPHICS"] = hardware_snapshot["graphics"]["preferred"]
        extra_env["COUCHMIX_MEMORY_MAX"] = str(advertised_mem_max)
        if show_stats:
            extra_env["MESA_SHADER_CACHE_SHOW_STATS"] = "true"

        try:
            jail = cartjail.Jail(
                rec["install_dir"], None, man,
                gpu_prefixes=sup.device["gpu"]["env_prefixes"],
                allow_software_gpu=sup.allow_software_gpu,
                fullscreen=sup.args.fullscreen,
                environ=env,
                extra_env=extra_env,
                bwrap=sup.args.bwrap,
                die_with_parent=True,
                shared_cache_dir=shared_cache,
                web_runtime=web_runtime_str,
                prepare=True,
                hardware_snapshot=hardware_snapshot,
            )
            jail_cmd, fds = jail.build()
            initial_cache = cache_usage(jail.cache_dirs) if jail.cache_dirs else None
        except (OSError, RuntimeError, ValueError, cartmanifest.Refused) as exc:
            duration_s = time.monotonic() - started
            _safe_write_stamp(sup, gid, shared_cache, asset_id=asset_id, mesa_id=mesa_id,
                              web_runtime_id=web_runtime_id, status="deferred",
                              duration_s=duration_s, reason="jail_failed")
            sup.events.write("prepare_deferred", game=gid, trigger=trigger,
                             duration_s=round(duration_s, 3), reason="jail_failed", detail=str(exc))
            return {"status": "deferred", "ran": True, "duration_s": round(duration_s, 3),
                    "reason": "jail_failed", "detail": str(exc), "log": ""}

        early_cancel = None
        with sup.lock:
            if job.cancel_reason is not None:
                early_cancel = job.cancel_reason
            elif cancelled is not None and cancelled():
                job.cancel_reason = "cancelled"
                early_cancel = "cancelled"
            else:
                sup.launch_seq += 1
                seq = sup.launch_seq

        if early_cancel is not None:
            status = "skipped" if early_cancel == "skipped" else "deferred"
            duration_s = time.monotonic() - started
            _safe_write_stamp(sup, gid, shared_cache, asset_id=asset_id, mesa_id=mesa_id,
                              web_runtime_id=web_runtime_id, status=status,
                              duration_s=duration_s, reason=early_cancel)
            return {"status": status, "ran": True, "duration_s": round(duration_s, 3),
                    "reason": early_cancel, "log": ""}

        cmd = jail_cmd
        if sup.args.scope:
            unit = f"couchmix-prepare-{os.getpid()}-{seq}"
            cmd = [
                "systemd-run", "--user", "--scope", "--quiet", f"--unit={unit}",
                "-p", f"MemoryMax={sup.mem_max}",
                "-p", "MemorySwapMax=0",
                "-p", f"TasksMax={sup.args.tasks_max or '15%'}",
                "-p", "CPUWeight=25",
                "-p", "TimeoutStopSec=2s",
                "--", *jail_cmd,
            ]

        ours = sup.cgroup_of(os.getpid())
        oom_base = 0 if unit or oom_kills_fn is None else oom_kills_fn(ours)

        try:
            proc = subprocess.Popen(
                cmd, env=env, pass_fds=fds, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True,
            )
        except OSError as exc:
            jail.close()
            duration_s = time.monotonic() - started
            _safe_write_stamp(sup, gid, shared_cache, asset_id=asset_id, mesa_id=mesa_id,
                              web_runtime_id=web_runtime_id, status="deferred",
                              duration_s=duration_s, reason="jail_failed")
            sup.events.write("prepare_deferred", game=gid, trigger=trigger,
                             duration_s=round(duration_s, 3), reason="jail_failed", detail=str(exc))
            return {"status": "deferred", "ran": True, "duration_s": round(duration_s, 3),
                    "reason": "jail_failed", "detail": str(exc), "log": ""}
        jail.close()

        oom_adj = getattr(sup.args, "oom_score_adj", 0)
        if oom_adj > 0:
            _set_oom_score_adj(proc.pid, max(300, oom_adj), getattr(sup, "proc_root", "/proc"))

        with sup.lock:
            job.proc = proc
            job.jail = jail
            job.unit = unit

        sup.events.write("prepare_started", game=gid, trigger=trigger, pid=proc.pid, unit=unit)
        if progress is not None:
            try:
                progress("preparing_shaders", 0, 0)
            except Exception:  # noqa: BLE001
                pass

        def _drain():
            log_holder[0] = _tail_reader(proc.stdout, progress)

        reader = threading.Thread(target=_drain, daemon=True)
        reader.start()

        timeout_s = max(0.5, float(getattr(sup.args, "prepare_timeout", DEFAULT_PREPARE_TIMEOUT_S)))
        deadline = started + timeout_s
        next_pressure = started + PRESSURE_SCAN_INTERVAL

        while proc.poll() is None:
            now = time.monotonic()
            with sup.lock:
                reason = job.cancel_reason
                if reason is None and cancelled is not None and cancelled():
                    job.cancel_reason = reason = "cancelled"
            if reason is None and now >= deadline:
                with sup.lock:
                    if job.cancel_reason is None:
                        job.cancel_reason = "timeout"
                    reason = job.cancel_reason
            if reason is None and initial_cache is not None and now >= next_pressure:
                next_pressure = now + PRESSURE_SCAN_INTERVAL
                try:
                    if below_reserve(shared_cache):
                        usage = cache_usage(jail.cache_dirs, initial_cache.entries)
                        if growth_over_reserve(shared_cache, usage, initial_cache, "shader cache"):
                            with sup.lock:
                                if job.cancel_reason is None:
                                    job.cancel_reason = "disk_full"
                                reason = job.cancel_reason
                except OSError:
                    pass
            if reason is not None:
                _terminate_proc(proc, unit)
                break
            wait = min(0.1, max(0.01, deadline - now))
            job.cancel_event.wait(wait)

        rc = proc.wait()
        reader.join(timeout=2.0)

        oom = False
        if unit:
            try:
                oom = sup.unit_result(unit) == "oom-kill"
            except (OSError, subprocess.SubprocessError):
                oom = False
            try:
                subprocess.run(["systemctl", "--user", "stop", unit + ".scope"],
                               capture_output=True, timeout=3.0)
            except (OSError, subprocess.SubprocessError):
                pass
        elif oom_kills_fn is not None:
            oom = oom_kills_fn(ours) > oom_base

        mounted_dirs = list(jail.cache_dirs)
        labels = {p: _cache_label(jail, p) for p in mounted_dirs}
        jail.release()
        jail = None

        evictions = []
        for path in mounted_dirs:
            try:
                excess = cache_over(path, cartjail.CACHE_DIR_CAP, label=labels[path])
            except OSError as exc:
                sup.events.write("cache_scan_failed", cart=gid, game=gid, error=str(exc))
                continue
            if excess:
                evictions.append((path, excess))

        cache_evicted = False
        if evictions:
            with sup.lock:
                # Never evict a cache that another launch of this game already mounted.
                in_use = sup.game is not None and sup.game is not game and sup.game.game_id == gid
                if not in_use:
                    for path, excess in evictions:
                        cache_evicted = True
                        try:
                            sup.library.clear_cache(path)
                            sup.events.write("cache_cleared", cart=gid, game=gid, detail=excess)
                        except OSError as exc:
                            sup.events.write("cache_clear_failed", cart=gid, game=gid, error=str(exc))

        duration_s = time.monotonic() - started
        with sup.lock:
            cancel_reason = job.cancel_reason

        if cancel_reason == "skipped":
            status, final_reason = "skipped", "skipped"
        elif cancel_reason in ("preempted", "cancelled", "shutdown", "disk_full"):
            status, final_reason = "deferred", cancel_reason
        elif cancel_reason == "timeout":
            status, final_reason = "failed", "timeout"
        elif oom:
            status, final_reason = "failed", "oom"
        elif cache_evicted:
            status, final_reason = "failed", "cache_too_large"
        elif rc == 0:
            status, final_reason = "ready", None
        else:
            sig, code = cartjail.exit_reason(rc)
            status = "failed"
            final_reason = f"signal_{sig}" if sig else f"exit_{code}"

        _safe_write_stamp(sup, gid, shared_cache, asset_id=asset_id, mesa_id=mesa_id,
                          web_runtime_id=web_runtime_id, status=status,
                          duration_s=duration_s, reason=final_reason)

        event_name = {
            "ready": "prepare_done",
            "skipped": "prepare_skipped",
            "deferred": "prepare_deferred",
        }.get(status, "prepare_failed")
        sup.events.write(event_name, game=gid, trigger=trigger,
                         duration_s=round(duration_s, 3), reason=final_reason)
        return {
            "status": status,
            "ran": True,
            "duration_s": round(duration_s, 3),
            "reason": final_reason,
            "log": log_holder[0],
        }
    finally:
        if proc is not None and proc.poll() is None:
            _terminate_proc(proc, unit)
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                pass
        if jail is not None:
            jail.release()
        if job is not None:
            with sup.lock:
                if sup.preparing is job:
                    sup.preparing = None
            job.done.set()
        if publication is not None:
            publication.close()
        if directory_fd is not None:
            os.close(directory_fd)
        if opened_store and trigger != "install":
            store.close()
