#!/usr/bin/env bash
# Install and run the project's AgentScope-based Web UI.
set -euo pipefail
project_dir="$(cd "$(dirname "$0")/.." && pwd)"
pnpm --dir "$project_dir/web_ui" install --frozen-lockfile --ignore-scripts
exec pnpm --dir "$project_dir/web_ui/frontend" exec vite --host 127.0.0.1 --port 5173 --strictPort
