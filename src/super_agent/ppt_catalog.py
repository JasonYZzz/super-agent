"""Public PPT Master library entries, their preview assets and launcher selections."""

import ast
import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Annotated
from urllib.parse import urlencode

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .ppt_sample import LAYOUTS

# Only show populated examples. The rest of the roster remains available at install time.
SAMPLE_ROOT = Path(__file__).with_name("ppt_samples")
PHOTO_LAYOUTS = {"editorial_bleed", "moments_square", "story_vertical", "xiaohongshu_post"}

KINDS = ("deck", "layout", "brand", "style")
Identifier = Annotated[str, Field(min_length=1, max_length=255)]


class PptSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template_keys: list[Identifier] = Field(max_length=1)
    visual_style: Identifier | None = None

    @field_validator("template_keys")
    @classmethod
    def registered_key(cls, keys):
        if keys and not re.fullmatch(
            r"library:(?:local:)?(deck|layout|brand|style):[^:/\\]+", keys[0]
        ):
            raise ValueError("请选择一个已注册的项目模板")
        return keys


PptChoice = Annotated[str, Field(min_length=1, max_length=128)] | PptSelection


@lru_cache(maxsize=256)
def _text(path, stamp):
    return path.read_text(encoding="utf-8")


def read(path):
    try:
        return _text(path, path.stat().st_mtime_ns)
    except (OSError, UnicodeError):
        return ""


def index(path):
    try:
        obj = json.loads(read(path))
    except ValueError:
        return {}
    return obj if isinstance(obj, dict) else {}


def safe_id(value):
    return (
        isinstance(value, str)
        and value not in ("", ".", "..")
        and not re.search(r"[:/\\\x00-\x1f]", value)
    )


def quality(kind, name, spec, folder):
    header = spec.split("---", 2)
    if len(header) != 3 or header[0].strip():
        return "缺少模板规范"
    fields = dict(re.findall(r"^([a-z_]+):\s*([^\n]+)$", header[1], re.MULTILINE))
    if fields.get("kind") != kind or fields.get(f"{kind}_id", "").strip("\"'") != name:
        return "注册标识与规范不一致"
    if kind in ("deck", "layout") and not any(folder.glob("*.svg")):
        return "缺少可复用的页面原型"
    # These identity presets explicitly describe every brand color as an approximation.
    if kind == "brand" and re.search(
        r"^\| Sources \|[^\n]*every value here is an approximation",
        spec,
        re.IGNORECASE | re.MULTILINE,
    ):
        return "规范注明全部品牌色为第三方估算"
    return ""


@dataclass
class Catalog:
    items: dict = field(default_factory=dict)
    assets: dict = field(default_factory=dict)
    excluded: dict = field(default_factory=dict)
    examples: dict = field(default_factory=dict)

    def image(self, key, role, path, root):
        if not path or not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
            return None
        self.assets[key, role] = path
        return "/plugins/ppt-master/catalog/image?" + urlencode({"key": key, "role": role})


@lru_cache(maxsize=4)
def _samples(source):
    try:
        for node in ast.parse(source).body:
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "SAMPLES" for t in node.targets
            ):
                return ast.literal_eval(node.value)
    except (ValueError, SyntaxError):
        pass
    return {}


