---
title: Godot 4
description: Create Linux export presets for arm64 and x86_64 in Godot 4. Save the presets before running couchmix init --template godot so the workflow uses their names.
---

Start in the folder that contains `project.godot`. You'll need the Linux
export templates for your version of Godot.

## Set up two Linux presets

In Godot, open **Project → Export** and add a Linux preset for each processor.
Set the architecture in each preset, even if you put the processor name in the
title.

| Preset name | Architecture | Couchmix target |
| --- | --- | --- |
| Linux ARM64 | `arm64` | `arm64` |
| Linux x86_64 | `x86_64` | `amd64` |

Save `export_presets.cfg` before you run `init`.

```sh
couchmix init --template godot
```

The kit reads the first matching preset for each architecture. If you already
have presets named **Pi build** and **PC build**, for example, you can keep
those names. If a preset is missing, the workflow uses the default name from
the table.

## Test a local export

For a project named **Star Hop**, the kit sets `exec` to `["bin/star-hop"]`.
Check the name in your [manifest](/docs/reference/manifest/) before exporting.

With Godot on your path, run these commands from the project folder. Use your
preset's exact name.

```sh
mkdir -p dist/bin
godot --headless --path . --export-release "Linux ARM64" dist/bin/star-hop
couchmix pack --arch arm64 --dir dist --no-build
```

You can also export from the editor to the same location. Keep any separate
`.pck` file and shared libraries with the executable. To build for a PC,
export with **Linux x86_64** into a clean folder and change `--arch` to
`amd64`.

[Run the exported game](/docs/build/existing/#test-an-exported-folder) on a
paired console. If it opens with missing assets, check the export filters and
make sure the archive includes the data file.

## Check the GitHub build

Commit `export_presets.cfg` with the project. Open the generated release
workflow and compare `GODOT_VERSION`, `PRESET_ARM64` and `PRESET_AMD64` with
your editor and presets. The kit reads the version from `config/features`. For
example, if the kit found `4.4` and you use `4.4.1`, change `GODOT_VERSION` to
`4.4.1`.

The [release workflow](/docs/publish/workflows/) downloads the standard Godot
editor and export templates on each runner. If you use the .NET edition or
custom export templates, change the download and export steps to match your
local build.

## Pre-compile shaders at install time

If your Godot game pauses on its first launch while compiling shaders, check
`OS.get_environment("COUCHMIX_PREPARE_SHADERS") == "1"` at startup (official
Godot 4 release export templates disable command-line scene path overrides, so
don't pass a `.tscn` path as an argument). In prepare mode, switch to a
lightweight warmup scene that instantiates your materials, draws a few frames,
prints `COUCHMIX_PROGRESS <done>/<total>`, and calls `get_tree().quit(0)`.
Enable `application/run/flush_stdout_on_print` in Project Settings so progress
lines stream live instead of buffering until exit.

Godot 4 also writes its own shader and pipeline caches (`shader_cache/`,
including `shader_cache/EGL/` under Compatibility/GLES3, and
`vulkan/pipelines.*.cache` under Forward+/Mobile) into `user://` inside
`/save`, which is temporary during `prepare_shaders` and per-profile during
play. Wrap your exported binary with a small executable shell script
(`bin/launch.sh`) that links those two directories into
`$COUCHMIX_SHADER_CACHE_DIR` before starting the game (adjust `user_dir` to
match `application/config/name`, or `$XDG_DATA_HOME/<custom_user_dir_name>` if
`use_custom_user_dir` is enabled):

```sh
#!/bin/sh
set -eu
if [ -n "${COUCHMIX_SHADER_CACHE_DIR:-}" ]; then
  user_dir="${XDG_DATA_HOME:-$HOME/.local/share}/godot/app_userdata/Star Hop"
  mkdir -p "$user_dir" "$COUCHMIX_SHADER_CACHE_DIR/godot/shader_cache" "$COUCHMIX_SHADER_CACHE_DIR/godot/vulkan"
  for d in shader_cache vulkan; do
    target="$COUCHMIX_SHADER_CACHE_DIR/godot/$d"
    link="$user_dir/$d"
    if [ "$(readlink "$link" 2>/dev/null || true)" != "$target" ]; then
      rm -rf "$link"
      ln -s "$target" "$link"
    fi
  done
fi
exec "$(dirname "$0")/star-hop" "$@"
```

Point `exec` and [`prepare_shaders`](/docs/reference/manifest/#shader-preparation)
at the wrapper in `couchmix.json` (passing `--audio-driver Dummy` in prepare
mode avoids probing unavailable audio hardware):

```json
{
  "exec": ["bin/launch.sh"],
  "prepare_shaders": ["bin/launch.sh", "--audio-driver", "Dummy"]
}
```

Test the hook on a paired console by running `couchmix prepare-shaders` twice;
the second run should finish much faster (and report Mesa shader cache hits on
Vulkan).
