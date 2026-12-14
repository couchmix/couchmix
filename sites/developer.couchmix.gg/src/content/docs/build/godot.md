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
