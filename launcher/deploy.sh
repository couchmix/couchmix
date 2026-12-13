#!/bin/sh
# Deploy the launcher to a developer-enabled Couchmix A/B image.
exec "$(dirname "$0")/../console/setup/deploy-component.sh" launcher "$@"
