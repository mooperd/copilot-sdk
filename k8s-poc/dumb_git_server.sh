#!/usr/bin/env bash
set -euo pipefail

# Run this from the root of the phr repo.
# Serves the repo over HTTP on port 9418 (read-only, no auth).
# Pods can clone from: http://host.internal:9418/repo.git
# (host.internal resolves to the Mac from inside OrbStack containers)

PORT="${1:-9418}"
BARE_DIR="/tmp/phr-bare.git"

echo "▶ Creating bare clone at $BARE_DIR..."
rm -rf "$BARE_DIR"
git clone --bare . "$BARE_DIR"

echo "▶ Updating server info..."
cd "$BARE_DIR"
git update-server-info

# Enable post-receive hook to auto-update server info on push
mkdir -p hooks
cat > hooks/post-receive << 'EOF'
#!/bin/sh
git update-server-info
EOF
chmod +x hooks/post-receive

# Allow push via dumb HTTP (though typically you'd use smart HTTP for push)
git config http.receivepack true

echo "▶ Starting HTTP server on port $PORT..."
echo "  Clone URL: http://host.internal:$PORT/"
echo "  (Ctrl+C to stop)"
echo ""

# Python's built-in HTTP server, serving the bare repo
cd "$BARE_DIR"
python3 -m http.server "$PORT" --bind 0.0.0.0
