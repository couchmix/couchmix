#!/usr/bin/env python3
"""Developer mode on the image itself: image/test-firstboot.sh
runs this once the image's root filesystem has booted twice in its
container, with nothing of the repo's code in the console but what the
image has. Standard library only; it drives Docker.

  devmode_boot.py --container C --network NET --image TAG --keys VOLUME --repo REPO [--card-dir DIR]

The card directory defaults to /boot/couchmix-card on A/B consoles.

Checked, in order:
  - on by default from the image's first boot, without system access (no
    sudo); then off, through the helper's own unit;
  - the card, as couchmix prepare-card writes it: a public key in
    couchmix-dev.pub, an empty couchmix-system-dev, a pairing secret in
    couchmix-dev.secret and a Wi-Fi network in couchmix-wifi.json on the
    boot partition, and a boot, turn developer mode on with that key and
    system access (the files renamed .used): SSH for keys only, the key
    in, sudo without a password, from "the computer" (another container
    on the network) too; the secret the user's, the Wi-Fi network
    NetworkManager's (a keyfile), neither left on the card;
  - pairing: couchmix-system (the image's, its user unit, as the console's
    user) advertises _couchmix._tcp through the image's avahi, couchmix
    find on "the computer" sees it, and couchmix pair puts a prompt
    and a code on the TV: a wrong code refused by the CLI, the right
    one pins the console's host key, and the key goes in only with Allow
    (as the launcher asks for it); ssh in with it, against the pin;
  - system access's extras: the reboot fallback in dry run, the user in
    systemd-journal and reading the journal;
  - run all three developer deploys over SSH and rsync;
  - off, from couchmix-system: no SSH, no keys, no card secret, no sudo
    rule, no extras, and still none after another boot.

The keys are made in the VOLUME, in Docker, for the run.
"""

import argparse
import base64
import hashlib
import json
import shlex
import subprocess
import sys
import time

USER = "couchmix"
HOME = f"/home/{USER}"
UID = 1000
RUN = f"/run/user/{UID}"
SSH_OPTS = "-o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=5"

fails = []


def sh(*args, check=True, timeout=900, input=None):
    r = subprocess.run(list(args), capture_output=True, text=True, timeout=timeout, input=input)
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(args[:5])}... exited {r.returncode}: {(r.stderr or r.stdout)[-800:]}")
    return r


class Console:
    def __init__(self, a):
        self.c, self.net, self.tag, self.keys, self.repo = a.container, a.network, a.image, a.keys, a.repo
        self.card_dir = a.card_dir.rstrip("/")

    def x(self, cmd, check=False, timeout=900):
        """A shell command in the console, as root."""
        return sh("docker", "exec", self.c, "sh", "-c", cmd, check=check, timeout=timeout)

    def user(self, cmd, check=False):
        """As the console's user, with its user manager's runtime directory."""
        return self.x(f"runuser -u {USER} -- env XDG_RUNTIME_DIR={RUN} sh -c {shlex.quote(cmd)}", check=check)

    def out(self, cmd):
        return self.x(cmd).stdout.strip()

    def mac(self, cmd, check=False, timeout=180):
        """A shell command on "the computer": another container on the network,
        from the same image, with the repo's couchmix-dev and the keys."""
        return sh("docker", "run", "--rm", "--network", self.net,
                  "-v", f"{self.repo}:/repo:ro", "-v", f"{self.keys}:/keys", self.tag,
                  "/bin/bash", "-c", cmd, check=check, timeout=timeout)

    def ask(self, msg):
        """One command to couchmix-system over its socket: the reply."""
        r = self.user(f"PYTHONPATH={HOME}/couchmix-system python3 -m couchmix_system "
                      f"--send {shlex.quote(json.dumps(msg))}", check=True)
        return json.loads(r.stdout)

    def devmode(self, timeout=20):
        # Disabling an active developer override restarts couchmix.target.
        # Its system socket disappears between the old and new user services.
        deadline = time.monotonic() + timeout
        while True:
            try:
                return self.ask({"cmd": "devmode"})["devmode"]
            except RuntimeError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.5)

    def wait_dev(self, pred, timeout, what):
        deadline, d = time.monotonic() + timeout, None
        while time.monotonic() < deadline:
            d = self.devmode(timeout=deadline - time.monotonic())
            if pred(d):
                return d
            time.sleep(1)
        raise RuntimeError(f"waited {timeout} s for {what}; last: {json.dumps(d)[:600]}")

    def can_sudo(self):
        return self.user("sudo -n true").returncode == 0

    def ip(self):
        return self.out("hostname -I").split()[0]

    def booted(self):
        for _ in range(240):
            if self.x("test -S /run/systemd/private").returncode == 0:
                break
            time.sleep(0.5)
        return self.out("timeout 300 systemctl is-system-running --wait")

    def restart(self):
        sh("docker", "restart", "-t", "20", self.c)
        state = self.booted()
        for _ in range(120):
            if self.x(f"test -S {RUN}/bus").returncode == 0:
                break
            time.sleep(0.5)
        return state


