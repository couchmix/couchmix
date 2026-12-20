---
title: Pair your console
description: Pair your computer and console on the same network. Use couchmix pair --development to playtest over SSH without granting full shell access.
---

Pair once per computer and console. This lets the [development kit](/docs/start/install/)
send games over SSH. If you set up pairing when you flashed the console, you
can go straight to [your first game](/docs/start/first-game/).

## Find the console

Connect both devices to the same home network. Wi-Fi and Ethernet both work.
On the console, open **Settings → About → Developer mode**. If it's off, choose
**Turn on**. Leave the launcher open while you pair.

On your computer, run this command.

```sh
couchmix find
```

Look for your console's name and ID. If you see several consoles, compare the
ID with **Console ID** under **Settings → About**.

## Game development only

Use this option to playtest with parental controls active. Anyone using
the approved laptop can run games on every profile and read shared Local
Dev logs and performance data. The console limits this key to its game
development agent. It grants no shell access.

```sh
couchmix pair --development
```

1. On the TV, look for **Approve this laptop for game development**.
   Check that the laptop name and key fingerprint match your terminal.
2. Type the six digits from the TV into your terminal. If the codes
   differ or you didn't start this request, choose **Don’t allow**.
3. When the terminal says the codes match, review the warning and choose
   **Approve**. Enter the parent PIN on the TV if prompted.

The kit creates a dedicated key. If the console is already paired, include
its ID, for example `couchmix pair --development --console 012345abcdef`.
That selects development access in the kit. Any existing full access
remains valid until [revoked on the console](#remove-a-pairing).

Run `couchmix dev` from a game folder to [start a playtest](/docs/develop/playtest/).
You can try other projects or rebuild without another approval. If the
console cannot confirm game development access, update the console and
try the same command again.

## Full console access

Reserve this option for trusted administrators. The shell can read
profile credentials, including itch.io tokens. Pairing when flashing
or preparing a card also gives the computer full access.

```sh
couchmix pair
```

1. Look for **Allow this computer?** on the TV. Check the computer name.
2. Type the six digits from the TV into your terminal and press Enter.
3. Wait for **Codes match** in the terminal. Then select **Allow** on the TV.
4. If parental controls are enabled, enter the parent PIN on the TV.
   This applies even while restrictions are temporarily lifted.

If the codes differ or you didn't start the request, choose **Don't allow**.
If the prompt expires, run `couchmix pair` again. Once paired, run
`couchmix dev` in your game folder.

## If the console doesn't appear

Open **Settings → About** on the console and look for **Address**. If it
says **Not connected**, connect to your network first. Guest Wi-Fi can
prevent devices from reaching each other.

Try the address directly, replacing the example with the one on your TV.

```sh
couchmix find --host 192.168.1.42
couchmix pair --console 192.168.1.42
```

For game development only, keep `--development` when you add `--console`.
If a game is running, press **Home** so you can see the pairing request.

## Switch consoles

Use the ID from `couchmix find` in place of `012345abcdef`. To pair a
second console and use it for one session, run these commands.

```sh
couchmix pair --console 012345abcdef
couchmix dev --console 012345abcdef
```

Run `couchmix use 012345abcdef` to make it the default. If you run that
command inside a project, it also updates the project's
[console setting](/docs/reference/config/#console).

## Remove a pairing

Run `couchmix forget 012345abcdef` to remove the saved pairing from this
computer. The console still has the computer's key.

On the TV, open **Settings → System → Game development** and choose
**Game development laptops**.
Select the laptop, choose **Revoke access**, then **Confirm revocation**.
Its connections and playtests end. Projects, saves and other laptops'
approvals stay in place. Review computers with full console access separately.
Revoking full console access disconnects all SSH sessions, including active
playtest watches. On laptops that still have access, run `couchmix dev`
again to restart the watch.
