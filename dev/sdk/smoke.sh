#!/bin/bash
# Build, check, pack and exercise GitHub and itch.io releases offline.
#   docker run --rm -v "$PWD":/src:ro IMAGE bash /src/dev/sdk/smoke.sh native|cross
set -euo pipefail

way="${1:?usage: smoke.sh native|cross}"
host=$(dpkg --print-architecture)
[[ "$COUCHMIX_ARCH" == "$host" ]] || { echo "Wrong SDK default: $COUCHMIX_ARCH on $host" >&2; exit 1; }
case "$way" in
  native) arch=$host; cc=gcc; cxx=g++; pc=pkg-config ;;
  cross) if [[ "$host" == amd64 ]]; then arch=arm64; triple=aarch64-linux-gnu
         else arch=amd64; triple=x86_64-linux-gnu; fi
         cc=$triple-gcc; cxx=$triple-g++; pc=$triple-pkg-config
         export CMAKE_TOOLCHAIN_FILE=/usr/local/share/couchmix/$triple.cmake ;;
  *) echo "Expected native or cross" >&2; exit 2 ;;
esac
export COUCHMIX_ARCH=$arch
case "$arch" in
  amd64) machine=x86-64; alignment=0x1000 ;;
  arm64) machine="ARM aarch64"; alignment=0x4000 ;;
esac
src="$(cd "$(dirname "$0")/../.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

say() { printf '== %s\n' "$*"; }

say "toolchain"
for tool in "$cc" "$cxx" "$pc" \
            cmake ninja make python3 git gh couchmix; do
  command -v "$tool" >/dev/null || { echo "missing $tool" >&2; exit 1; }
done
couchmix --version

say "the couchmix-1 runtime's development files"
"$pc" --exists --print-errors \
  sdl2 SDL2_image SDL2_mixer SDL2_ttf SDL2_net sdl3 sdl3-image sdl3-ttf \
  egl glesv2 glesv1_cm gl opengl glu gbm vulkan openal libpipewire-0.3 libpulse alsa \
  wayland-client wayland-egl libdecor-0 xkbcommon x11 xext xi

if [[ "$arch" == arm64 ]]; then triple=aarch64-linux-gnu; else triple=x86_64-linux-gnu; fi
wrapper=$triple-pkg-config
if [[ "$arch" == "$host" ]]; then
  local_pc=/usr/local/lib/pkgconfig
else
  local_pc=/usr/local/lib/$triple/pkgconfig
fi
mkdir -p "$work/pc" "$local_pc"
printf 'Name: probe\nDescription: SDK smoke\nVersion: 1\n' > "$work/pc/couchmix-override.pc"
PKG_CONFIG_LIBDIR="$work/pc" "$wrapper" --exists couchmix-override
cp "$work/pc/couchmix-override.pc" "$local_pc/couchmix-local.pc"
"$wrapper" --exists couchmix-local

say "the starter game ($way)"
cp -R "$src/dev/kit/starter" "$work/game"
cd "$work/game"
python3 build.py --force --with "$way"
grep -Fq "$machine" <<< "$(file bin/game)" || { file bin/game; exit 1; }
couchmix check --arch "$arch" --json
couchmix pack --no-build --arch "$arch" --json -o "$work/game-linux-$arch.tar.gz"
packed="$(tar -tzf "$work/game-linux-$arch.tar.gz")"
grep -Eqx '(\./)?bin/game' <<< "$packed" || { echo "the packed game has no bin/game:" >&2; echo "$packed" >&2; exit 1; }

say "couchmix github-action, as couchmix/release-action runs it (gh faked)"
mkdir "$work/bin"
install -m755 "$src/dev/tests/fake_release_gh.py" "$work/bin/gh"
cat > "$work/gh.json" <<'EOF'
{"repo":"couchmix/smoke-windows","private":false,"topics":["couchmix-game"],"remote_tags":["v0.1.0-beta.1"],"pushed":true,"releases":[]}
EOF
cd "$work/game"
# A Docker action keeps an input's hyphens in its variable's name.
env PATH="$work/bin:$PATH" FAKE_GH_LOG="$work/gh.log" FAKE_GH_STATE="$work/gh.json" GITHUB_ACTIONS=true \
  GITHUB_REPOSITORY=couchmix/smoke-windows GITHUB_REF_TYPE=tag GITHUB_REF_NAME=v0.1.0-beta.1 \
  GITHUB_OUTPUT="$work/outputs" INPUT_DIR=. INPUT_ARCH="$arch" INPUT_TAG= INPUT_GAME=game INPUT_PRERELEASE=auto \
  'INPUT_GENERATE-NOTES=true' INPUT_TOKEN=token \
  couchmix github-action
for line in tag=v0.1.0-beta.1 prerelease=true "asset=game-linux-$arch.tar.gz"; do
  grep -qx "$line" "$work/outputs" || { echo "no $line in the outputs:" >&2; cat "$work/outputs" >&2; exit 1; }