def check(name, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f": {detail}" if detail and not ok else ""), flush=True)
    if not ok:
        fails.append(name)
    return ok


def fingerprint(pub):
    blob = base64.b64decode(pub.split()[1])
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")


def last_json(text):
    for line in reversed((text or "").strip().splitlines()):
        try:
            return json.loads(line)
        except ValueError:
            continue
    return {}


CD = "env XDG_CONFIG_HOME=/keys/state python3 /repo/dev/couchmix-dev"


def pair_on_tv(con, key):
    """couchmix pair from "the computer", and the code on the TV, as
    the person would read it there. (pair's reply, the TV's prompt)."""
    r = con.mac(f"{CD} pair --json --key /keys/{key}.pub")
    out = last_json(r.stdout)
    pending = None
    if out.get("status") == "waiting_for_code":
        pending = con.wait_dev(lambda d: (d["pair"] or {}).get("pending"), 30, "a prompt on the TV")["pair"]["pending"]
    return out, pending, r


def code_then_tv(con, code, accept=True):
    """pair --code, left running while it waits for the TV; then Allow
    (accept) or Don't allow, as the launcher asks for it."""
    p = subprocess.Popen(["docker", "run", "--rm", "--network", con.net,
                          "-v", f"{con.repo}:/repo:ro", "-v", f"{con.keys}:/keys", con.tag, "/bin/bash", "-c",
                          f"{CD} pair --json --code {code}"],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        time.sleep(5)
        con.ask({"cmd": "devmode_pair", "accept": accept})
    finally:
        out, err = p.communicate(timeout=180)
    return subprocess.CompletedProcess(p.args, p.returncode, out, err)


def ssh_works(con, key, cmd="true"):
    r = con.mac(f"install -m 600 /keys/{key} /tmp/k && ssh {SSH_OPTS} -i /tmp/k {USER}@{con.ip()} {cmd}")
    return r


def run(con):
    sh("docker", "run", "--rm", "-v", f"{con.keys}:/keys",  con.tag, "/bin/sh", "-c",
       "rm -rf /keys/boot /keys/boot.pub /keys/mac /keys/mac.pub /keys/state && "
       "ssh-keygen -q -t ed25519 -N '' -C boot@test -f /keys/boot && "
       "ssh-keygen -q -t ed25519 -N '' -C mac@test -f /keys/mac && chmod 644 /keys/*.pub")
    boot_pub = con.mac("cat /keys/boot.pub", check=True).stdout.strip()
    mac_pub = con.mac("cat /keys/mac.pub", check=True).stdout.strip()

    print("== on by default, from the first boot; then off", flush=True)
    st = json.loads(con.out("python3 /usr/local/libexec/couchmix-devmode status") or "{}")
    check("on by default: how=default, no system access, no extras", st.get("on") and st.get("how") == "default"
          and st.get("system") is False and (st.get("extras") or {}).get("state") == "none", json.dumps(st))
    check("on by default: SSH running, no sudo", not con.can_sudo() and con.out("systemctl is-active ssh") == "active")
    r = con.x("systemctl start couchmix-devmode@off.service")
    check("off, through the helper's unit", r.returncode == 0, r.stderr)

    print("== developer mode and system access from the card's boot partition (a third boot)", flush=True)
    check("off before: no sudo, SSH not running", not con.can_sudo() and con.out("systemctl is-active ssh") != "active")
    secret = "5e" * 32
    wifi = json.dumps({"ssid": "Couchmix test", "psk": "not a real one", "hidden": False})
    sh("docker", "exec", "-i", con.c, "sh", "-c",
       f"mkdir -p {con.card_dir} && cat > {con.card_dir}/couchmix-dev.pub && : > {con.card_dir}/couchmix-system-dev"
       f" && echo {secret} > {con.card_dir}/couchmix-dev.secret && echo {shlex.quote(wifi)} > {con.card_dir}/couchmix-wifi.json",
       input=boot_pub + "\n")
    print(f"booted: {con.restart()}", flush=True)
    for _ in range(60):
        if con.out("systemctl is-active ssh") == "active":
            break
        time.sleep(0.5)
    check("couchmix-devmode-boot ran and succeeded",
          con.out("systemctl show -P Result couchmix-devmode-boot.service") == "success",
          con.out("journalctl -b -u couchmix-devmode-boot -o cat --no-pager | tail -5"))
    check("the key file and couchmix-system-dev renamed .used",
          con.x(f"test -f {con.card_dir}/couchmix-dev.pub.used && test ! -e {con.card_dir}/couchmix-dev.pub && "
                f"test -f {con.card_dir}/couchmix-system-dev.used && test ! -e {con.card_dir}/couchmix-system-dev"
                ).returncode == 0, con.out(f"ls {con.card_dir}"))
    st = json.loads(con.out("python3 /usr/local/libexec/couchmix-devmode status") or "{}")
    check("on, how=boot, with system access from the card", st.get("on") and st.get("how") == "boot"
          and st.get("system") is True and st.get("system_how") == "card", json.dumps(st))
    check("the secret the user's, 0600, and gone from the card",
          con.out(f"stat -c '%U %a' {HOME}/.config/couchmix/dev-card-secret") == f"{USER} 600"
          and con.out(f"cat {HOME}/.config/couchmix/dev-card-secret") == secret
          and con.x(f"ls {con.card_dir}/couchmix-dev.secret*").returncode != 0, con.out(f"ls {con.card_dir}"))
    conns = con.out("ls /etc/NetworkManager/system-connections")
    keyfile = f"/etc/NetworkManager/system-connections/{conns}"
    check("the Wi-Fi network a NetworkManager keyfile, root's and 0600, and gone from the card",
          conns.startswith("couchmix-card-") and con.out(f"stat -c '%U %a' {shlex.quote(keyfile)}") == "root 600"
          and "psk=not\\sa\\sreal\\sone" in con.out(f"cat {shlex.quote(keyfile)}")
          and con.x(f"ls {con.card_dir}/couchmix-wifi.json*").returncode != 0, conns)
    check("SSH running and enabled", con.out("systemctl is-active ssh") == "active"
          and con.out("systemctl is-enabled ssh") == "enabled")
    conf = con.out(f"sshd -T -C user={USER},host=x,addr=10.0.0.1").lower()
    check("sshd: keys only, the console's user only", all(w in conf for w in (
        "passwordauthentication no", "kbdinteractiveauthentication no", "authenticationmethods publickey",
        f"allowusers {USER}", "permitrootlogin no")), conf[:300])
    check("authorized_keys holds that key only", con.out(f"cat {HOME}/.ssh/authorized_keys") == boot_pub)
    check("sudo without a password", con.can_sudo())
    r = ssh_works(con, "boot", "sudo -n id -u")
    check("ssh in from the computer with the boot key, and sudo", r.returncode == 0 and r.stdout.strip() == "0",
          r.stdout + r.stderr)
    r = con.mac(f"ssh {SSH_OPTS} -o PubkeyAuthentication=no -o PreferredAuthentications=password,keyboard-interactive "
                f"{USER}@{con.ip()} true")
    check("no password offered", r.returncode != 0 and "permission denied (publickey)" in r.stderr.lower(), r.stderr)
    r = con.mac(f"install -m 600 /keys/boot /tmp/k && ssh {SSH_OPTS} -i /tmp/k root@{con.ip()} true")
    check("not root", r.returncode != 0, r.stderr)

    print("== pairing a computer, through couchmix-system", flush=True)
    r = con.user("systemctl --user start couchmix-supervisor.service couchmix-system.service")
    check("couchmix-system's user unit started", r.returncode == 0, r.stderr)
    for _ in range(60):
        if con.user(f"test -S {RUN}/couchmix-system.sock").returncode == 0:
            break
        time.sleep(0.5)
    d = con.devmode()
    check("couchmix-system: on, from the boot key", d["available"] and d["on"] and d["how"] == "boot"
          and d["locked"] is None and d["ssh"] == "active", json.dumps(d))
    con.wait_dev(lambda d: (d["pair"] or {}).get("listening"), 15, "pairing listening")
    identity_file = ("/data/system/console-id" if con.x("grep -Fxq LAYOUT=ab /etc/couchmix-release").returncode == 0
                     else "/etc/machine-id")
    seed = con.out(f"cat {identity_file}")
    cid = hashlib.sha256(b"couchmix-console-id\n" + seed.encode()).hexdigest()[:12]
    check("the console advertises its installed identity", bool(seed) and con.ask({"cmd": "status"})["identity"]["id"] == cid)
    time.sleep(2)  # avahi has the record out
    r = con.mac(f"{CD} find --json")
    mine = [c for c in last_json(r.stdout).get("consoles", []) if c.get("id") == cid]
    check("find: the console over mDNS (the image's avahi), to pair", len(mine) == 1 and mine[0]["state"] == "dev"
          and mine[0]["next"] == "pair", r.stdout + r.stderr)
    out, pending, r = pair_on_tv(con, "mac")
    check("pair: the TV shows the key sent", (pending or {}).get("fingerprint") == fingerprint(mac_pub),
          json.dumps(out) + r.stderr)
    code = (pending or {}).get("code") or "000000"
    wrong = f"{(int(code) + 1) % 1000000:06d}"
    r = con.mac(f"{CD} pair --json --code {wrong}")
    check("pair: a wrong code refused", r.returncode == 1 and last_json(r.stdout).get("status") == "code_mismatch",
          r.stdout + r.stderr)
    con.ask({"cmd": "devmode_pair", "accept": False})
    time.sleep(1.1)
    out, pending, r = pair_on_tv(con, "mac")
    r = code_then_tv(con, (pending or {}).get("code") or "000000")
    check("pair: the right code and Allow", r.returncode == 0 and last_json(r.stdout).get("status") == "paired",
          r.stdout + r.stderr)
    keys = con.out(f"cat {HOME}/.ssh/authorized_keys").splitlines()
    check("authorized_keys: the boot key and the paired one", keys == [boot_pub, mac_pub], "\n".join(keys))
    host = con.out("cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub")
    r = con.mac(f"install -m 600 /keys/mac /tmp/k && ssh -o BatchMode=yes -o HostKeyAlias=couchmix-{cid} "
                "-o UserKnownHostsFile=/keys/state/couchmix-dev/known_hosts -o StrictHostKeyChecking=yes "
                f"-o ConnectTimeout=5 -i /tmp/k {USER}@{con.ip()} sudo -n id -u")
    check("ssh in with the paired key against the pinned host key, and sudo",
          r.returncode == 0 and r.stdout.strip() == "0", r.stdout + r.stderr)
    check("the pin is the console's host key", f"couchmix-{cid} {host}" in con.mac(
        "cat /keys/state/couchmix-dev/known_hosts").stdout)

    print("== system access's extras", flush=True)
    d = con.devmode()
    check("extras installed", d["extras"] == "installed", d.get("extras_error") or "")
    check("the reboot fallback in dry run", con.x(f"test -f {HOME}/.config/couchmix/reboot-dry-run").returncode == 0)
    check("the user in systemd-journal", "systemd-journal" in con.out(f"id -nG {USER}").split())
    r = ssh_works(con, "mac", "journalctl -b -n 1 --no-pager -q")
    check("the user reads the journal", r.returncode == 0
          and "insufficient permissions" not in r.stderr, r.stderr)

    print("== deploy with developer system access", flush=True)
    # The stand-in computer has the packaged application and its recorded
    # revision. Supply that revision in place of a Git checkout on the host.
    r = con.mac(f"""set -eu
install -d -m 700 /root/.ssh
install -m 600 /keys/mac /root/.ssh/id_ed25519
cat >/root/.ssh/config <<CONF
Host deploy-console
    HostName {con.ip()}
    HostKeyAlias couchmix-{cid}
    UserKnownHostsFile /keys/state/couchmix-dev/known_hosts
    StrictHostKeyChecking yes
    BatchMode yes
CONF
mkdir /tmp/deploy-bin
printf '%s\n' '#!/bin/sh' 'cat /opt/couchmix/console/REVISION' >/tmp/deploy-bin/git
chmod +x /tmp/deploy-bin/git
export PATH=/tmp/deploy-bin:$PATH
cd /opt/couchmix
echo '# deploy test' >> console/setup/udev/71-couchmix-pads.rules
for script in launcher/deploy.sh system/deploy.sh console/setup/deploy.sh; do
    "$script" --no-wait {USER}@deploy-console
done""", timeout=1800)
    for _ in range(60):  # the console refresh restarted couchmix-system
        if con.user(f"test -S {RUN}/couchmix-system.sock").returncode == 0 and con.user(
                f"PYTHONPATH={HOME}/couchmix-system python3 -m couchmix_system --send "
                + shlex.quote(json.dumps({"cmd": "devmode"}))).returncode == 0:
            break
        time.sleep(1)
    tail = "\n".join((r.stdout + r.stderr).strip().splitlines()[-12:])
    check("paired developer can deploy launcher, system and console", r.returncode == 0, tail)
    check("deploy identifies the edited device rule that needs an image",
          "  console/setup/udev/71-couchmix-pads.rules" in r.stderr.splitlines(), tail)
    check("the deployed rule stays in the developer override",
          con.x("grep -Fxq '# deploy test' /opt/couchmix/console/setup/udev/71-couchmix-pads.rules && "
                "! grep -Fxq '# deploy test' /etc/udev/rules.d/71-couchmix-pads.rules").returncode == 0)
    check("the active override is a user-owned bind mount",
          con.user("mountpoint -q /opt/couchmix && test -O /data/dev-override && test -O /data/dev-override/lib").returncode == 0)
    d = con.devmode()
    check("the deploy preserved developer mode", d["on"] and d["locked"] is None, json.dumps(d))
    check("the deploy preserved system access", d["extras"] == "installed", json.dumps(d))

    print("== off, from couchmix-system", flush=True)
    r = con.ask({"cmd": "devmode", "on": False})
    check("off asked", r.get("ok"), json.dumps(r))
    d = con.wait_dev(lambda d: not d["on"] and not d["busy"], 600, "off")
    check("off: no error", d["error"] is None, json.dumps(d))
    check("off: SSH stopped and disabled", con.out("systemctl is-active ssh") != "active"
          and con.out("systemctl is-enabled ssh") == "disabled")
    check("off: nothing on port 22", not con.out("ss -Hltn 'sport = :22'"))
    r = ssh_works(con, "mac")
    check("off: ssh refused", r.returncode != 0 and "refused" in r.stderr.lower(), r.stderr)
    check("off: no keys", con.x(f"test -e {HOME}/.ssh/authorized_keys").returncode != 0)
    check("off: no card secret", con.x(f"test -e {HOME}/.config/couchmix/dev-card-secret").returncode != 0)
    check("off: no sudo", not con.can_sudo())
    check("off: no sudo rule, no sshd drop-in",
          con.out("ls /etc/sudoers.d/couchmix-dev /etc/ssh/sshd_config.d/00-couchmix-dev.conf 2>/dev/null") == "")
    dry = f"{HOME}/.config/couchmix/reboot-dry-run"
    left = [dry] if con.x(f"test -e {dry}").returncode == 0 else []
    if "systemd-journal" in con.out(f"id -nG {USER}").split():
        left.append("systemd-journal")
    check("off: no extras", not left, ", ".join(left))
    check("off: pairing closed", not (con.devmode()["pair"] or {}).get("listening")
          and not con.out("ss -Hltn 'sport = :7979'"))

    print("== off after another boot", flush=True)
    print(f"booted: {con.restart()}", flush=True)
    check("still off: SSH not running, nothing on port 22", con.out("systemctl is-active ssh") != "active"
          and not con.out("ss -Hltn 'sport = :22'"))
    check("still off: no sudo", not con.can_sudo())
    if con.x("grep -Fxq LAYOUT=ab /etc/couchmix-release").returncode == 0:
        check("developer mode remains off after slot state restoration",
              con.out("systemctl show -P Result couchmix-devmode-boot.service") == "success"
              and json.loads(con.out("/usr/local/libexec/couchmix-devmode status"))["on"] is False)
    else:
        check("couchmix-devmode-boot didn't run (no key file)",
              con.out("systemctl show -P ConditionResult couchmix-devmode-boot.service") == "no")


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    for a in ("container", "network", "image", "keys", "repo"):
        p.add_argument(f"--{a}", required=True)
    p.add_argument("--card-dir", default="/boot/couchmix-card")
    con = Console(p.parse_args())
    try:
        run(con)
    except Exception as e:  # noqa: BLE001
        check("the run", False, str(e))
        print(con.x("journalctl -u 'couchmix-devmode*' -n 40 --no-pager").stdout)
    print(f"\ndeveloper mode: {len(fails)} failed" if fails else "\ndeveloper mode: all passed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
