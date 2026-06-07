from pathlib import Path

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_ALIGN_VERTICAL
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor


OUT = Path("outputs")
OUT.mkdir(exist_ok=True)
DOCX = OUT / "密码芯片Agent设计项目简介.docx"

BLUE = RGBColor(31, 78, 121)
DARK = RGBColor(23, 43, 77)
MUTED = RGBColor(89, 89, 89)
LIGHT_BLUE = "EAF2F8"
LIGHT_GRAY = "F3F5F7"
BORDER = "C9D3DF"


def set_run_font(run, size=10.5, bold=False, color=None, name="微软雅黑"):
    run.font.name = name
    run._element.rPr.rFonts.set(qn("w:eastAsia"), name)
    run._element.rPr.rFonts.set(qn("w:ascii"), "Calibri")
    run._element.rPr.rFonts.set(qn("w:hAnsi"), "Calibri")
    run.font.size = Pt(size)
    run.bold = bold
    if color is not None:
        run.font.color.rgb = color


def set_para(p, before=0, after=4, line=1.08, align=None):
    fmt = p.paragraph_format
    fmt.space_before = Pt(before)
    fmt.space_after = Pt(after)
    fmt.line_spacing = line
    if align is not None:
        p.alignment = align


def add_text(p, text, size=10.5, bold=False, color=None):
    run = p.add_run(text)
    set_run_font(run, size=size, bold=bold, color=color)
    return run


def shade_cell(cell, fill):
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = tc_pr.find(qn("w:shd"))
    if shd is None:
        shd = OxmlElement("w:shd")
        tc_pr.append(shd)
    shd.set(qn("w:fill"), fill)


def set_cell_margins(cell, top=80, start=120, bottom=80, end=120):
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = tc_pr.first_child_found_in("w:tcMar")
    if tc_mar is None:
        tc_mar = OxmlElement("w:tcMar")
        tc_pr.append(tc_mar)
    for m, v in (("top", top), ("start", start), ("bottom", bottom), ("end", end)):
        node = tc_mar.find(qn(f"w:{m}"))
        if node is None:
            node = OxmlElement(f"w:{m}")
            tc_mar.append(node)
        node.set(qn("w:w"), str(v))
        node.set(qn("w:type"), "dxa")


def set_table_borders(table, color=BORDER, size="6"):
    tbl_pr = table._tbl.tblPr
    borders = tbl_pr.first_child_found_in("w:tblBorders")
    if borders is None:
        borders = OxmlElement("w:tblBorders")
        tbl_pr.append(borders)
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        tag = f"w:{edge}"
        element = borders.find(qn(tag))
        if element is None:
            element = OxmlElement(tag)
            borders.append(element)
        element.set(qn("w:val"), "single")
        element.set(qn("w:sz"), size)
        element.set(qn("w:space"), "0")
        element.set(qn("w:color"), color)


def add_heading(doc, text):
    p = doc.add_paragraph()
    set_para(p, before=8, after=3, line=1.05)
    add_text(p, text, size=12, bold=True, color=BLUE)
    return p


def add_bullet(doc, text, bold_prefix=None):
    p = doc.add_paragraph(style="List Bullet")
    set_para(p, before=0, after=2, line=1.05)
    if bold_prefix and text.startswith(bold_prefix):
        add_text(p, bold_prefix, size=9.7, bold=True, color=DARK)
        add_text(p, text[len(bold_prefix):], size=9.7)
    else:
        add_text(p, text, size=9.7)
    return p


doc = Document()
section = doc.sections[0]
section.orientation = WD_ORIENT.PORTRAIT
section.page_width = Cm(21.0)
section.page_height = Cm(29.7)
section.top_margin = Cm(1.25)
section.bottom_margin = Cm(1.15)
section.left_margin = Cm(1.45)
section.right_margin = Cm(1.45)
section.header_distance = Cm(0.7)
section.footer_distance = Cm(0.7)

styles = doc.styles
normal = styles["Normal"]
normal.font.name = "微软雅黑"
normal._element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
normal._element.rPr.rFonts.set(qn("w:ascii"), "Calibri")
normal._element.rPr.rFonts.set(qn("w:hAnsi"), "Calibri")
normal.font.size = Pt(10.5)
normal.paragraph_format.space_after = Pt(4)
normal.paragraph_format.line_spacing = 1.08

for style_name in ("List Bullet", "List Number"):
    style = styles[style_name]
    style.font.name = "微软雅黑"
    style._element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
    style.font.size = Pt(9.7)
    style.paragraph_format.space_after = Pt(2)
    style.paragraph_format.line_spacing = 1.05
    style.paragraph_format.left_indent = Cm(0.62)
    style.paragraph_format.first_line_indent = Cm(-0.25)

header = section.header.paragraphs[0]
set_para(header, after=0, line=1.0)
header.alignment = WD_ALIGN_PARAGRAPH.RIGHT
add_text(header, "ICer / RTL Agent for Cryptographic Chips", size=8.5, color=MUTED)

footer = section.footer.paragraphs[0]
set_para(footer, after=0, line=1.0)
footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
add_text(footer, "内部项目简介 · 一页纸", size=8.5, color=MUTED)

title = doc.add_paragraph()
set_para(title, after=2, line=1.0)
add_text(title, "题目：面向密码芯片设计的自主迭代 Agent", size=18, bold=True, color=DARK)

subtitle = doc.add_paragraph()
set_para(subtitle, after=7, line=1.12)
add_text(
    subtitle,
    "项目简介：构建一个以大模型 Agent 为核心的密码芯片设计闭环系统，使其能够在给定应用场景、硬约束和软约束后，自动完成 RTL 设计、仿真验证、综合评估、PPA 优化与侧信道安全修复，迭代寻找满足安全测评的最优设计方案。",
    size=10.6,
)

