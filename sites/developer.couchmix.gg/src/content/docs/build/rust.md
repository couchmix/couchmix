---
title: Rust
description: Use couchmix init --template rust to set up a Cargo project. Package the Linux binary with its assets and use 16 KiB alignment for ARM64 builds.
---

Start in the folder containing your game’s `Cargo.toml`.

```sh
couchmix init --template rust
```

The kit uses the first `[[bin]]` name in `Cargo.toml`, or the package name if
you haven't declared a binary. For a binary named `star-hop`, check that
[couchmix.json](/docs/reference/manifest/) starts the game with
`"exec": ["bin/star-hop"]`.

## Try a local build

These commands build on an x86_64 Linux computer for an AMD64 console. Replace
`star-hop` with the name of your binary. Add `/target` to `.gitignore` so the
kit skips Cargo's intermediate files. Keep `bin/star-hop` visible to Git.

```sh
cargo build --release --bin star-hop
install -D -m 755 target/release/star-hop bin/star-hop
couchmix check --arch amd64
```

For [playtesting](/docs/develop/playtest/) on that same type of console, put
the build and copy steps in [couchmix-dev.json](/docs/reference/config/).

```json
{
  "build": "cargo build --release --bin star-hop && install -D -m 755 target/release/star-hop bin/star-hop",
  "watch": ["src/**/*", "assets/**/*", "Cargo.toml", "Cargo.lock"]
}
```

Run `couchmix dev` and edit a file under `src/`. The kit rebuilds the program,
sends the changed files to the console and restarts the game.

## Build for ARM64

On an ARM64 Linux machine, set the linker flag for the Pi's 16 KiB pages
before building.

```sh
RUSTFLAGS="-C link-arg=-Wl,-z,max-page-size=16384" cargo build --release --bin star-hop
install -D -m 755 target/release/star-hop bin/star-hop
couchmix pack --arch arm64 --no-build
```

If you build on a different processor, configure Cargo's target and linker
first. The kit's `--arch` option checks the output and sets `COUCHMIX_ARCH`
for your build command. Cargo needs its own target setting to cross-compile.

## Check the release workflow

The generated [GitHub workflow](/docs/publish/workflows/) runs Cargo on
separate ARM64 and AMD64 Linux runners in the Couchmix SDK. It uses `--locked`
when `Cargo.lock` was present during `init`. Commit that file with your
changes.

The workflow copies the binary to `dist/bin/` and any `assets/` folder to
`dist/assets/`. For a workspace, check the path to `target/release/` and
select the right package or binary in the build step. Add any other game data
or [libraries the console doesn't provide](/docs/reference/runtime/) before
the packaging step.
