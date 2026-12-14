"""Compile selected Dashi React layouts using the local distribution's own renderer."""

import json
import re
import subprocess
from math import cos, sin
from pathlib import Path

from native import Slide, save

# Source page IDs, in reading order. Exclude layouts that need uploaded photography.
ROSTERS = [
    ("#5B8DEF", [5, 7, 10, 12, 83]),
    ("#4AE783", [1, 6, 14, 20, 47]),
    ("#254AFF", [1, 6, 7, 15, 39]),
    ("#63F059", [1, 8, 9, 10, 71]),
    ("#E0301E", [5, 7, 8, 9, 18]),
    ("#C8F135", [5, 7, 10, 15, 71]),
    ("#92D620", [5, 6, 8, 10, 15]),
    ("#FF3896", [2, 6, 7, 8, 16]),
    ("#386DF3", [1, 10, 9, 12, 111]),
    ("#CFAB78", [1, 6, 7, 21, 95]),
    ("#F36021", [1, 6, 8, 21, 87]),
    ("#F15A29", [2, 7, 8, 10, 6]),
]
# The research cover in theme 08 contains three file upload controls.
# Reuse its typography-only title page with copy matching the report inside.
RESEARCH_COVER = {
    "复盘 · review": "融资 · funding",
    "规划 2026 →": "观察 2024 →",
    "2025—2026 学年工作总结": "美国 AI 企业大额融资观察",
    "深耕": "资本",
    "教学": "流向",
    "聚力": "行业",
    "成长": "图谱",
    "全域工作复盘 & 6 大提升行动规划": "单笔一亿美元以上的融资事件",
    "夯实教学根基": "追踪季度走势",
    "拓宽育人边界": "比较行业分布",
    "GROW TOGETHER": "AI CAPITAL LAB",
    "02": "01",
    "03": "05",
}
# Keep the original data story while giving the examples different editorial angles.
HEADLINES = {
    1: {"美国大额融资 AI 公司": "AI 融资年度", "调研报告": "关键数字"},
    2: {"2024 美国大额融资": "资金流向哪里？", "AI 公司调研报告": "AI 投资全景"},
    3: {"2024 美国大额融资": "从算力到应用", "公司调研报告": "产业链透视"},
    5: {"美国大额融资": "季度资金流向", "AI 公司调研报告": "AI 融资走势"},
    6: {"美国大额融资": "第四季度", "AI 公司调研报告": "融资降温了吗？"},
    7: {"美国大额融资": "逐月追踪", "公司调研报告": "融资热度"},
    8: RESEARCH_COVER,
    9: {"美国大额融资": "追踪 97 笔", "AI 公司调研报告": "大额 AI 融资", "120+ 笔": "97 笔"},
}
CONCLUSIONS = {
    5: ("融资额在第三季度", "见顶", "随后", "回落"),
    6: ("第四季度融资额较", "上季度", "下降", "35.2%"),
    7: ("年度融资曲线受", "大交易", "影响", "更明显"),
    8: ("判断企业价值，先看", "收入", "再看", "留存率"),
}


def illustrate(slide, layout):
    """Replace the source drop zones with editable geometry."""
    if layout == "theme02_001":
        slide.rect(811, 126, 399, 445, "#0A1011")
        for i in range(25):
            d = i * 5
            slide.shape(
                "path",
                d=f"M835 {383 + d} C920 {618 - d} 1060 {51 + d} 1192 {300 - d}",
                stroke="#41FF9D" if i < 13 else "#A187FF",
                stroke_width=3,
                fill="none",
            )
    elif layout == "theme03_001":
        slide.rect(78, 455, 1124, 152, "#171717")
        for i in range(90):
            h = 10 + abs(97 * sin(i * 0.19) * cos(i * 0.051))
            slide.rect(99 + 12 * i, 531 - h / 2, 7, h, "#3355FF" if i < 68 else "#CBFB34")
    elif layout == "theme06_005":
        slide.rect(854, 170, 364, 204, "#101010")
        for i in range(12):
            slide.shape(
                "path",
                d=f"M872 {332 - i * 5} L961 {298 - i * 8} L1042 {317 - i * 4} L1196 {254 - i * 6}",
                stroke="#C8F135",
                stroke_width=2,
                fill="none",
            )
    elif layout == "theme11_087":
        slide.rect(758, 143, 439, 431, "#190F0B")
        for i in range(17):
            a = 790 + 20 * i
            slide.shape(
                "path",
                d=f"M{a} 512 L{a + 56} {423 - i * 15} L{a + 62} {423 - i * 15} L{a + 6} 512 Z",
                fill="#FF7129" if i < 12 else "#FFD08E",
            )


FIT = Path(__file__).with_name("fit.js").read_text()
EXTRACT = Path(__file__).with_suffix(".js").read_text()


