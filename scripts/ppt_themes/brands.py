"""Original, unofficial presentation themes. Each story uses illustrative data."""

from dataclasses import dataclass
from math import cos, sin, tau
from xml.etree import ElementTree as ET

from native import Slide, save


@dataclass(frozen=True)
class Story:
    name: str
    paper: str
    ink: str
    accent: str
    summary: str
    eyebrow: str
    title: str
    subtitle: str
    lead: str
    observation: str
    process: str
    steps: tuple[str, str, str]
    metric: str
    values: tuple[int, int, int, int]
    unit: str
    action: str
    end: str


STORIES = [
    Story(
        "Apple",
        "#F5F5F7",
        "#1D1D1F",
        "#0066CC",
        "居中大标题和银色光环，适合硬件发布与产品演示。",
        "AUDIO    /    STUDIO SERIES",
        "听见更多细节。",
        "双单元耳机 · 声学设计",
        "轻声，也有层次。",
        "夜间试听时，听众最容易错过的是弦乐的尾音。",
        "从录音室到耳边",
        ("采集|录下不同声部的原声", "分频|分开处理低音和高音", "回听|用同一段弦乐盲测"),
        "听清尾音的听众占比",
        (48, 56, 74, 89),
        "%",
        "把音量调低，再听一次。",
        "现场试听 · 弦乐四重奏",
    ),
    Story(
        "Google",
        "#FFFFFF",
        "#202124",
        "#1967D2",
        "四色几何与清晰的信息层次，适合产品说明和用户研究。",
        "Maps    /    Field research",
        "步行的城市",
        "街区地图 · 寻路体验研究",
        "路口是最容易走错的地方",
        "人们会记住街角的面包店，却常常记不住路名。",
        "让地标出现在转弯前",
        ("观察|记录行人停下的位置", "标注|选择两侧可见的地标", "复测|邀请新访客独立寻路"),
        "首次走对路口的比例",
        (52, 64, 78, 91),
        "%",
        "让下一次转弯更清楚",
        "下一站 · 在老城区测试夜间指引",
    ),
    Story(
        "Anthropic",
        "#F6F1E7",
        "#27251F",
        "#B44D30",
        "暖纸色、衬线标题和手绘线条，适合研究笔记与技术写作。",
        "Research notes    /    Vol. 01",
        "答案从何而来",
        "长文阅读中的引用设计",
        "一句话，需要多少上下文？",
        "读者会回到原文，查看结论成立的条件。",
        "把证据放在结论旁边",
        (
            "划出论点|标记需要核实的句子",
            "定位原文|展示引文前后的段落",
            "检查边界|说明结论适用的范围",
        ),
        "找到原文所需的时间",
        (86, 64, 42, 23),
        "秒",
        "留一条回到原文的路",
        "下一轮阅读实验将加入多篇文献交叉引用。",
    ),
    Story(
        "NVIDIA",
        "#101010",
        "#FFFFFF",
        "#76B900",
        "黑底、亮绿与阵列图形，适合算力评测和工程方案。",
        "COMPUTE    /    01",
        "并行渲染",
        "实时场景性能评测",
        "画面卡顿发生在光照阶段",
        "逐帧跟踪发现，连续的阴影计算让主队列等待。",
        "将光照任务拆分到多条队列",
        ("分块|按屏幕区域划分任务", "并行|独立计算每块的阴影", "合成|按深度信息合并帧缓冲"),
        "每帧渲染耗时",
        (48, 36, 22, 14),
        "ms",
        "下一帧，挑战实时光追",
        "测试计划 · 在动态光源场景复测峰值耗时",
    ),
    Story(
        "Gemini",
        "#F4F7FF",
        "#192B50",
        "#395CCC",
        "柔和光谱与星芒，适合多模态应用、创意工具展示。",
        "Creative lab    /    Multimodal",
        "灵感有了画面",
        "从一段声音到一组分镜",
        "先听见雨，再看见街道",
        "一段雨声里，近处是脚步，远处是渐弱的车流。",
        "把声音拆成三个镜头",
        ("近景|雨滴溅落在灰色台阶", "中景|一把黄伞经过橱窗", "远景|街灯倒映在路面上"),
        "首轮分镜采纳率",
        (34, 49, 68, 82),
        "%",
        "下一幕，由你来写",
        "试试用清晨的鸟鸣替换街头雨声",
    ),
    Story(
        "Meta",
        "#F0F6FF",
        "#192D43",
        "#0064E0",
        "蓝色连续曲线与宽松留白，适合社区、社交和协作产品。",
        "COMMUNITY   /   GROUPS",
        "让邻里相遇",
        "社区活动体验设计",
        "参加之前，先认识同行的人",
        "新成员会先看谁报名了，再决定是否加入。",
        "从一次邀请到线下相遇",
        ("发现|浏览步行可达的活动", "结伴|邀请熟悉的朋友同行", "见面|在集合点找到组织者"),
        "报名后的到场率",
        (41, 53, 67, 81),
        "%",
        "下周六，在公园见",
        "开放试点 · 三个街区的周末散步小组",
    ),
    Story(
        "Nike",
        "#101010",
        "#FFFFFF",
        "#DEFF36",
        "黑白重字与斜向动势，适合运动企划和新品发布。",
        "CITY RUNNING    /    05 KM",
        "破晓开跑",
        "日出前的城市五公里",
        "最难的是迈出第一步",
        "新手担心掉队，报名时最想知道有没有人等自己。",
        "把五公里分成三段",
        ("热身|沿河慢跑一公里", "稳住|跟随配速员跑三公里", "冲线|最后一公里自由提速"),
        "连续四周到场人数",
        (32, 47, 63, 86),
        "人",
        "一起跑完最后一公里",
        "周六 05:45  /  南岸步道集合",
    ),
    Story(
        "DeepSeek",
        "#FFFFFF",
        "#13264E",
        "#386AFE",
        "轻量线框、蓝白层次与等宽数字，适合开源技术分享。",
        "OPEN MODELS    /    INFERENCE",
        "推理提速",
        "长上下文服务的缓存实验",
        "不同问题共享同一段文档",
        "连续追问时，系统反复处理了相同的前缀。",
        "让后续请求复用计算结果",
        ("识别|对公共前缀分块编号", "复用|读取命中的缓存块", "续算|仅处理新增的问题"),
        "首字返回耗时",
        (920, 650, 410, 230),
        "ms",
        "把时间留给新问题",
        "下一组实验 · 测试高并发下的缓存命中率",
    ),
    Story(
        "OpenAI",
        "#F8F8F5",
        "#151515",
        "#146755",
        "黑白排版与薄荷色渐变，适合模型评估和产品研究。",
        "Evaluation series    /    01",
        "模型如何读图",
        "图表理解能力评估",
        "读到数字，还要看对单位",
        "同样的柱高，在不同坐标刻度下代表不同的值。",
        "把一次回答拆开检查",
        ("读图|提取图例和坐标刻度", "计算|按题意换算计量单位", "验证|对照原始数据核验"),
        "复杂图表回答正确率",
        (54, 63, 72, 88),
        "%",
        "从错误中选择下一道题",
        "下一轮将加入双轴图和对数刻度。",
    ),
    Story(
        "IBM",
        "#001D6C",
        "#FFFFFF",
        "#78A9FF",
        "深蓝网格、分栏与高对比线条，适合企业架构和交付方案。",
        "Enterprise systems    /    Consulting",
        "数据迁移计划",
        "跨区域订单平台升级",
        "先迁移已结算的历史订单",
        "历史记录以读取为主，适合验证新库的一致性。",
        "逐批切换订单读取流量",
        ("复制|按订单日期拆分批次", "校验|逐行比对金额与状态", "切换|按区域开放新库读取"),
        "新库承接的查询比例",
        (10, 35, 65, 100),
        "%",
        "下一批，迁移实时订单",
        "放行条件 · 连续七天通过双库对账",
    ),
]


