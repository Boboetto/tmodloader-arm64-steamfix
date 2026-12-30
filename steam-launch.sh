#!/bin/sh
# Steam LaunchOptions wrapper: run tModLoader's native Linux ARM64 build.
# Steam's default command (%command%) is intentionally ignored so Proton is never used.
exec /usr/libexec/armada/armada-game-launch \
    /var/home/armada/.local/share/tModLoader-ARM64/start-tModLoader.sh