def compile_theme(browser, source, root, number):
    theme = f"theme{number:02}"
    accent, pages = ROSTERS[number - 1]
    metadata = json.loads(
        subprocess.check_output(
            [
                "node",
                "--input-type=module",
                "-e",
                (
                    f"import {{theme,pages}} from './src/components/themes/{theme}/metadata.js';"
                    "console.log(JSON.stringify({theme,pages:pages.map(({label,bgClass})=>({label,bgClass}))}))"
                ),
            ],
            cwd=source,
        )
    )
    labels = metadata["pages"]
    meta = metadata["theme"]
    info = {
        "label": meta["label"],
        "label_en": "Dashi " + theme,
        "series": "dashi",
        "subject": theme,
        "accent": accent,
        "summary": meta["scenario"] + "。",
        "roles": [f"{labels[n - 1]['label']} ({theme} / {n:03})" for n in pages],
        "direction": f"Dashi PPT · {theme} · {meta['label']}。适合{meta['audience']}。"
        "保留背景层中的装饰，文字逐项替换。选用数据页时根据内容重制数据图形。",
    }
    css = (source / "assets/template-swiss.html").read_text()
    shared = "".join(re.findall(r"\.bg-[a-z]+\{background:radial-gradient[^}]+\}", css))
    page = browser.new_page(viewport={"width": 1920, "height": 1080}, device_scale_factor=2 / 3)
    page.route("**/*", lambda route: route.abort())
    page.set_content(
        "<style>*{margin:0;padding:0;box-sizing:border-box}"
        ".slide,.imported-theme-root{position:absolute;inset:0;width:1920px;height:1080px;overflow:hidden}"
        + shared
        + "</style>"
    )
    page.add_script_tag(path=source / f"dist/theme-runtime/imported-theme-runtime.{theme}.js")
    (root / "images").mkdir(parents=True)
    slides = []
    for n in pages:
        layout = f"{theme}_{n:03}"
        frame = (
            f'<section class="slide imported-theme-slide {labels[n - 1]["bgClass"]}">'
            f'<div class="imported-theme-root" data-theme-key="{theme}" '
            f'data-page-key="{theme}_page{n:03}"></div></section>'
        )
        if not page.evaluate(
            """html=>{
            document.body.innerHTML=html;
            return window.__renderRuntimeSlide(document.querySelector('.slide'),{},
                {trusted:true,suppressMotion:true})
            }""",
            frame,
        ):
            raise ValueError(f"Unable to render {layout}")
        page.evaluate("document.fonts.ready")
        lines = page.evaluate(EXTRACT)
        lines = [
            l
            for l in lines
            if 6 <= l["size"] <= 300
            and l["opacity"] >= 0.15
            and l["width"] > 1
            and l["text"].strip() not in ("“", "_", "®", "<Part02>", "TL;DR")
            and not (number == 11 and l["x"] < 50)
            and not re.search("配图|DROP IMAGE|拖拽上传", l["text"])
            and not (layout == "theme03_001" and l["text"] == "01")
            and not (layout == "theme11_087" and l["x"] > 760 and 145 < l["y"] < 572)
        ]
        if len(lines) < 2:
            raise ValueError(f"Missing content in {layout}")
        page.screenshot(path=root / "images" / f"{layout}.jpg", quality=94)
        slide = Slide(root.name, layout, "#FFFFFF")
        slide.shape(
            "image",
            x=0,
            y=0,
            width=1280,
            height=720,
            href=f"../images/{layout}.jpg",
            data_pptx_layer="layout",
            data_pptx_editable="false",
        )
        illustrate(slide, layout)
        copy = HEADLINES.get(number, {}) if n == pages[0] else {}
        if n == pages[-1] and number in CONCLUSIONS:
            copy = dict(
                zip(
                    ("资本下一阶段，将从", "赌叙事", "转向", "看兑现"),
                    CONCLUSIONS[number],
                    strict=True,
                )
            )
        for line in lines:
            line["text"] = copy.get(line["text"].strip(), line["text"])
        if layout == "theme09_111":
            # The source curves these eight glyphs individually. Keep the word editable.
            glyphs = [l for l in lines if 340 < l["x"] < 600 and 180 < l["y"] < 230]
            if glyphs:
                glyphs[0].update(text="Insight", width=240)
                lines = [l for l in lines if l not in glyphs[1:]]
        lines = page.evaluate(FIT, lines)
        title = max(
            lines,
            key=lambda l: (
                bool(re.search(r"[一-龥a-zA-Z]", l["text"])),
                round(l["size"] / 6),
                len(l["text"]),
            ),
        )
        for line in lines:
            slide.text(**line, title=line is title)
        slides.append((layout, slide))
    page.close()
    return save(root, info, slides)
