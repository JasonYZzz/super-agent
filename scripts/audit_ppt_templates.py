"""Audit registered PPT Master libraries with the native installer without changing any template."""

import argparse
import json
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET

from super_agent.ppt_catalog import catalog
from super_agent.ppt_sample import SVG, sample_svg


def check_samples(library, item):
    """Check the rendered sample, including the native picture carrier used for empty art."""
    errors = []
    for position, url in enumerate(item.get("pages", []), 1):
        role = parse_qs(urlsplit(url).query)["role"][0]
        path = library.assets[item["key"], role]
        try:
            content = (
                path.read_bytes()
                if role == "sample"
                else sample_svg(
                    path,
                    item["subject"] or item["label"],
                    position,
                    item["key"],
                    library.examples.get(item["key"]),
                )
            )
            root = ET.fromstring(content)
        except (OSError, ValueError, ET.ParseError) as exc:
            errors.append(f"{role}: {exc}")
            continue
        if root.tag != SVG + "svg" or not any(
            (node.text or "").strip() for node in root.iter(SVG + "text")
        ):
            errors.append(f"{role}: no slide text")
        if b"{{" in content or b"iVBORw0KGgoAAAANSUhEUgAAAAEAAAAB" in content:
            errors.append(f"{role}: unresolved text or one-pixel image")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skill-dir", type=Path, required=True)
    parser.add_argument("--python", type=Path, required=True)
    args = parser.parse_args()
    root = args.skill_dir.resolve()
    installer = root / "scripts/apply_template.py"
    if not installer.is_file():
        parser.error(f"Missing installer: {installer}")
    library = catalog(root)
    keys = sorted(key for key in {*library.items, *library.excluded} if key.startswith("library:"))

    def inspect(key):
        parts = key.split(":")
        kind, name = parts[-2:]
        folder = root / "templates"
        if len(parts) == 4:
            folder /= "local"
        with tempfile.TemporaryDirectory() as project:
            result = subprocess.run(
                [
                    args.python,
                    installer,
                    project,
                    "--root",
                    folder / (kind + "s") / name,
                    "--dry-run",
                ],
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
            )
        item = library.items.get(key, {})
        return {
            "key": key,
            "native_preflight": "failed" if result.returncode else "passed",
            "error": result.stderr.strip() if result.returncode else None,
            "listed": key in library.items,
            "exclusion": library.excluded.get(key),
            "listed_poster": bool(item.get("poster")),
            "listed_cover": bool(item.get("cover")),
            "sample_count": len(item.get("pages", [])),
            "sample_errors": check_samples(library, item),
        }

    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(inspect, keys))
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    return int(
        not rows or any(row["native_preflight"] == "failed" or row["sample_errors"] for row in rows)
    )


if __name__ == "__main__":
    raise SystemExit(main())
