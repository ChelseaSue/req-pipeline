#!/usr/bin/env python3
"""A made-up delivery template library and git repository for trying and testing swit's delivery mode.

Everything is invented (project P1, product X1, people A / B); the forms only carry what the delivery mode reads:
labels, both kinds of check boxes (■ □ and Wingdings symbols), a "must be submitted" list, signature pictures,
a register with a growing history, a comment, a logo, merged cells, a code review checklist with drop-down values.

  sample.py <folder>      -> <folder>/发版文档/{大版本,小版本}/…, <folder>/repo (git), <folder>/fw.hex
"""
from __future__ import annotations

import base64
import io
import subprocess
import sys
from pathlib import Path

import docx
import openpyxl
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from openpyxl.comments import Comment
from openpyxl.drawing.image import Image as XlImage
from openpyxl.worksheet.datavalidation import DataValidation

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==')
OLD = {'software': 'V260101201', 'app': 'A260101201', 'boot': 'B260101101', 'hardware': 'H26010101'}


def sym(run, char):
    s = OxmlElement('w:sym')
    s.set(qn('w:font'), 'Wingdings 2')
    s.set(qn('w:char'), char)
    run._r.append(s)


def word_form(path: Path, handover: bool, version=OLD['software']):
    d = docx.Document()
    d.add_paragraph('软 件 提 测 检 查 单' if not handover else '软 件 移 交 单')
    d.add_paragraph('紧急程度：■紧急  □一般      ■PPAP前 □PPAP后')
    rows = [('移 交 类 型', '□首版  ■BUG修复  □变更  此处请填写变更号     □其他：'),
            ('项 目 编 号', 'P1', '产 品 名 称', 'X1'),
            ('变更前软件版本号（或首版）', 'V260101100', '变更后软件版本号', version),
            ('变更前硬件版本号（或首版）', OLD['hardware'], '变更后硬件版本号', 'NA')]
    if handover:
        rows.append(('软件文件大小', '1 KB (1,024 字节)', '软件文件最后修改时间', '2026年1月1日，10:00:00'))
    rows += [('软件烧录CheckSum值（CRC of data）', '0x1234ABCD'),
             ('软件存放路径 / SVN版本: [12]', f'https://svn.example/rel/{OLD["app"]}/P1_{version}_X1.hex'),
             ('修改前内容：（需列出缺陷编号）', f'修改后内容：\n内部 APP 版本号: {OLD["app"]}'),
             ('必须提交：', ''), ('申请人', '组长')]
    t = d.add_table(rows=len(rows) + 1, cols=4)
    for i, r in enumerate(rows):
        cells = t.rows[i].cells
        if r[0] == '必须提交：':
            whole = cells[0].merge(cells[3])
            whole.text = '必须提交：'
            p = whole.add_paragraph('a：是否有代码同行评审报告   ')
            sym(p.add_run(), '0052')
            p.add_run(f'是  □否 {version}   b：是否有软件测试报告  ')
            sym(p.add_run(), '0052')
            p.add_run('是  ')
            sym(p.add_run(), '00A3')
            p.add_run('否   V1.0   ')
            p2 = whole.add_paragraph('c：是否有需求偏差矩阵    □是 ')
            sym(p2.add_run(), '0052')
            p2.add_run('否            ')
        elif r[0].startswith('修改前'):
            before, after = cells[0].merge(cells[1]), cells[2].merge(cells[3])
            before.text = r[0]
            before.add_paragraph('NA')
            lines = r[1].split('\n')
            after.text = lines[0]
            for line in lines[1:]:
                after.add_paragraph(line)
        elif len(r) == 2:
            cells[0].text = r[0]
            cells[1].merge(cells[3]).text = r[1]
        else:
            for k, v in enumerate(r):
                cells[k].text = v
    sig = t.rows[len(rows)].cells
    sig[0].paragraphs[0].add_run().add_picture(io.BytesIO(PNG))        # the previous version's signature
    t.rows[2].cells[3].paragraphs[0].add_run().add_picture(io.BytesIO(PNG))   # and a stamp next to a value
    d.save(str(path))


def logo(ws, cell='A1'):
    img = XlImage(io.BytesIO(PNG))
    ws.add_image(img, cell)


