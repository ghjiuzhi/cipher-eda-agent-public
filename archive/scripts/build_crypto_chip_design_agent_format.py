from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Cm, Pt


OUT = Path("outputs")
OUT.mkdir(exist_ok=True)
DOCX = OUT / "基于大模型的密码芯片设计智能体关键技术研究.docx"


def set_font(run, east="宋体", ascii_font="Times New Roman", size=15, bold=False):
    run.font.name = ascii_font
    run._element.rPr.rFonts.set(qn("w:eastAsia"), east)
    run._element.rPr.rFonts.set(qn("w:ascii"), ascii_font)
    run._element.rPr.rFonts.set(qn("w:hAnsi"), ascii_font)
    run.font.size = Pt(size)
    run.bold = bold


def add_para(doc, text, size=14.2, after=4, line=1.65):
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    p.paragraph_format.first_line_indent = Cm(0.82)
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(after)
    p.paragraph_format.line_spacing = line
    r = p.add_run(text)
    set_font(r, size=size)
    return p


doc = Document()
section = doc.sections[0]
section.page_width = Cm(21)
section.page_height = Cm(29.7)
section.top_margin = Cm(1.75)
section.bottom_margin = Cm(1.1)
section.left_margin = Cm(2.05)
section.right_margin = Cm(2.05)

normal = doc.styles["Normal"]
normal.font.name = "Times New Roman"
normal._element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")
normal._element.rPr.rFonts.set(qn("w:ascii"), "Times New Roman")
normal._element.rPr.rFonts.set(qn("w:hAnsi"), "Times New Roman")
normal.font.size = Pt(11.6)

title = doc.add_paragraph()
title.alignment = WD_ALIGN_PARAGRAPH.CENTER
title.paragraph_format.space_after = Pt(10)
title.paragraph_format.line_spacing = 1.25
r = title.add_run("基于大模型的密码芯片设计智能体关键技术\n研究")
set_font(r, east="黑体", ascii_font="Times New Roman", size=17.2, bold=True)

paragraphs = [
    "密码芯片设计需要同时满足功能正确性、工程可实现性、PPA 指标和物理安全性要求。传统流程依赖工程师在算法理解、RTL 编写、仿真调试、综合分析、约束收敛和侧信道测评之间反复切换，周期长、试错成本高，且 PPA 优化与侧信道防护常常相互牵制。本项目拟研究基于大语言模型的密码芯片设计智能体，使其能够在给定算法描述、目标器件、硬约束和软约束后，自主完成 RTL 设计、仿真、综合、PPA 寻优与侧信道安全修复。",
    "本项目面向 Spartan-7 系列 FPGA 原型验证场景，选取 Xilinx Spartan-7 XC7S50-1CSGA324C 作为典型目标器件。用户输入包括算法自然语言描述、接口时序要求、测试向量、目标频率、资源上限、功耗上限等硬约束，以及尽量低功耗、尽量低资源开销、尽量高吞吐率、便于后续 ASIC 迁移等软约束。智能体根据输入生成 Verilog/SystemVerilog RTL，调用仿真工具完成 testbench 回归，调用综合与实现工具获取时序、功耗、LUT/FF/BRAM/DSP 等报告，并依据日志和报告自动修复语法、功能、时序和协议问题。",
    "项目重点研究“生成—验证—评估—修复—寻优”的自主闭环机制。智能体不仅输出可运行代码，还要理解 EDA 工具反馈，将硬约束作为准入条件，将软约束转化为多目标优化函数，在流水线级数、并行度、资源复用、状态机组织、时钟使能、随机化结构和防护插入位置等设计变量之间迭代搜索，逐步逼近满足约束的 Pareto 优选方案。每轮迭代记录设计修改原因、指标变化和失败证据，形成可复现、可解释的设计轨迹。",
    "在侧信道安全方面，项目依据国家标准《GB/T 37092-2018 信息安全技术 密码模块安全要求》确定密码模块安全要求，测试方法符合行业标准《GM/T 0083-2020 密码模块非侵入式攻击缓解技术指南》以及国际标准《ISO/IEC 17825-2016: Information technology – Security techniques – Testing methods for the mitigation of non-invasive attack classes against cryptographic modules》。智能体在仿真波形、功耗估计或实测采样数据基础上开展泄露检测与攻击评估，识别潜在泄露位置，并通过掩码、隐藏、随机化、平衡化或结构重写等方式修复泄露，再重新进入功能、PPA 和侧信道测评闭环。",
    "本项目的主要创新点体现在约束驱动、工具闭环、安全协同和可解释交付四个方面：从“写 RTL”扩展为读懂算法描述、硬约束和软约束并自主规划设计空间；集成仿真、综合、实现、功耗估计和侧信道分析工具链，使大模型能够基于真实工程反馈迭代；将 PPA 寻优与侧信道泄露修复统一到同一优化流程中，避免单纯追求性能或面积导致安全退化；最终输出 RTL、测试结果、综合报告、侧信道测评报告和设计决策记录，支撑方案评审、复现和工程化。",
]

for text in paragraphs:
    add_para(doc, text, size=11.6, after=2, line=1.22)

doc.save(DOCX)
print(DOCX.resolve())
