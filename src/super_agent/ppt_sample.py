"""Read-only sample slides rendered from the registered template's actual SVG prototypes."""

import base64
import re
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree as ET

SVG = "{http://www.w3.org/2000/svg}"
XLINK = "{http://www.w3.org/1999/xlink}href"
RASTER = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
TOKEN = re.compile(r"\{\{([A-Z][A-Z_0-9]*)\}\}")
SECTIONS = ("项目背景", "方案设计", "实施计划", "下一步", "附录")
COPY = {
    "ANNOTATION": "阶段评估",
    "ATTRIBUTION": "项目工作组",
    "BRAND_LINE": "项目简报",
    "CAPTION": "现场记录",
    "CLOSING_MESSAGE": "下一步，一起推进实施",
    "CONTACT_LINE": "项目工作组",
    "CTA_TEXT": "确认下一步安排",
    "FOOTER_NOTE": "内部讨论稿",
    "QUOTE_TEXT": "从一个具体的问题开始。",
    "SUPPORT_TEXT": "聚焦实际需求，明确阶段成果。",
    "LEFT_CAPTION": "实施前",
    "RIGHT_CAPTION": "实施后",
    "LEFT_CONTENT": "梳理现有流程和使用需求",
    "RIGHT_CONTENT": "确定试点范围与验收标准",
    "TOP_CONTENT": "统一目标与评价标准",
    "BOTTOM_CONTENT": "分阶段落地并复盘",
    "X_AXIS": "实施难度",
    "Y_AXIS": "预期收益",
    "SUBTITLE": "项目概览与实施计划",
    "AUTHOR": "项目工作组",
    "AUTHOR_EN": "PROJECT TEAM",
    "DATE": "2026",
    "SECTION_NAME": "方案设计",
    "CHAPTER_NUM": "01",
    "CHAPTER_TITLE": "项目背景",
    "CHAPTER_SUBTITLE": "目标、范围与关键问题",
    "CHAPTER_DESC": "从现状出发，明确本次讨论的重点。",
    "CONTENT_AREA": "先梳理现状，再确认目标、责任分工与下一步。",
    "BODY_TEXT": "明确目标与交付范围，按阶段推进并定期复盘。",
    "SOURCE": "项目工作组 · 讨论稿",
    "THANK_YOU": "谢谢",
    "THANK_YOU_EN": "THANK YOU",
    "ENDING_SUBTITLE": "讨论与交流",
    "CONTACT_INFO": "项目工作组",
    "PAGE_TITLE": "实施重点",
    "KEY_MESSAGE": "先明确重点，再推进实施",
    "LEFT_TITLE": "当前进展",
    "RIGHT_TITLE": "下一步",
}


NUMBERED_COPY = {
    "TOC_ITEM": SECTIONS,
    "ITEM": SECTIONS,
    "KPI": ("12 项", "86%", "3 组", "4 周"),
    "STEP": ("调研", "设计", "试点", "复盘"),
    "CARD": ("用户需求", "现状分析", "改进计划"),
    "BLOCK": ("观察现状", "梳理问题", "明确行动"),
    "QUADRANT": ("优先行动", "持续投入", "小步试点", "跟踪观察"),
    "CAPTION": ("场景观察", "工作记录", "方案草图", "阶段成果"),
}


