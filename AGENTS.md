# Repository Guidelines

## Project Structure

- `src/super_agent/` contains the Python AgentScope harness. Start at `app.py` for service wiring and `run_api.py` for run endpoints. For the two-member ticket workflow, see `team_runs.py` and `ticket_review.py`. Bundled agent definitions live in `templates/` and skills in `skills/` within the package.
- `web_ui/` is a pnpm workspace. The React frontend in `frontend/` sends chat requests directly to the Python service. The example Express server lives in `backend/`. Place imported images in `frontend/src/assets/` and static files in `frontend/public/`.
- `tests/` holds Python tests. `scripts/` contains the UI launcher and verification tools. See `docs/acceptance.md` for historical acceptance results and `deploy/` for container and Kubernetes configuration.

## Build and Local Development

Run commands from the repository root. Use uv with Python 3.11 for local development and Node.js 24 with pnpm for the UI.

1. Run `uv sync --frozen --python 3.11` to install the locked Python dependencies.
2. Run `uv run --frozen python -m super_agent.demo --prepare --output .runtime/local` to seed the offline ticket demo. Execute the startup command it prints to serve the prepared workspace.
3. In another terminal, run `./scripts/start_web_ui.sh` to install frontend dependencies and launch Vite. Open `http://127.0.0.1:5173` and connect to `http://127.0.0.1:8000`.

Build the Python wheel with `uv build --wheel`. Build both web packages with `pnpm --dir web_ui build` after installing their dependencies.

## Coding Style and Naming

Use four-space indentation and snake_case for Python functions and modules. Ruff uses a 100-character line length. Run `uv run --frozen ruff check src tests scripts`. Use PascalCase for React components and a `use` prefix for hooks. Follow the workspace Prettier settings for TypeScript, including tabs and single quotes. Run `pnpm --dir web_ui format:check` for Prettier and frontend ESLint checks.

## Testing

Name pytest files `test_*.py` and functions `test_*`. Pytest-asyncio runs async tests automatically. Run `uv run --frozen pytest -q` for the suite or append `tests/test_core_runs.py` to focus on run behavior. Team regression tests use `tests/test_team_runs.py` and the browser fixture `examples/ticket-review.csv`. The project sets no minimum coverage percentage. For changes affecting approvals, restart recovery, or report delivery, exercise the offline acceptance flow with `uv run --frozen python -m super_agent.demo`.

## Commits and Pull Requests

Recent feature commits use scoped, imperative subjects such as `feat(webui): streamline chat and dock document previews`. In a PR, describe the behavior change, link any related issue, and list the checks you ran. Include screenshots for visible UI changes.