def register(path: Path, rows: int = 2, version=OLD['software']):
    wb = openpyxl.Workbook()
    r = wb.active
    r.title = '表单格式修订履历表'
    r['A1'] = '修订履历表'
    logo(r)
    h = wb.create_sheet('软件版本履历表')
    logo(h)
    h.append(['【P1】软件版本履历表'])
    h.append(['序号', '项目编号', '内部硬件版本', '内部软件版本', '客户软件版本号', '版本说明', '发布者', '发布时间', '备注'])
    h.append(['例子：1', 'X-0', 'H0', 'APP: A0', 'P0', '示例', 'xxx', '2020/1/1'])
    for n in range(1, rows + 1):
        app = OLD['app'] if n == rows else f'A26010110{n}'
        h.append([n, 'P1', OLD['hardware'], f'APP: {app}\nBOOT：{OLD["boot"]}', f'\nF195：020{n}\nF189:01.02\n',
                  f'APP:\n修复内容：\n{n}.第 {n} 版的修复', 'A', f'2026/1/{n}',
                  f'checksum值:读取CRC of data 0x0000000{n}'])
        for c in range(1, 10):
            h.cell(h.max_row, c).number_format = '@' if c in (8,) else 'General'
    m = wb.create_sheet(f'【软件版本发布管理{version}】')
    logo(m)
    m['A1'] = '【X1】软件版本发布管理表'
    m['A2'], m['C2'], m['E2'] = '项目编号', 'P1', '日期'
    m.merge_cells('A2:B2')
    m.merge_cells('E2:F2')
    import datetime as dt
    m['G2'] = dt.datetime(2026, 1, 2)
    m['G2'].number_format = 'mm-dd-yy'
    m['A3'], m['C3'], m['E3'], m['G3'] = '版本类型', '公司内部版本', '客户软件版本号', '客户零件号'
    m['A4'], m['B4'], m['C4'], m['E4'], m['G4'] = '产品版本', 'App Software Version', OLD['app'], '01.02', 12345678
    m['B4'].comment = Comment('APP 版本说明', 'A')
    m['B5'], m['C5'] = 'Bootloader Software Version', OLD['boot']
    m['B6'], m['C6'] = 'Hardware Version', OLD['hardware']
    m['B7'], m['C7'] = '合成烧录文件checksum值\n（CRC of data）', ' 0x1234ABCD\n'
    m['A9'], m['B9'], m['C9'], m['D9'] = '功能编号', '功能清单', '功能项目', '开发内容'
    m['D10'], m['E10'] = '实现程度', '情况说明'
    m['A11'], m['B11'], m['C11'], m['D11'] = 'FN1', '诊断', '读版本号', '全部实现'
    m['A12'], m['B12'], m['C12'], m['D12'], m['C13'], m['D13'] = 'FN2', '风扇', '开路检测', '全部实现', '故障恢复', '全部实现'
    m.merge_cells('A12:A14')
    m.merge_cells('B12:B14')
    m['E20'] = '保存期限：五年'
    wb.save(str(path))


