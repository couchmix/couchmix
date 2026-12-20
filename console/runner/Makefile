# Native components of the game runner. Only the audio fader needs PipeWire headers.
CFLAGS ?= -O2 -g
CFLAGS += -Wall -Wextra -Wno-unused-parameter -fPIC

all: couchmix-shim.so couchmix-wlproxy couchmix-audio-fader couchmix-hw-bench libVkLayer_couchmix_vram.so

couchmix-audio-fader: audio_fader.c
	$(CC) $(CFLAGS) -I/usr/include/pipewire-0.3 -I/usr/include/spa-0.2 -o $@ $< -lpipewire-0.3

libVkLayer_couchmix_vram.so: vram_layer.c
	$(CC) $(CFLAGS) -fvisibility=hidden -shared -o $@ $< -pthread

tests/vram_layer_test: tests/vram_layer_test.c vram_layer.c
	$(CC) $(CFLAGS) -o $@ $< -pthread

test-vram: libVkLayer_couchmix_vram.so tests/vram_layer_test
	tests/vram_layer_test

couchmix-wlproxy: wlproxy.c
	$(CC) $(CFLAGS) -o $@ $<

tests/wlproxy_test: tests/wlproxy_test.c
	$(CC) $(CFLAGS) -o $@ $<

test-proxy: couchmix-wlproxy tests/wlproxy_test
	tests/wlproxy_test ./couchmix-wlproxy

couchmix-hw-bench: hw_bench.c
	$(CC) $(CFLAGS) -o $@ $< -ldl -lm -lpthread

test-hw-bench: couchmix-hw-bench
	./couchmix-hw-bench --cpu-only --quick >/dev/null

# Resolve libc calls before installing a fatal signal handler. Lazy symbol
# resolution during a crash could need the interrupted loader's locks.
couchmix-shim.so: shim.c
	$(CC) $(CFLAGS) -fvisibility=hidden -shared -Wl,-z,now -o $@ shim.c

test: test-vram test-proxy test-hw-bench couchmix-shim.so

# The walls fixture (tests/test_runner.py, Walls): needs libsdl2-dev.
tests/walls/bin/walls: tests/walls.c
	mkdir -p tests/walls/bin
	$(CC) $(CFLAGS) -o $@ $< $$(pkg-config --cflags --libs sdl2)

tests/walls/couchmix.json: Makefile
	mkdir -p tests/walls
	printf '%s\n' '{"games":{"walls":{"exec":["bin/walls"]}}}' > $@

walls: tests/walls/bin/walls tests/walls/couchmix.json

# The toplevel fixture (tests/test_runner.py, Toplevel): a window made as GLFW
# makes one. Needs libegl-dev for its presentation calls.
tests/toplevel/bin/toplevel: tests/toplevel.c
	mkdir -p tests/toplevel/bin
	$(CC) $(CFLAGS) -o $@ $< -ldl -Wl,--no-as-needed -lEGL

toplevel: tests/toplevel/bin/toplevel

# The density fixture (tests/test_runner.py, Density): an SDL2 game that asks
# for a high-density window. Needs libsdl2-dev.
tests/density/bin/density: tests/density.c
	mkdir -p tests/density/bin
	$(CC) $(CFLAGS) -o $@ $< $$(pkg-config --cflags --libs sdl2)

density: tests/density/bin/density

clean:
	rm -rf libVkLayer_couchmix_vram.so tests/vram_layer_test couchmix-wlproxy tests/wlproxy_test couchmix-hw-bench couchmix-shim.so couchmix-audio-fader \
	  tests/walls tests/toplevel tests/density

.PHONY: test-vram all test test-proxy test-hw-bench walls toplevel density clean
