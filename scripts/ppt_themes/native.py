"""Write native PPT Master deck workspaces with editable PowerPoint text slots."""

import json
from pathlib import Path
from xml.etree import ElementTree as ET


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


class Slide:
    def __init__(self, ident, layout, background):
        self.root = ET.Element(
            "svg",
            {
                "xmlns": "http://www.w3.org/2000/svg",
                "width": "1280",
                "height": "720",
                "viewBox": "0 0 1280 720",
                "data-pptx-master": ident,
                "data-pptx-master-name": ident,
                "data-pptx-layout": layout,
                "data-pptx-layout-name": layout.title(),
            },
        )
        self.values = {}
        self.rect(0, 0, 1280, 720, background)

    def shape(self, tag, **attrs):
        node = ET.SubElement(
            self.root, tag, {k.replace("_", "-"): str(v) for k, v in attrs.items()}
        )
        node.set("id", f"art-{len(self.root)}")
        return node

    def rect(self, x, y, w, h, fill, **attrs):
        return self.shape("rect", x=x, y=y, width=w, height=h, fill=fill, **attrs)

    def text(
        self,
        x,
        y,
        text,
        size,
        color,
        weight=400,
        width=None,
        mono=False,
        opacity=1,
        title=False,
        center=False,
        serif=False,
    ):
        idx = len(self.values) + 1
        key = "TITLE" if title else f"TEXT_{idx:02}"
        self.values[key] = text.strip()
        x, y, size = round(x, 1), round(y, 1), round(size, 1)
        w = min(
            2 * min(x, 1280 - x) if center else 1280 - x,
            width or (1120 if center else 1280 - x - 40),
        )
        left = x - w / 2 if center else x
        bounds = [max(0, left - 1), max(0, y - size), max(1, w), size * 1.4]
        slot = ET.SubElement(
            self.root,
            "g",
            {
                "id": f"slot-{idx}",
                "data-pptx-placeholder": "title" if title else "body",
                "data-pptx-bounds": " ".join(f"{n:.1f}" for n in bounds),
            },
        )
        if not title:
            slot.set("data-pptx-idx", str(idx))
        family = "Consolas" if mono else "Georgia, Songti SC, SimSun" if serif else "Arial"
        node = ET.SubElement(
            slot,
            "text",
            {
                "id": f"content-{idx}",
                "data-pptx-carrier": "true",
                "x": str(x),
                "y": str(y),
                "fill": color,
                "font-size": str(size),
                "font-weight": str(weight),
                "font-family": family + ", PingFang SC, Microsoft YaHei, sans-serif",
            },
        )
        if center:
            node.set("text-anchor", "middle")
        if opacity < 1:
            node.set("fill-opacity", f"{opacity:.2f}")
        node.text = "{{" + key + "}}"


def save(root: Path, info, slides):
    folder = root / "templates"
    folder.mkdir(parents=True, exist_ok=True)
    examples = {}
    roster = []
    for n, (layout, slide) in enumerate(slides, 1):
        filename = f"{n:02}_{layout}.svg"
        ET.indent(slide.root)
        ET.ElementTree(slide.root).write(folder / filename, encoding="utf-8")
        examples[filename] = slide.values
        roster.append(f"- `{filename}` · {info['roles'][n - 1]}")
    write_json(root / "super_agent.json", {**info, "provider": "super-agent", "examples": examples})
    spec = f"""---
deck_id: {root.name}
kind: deck
category: {info["series"]}
summary: {info["summary"]}
primary_color: "{info["accent"]}"
canvas_format: ppt169
canvas_width: 1280
canvas_height: 720
canvas_viewbox: "0 0 1280 720"
replication_mode: standard
native_structure_mode: structured
page_count: {len(slides)}
---

# {info["label"]}

## I. Template Overview

{info["summary"]}

## II. Color Scheme

{info["accent"]} 为强调色。保留原型中的底色、文字对比和明暗节奏。

## III. Typography

沿用每页标明的字体、字号和对齐。按占位宽度控制字数，长段落拆页。

## IV. Signature Design Elements

{info["direction"]}

## V. Page Roster

{chr(10).join(roster)}

## VI. Content

所有双花括号均为可替换文本。以下是演示用的排版示例，数据与结论不可当作用户事实。
按用户资料重写，标题给出本页结论。新数据应按实际比例重绘图表，勿在示例图形上只改数字。
保留母版、版式、占位符和文字可编辑性。优先使用与内容匹配的原型。

"""
    for filename, fields in examples.items():
        spec += f"### {filename}\n\n"
        spec += "".join(f"- {k} · {v}\n" for k, v in fields.items()) + "\n"
    (folder / "design_spec.md").write_text(spec, encoding="utf-8")
    return {
        "summary": info["label"] + " · " + info["summary"],
        "canvas_format": "ppt169",
        "primary_color": info["accent"],
        "page_count": len(slides),
    }
