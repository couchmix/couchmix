step_runner() {
  say "runner native helpers"
  mkdir -p "$CM/lib"
  # Built again only when its source changed: the stamp is the source's
  # sha256 (couchmix-system's About shows it as the runner's revision).
  local stamp build
  stamp=$(cat "$CONSOLE/runner/shim.c" "$CONSOLE/runner/audio_fader.c" "$CONSOLE/runner/wlproxy.c" "$CONSOLE/runner/hw_bench.c" "$CONSOLE/runner/vram_layer.c" "$CONSOLE/runner/VkLayer_couchmix_vram.json" "$CONSOLE/runner/Makefile" | sha256sum | cut -d' ' -f1)
  if [ -f "$CM/lib/couchmix-shim.so" ] && [ -x "$CM/lib/couchmix-wlproxy" ] && [ -x "$CM/lib/couchmix-audio-fader" ] && [ -x "$CM/lib/couchmix-hw-bench" ] && [ -f "$CM/lib/libVkLayer_couchmix_vram.so" ] && [ -f "$CM/lib/VkLayer_couchmix_vram.json" ] \
     && [ "$(cat "$CM/lib/couchmix-shim.stamp" 2>/dev/null)" = "$stamp" ]; then
    echo "up to date"
  else
    # A developer image acquires the compiler only when the native sources
    # changed. The image builder already has its complete toolchain.
    if (( $# )); then "$@"; fi
    build=$(mktemp -d)
    cp "$CONSOLE/runner/shim.c" "$CONSOLE/runner/audio_fader.c" "$CONSOLE/runner/wlproxy.c" "$CONSOLE/runner/hw_bench.c" "$CONSOLE/runner/vram_layer.c" "$CONSOLE/runner/VkLayer_couchmix_vram.json" "$CONSOLE/runner/Makefile" "$build/"
    make -s -C "$build" all
    # Beside it, then renamed over it: a running game keeps the old one.
    install -m 644 "$build/couchmix-shim.so" "$CM/lib/couchmix-shim.so.new"
    mv -f "$CM/lib/couchmix-shim.so.new" "$CM/lib/couchmix-shim.so"
    install -m 755 "$build/couchmix-wlproxy" "$CM/lib/couchmix-wlproxy.new"
    mv -f "$CM/lib/couchmix-wlproxy.new" "$CM/lib/couchmix-wlproxy"
    install -m 755 "$build/couchmix-audio-fader" "$CM/lib/couchmix-audio-fader.new"
    mv -f "$CM/lib/couchmix-audio-fader.new" "$CM/lib/couchmix-audio-fader"
    install -m 755 "$build/couchmix-hw-bench" "$CM/lib/couchmix-hw-bench.new"
    mv -f "$CM/lib/couchmix-hw-bench.new" "$CM/lib/couchmix-hw-bench"
    for file in libVkLayer_couchmix_vram.so VkLayer_couchmix_vram.json; do
      install -m 644 "$build/$file" "$CM/lib/$file.new"
      mv -f "$CM/lib/$file.new" "$CM/lib/$file"
    done
    rm -rf "$build"
    echo "$stamp" > "$CM/lib/couchmix-shim.stamp"
    echo "runner built: $CM/lib"
  fi
}
