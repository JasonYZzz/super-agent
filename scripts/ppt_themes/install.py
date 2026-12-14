"""Install Dashi and original brand themes into PPT Master's local deck library."""

import argparse
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
from pathlib import Path
from tempfile import TemporaryDirectory

from brands import STORIES, build
from dashi import ROSTERS, compile_theme
from native import write_json
from playwright.sync_api import sync_playwright


def validate(workspace, skill, python):
    with TemporaryDirectory() as project:
        for script, args in (
            (
                "svg_quality_checker.py",
                [workspace / "templates", "--template-mode", "--canonical-authoring"],
            ),
            ("apply_template.py", [project, "--root", workspace, "--dry-run"]),
        ):
            result = subprocess.run(
                [python, skill / "scripts" / script, *args],
                text=True,
                capture_output=True,
                check=False,
                timeout=180,
            )
            if result.returncode:
                raise RuntimeError(f"{workspace.name}: {result.stderr}\n{result.stdout}")


def publish(dest, stage, records):
    index = dest / "decks_index.json"
    existing = json.loads(index.read_text()) if index.exists() else {}
    for key in records:
        target = dest / key
        if key in existing or target.exists() or target.is_symlink():
            marker = target / "super_agent.json"
            if (
                target.is_symlink()
                or marker.is_symlink()
                or not marker.is_file()
                or json.loads(marker.read_text()).get("provider") != "super-agent"
            ):
                raise FileExistsError(f"Unmanaged deck: {target}")
    # Interleave collections on the first screen while retaining their filter order.
    ordered = {}
    groups = [[k for k in records if k.startswith(prefix)] for prefix in ("dashi-", "brand-")]
    for pair in zip_longest(*groups):
        for key in pair:
            if key:
                ordered[key] = records[key]
    write_json(
        stage / index.name, {**ordered, **{k: v for k, v in existing.items() if k not in records}}
    )
    backup = stage / "previous"
    backup.mkdir()
    moved = []
    try:
        for key in records:
            target = dest / key
            if target.exists():
                target.rename(backup / key)
            moved.append(key)
            (stage / key).rename(target)
        (stage / index.name).replace(index)
    except BaseException:
        for key in reversed(moved):
            if (dest / key).exists():
                (dest / key).rename(stage / key)
            if (backup / key).exists():
                (backup / key).rename(dest / key)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skill-dir", type=Path, required=True)
    parser.add_argument("--dashi-dir", type=Path, required=True)
    parser.add_argument("--python", type=Path)
    args = parser.parse_args()
    skill = args.skill_dir.resolve()
    python = args.python or skill / ".venv/bin/python"
    source = args.dashi_dir.resolve() / "skills/dashi-ppt/project"
    dest = skill / "templates/local/decks"
    if (
        not (skill / "scripts/apply_template.py").is_file()
        or not (source / "dist/theme-runtime").is_dir()
    ):
        parser.error("Expected PPT Master and a built Dashi PPT distribution")
    dest.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp)
        records = {}
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for n in range(1, len(ROSTERS) + 1):
                key = f"dashi-{n:02}"
                records[key] = compile_theme(browser, source, stage / key, n)
            browser.close()
        for brand in STORIES:
            key = "brand-" + brand.name.lower()
            records[key] = build(stage / key, brand)
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda key: validate(stage / key, skill, python), records))
        publish(dest, stage, records)
        print(f"Installed {len(records)} themes into {dest}")


if __name__ == "__main__":
    main()