def gradient(slide, colors):
    defs = ET.SubElement(slide.root, "defs")
    grad = ET.SubElement(
        defs, "linearGradient", id="spectrum", x1="0%", x2="100%", y1="0%", y2="100%"
    )
    for i, c in enumerate(colors):
        ET.SubElement(
            grad, "stop", {"offset": f"{100 * i / (len(colors) - 1):.0f}%", "stop-color": c}
        )
    return "url(#spectrum)"


GOOGLE = ("#4285F4", "#EA4335", "#FBBC04", "#34A853")


def artwork(s, b, x, y, r):
    """Signature vector illustration, scaled for both cover and chapter breaks."""

    def circle(cx, cy, rad, fill, **style):
        s.shape("circle", cx=round(cx, 2), cy=round(cy, 2), r=round(rad, 2), fill=fill, **style)

    def path(points, fill, **style):
        d = "M " + " L ".join(f"{a:.2f} {v:.2f}" for a, v in points) + " Z"
        s.shape("path", d=d, fill=fill, **style)

    if b.name == "Apple":
        metal = gradient(s, ["#1D2736", "#ADBFD8", "#FFFFFF", "#5F7187", "#161B29", "#D2DFF3"])
        for i in range(7):
            circle(x, y, r * (1 - i * 0.11), "none", stroke=metal, stroke_width=round(0.085 * r, 1))
    elif b.name == "Google":
        circle(x - r * 0.48, y - r * 0.48, r * 0.46, GOOGLE[0])
        s.rect(x + r * 0.02, y - r * 0.94, r * 0.92, r * 0.92, GOOGLE[1], rx=r * 0.15)
        s.rect(x - r * 0.94, y + r * 0.08, 1.88 * r, 0.84 * r, GOOGLE[3], rx=0.42 * r)
        circle(x - 0.5 * r, y + 0.5 * r, r * 0.42, GOOGLE[2])
    elif b.name == "Anthropic":
        for i in range(22):
            angle = tau * i / 22
            length = r * (0.84 + 0.16 * sin(i * 7))
            path(
                [
                    (x + r * 0.15 * cos(angle - 0.2), y + r * 0.15 * sin(angle - 0.2)),
                    (x + length * cos(angle), y + length * sin(angle)),
                    (x + length * cos(angle + 0.11), y + length * sin(angle + 0.11)),
                    (x + r * 0.15 * cos(angle + 0.22), y + r * 0.15 * sin(angle + 0.22)),
                ],
                "#D97757",
            )
    elif b.name == "NVIDIA":
        for i in range(9):
            for j in range(9):
                a = x + (j - i) * r / 8.5
                v = y + (i + j - 8) * r / 12
                h = r * (0.08 + 0.39 * (cos((i - 3) * 0.65) * cos((j - 4) * 0.68) + 1) / 2)
                w = r / 9.6
                points = [(a - w, v - h), (a, v - h - w / 2), (a + w, v - h), (a, v - h + w / 2)]
                path([points[0], points[3], (a, v + w / 2), (a - w, v)], "#385800")
                path([points[3], points[2], (a + w, v), (a, v + w / 2)], "#568500")
                path(points, ("#76B900", "#98D519", "#C1F250")[(i + j) % 3])
    elif b.name == "Gemini":
        color = gradient(s, ["#24C9FF", "#1D6EF4", "#924DF0", "#F87FA5"])
        for a, v, d in [(x, y, r), (x + 0.76 * r, y - 0.73 * r, r * 0.23)]:
            s.shape(
                "path",
                d=f"M{a} {v - d} Q{a} {v} {a + d} {v} Q{a} {v} {a} {v + d} "
                f"Q{a} {v} {a - d} {v} Q{a} {v} {a} {v - d} Z",
                fill=color,
            )
    elif b.name == "Meta":
        blue = gradient(s, ["#043BCB", "#007FFF", "#6CDCFF"])
        for i in range(7):
            d = r * (0.65 - i * 0.048)
            s.shape(
                "path",
                d=f"M{x} {y} C{x - r * 1.52} {y - 2 * d} {x - r * 1.52} {y + 2 * d} {x} {y} "
                f"C{x + r * 1.52} {y - 2 * d} {x + r * 1.52} {y + 2 * d} {x} {y} Z",
                fill="none",
                stroke=blue,
                stroke_width=round(r * 0.034, 1),
            )
    elif b.name == "Nike":
        for i in range(6):
            a = x + r * (i * 0.21 - 0.1)
            path(
                [
                    (a, y - r),
                    (a + r * (0.03 + i * 0.028), y - r),
                    (a - r * (0.97 - i * 0.028), y + r),
                    (a - r, y + r),
                ],
                b.accent,
            )
    elif b.name == "DeepSeek":
        for i in range(19):
            v = y - r * 0.95 + i * r * 0.065
            s.shape(
                "path",
                d=f"M{x - r} {v + r * 0.65} C{x - r * 0.22} {v - r * 0.85} "
                f"{x + r * 0.22} {v + r * 1.5} {x + r} {v}",
                fill="none",
                stroke=b.accent,
                stroke_width=round(1 + r * 0.014, 1),
            )
    elif b.name == "OpenAI":
        color = gradient(s, ["#D6FAD8", "#74DEB6", "#126353", "#082A23"])
        s.rect(x - r, y - r, 2 * r, 2 * r, color)
        for i in range(13):
            circle(
                x,
                y + 0.033 * r * i,
                r * (0.83 - i * 0.05),
                "none",
                stroke="#EFFFEA",
                stroke_width=2,
            )
    elif b.name == "IBM":
        for i in range(16):
            w = r * (1.9 - 0.008 * (7.5 - i) ** 2)
            s.rect(
                x - w / 2,
                y - r + i * r / 8,
                w,
                r * 0.085,
                ["#4589FF", "#78A9FF", "#A6C8FF"][i // 6],
            )
            s.rect(x - r * 0.07, y - r + i * r / 8, r * 0.14, r * 0.085, b.paper)


def build(root, b):
    serif = b.name == "Anthropic"
    technical = b.name in ("NVIDIA", "IBM", "DeepSeek")
    dark = b.ink == "#FFFFFF"

    def page(name, inverted=False):
        slide = Slide(root.name, name, b.ink if inverted else b.paper)
        slides.append((name, slide))
        return slide

    def header(slide, n, reverse=False):
        color = b.paper if reverse else b.ink
        slide.text(72, 73, b.eyebrow, 20, color, mono=technical, serif=serif)
        slide.text(1144, 73, f"0{n} / 05", 18, color, mono=True)
        if technical or serif:
            slide.rect(72, 102, 1136, 2, color)

    slides = []
    s = page("cover")
    if b.name == "Apple":
        s.text(640, 76, b.eyebrow, 19, b.accent, 700, center=True)
        s.text(640, 186, b.title, 86, b.ink, 700, title=True, center=True)
        s.text(640, 246, b.subtitle, 28, b.ink, center=True)
        artwork(s, b, 640, 490, 190)
    else:
        header(s, 1)
        artwork(s, b, 944, 384, 215 if b.name == "Meta" else 239)
        if b.name == "Google":
            for i, c in enumerate(GOOGLE):
                s.shape("circle", cx=82 + i * 29, cy=251, r=10, fill=c)
        if b.name == "Nike":
            s.text(65, 305, "RUN", 146, b.accent, 700)
        size = 127 if b.name == "Nike" else min(116, 605 // len(b.title))
        s.text(
            66,
            450 if b.name == "Nike" else 379,
            b.title,
            size,
            b.accent if b.name in ("Gemini", "DeepSeek") else b.ink,
            400 if serif else 700,
            width=632,
            title=True,
            serif=serif,
        )
        s.text(74, 528 if b.name == "Nike" else 461, b.subtitle, 32, b.ink, serif=serif)
        if technical:
            s.rect(74, 528, 125, 8, b.accent)
    inverse = b.name in ("Apple", "Google", "NVIDIA", "IBM", "Nike")
    s = page("insight", inverse)
    header(s, 2, inverse)
    fg = b.paper if inverse else b.ink
    if b.name in ("Anthropic", "OpenAI", "Gemini", "Meta"):
        artwork(s, b, 245, 389, 164)
        s.text(
            493,
            337,
            b.lead,
            min(62, 705 // len(b.lead)),
            fg,
            400 if serif else 700,
            title=True,
            serif=serif,
        )
        s.text(495, 428, b.observation, 26, fg, serif=serif)
    else:
        s.text(640, 352, b.lead, min(94, 1080 // len(b.lead)), fg, 700, title=True, center=True)
        s.text(640, 450, b.observation, 31, fg, center=True)
        s.rect(597, 536, 86, 7, fg if inverse and dark else b.accent)
    s = page("process")
    header(s, 3)
    if technical or serif:
        s.text(72, 210, b.process, 55, b.ink, 700, title=True, serif=serif)
        for i, step in enumerate(b.steps):
            title, note = step.split("|")
            y = 337 + i * 118
            s.rect(72, y - 63, 1136, 1, b.accent)
            s.text(72, y, f"0{i + 1}", 36, b.accent, mono=True)
            s.text(242, y, title, 36, b.ink, 700, serif=serif)
            s.text(640, y, note, 28, b.ink)
    else:
        s.text(72, 207, b.process, 58, b.ink, 700, title=True)
        for i, step in enumerate(b.steps):
            title, note = step.split("|")
            x = 72 + i * 390
            c = GOOGLE[i] if b.name == "Google" else b.accent
            s.rect(x, 301, 346, 5, c)
            s.text(x, 408, f"0{i + 1}", 82, c, 700)
            s.text(x, 491, title, 41, b.ink, 700)
            s.text(x, 553, note, 25, b.ink)
    s = page("comparison")
    header(s, 4)
    s.text(72, 203, b.metric, 54, b.ink, 700, title=True, serif=serif)
    for i, value in enumerate(b.values):
        color = GOOGLE[i] if b.name == "Google" else b.accent
        phase = f"第 {i + 1} 周" if b.name == "Nike" else f"第 {i + 1} 轮"
        if technical or dark:
            y = 278 + i * 91
            s.text(72, y + 31, phase, 23, b.ink)
            w = 818 * value / max(b.values)
            s.rect(220, y, w, 42, color, fill_opacity=1 if i == 3 else 0.57)
            s.text(1078, y + 32, f"{value}{b.unit}", 28, b.ink, 700)
        else:
            x = 214 + i * 282
            h = 247 * value / max(b.values)
            s.rect(
                x - 92,
                566 - h,
                184,
                h,
                color,
                rx=0 if serif else 9,
                fill_opacity=1 if i == 3 or b.name == "Google" else 0.45,
            )
            s.text(x, 545 - h, f"{value}{b.unit}", 33, b.ink, 700, width=235, center=True)
            s.text(x, 618, phase, 23, b.ink, width=235, center=True)
    s = page("closing")
    artwork(s, b, 640, 189, 101)
    s.text(
        640,
        418,
        b.action,
        min(81, 1080 // len(b.action)),
        b.ink,
        400 if serif else 700,
        title=True,
        center=True,
        serif=serif,
    )
    s.text(640, 514, b.end, 28, b.ink, center=True)
    info = {
        "label": b.name,
        "label_en": b.name,
        "series": "brandTheme",
        "subject": b.title,
        "summary": b.summary,
        "accent": b.accent,
        "roles": ["封面", "关键发现", "步骤说明", "数据比较", "结束页"],
        "direction": b.summary + "保留图形语言和留白。此主题为独立创作的风格参考，"
        "不代表品牌官方发布或授权。不要虚构品牌背书。",
    }
    return save(root, info, slides)
