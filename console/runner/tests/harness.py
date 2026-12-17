"""Exercise the runner jail in a separate process for integration tests."""

import argparse
import os
import resource
import select
import shutil
import signal
import subprocess
import sys
import tempfile

from runner import jail, manifest


def kill_jail(proc, j):
    """Kill this launch's namespace init and private process group.

    Killing only the outer bwrap process can leave its namespace init
    behind.
    The process group belongs to this launch because Popen creates a new
    session. The namespace init also takes descendants that changed groups.
    """
    child = j.child_pid
    if child is None:
        child = j.read_info(timeout=0.1)
    if child is not None:
        try:
            os.kill(child, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def main(argv=None):
    p = argparse.ArgumentParser(description="Run a game directory in the jail.")
    p.add_argument("game", help="the game directory")
    p.add_argument("--save-dir", help="the game's saves (default: a temporary directory)")
    p.add_argument("--cache-dir", help="the game's shader cache, kept between runs (default: none, Mesa's "
                                       "cache is in the jail's /tmp)")
    p.add_argument("--require-map", action="store_true",
                   help="require the proxy to have observed a mapped game surface before exit")
    p.add_argument("--fullscreen", action="store_true")
    p.add_argument("--print", action="store_true", help="print the bwrap command and exit")
    a = p.parse_args(argv)

    tmp = tempfile.mkdtemp(prefix="couchmix-run-")
    j = proc = None
    handlers = {}
    try:
        root = a.game
        man = manifest.load_tree(root)
        save = a.save_dir or os.path.join(tmp, "save")
        os.makedirs(save, exist_ok=True)
        if a.cache_dir:
            os.makedirs(a.cache_dir, exist_ok=True)
        options = {}
        if man.multi_profile:
            from supervisor.sessions import Session
            player = {"id": "default", "name": "Player 1", "avatar": 0}
            session = Session(None, {}, [player], "default", man.players)
            options.update(player_saves={"default": save}, shared_save_dir=os.path.join(tmp, "shared"),
                           session=session.snapshot(),
                           environ={**os.environ, "XDG_RUNTIME_DIR": os.getenv("XDG_RUNTIME_DIR") or tmp})
        j = jail.Jail(root, save, man,
                      fullscreen=a.fullscreen, cache_dir=a.cache_dir,
                      data_dir=os.path.join(tmp, "data"), **options)
        args, fds = j.build()
        if a.print:
            print(" ".join(args))
            return 0

        def relay(_signum, _frame):
            try:
                game_pid = j.game_pid(timeout=0.5)
                if game_pid:
                    os.kill(game_pid, signal.SIGTERM)
                else:
                    kill_jail(proc, j)
            except ProcessLookupError:
                pass

        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, pass_fds=fds, start_new_session=True)
        j.close()
        for s in (signal.SIGTERM, signal.SIGINT):
            handlers[s] = signal.signal(s, relay)
        j.start_network()
        while True:
            try:
                rc = proc.wait()
                break
            except InterruptedError:
                continue
        if a.require_map and rc == 0:
            if j.proxy is None:
                raise RuntimeError("no Wayland proxy for the game")
            with j.proxy.take_notification() as notify:
                if not select.select([notify], [], [], 2)[0] or notify.read(2) != b"M\n":
                    raise RuntimeError("the Wayland proxy did not observe a mapped game surface")
    except (manifest.Refused, OSError, RuntimeError) as error:
        reason = getattr(error, "reason", "jail_failed" if j is not None else "bad_tree")
        print(f"couchmix-run: refused {reason}: {getattr(error, 'detail', error)}", file=sys.stderr)
        return 64
    finally:
        try:
            if proc is not None:
                kill_jail(proc, j)
                proc.wait()
        finally:
            if j is not None:
                j.release()
            for signum, previous in handlers.items():
                signal.signal(signum, previous)
            shutil.rmtree(tmp, ignore_errors=True)
    return exit_like(rc)


def exit_like(rc):
    """End the way the game did: with its exit code, or killed by its signal,
    so whatever ran couchmix-run (a shell, a test, a tool) sees a crash or a
    kill as the game's own."""
    sig, code = jail.exit_reason(rc)
    if sig:
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        if sig not in (signal.SIGKILL, signal.SIGSTOP):  # can't be caught, so no handler to undo
            signal.signal(sig, signal.SIG_DFL)
        os.kill(os.getpid(), sig)
        return 128 + sig
    return code


if __name__ == "__main__":
    sys.exit(main())