def review(path: Path, version=OLD['software']):
    wb = openpyxl.Workbook()
    c = wb.active
    c.title = '封面Cover'
    c['A11'] = '软件代码-评审检查单'
    logo(c, 'A2')
    ws = wb.create_sheet('评审检查单Review Checklist')
    ws['A3'], ws['B3'], ws['D3'], ws['E3'] = '工作产品名称\nWork product name', f'P1_{version}软件代码', '工作产品规模（页数/行数/个数）', 1
    ws['F3'], ws['G3'] = '评审\nReview version number', version
    ws['A4'], ws['B4'], ws['D4'], ws['E4'] = '评审日期\nReview date', '2026-01-02', '评审地点', '线上'
    ws['A5'], ws['B5'], ws['E5'], ws['F5'], ws['G5'] = '评审参与人', '角色', '预审时间（小时）', '预审缺陷个数', '会议缺陷个数'
    ws['A6'], ws['B6'], ws['E6'], ws['F6'], ws['G6'] = '甲', '专家', 0.5, 0, 0
    ws['A7'], ws['B7'], ws['E7'], ws['F7'], ws['G7'] = '乙', '作者', 0.5, 0, 0
    ws['A8'] = '评审范围说明'
    ws['A9'], ws['B9'], ws['C9'], ws['E9'], ws['F9'] = '类别', '序号', '检查项', '结果', '评审发现ID或描述'
    items = ['没有递归(即函数不能调用自己)', '是否执行静态验证和单元测试', '是否执行集成测试', '是否执行合格性测试',
             '版本号与软件版本号是否一致']
    for i, it in enumerate(items, 1):
        ws.cell(9 + i, 2, i)
        ws.cell(9 + i, 3, it)
        ws.cell(9 + i, 5, 'Y-通过adopt')
    for i, v in enumerate(['Y-通过adopt', 'N-严重缺陷', 'M-一般缺陷', 'NA-不适用'], 3):
        ws.cell(i, 10, v)
    dv = DataValidation(type='list', formula1='$J$3:$J$6')
    dv.add('E10:E14')
    ws.add_data_validation(dv)
    ws['A16'], ws['E16'], ws['E17'], ws['E18'] = '评审状态', '编制Prepared by：', '评审Reviewed by：', '批准Approved by：'
    for cell in ('F16', 'F17', 'G18'):
        logo(ws, cell)                                                     # the previous version's signatures
    d = wb.create_sheet('评审缺陷跟踪表Defect Tracking Form')
    d.append(['评审缺陷跟踪表'])
    d.append([])
    d.append(['缺陷ID', '评审员', '位置', '发现阶段', '缺陷描述', '严重程度', '确认意见', '修改措施', '责任人', '计划完成时间',
              '修改后版本', '状态'])
    d.append([1, '甲', 'NA', '会议', '接口一致性', '一般', '接受', '补充文档', '乙', '2026.1.9', '下一版本', '开放/Open'])
    d.append([2, '甲', 'NA', '会议', '注释', '一般', '接受', '已改', '乙', '2026.1.9', version, '关闭/Closed'])
    wb.save(str(path))


def git(repo, *args):
    subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True)


def build(root: str | Path) -> dict:
    root = Path(root)
    lib = root / '发版文档'
    for kind in ('大版本', '小版本'):
        (lib / kind).mkdir(parents=True, exist_ok=True)
        word_form(lib / kind / f'P1_{OLD["software"]}_X1软件提测检查单.docx', False)
        register(lib / kind / f'P1_{OLD["software"]}_软件版本发布管理表.xlsx')
    word_form(lib / '大版本' / f'P1_{OLD["software"]}_X1-软件移交通知单.docx', True)
    review(lib / '大版本' / f'P1-Review Checklist - Software Code_{OLD["software"]}.xlsx')
    (lib / '大版本' / 'P1-软件合格性测试报告.xlsx').write_bytes((lib / '小版本' / f'P1_{OLD["software"]}_软件版本发布管理表.xlsx').read_bytes())
    repo = root / 'repo'
    (repo / 'src').mkdir(parents=True, exist_ok=True)
    git(repo, 'init', '-q')
    git(repo, 'config', 'user.name', 't')
    git(repo, 'config', 'user.email', 't@t')
    (repo / 'src' / 'version.h').write_text(f'#define APP_VERSION "{OLD["app"]}"\n', encoding='utf-8')
    git(repo, 'add', '-A')
    git(repo, 'commit', '-q', '-m', 'V260101201')
    prev = subprocess.run(['git', '-C', str(repo), 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
    (repo / 'src' / 'version.h').write_text('#define APP_VERSION "A260101202"\n#define BOOT "B260101101"\n',
                                           encoding='utf-8')
    (repo / 'src' / 'fan.c').write_text('int fan(void) { return 1; }\n', encoding='utf-8')
    git(repo, 'add', '-A')
    git(repo, 'commit', '-q', '-m', '修复 DEF-12 风扇堵转不报故障', '-m', '关联 REQ-003')
    hexf = root / 'fw.hex'
    hexf.write_text(':00000001FF\n', encoding='ascii')
    return {'library': lib, 'repo': repo, 'prev_commit': prev, 'hex': hexf, 'old': OLD}


if __name__ == '__main__':
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(2)
    print(build(sys.argv[1]))
