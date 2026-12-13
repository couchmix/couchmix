#!/bin/sh
# Deploy console, launcher and system to a developer-enabled Couchmix A/B image.
exec "$(dirname "$0")/deploy-component.sh" console "$@"