table = doc.add_table(rows=1, cols=2)
table.autofit = False
table.allow_autofit = False
set_table_borders(table)
widths = [Cm(9.0), Cm(9.1)]
for idx, width in enumerate(widths):
    table.columns[idx].width = width
    table.cell(0, idx).width = width
for cell in table.rows[0].cells:
    set_cell_margins(cell, top=110, bottom=110, start=150, end=150)
    cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
    shade_cell(cell, LIGHT_BLUE)

p = table.cell(0, 0).paragraphs[0]
set_para(p, after=2, line=1.08)
add_text(p, "典型应用场景", size=10.4, bold=True, color=BLUE)
p = table.cell(0, 0).add_paragraph()
set_para(p, after=0, line=1.08)
add_text(
    p,
    "面向轻量级物联网安全芯片/边缘安全模块，设计 AES/SM4 等对称密码核心。目标是在指定工艺库、频率、面积、功耗、吞吐率、接口协议和随机数资源约束下，生成可综合、可验证、可量化评估的 RTL，并通过功耗/电磁侧信道测评。",
    size=9.5,
)

p = table.cell(0, 1).paragraphs[0]
set_para(p, after=2, line=1.08)
add_text(p, "核心思想", size=10.4, bold=True, color=BLUE)
p = table.cell(0, 1).add_paragraph()
set_para(p, after=0, line=1.08)
add_text(
    p,
    "把芯片设计过程抽象为“生成-验证-评估-修复-寻优”的闭环：Agent 根据任务约束提出结构方案，调用 EDA 工具链获得真实反馈，再基于仿真日志、综合报告、PPA 指标和侧信道分析结果自动修改 RTL 与微结构。",
    size=9.5,
)

add_heading(doc, "Agent 闭环能力")
for text, prefix in [
    ("RTL 设计与修复：根据算法规范、接口约束和测试向量生成 Verilog/SystemVerilog，自动修复语法、功能、时序和协议问题。", "RTL 设计与修复："),
    ("仿真与综合：调用仿真器完成 testbench 回归，调用综合工具获得面积、频率、功耗和关键路径报告。", "仿真与综合："),
    ("PPA 优化寻优：在流水线级数、并行度、资源复用、S-box 实现、门控时钟等设计变量中搜索 Pareto 最优点。", "PPA 优化寻优："),
    ("侧信道防护与修复：执行 TVLA、CPA/DPA 等泄露评估，针对泄露位置引入掩码、隐藏、随机化或结构重写，并重新验证。", "侧信道防护与修复："),
]:
    add_bullet(doc, text, prefix)

add_heading(doc, "约束输入与评价指标")
matrix = doc.add_table(rows=4, cols=3)
matrix.autofit = False
matrix.allow_autofit = False
set_table_borders(matrix)
col_widths = [Cm(3.2), Cm(7.4), Cm(7.4)]
headers = ["维度", "硬约束（必须满足）", "软约束（优化目标）"]
for i, text in enumerate(headers):
    cell = matrix.cell(0, i)
    cell.width = col_widths[i]
    shade_cell(cell, LIGHT_GRAY)
    set_cell_margins(cell, top=90, bottom=90, start=120, end=120)
    p = cell.paragraphs[0]
    set_para(p, after=0, line=1.0, align=WD_ALIGN_PARAGRAPH.CENTER)
    add_text(p, text, size=9.2, bold=True, color=DARK)

rows = [
    ("功能与实现", "算法结果正确；接口协议通过；RTL 可综合；时钟频率达到目标。", "减少关键路径；提高吞吐率；降低控制复杂度。"),
    ("PPA", "面积/功耗不超过预算；综合无 latch、无严重时序违例。", "在面积、功耗、性能之间寻找 Pareto 前沿。"),
    ("安全测评", "TVLA |t| 小于阈值；CPA/DPA 攻击成功率低于要求。", "最小化防护开销，同时保持可验证性和可复现性。"),
]
for r, row in enumerate(rows, start=1):
    for c, text in enumerate(row):
        cell = matrix.cell(r, c)
        cell.width = col_widths[c]
        set_cell_margins(cell, top=80, bottom=80, start=120, end=120)
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        p = cell.paragraphs[0]
        set_para(p, after=0, line=1.02, align=WD_ALIGN_PARAGRAPH.CENTER if c == 0 else None)
        add_text(p, text, size=8.8, bold=(c == 0), color=DARK if c == 0 else None)

add_heading(doc, "预期产出")
for text, prefix in [
    ("自动化设计平台原型：支持从任务描述到 RTL、验证日志、综合报告和侧信道报告的闭环执行。", "自动化设计平台原型："),
    ("密码芯片基准案例：形成 AES/SM4 轻量级核心的多版本设计库，记录每轮修改原因和指标变化。", "密码芯片基准案例："),
    ("可解释优化报告：输出候选设计的功能正确性、PPA、泄露评分、防护开销和最终推荐理由。", "可解释优化报告："),
    ("评测结论：证明 Agent 能在硬约束内自主迭代，并在软约束下逼近更优 PPA/安全折中。", "评测结论："),
]:
    add_bullet(doc, text, prefix)

closing = doc.add_paragraph()
set_para(closing, before=3, after=0, line=1.05)
add_text(closing, "一句话目标：", size=10, bold=True, color=BLUE)
add_text(closing, "让 Agent 不只会“写 RTL”，而是能像初级芯片设计工程师一样读约束、跑工具、看报告、修漏洞、做取舍，并交付通过功能、PPA 与侧信道安全评测的密码芯片设计。", size=9.7)

doc.save(DOCX)
print(DOCX.resolve())