# Copy and chart data for the reviewed native rosters only. Keep local namesakes independent.
DECKS = {
    "library:deck:中国电信": {
        "SUBTITLE": "从园区能耗监测到分时调度",
        "AUTHOR": "园区数字化项目组",
        "CHAPTER_SUBTITLE": "先从用电最集中的三座厂房开始",
        "PAGE_TITLE": "三座厂房占园区用电量的七成",
        "SOURCE": "示例数据  /  园区 6 月电表读数",
        "ENDING_SUBTITLE": "讨论试点厂房与计量点位",
        "CONTACT_INFO": "园区数字化项目组",
        "sections": ("用电分布", "计量点位设计", "分时调度试点", "节能效果验证"),
        "chart": ("用电量占比", "一号厂房", "二号厂房", "三号厂房", "其他楼宇"),
        "values": (32, 22, 16, 30),
        "unit": "%",
        "accent": "#BC151E",
    },
    "library:deck:中汽研": {
        "SUBTITLE": "城市通勤工况下的能耗对比",
        "AUTHOR": "整车测评组",
        "AUTHOR_EN": "VEHICLE EVALUATION",
        "CHAPTER_SUBTITLE": "同一车型在四种速度区间的表现",
        "PAGE_TITLE": "中速行驶时，百公里电耗最低",
        "CONTENT_AREA": "四组工况  /  同一车型",
        "ENDING_SUBTITLE": "测试条件与结果讨论",
        "CONTACT_INFO": "整车测评组",
        "sections": ("分段能耗对比", "试验条件", "测试路线", "重复性分析", "验证计划"),
        "chart": ("百公里电耗  ·  示例数据", "20 km/h", "40 km/h", "60 km/h", "80 km/h"),
        "values": (15.2, 12.6, 13.8, 16.9),
        "unit": " kWh",
        "accent": "#004098",
    },
}
LAYOUTS = {
    "library:layout:presentation_core": {
        "pages": ("01_title_slide", "13_kpi_dashboard", "14_process_timeline"),
        "TITLE": "门店补货试点进展",
        "SUBTITLE": "华东区  /  十二家门店的八周跟踪",
        "accent": "#087969",
        "kpi_title": "八周内，畅销品缺货率从 8% 降至 3%",
        "kpis": ("12 家门店", "84 个单品", "补货 2 天", "缺货率 3%"),
        "chart": (
            "畅销品缺货率  /  每两周统计一次  ·  示例数据",
            "第 2 周",
            "第 4 周",
            "第 6 周",
            "第 8 周",
        ),
        "values": (8, 6, 5, 3),
        "unit": "%",
        "timeline": "下一批门店分四周接入",
        "steps": ("核对库存", "调整订货量", "跟踪到货", "复核缺货率"),
        "notes": ("清点畅销品", "按近四周销量", "记录延误订单", "对照试点组"),
        "takeaway": "连续两周缺货率低于 4% 的门店，转入常规补货。",
    },
    "library:layout:presentation_core_43": {
        "pages": ("01_title_slide", "12_kpi_grid", "13_process_timeline"),
        "TITLE": "影子会走多远？",
        "SUBTITLE": "校园日照观察课  /  测量与记录",
        "accent": "#B95522",
        "kpi_title": "同一根标杆，正午的影子最短",
        "kpis": ("09:00    82 cm", "11:00    46 cm", "12:00    38 cm", "14:00    57 cm"),
        "chart": ("影长记录  /  示例数据", "09:00", "11:00", "12:00", "14:00"),
        "values": (82, 46, 38, 57),
        "unit": " cm",
        "timeline": "在操场上画一张影子地图",
        "steps": ("固定标杆", "标出影尖", "测量影长", "连接标记"),
        "notes": ("选一块平地", "写下观察时刻", "从杆底量起", "比较方向变化"),
        "takeaway": "想一想，如果明天换一根更长的标杆，哪些记录会改变？",
    },
    "library:layout:report_core": {
        "pages": ("01_cover", "07_kpi_row", "08_chart_insight", "10_process_timeline"),
        "TITLE": "城市阅读年度报告",
        "SUBTITLE": "公共图书馆  /  借阅趋势与服务规划",
        "DATE": "2025 年度",
        "accent": "#315384",
        "FOOTER_NOTE": "公共文化服务研究组    /    年度借阅统计    ·    示例数据",
        "kpi_title": "全年借阅 238 万册，距目标还差 10 万册",
        "kpis": ("馆藏 420 万册", "读者 36 万人", "借阅 238 万册", "达成率 96%"),
        "chart": ("分馆借阅量", "中心馆", "城北馆", "滨江馆", "社区书屋"),
        "values": (102, 61, 43, 32),
        "unit": " 万册",
        "timeline": "下一年度优先改善社区借还服务",
        "steps": ("梳理需求", "调配馆藏", "试行通借通还", "评估成效"),
        "notes": ("分析预约队列", "增补热门书目", "连通社区书屋", "比较等待时长"),
        "takeaway": "首批覆盖预约等待时间最长的十家社区书屋。",
    },
}


def _text(root, x, y, copy, size, color, anchor="start"):
    label = ET.SubElement(
        root,
        SVG + "text",
        {
            "x": str(x),
            "y": str(y),
            "fill": color,
            "text-anchor": anchor,
            "font-family": "Arial, PingFang SC, Microsoft YaHei, sans-serif",
            "font-size": str(size),
        },
    )
    label.text = copy


def _bars(root, data, x, y, width, row):
    title, *labels = data["chart"]
    _text(root, x, y, title, 23, "#334155")
    for i, (name, value) in enumerate(zip(labels, data["values"], strict=True)):
        top = y + row * (i + 1)
        _text(root, x, top, name, 21, "#475569")
        length = (width - 264) * value / max(data["values"])
        _rect(root, x + 126, top - 17, length, 18, data["accent"])
        _text(root, x + width, top, str(value) + data["unit"], 22, "#1E293B", "end")


def _rect(root, x, y, width, height, color):
    ET.SubElement(
        root,
        SVG + "rect",
        {
            "x": str(x),
            "y": str(y),
            "width": str(width),
            "height": str(height),
            "fill": color,
        },
    )


