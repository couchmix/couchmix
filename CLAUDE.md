# Couchmix

Couchmix runs native Linux games on Raspberry Pi 5, ROCK 5C, Orange Pi
5B and x86_64 PCs. RoomGlass discovers public GitHub games and selects a
release asset for the console's architecture. The development kit syncs unpacked game folders over SSH to Local
Dev. The supervisor, library, runner and device services live beside the
launcher in this repository. See the
[game manifest](sites/developer.couchmix.gg/src/content/docs/reference/manifest.md)
and [board image instructions](image/README.md).

## Claim the Pi before you use it

Other sessions use the Pi (`couchmix@couchmix.local`) too. Before you deploy
to it or run tests on it (the soak, the hardware checks, anything that
drives the console), claim it, and release it when you're done:

```sh
console/setup/claim.sh couchmix@couchmix.local "<who>" "<what>" <minutes>   # take it, or renew yours
console/setup/claim.sh couchmix@couchmix.local release "<who>"
console/setup/claim.sh couchmix@couchmix.local                              # who holds it
```

`<who>` names you alone: your branch or worktree plus your task (say
`repo-overview-648ee9/threads-check`), since other agents may work in the
same worktree. Two agents under one name don't wait for each other, the
second one's claim replaces the first's, and either one's release ends
it. `<what>` says what you'll run. Claim only as long as you need; take it
again under the same `<who>` to extend it. If someone else holds it,
`claim.sh` says who and what and waits; `--no-wait` gives up instead
(exit 75), which suits a command with a timeout. Don't release
(`--force`) or work around anyone else's claim: wait, or ask the user.

The deploy scripts (`console/setup/deploy.sh`, `launcher/deploy.sh`,
`system/deploy.sh`) and, on the Pi, `bench/soak.py` wait for someone else's claim too. Give them your `<who>` so your own claim doesn't
stop them: `console/setup/deploy.sh --who "<who>" couchmix@couchmix.local`, and
`--who "<who>"` on the soak command line.
Put it on the command line of anything you start with `systemd-run`: the
unit doesn't see your shell's `COUCHMIX_WHO`, and without a name it waits
for your own claim to run out. `system/pi/check_restart.py` drives the
console without looking at the claim: hold yours while you run it.