done
python3 - "$work/gh.json" "$arch" <<'PYTHON'
import json, sys
with open(sys.argv[1]) as stream:
    release, = json.load(stream)["releases"]
assert not release["draft"] and release["prerelease"]
asset, = release["assets"]
assert asset["name"] == f"game-linux-{sys.argv[2]}.tar.gz" and asset["state"] == "uploaded"
PYTHON

say "itch.io starter export and verified release matrix ($way)"
# Supply the result of setup so the SDK test never contacts a creator page.
python3 - "$arch" "$way" <<'PYTHON'
import json, sys
from pathlib import Path
arch, way = sys.argv[1:]
path = Path("couchmix-dev.json")
settings = json.loads(path.read_bytes())
settings["build"] = f"python3 build.py --force --with {way}"
settings["publish"] = {"game": {"target": "itch:alice/game", "game_id": 123456, "mode": "actions",
                                "targets": [arch], "exports": {"full": "dist/{arch}/full"}}}
path.write_text(json.dumps(settings))
PYTHON
couchmix publish-target --game game
couchmix release --game game v1.0.0 --upload --dry-run --json > "$work/plan.json"
(
  export GITHUB_REF_NAME=game/v1.0.0 GITHUB_REF_TYPE=tag GITHUB_EVENT_NAME=push GITHUB_REF_PROTECTED=true
  flags=(--game game --target alice/game --game-id 123456 --targets "$arch" --stage "$work/stage")
  couchmix itch-ci package "${flags[@]}" --arch "$arch"
  GITHUB_OUTPUT="$work/matrix" couchmix itch-ci verify "${flags[@]}"
  grep -Eqx 'digest=[0-9a-f]{64}' "$work/matrix"
  # Run the packaged publisher away from the game checkout. Replace only
  # the public metadata read and the external Butler process.
  cd "$work"
  install -m755 "$src/dev/tests/fake_butler.py" "$work/bin/butler"
  echo '{"id":123456}' > server.json
  export PATH="$work/bin:$PATH" FAKE_BUTLER="$work" BUTLER_API_KEY=creator-credential
  export COUCHMIX_MATRIX_DIGEST="$(cut -d= -f2 "$work/matrix")"
  python3 -I - "$(command -v couchmix)" itch-ci publish "${flags[@]}" <<'PYTHON'
import runpy, sys
sys.argv.pop(0)
sys.path.insert(0, sys.argv[0])
from library import itch
def page(self, url):
    assert url == "https://alice.itch.io/game/data.json"
    return {"id": 123456, "title": "Hello, Couch!", "links": {"self": "https://alice.itch.io/game"}}
itch.Source.read = page
runpy.run_path(sys.argv[0], run_name="__main__")
PYTHON
  diff -r "$work/stage/$arch/full" "$work/couchmix-linux-$arch"
)
python3 -I - "$(command -v couchmix)" "$work" "$arch" <<'PYTHON'
import json, sys, tarfile
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from library import itch, itch_catalog
work, arch = Path(sys.argv[2]), sys.argv[3]
plan = json.loads((work / "plan.json").read_bytes())
assert plan["provider"] == "itch" and plan["dry_run"] and plan["channels"] == [itch.channel(arch)]
folder = work / "stage" / arch / "full"
release = itch.validate_descriptor(json.loads((folder / itch.DESCRIPTOR).read_bytes()))
assert release["version"] == "v1.0.0" and release["arch"] == arch
with tarfile.open(folder / release["archive"]) as archive:
    assert set(archive.getnames()) == {"couchmix.json", "bin/game", "cover.png"}
    assert archive.extractfile("bin/game").read() == Path("bin/game").read_bytes()
    game = json.load(archive.extractfile("couchmix.json"))["games"]["game"]
    assert "exec" not in itch_catalog.approval(release["game_id"], plan["project"], "game", game)
PYTHON

say "CMake with the SDK's toolchain file"
mkdir "$work/cmake"
cd "$work/cmake"
cat > CMakeLists.txt <<'EOF'
cmake_minimum_required(VERSION 3.21)
project(probe C)
find_package(PkgConfig REQUIRED)
pkg_check_modules(SDL3 REQUIRED IMPORTED_TARGET sdl3)
add_executable(probe main.c)
target_link_libraries(probe PRIVATE PkgConfig::SDL3)
EOF
printf '#include <SDL3/SDL.h>\nint main(void) { return SDL_Init(0) ? 0 : 1; }\n' > main.c
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release >/dev/null
cmake --build build >/dev/null
grep -Fq "$machine" <<< "$(file build/probe)" || { file build/probe; exit 1; }
aligns="$(readelf -lW build/probe | awk '$1 == "LOAD" { print $NF }' | sort -u)"
[ "$aligns" = "$alignment" ] || { echo "PT_LOAD alignment is $aligns, expected $alignment" >&2; exit 1; }

say "ok"
