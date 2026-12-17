# Native builds use the compiler's Linux target. The SDK also provides an
# ARM64 cross compiler and an architecture-specific pkg-config wrapper.
PKG_CONFIG ?= pkg-config
TARGET := $(firstword $(subst -, ,$(shell $(CC) -dumpmachine)))
ifeq ($(TARGET),aarch64)
LDFLAGS += -Wl,-z,max-page-size=16384
else ifeq ($(TARGET),x86_64)
LDFLAGS += -Wl,-z,max-page-size=4096
else
$(error Unsupported compiler target $(TARGET))
endif
CFLAGS ?= -O2
CFLAGS += -Wall -Wextra
OUT ?= out
GAMES := probe hello-gl hello-sdl3 time-trial

.PHONY: all $(GAMES)
all: $(GAMES)
$(GAMES): %: $(OUT)/%/bin/game $(OUT)/%/couchmix.json

$(OUT)/probe/bin/game: LIBS = sdl2
$(OUT)/hello-gl/bin/game: LIBS = sdl2 glesv2
$(OUT)/hello-sdl3/bin/game: LIBS = sdl3
$(OUT)/time-trial/bin/game: LIBS = sdl3 sdl3-image sdl3-ttf
$(OUT)/time-trial/bin/game: time-trial/jsmn.h

$(OUT)/%/bin/game: %/main.c
	@mkdir -p $(@D)
	$(CC) $(CPPFLAGS) $(CFLAGS) -o $@ $< $$($(PKG_CONFIG) --cflags --libs $(LIBS)) $(LDFLAGS) -lm

$(OUT)/%/couchmix.json: %/couchmix.json
	@mkdir -p $(@D)
	cp $< $@