def catalog(root: Path):
    result = Catalog()
    library = root / "templates"
    covers = root / "assets/template-covers"
    for kind in KINDS:
        metadata = index(covers / kind / "posters.json")
        for local in (False, True):
            layer = (library / "local" if local else library) / (kind + "s")
            for name, info in index(layer / f"{kind}s_index.json").items():
                if not safe_id(name) or not isinstance(info, dict):
                    continue
                key = f"library:{'local:' if local else ''}{kind}:{name}"
                workspace = layer / name
                folder = workspace / "templates"
                if workspace.resolve().parent != layer.resolve():
                    continue
                spec = read(folder / "design_spec.md")
                reason = quality(kind, name, spec, folder)
                if not local and kind == "layout" and name in PHOTO_LAYOUTS:
                    reason = "图片版式仅有占位图，缺少成套样张"
                if reason:
                    result.excluded[key] = reason
                    continue
                entry = {} if local else metadata.get(name, {})
                manifest = workspace / "super_agent.json"
                if local and kind == "deck" and manifest.resolve().parent == workspace.resolve():
                    data = index(manifest)
                    if data.get("provider") == "super-agent" and data.get("series") in (
                        "dashi",
                        "brandTheme",
                    ):
                        entry = data
                if not isinstance(entry, dict):
                    entry = {}
                export = next(iter(sorted((workspace / "exports").glob("*_cover.webp"))), None)
                original = export or (None if local else covers / kind / name / "cover.webp")
                poster = None if local else covers / kind / name / "poster.webp"
                result.items[key] = {
                    "key": key,
                    "kind": kind,
                    "id": name,
                    "local": local,
                    "label": entry.get("label") or name,
                    "subject": LAYOUTS.get(key, {}).get("TITLE") or entry.get("subject", ""),
                    "summary": entry.get("summary") or info.get("summary", ""),
                    "summary_en": info.get("summary", ""),
                    "poster": result.image(key, "poster", poster, covers),
                    "cover": result.image(key, "cover", original, workspace if export else covers),
                }
                if local and entry:
                    examples = entry.get("examples")
                    paths = list(folder.glob("*.svg"))
                    if (
                        not isinstance(examples, dict)
                        or len(paths) < 3
                        or not all(
                            path.resolve().parent == folder.resolve()
                            and isinstance(fields := examples.get(path.name), dict)
                            and fields
                            and all(isinstance(value, str) for value in fields.values())
                            for path in paths
                        )
                    ):
                        del result.items[key]
                        result.excluded[key] = "主题样张不完整"
                        continue
                    result.examples[key] = examples
                    result.items[key].update(series=entry["series"], label_en=entry.get("label_en"))
                if key == "library:style:workshop-teaching":
                    result.items[key]["subject"] = "纸桥承重实验"
                if not local and kind in ("brand", "style"):
                    example = SAMPLE_ROOT / kind / f"{name}.svg"
                    url = result.image(key, "sample", example, SAMPLE_ROOT)
                    if url:
                        result.items[key].update(pages=[url], page_ratio=16 / 9)
                if kind in ("deck", "layout"):
                    paths = sorted(
                        folder.glob("*.svg"),
                        key=lambda p: [
                            int(part) if part.isdigit() else part.casefold()
                            for part in re.split(r"(\d+)", p.name)
                        ],
                    )
                    if key in LAYOUTS:
                        paths = [folder / f"{stem}.svg" for stem in LAYOUTS[key]["pages"]]
                    pages = []
                    for path in paths:
                        url = result.image(key, f"page-{len(pages) + 1}", path, workspace)
                        if url:
                            pages.append(url)
                    if not pages:
                        del result.items[key]
                        result.excluded[key] = "缺少可预览的样页"
                        continue
                    result.items[key]["pages"] = pages
                    width = re.search(r"^canvas_width: (\d+)$", spec, re.MULTILINE)
                    height = re.search(r"^canvas_height: (\d+)$", spec, re.MULTILINE)
                    if width and height and int(height[1]) > 0:
                        result.items[key]["page_ratio"] = int(width[1]) / int(height[1])
    # Older standalone skill installations still rely on the single-page presets.
    series = {item.get("series") for item in result.items.values()}
    for kind, replacement in (("style", "dashi"), ("brand", "brandTheme")):
        if replacement in series:
            for key in list(result.items):
                if (
                    key.startswith(f"library:{kind}:")
                    and len(result.items[key].get("pages", [])) < 2
                ):
                    del result.items[key]
                    result.excluded[key] = "已由多页主题替代"
    result.assets = {k: v for k, v in result.assets.items() if k[0] in result.items}
    result.items = dict(sorted(result.items.items(), key=lambda pair: "series" not in pair[1]))
    static = root / "scripts/confirm_ui/static"
    samples = _samples(read(root / "scripts/surface/themes.py"))
    for group in index(static / "catalogs.json").get("visual_styles", []):
        if not isinstance(group, dict):
            continue
        for item in group.get("items") or []:
            name = item.get("id") if isinstance(item, dict) else None
            if not safe_id(name):
                continue
            if name not in samples:
                continue
            key = "visual:" + name
            cover = result.image(key, "cover", static / "style_previews" / (name + ".svg"), static)
            if not cover:
                continue
            colors, rendering = samples[name]
            result.items[key] = {
                "key": key,
                "id": name,
                "kind": "visual",
                "label": item.get("label_zh") or name,
                "label_en": item.get("label_en") or name,
                "summary": item.get("desc_zh", ""),
                "summary_en": item.get("desc_en", ""),
                "cover": cover,
                "rendering": rendering,
                "palette": ["#" + color for color in colors.split()],
            }
    return result