def _populate(root, key, values):
    layout = root.get("data-pptx-layout", "")
    if key in DECKS:
        data = DECKS[key]
        first = data["sections"][0]
        values.update(data, CHAPTER_TITLE=first, SECTION_NAME=first)
        values.update({f"TOC_ITEM_{i}_TITLE": title for i, title in enumerate(data["sections"], 1)})
        if layout == "content":
            values["CONTENT_AREA"] = ""
            _bars(root, data, 148, 222, 960, 80)
    if key not in LAYOUTS:
        return
    data = LAYOUTS[key]
    values.update(data)
    if layout in ("title_slide", "cover"):
        # A small subject-specific illustration occupies the unfilled half of the title slide.
        if layout == "cover":
            for i in range(10):
                height = 140 + (i * 73 % 300)
                x = 730 + 48 * i
                _rect(root, x, 590 - height, 36, height, ("#D2B587", "#8299BA", "#F5EBDD")[i % 3])
                for y in (610 - height, 616 - height, 562):
                    _rect(root, x, y, 36, 3, "#31425B")
        elif root.get("width") == "1024":
            ET.SubElement(
                root, SVG + "circle", {"cx": "775", "cy": "220", "r": "108", "fill": "#F9B652"}
            )
            ET.SubElement(
                root, SVG + "path", {"d": "M740 535l210 64h-58l-180-64Z", "fill": "#C2CFDB"}
            )
            _rect(root, 712, 305, 28, 230, "#23304A")
        else:
            for i, color in enumerate(("#ADF0D4", "#39B599", "#087969")):
                for j in range(i + 1):
                    x, y = 758 + 142 * i, 438 - 142 * j
                    _rect(root, x, y, 130, 130, color)
                    _rect(root, x + 52, y, 26, 38, "#E4F6EE")
                    _rect(root, x + 15, y + 97, 39, 17, "#E4F6EE")
    elif layout.startswith("kpi"):
        values.update(PAGE_TITLE=data["kpi_title"], CONTENT_AREA="")
        values.update({f"KPI_{i}": value for i, value in enumerate(data["kpis"], 1)})
        if root.get("width") == "1024":
            _bars(root, data, 90, 478, 830, 49)
        else:
            _bars(root, data, 110, 380, 1060, 54)
    elif layout == "process_timeline":
        values.update(PAGE_TITLE=data["timeline"], KEY_MESSAGE=data["takeaway"])
        values.update({f"STEP_{i}": value for i, value in enumerate(data["steps"], 1)})
        nodes = list(root.iter(SVG + "circle"))
        for i, (node, note) in enumerate(zip(nodes, data["notes"])):
            x = node.get("cx")
            node.set("fill", data["accent"])
            _text(root, x, int(node.get("cy")) - 42, f"0{i + 1}", 36, data["accent"], "middle")
            _text(root, x, 442, note, 21, "#475569", "middle")
    elif layout == "chart_insight":
        values.update(
            PAGE_TITLE="第四季度借阅量首次超过计划",
            KEY_MESSAGE="第四季度多借出 4 万册",
            SOURCE="单位  /  万册",
        )
        _text(root, 896, 360, "78 万册", 48, data["accent"])
        _text(root, 896, 412, "第四季度实际借阅量", 21, "#475569")
        _text(root, 896, 468, "同期计划为 74 万册", 21, "#475569")
        for label in root.iter(SVG + "text"):
            label.text = {"Actual": "实际", "Plan": "计划"}.get(label.text, label.text)


def sample_svg(
    path: Path, subject: str, position: int, key: str = "", examples: dict | None = None
) -> bytes:
    tree = ET.parse(path)
    root = tree.getroot()
    if root.tag != SVG + "svg":
        raise ValueError("Invalid slide")
    workspace = path.parent.parent.resolve()
    values = {**COPY, "TITLE": subject, "PAGE_NUM": str(position), "SLIDE_NUM": str(position)}
    _populate(root, key, values)
    if "toc" in path.stem.lower():
        values["PAGE_TITLE"] = "目录"

    if examples:
        values.update(examples[path.name])

    def substitute(match):
        key = match[1]
        if key in values:
            return values[key]
        item = re.fullmatch(r"([A-Z_]+)_(\d+)(?:_TITLE)?", key)
        if item:
            choices = NUMBERED_COPY.get(item[1], ())
            if 1 <= int(item[2]) <= len(choices):
                return choices[int(item[2]) - 1]
        return key.replace("_", " ").title()

    for node in root.iter():
        if node.tag in (SVG + "text", SVG + "tspan") and node.text:
            node.text = TOKEN.sub(substitute, node.text)
        if node.tag != SVG + "image":
            continue
        attr = "href" if "href" in node.attrib else XLINK
        ref = node.get(attr, "")
        if ref.startswith("data:"):
            continue
        # The browser renders the slide as a single sandboxed image. Only inline
        # raster artwork owned by this template, never fetch a URL or another library.
        asset = (path.parent / unquote(ref)).resolve()
        mime = RASTER.get(asset.suffix.lower())
        if (
            mime
            and any(asset.is_relative_to(workspace / d) for d in ("images", "icons"))
            and asset.is_file()
        ):
            encoded = base64.b64encode(asset.read_bytes()).decode("ascii")
            node.set(attr, f"data:{mime};base64,{encoded}")
        else:
            node.attrib.pop(attr, None)
    return ET.tostring(root, encoding="utf-8")
