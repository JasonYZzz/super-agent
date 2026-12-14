# Repository Guidelines

## Project Structure

- `src/super_agent/` contains the Python AgentScope harness. Start at `app.py` for service wiring and `run_api.py` for run endpoints. For role delegation, read `conversation.py`, `runs.py` and `workbench.py`. Bundled agent definitions live in `templates/` and skills in `skills/` within the package.
- The model window of the assistant's sessions is installed by `context_engine.py`: `context_window.py` projects a request from the whole record, `context_meter.py` estimates tokens and `context_store.py` keeps committed checkpoints. `policy.py` fixes at admission whether a run is `autonomous` or `capped`. `docs/context-engine-upgrade-plan.md` is the plan behind them and records what was verified.
- `web_ui/` is a pnpm workspace. The React frontend in `frontend/` sends chat requests directly to the Python service. The example Express server lives in `backend/`. Place imported images in `frontend/src/assets/` and static files in `frontend/public/`.
- Interactive plugins pair an external skill directory with card tools. Read `plugin_host.py` for the mechanism, `plugin_api.py` for the browser bridge and `ppt_master.py` for the PPT Master plugin. Its cards live in `web_ui/frontend/src/plugins/`.
- `tests/` holds Python tests. `scripts/` contains the UI launcher and verification tools. See `docs/bot-design.html` for the current technical review, `docs/acceptance.md` for historical acceptance results and `deploy/` for container and Kubernetes configuration.

## Build and Local Development

Run commands from the repository root. Use uv with Python 3.11 for local development and Node.js 24 with pnpm for the UI.

1. Run `uv sync --frozen --python 3.11` to install the locked Python dependencies.
2. Run `uv run --frozen python -m super_agent.demo --prepare --output .runtime/local` to prepare the offline project brief demo. Execute the startup command it prints to serve the prepared workspace. The API does not reload on code changes, so restart it after editing Python.
3. In another terminal, run `./scripts/start_web_ui.sh` to install frontend dependencies and launch Vite. Open `http://127.0.0.1:5173` and connect to `http://127.0.0.1:8000`.

Build the Python wheel with `uv build --wheel`. Build both web packages with `pnpm --dir web_ui build` after installing their dependencies.

## Coding Style and Naming

Use four-space indentation and snake_case for Python functions and modules. Ruff uses a 100-character line length. Run `uv run --frozen ruff check src tests scripts`. Use PascalCase for React components and a `use` prefix for hooks. Follow the workspace Prettier settings for TypeScript, including tabs and single quotes. Run `pnpm --dir web_ui format:check` for Prettier and frontend ESLint checks.

## Testing

Name pytest files `test_*.py` and functions `test_*`. Pytest-asyncio runs async tests automatically. Run `uv run --frozen pytest -q` for the suite or append `tests/test_core_runs.py` to focus on run behavior. Role delegation and team regressions use `tests/test_workbench.py` and `tests/test_assistant_workspace.py`. The plugin bridge and its timed cards use `tests/test_plugins.py`; its cards in a browser use `scripts/verify_plugin_cards.py`. Window metering, trimming and round verdicts use `tests/test_context_window.py`; the engine inside real sessions (pressure, refused requests, cancel, restart, model switch) uses `tests/test_context_engine.py`. Give a test model a window of at least about 24,000 tokens: the tool schemas alone cost 12,000 to 14,000. Try `examples/project-meeting.md` in the browser. The project sets no minimum coverage percentage. For changes affecting approvals, restart recovery, or report delivery, exercise the offline acceptance flow with `uv run --frozen python -m super_agent.demo`. `scripts/verify_web_ui.py` expects the dev server on port 5173; pass `--ui http://127.0.0.1:<port>` to run it against one on another port and leave a running dev server alone.

## Commits and Pull Requests

Recent feature commits use scoped, imperative subjects such as `feat(webui): streamline chat and dock document previews`. In a PR, describe the behavior change, link any related issue, and list the checks you ran. Include screenshots for visible UI changes.
