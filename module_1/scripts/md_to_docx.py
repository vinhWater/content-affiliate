# -*- coding: utf-8 -*-
"""
Chuyển một file Markdown sang Word (.docx).

    python module_1\\scripts\\md_to_docx.py module_1\\HUONG_DAN_VAN_HANH.md
    python module_1\\scripts\\md_to_docx.py vao.md --out ra.docx

Hỗ trợ đúng những gì các tài liệu của Module 1 dùng: tiêu đề #/##/###, đoạn văn,
danh sách gạch đầu dòng và đánh số, bảng |...|, khối mã ```, trích dẫn >, đường
kẻ ---, chữ **đậm** và `mã` trong dòng.

Cần python-docx: pip install python-docx
"""

from __future__ import annotations

import argparse
import pathlib
import re
import sys

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

INLINE = re.compile(r"(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\([^)]+\)|(?<![\w*])\*[^*\s][^*]*\*(?![\w*]))")
CODE = re.compile(r"(`[^`]+`)")
MONO = "Consolas"


def _code_run(par, text: str, bold: bool = False):
    run = par.add_run(text)
    run.font.name = MONO
    run.font.size = Pt(9.5)
    run.font.color.rgb = RGBColor(0xA3, 0x1F, 0x34)
    run.bold = bold
    return run


def add_inline(par, text: str) -> None:
    """Ghi một dòng có **đậm**, *nghiêng*, `mã` và [liên kết](url) vào đoạn văn."""
    for part in INLINE.split(text):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**"):
            # Chữ đậm có thể chứa `mã` bên trong: "**Đổi `request_id`**"
            for sub in CODE.split(part[2:-2]):
                if sub.startswith("`") and sub.endswith("`") and len(sub) > 1:
                    _code_run(par, sub[1:-1], bold=True)
                elif sub:
                    par.add_run(sub).bold = True
        elif part.startswith("`") and part.endswith("`"):
            _code_run(par, part[1:-1])
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            par.add_run(part[1:-1]).italic = True
        elif part.startswith("["):
            m = re.match(r"\[([^\]]+)\]\(([^)]+)\)", part)
            par.add_run(f"{m.group(1)} ({m.group(2)})")
        else:
            par.add_run(part)


def shade(cell, hex_color: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_color)
    tc_pr.append(shd)


def add_table(doc, rows) -> None:
    rows = [r for r in rows if not re.fullmatch(r"\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?", r.strip())]
    cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows]
    width = max(len(r) for r in cells)
    table = doc.add_table(rows=len(cells), cols=width)
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.LEFT
    for i, row in enumerate(cells):
        for j in range(width):
            cell = table.cell(i, j)
            cell.text = ""
            par = cell.paragraphs[0]
            add_inline(par, row[j] if j < len(row) else "")
            for run in par.runs:
                run.font.size = Pt(9.5)
                if i == 0:
                    run.bold = True
            if i == 0:
                shade(cell, "E8EEFE")
    doc.add_paragraph()


def add_code(doc, lines) -> None:
    par = doc.add_paragraph()
    par.paragraph_format.left_indent = Pt(12)
    for k, line in enumerate(lines):
        run = par.add_run(line)
        run.font.name = MONO
        run.font.size = Pt(9)
        if k < len(lines) - 1:
            run.add_break()
    p_pr = par._p.get_or_add_pPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), "F2F4F7")
    p_pr.append(shd)


def convert(md_path: pathlib.Path, out_path: pathlib.Path) -> int:
    lines = md_path.read_text(encoding="utf-8").splitlines()
    doc = Document()
    normal = doc.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(11)

    i, blocks = 0, 0
    while i < len(lines):
        line = lines[i]
        s = line.strip()

        if s.startswith("```"):
            j = i + 1
            code = []
            while j < len(lines) and not lines[j].strip().startswith("```"):
                code.append(lines[j])
                j += 1
            add_code(doc, code)
            i = j + 1
            blocks += 1
            continue

        if s.startswith("|"):
            j = i
            rows = []
            while j < len(lines) and lines[j].strip().startswith("|"):
                rows.append(lines[j])
                j += 1
            add_table(doc, rows)
            i = j
            blocks += 1
            continue

        m = re.match(r"^(#{1,4})\s+(.*)", s)
        if m:
            level = len(m.group(1))
            # # -> Tiêu đề tài liệu, ## -> Heading 1, ### -> Heading 2 ...
            heading = doc.add_heading(level=level - 1)
            add_inline(heading, m.group(2))
            i += 1
            blocks += 1
            continue

        if s in ("---", "***"):
            i += 1
            continue

        if s.startswith(">"):
            par = doc.add_paragraph()
            par.paragraph_format.left_indent = Pt(18)
            add_inline(par, s.lstrip("> ").strip())
            for run in par.runs:
                run.italic = True
            i += 1
            blocks += 1
            continue

        m = re.match(r"^(\s*)[-*]\s+(.*)", line)
        if m:
            style = "List Bullet 2" if len(m.group(1)) >= 2 else "List Bullet"
            add_inline(doc.add_paragraph(style=style), m.group(2))
            i += 1
            blocks += 1
            continue

        m = re.match(r"^\s*\d+\.\s+(.*)", line)
        if m:
            add_inline(doc.add_paragraph(style="List Number"), m.group(1))
            i += 1
            blocks += 1
            continue

        if not s:
            i += 1
            continue

        # Đoạn văn: gộp các dòng liền nhau
        buf = [s]
        j = i + 1
        while j < len(lines):
            t = lines[j].strip()
            if (not t or t.startswith(("#", "|", "```", ">", "- ", "* ")) or t == "---"
                    or re.match(r"^\d+\.\s", t)):
                break
            buf.append(t)
            j += 1
        add_inline(doc.add_paragraph(), " ".join(buf))
        i = j
        blocks += 1

    doc.save(out_path)
    return blocks


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Markdown -> Word")
    parser.add_argument("src")
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    src = pathlib.Path(args.src)
    out = pathlib.Path(args.out) if args.out else src.with_suffix(".docx")
    n = convert(src, out)
    print(f"Đã ghi {out} ({n} khối)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
