---
title: .NET
description: Publish a self-contained .NET game for linux-arm64 or linux-x64. Include the runtime and content files and match the executable name in couchmix.json.
---

Run this command in the folder with your game's `.csproj` file.

```sh
couchmix init --template dotnet
```

If the folder has several projects, the kit looks for one with `OutputType`
set to `Exe` or `WinExe`. Check the project name in the generated release
workflow before building.

## Choose the launch program

For `StarHop.csproj`, the Linux executable normally has the name `StarHop`. If
the project sets `AssemblyName`, use that name instead. Match capitalization
exactly in [couchmix.json](/docs/reference/manifest/).

```json
{
  "games": {
    "star-hop": {
      "title": "Star Hop",
      "exec": ["bin/StarHop"]
    }
  }
}
```

The console starts the Linux executable directly. A self-contained publish
includes the .NET runtime with your game.

## Publish to a local folder

Use a separate folder for each build so the libraries for one processor stay
out of the other build.

### ARM console

```sh
dotnet publish StarHop.csproj -c Release -r linux-arm64 --self-contained true -o dist/arm64/bin
couchmix pack --dir dist/arm64 --arch arm64 --no-build
```

### Intel or AMD PC

```sh
dotnet publish StarHop.csproj -c Release -r linux-x64 --self-contained true -o dist/amd64/bin
couchmix pack --dir dist/amd64 --arch amd64 --no-build
```

The .NET runtime name for an AMD64 console is `linux-x64`. Both builds put the
executable under `bin/`, so the same manifest works for each.

## Check the game content

[Run the archive on your console](/docs/build/existing/#test-an-exported-folder)
and load a level that uses textures and sound. If files are missing, check the
publish folder. The game starts in the root of the archive, one level above
`bin/`. Use `AppContext.BaseDirectory` to find files you ship beside the
executable.

The generated [GitHub workflow](/docs/publish/workflows/) builds each target
in a clean job and publishes to `dist/bin/`. If you have several target
frameworks, select the one you tested with `-f` in both your local command and
the workflow.
