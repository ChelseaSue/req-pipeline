#!/usr/bin/env python3
"""Draw the AUTOSAR layered-architecture figure (SAD 7.2.1 main figure) from a JSON config.

Why a script instead of PlantUML: PlantUML `package` diagrams can only stack boxes; they cannot express
the layout an AUTOSAR review needs — BSW / OS / CDD stacks side by side inside the BSW region, MCAL ‖ AMAL
at the bottom, a Library column on the right, an ASIL-partition column next to the SWC tiers. The
dependency relation itself still lives in the SAD as a PlantUML block + legal-edge table (that is what
layer_check.py reads); this figure is the human-readable layout view.

Layer names are AUTOSAR-standard and fixed here. Everything project-specific — SWC names, BSW modules,
device drivers, phase/sourcing tags, which items are additions relative to a platform team's design
(`star`) — comes from the config. Optional parts (ASIL column, customer-adaptation tier, config columns,
CDD stack, AMAL, OS adapter) are simply omitted from the config when the project does not have them; the
layout reflows.

Usage:
  python3 draw_autosar_arch.py <arch.json> --out <figure.png>
  python3 draw_autosar_arch.py --example > arch.json      # dump an example config to start from

Module entries are ["Name", "one-line description"], plus an optional third element:
  true  = star, an addition relative to the platform team's design (red dashed, ★)
  "new" = added/changed relative to the previous version of this document (teal dashed, ◆)

Product-line options: `customer` (tier beside the platform tier), `config_upper` / `config_lower`
(configuration column split at the RTE), `zones` (application / basic software brackets on the left).
"""
import argparse
import json
import sys

EXAMPLE = {
    "_comment": "示例配置，名称全是占位名，必须按本项目输入替换；用不到的键直接删掉"
                "（asil / customer / config_upper / config_lower / zones / cdd / mcal.right 等都可省略）。",
    "title": "<产品线名称> 分层软件架构",
    "rule": "规则：SWC 只经 RTE 访问下层；产品 SWC → 平台 SWC 单向；产品应用与客户适配互不依赖；"
            "RTE 访问硬件只经 IoHwAb 与 CDD Server；MCAL ‖ OS 平级",
    "zones": {"upper": "应用软件", "lower": "底层软件"},
    "product": {"title": "产品应用 SWC · 产品专有（QM）", "tag": "换产品 = 替换本档", "cols": 4,
                "modules": [["Prd_Cmd", "指令仲裁"], ["Prd_Mode", "工作模式"], ["Prd_FuncA", "业务功能 A"],
                            ["Prd_FuncB", "业务功能 B"], ["Prd_FuncC", "业务功能 C"], ["Prd_FaultPolicy", "组合降级策略"],
                            ["Prd_Status", "状态汇总"], ["Prd_EngMode", "工程模式"]]},
    "platform": {"title": "平台应用 SWC · 跨产品复用（QM）", "tag": "参数由配置注入", "cols": 4,
                 "modules": [["Plt_PwrMon", "电压监控"], ["Plt_Sense", "模拟量采集"], ["Plt_DigIn", "数字输入去抖"],
                             ["Plt_LoadAct", "负载+强制控制"], ["Plt_Motor", "电机"], ["Plt_FaultAgg", "故障聚合+抑制"],
                             ["Plt_DiagApp", "通用诊断"], ["Plt_ModeMgr", "系统模式"]]},
    "customer": {"title": "客户适配 SWC", "cols": 1,
                 "modules": [["Cst_ComAdapt", "信号 / 故障码映射", "new"], ["Cst_DiagAdapt", "DID / DTC / 安全算法", "new"]]},
    "asil": {"title": "ASIL 分区",
             "text": "按产品 HARA 启用\n\n需 OS-Application\n+ MPU 分区\n\n跨分区通信用 E2E\n\n本项目：不涉及"},
    "rte": "RTE　（S/R · C/S 端口 · Com 信号映射 · 服务端口 · Runnable→任务映射 · SchM）",
    "bsw": {"title": "AUTOSAR BSW 栈", "tag": "一期 · 外购",
            "services": {"cols": 3, "modules": [["EcuM BswM ComM", "模式管理", True], ["LinSM WdgM", "LIN 状态 / 看门狗", True],
                                                 ["Com PduR", "信号 / 路由"], ["Dcm Dem Det", "诊断 / DTC"],
                                                 ["FiM", "故障→功能抑制", True], ["NvM  Csm", "存储 / 加密"]]},
            "iohwab": {"title": "IoHwAb · 平台自研", "star": True, "cols": 2,
                       "modules": [["IoHwAb_Ain", "模拟输入"], ["IoHwAb_Dio", "数字 IO"], ["IoHwAb_Power", "板级电源"],
                                   ["IoHwAb_PwrStage", "功率通道→CDD"]]},
            "ecual": {"cols": 2, "modules": [["LinIf LinTp", "LIN 变体"], ["CanIf CanTp", "CAN 变体"],
                                              ["MemIf Fee", "存储抽象"], ["CryIf  WdgIf", "加密 / 看门狗"]]}},
    "os": {"title": "OS 栈", "tag": "",
           "adapter": ["AOAL", "AUTOSAR OS 接口适配\n二期 · 平台自研"],
           "kernels": [["FreeRTOS", "一期"], ["Autosar\nOS", "二期"], ["自研 OS", "二期"]]},
    "cdd": {"title": "CDD 栈", "tag": "一期 · 自研",
            "server": [["CDD Server", "CddSrv_Motor\n（RTE 可见的电机服务）"]],
            "drivers": {"title": "CDD IF · 器件驱动 / 算法", "cols": 2,
                        "modules": [["CDD_MotorAlg", "电机算法核"], ["CDD_DevA", "多路功率驱动"],
                                    ["CDD_DevB", "电机预驱"], ["CDD_Sbc", "系统基础芯片"]]}},
    "mcal": {"left": {"title": "AUTOSAR MCAL · <MCU 型号>", "tag": "一期 · 外购",
                      "content": ["Mcu Port Dio Adc Pwm Gpt Spi Can Lin Uart Wdg Fls Crypto", ""]},
             "right": {"title": "AMAL", "tag": "二期 · 无 AUTOSAR MCAL 的芯片",
                       "content": ["SDK / DriverLibrary", "厂商提供（外购）"]}},
    "config_upper": {"title": "应用配置", "tag": "配置工具",
                     "modules": [["产品功能包", "功能开关 · 算法变体\n阈值 / 时间\n故障→功能抑制矩阵"],
                                 ["客户包", "信号映射 · 取值表\n故障码 / DTC / DID\n版本标识"]]},
    "config_lower": {"title": "硬件配置", "tag": "配置工具",
                     "modules": [["板级包", "逻辑负载→器件通道\n采样换算表\n硬件版本差异"],
                                 ["对象包", "电机等电参数\n曲线 · 算法库版本"]]},
    "library": {"title": "公共库 Library", "tag": "无需配置",
                "modules": [["E2E / CRC", "端到端保护 / 校验"], ["Queue / Std_Types", "队列 / 公共类型"]]},
    "star_legend": "★ 相对基础软件平台方案的补充",
    "new_legend": "◆ 相对上一版新增或修改",
}

K = {  # fill, border
    "prd": ("#FFF1DE", "#E08A1E"), "plt": ("#E6F0FF", "#3B6FC4"), "rte": ("#FFE88A", "#C9A400"),
    "std": ("#E6F6EC", "#2E8B57"), "cdd": ("#F1EAFB", "#7B52B5"), "ven": ("#EFEFEF", "#777777"),
    "xc": ("#FFF9DB", "#B89B12"), "cst": ("#FDE8EE", "#C2416B"), "w": ("#FFFFFF", "#999999"), "region": ("#FBFBF7", "#2E8B57"),
}
STAR = "#D9363E"
NEW = "#0B8A8A"


def draw(cfg, out):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import FancyBboxPatch

    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "WenQuanYi Zen Hei"]
    fig, ax = plt.subplots(figsize=(18, 13.4), dpi=150)
    ax.set_xlim(0, 18)
    ax.set_ylim(0, 13.4)
    ax.axis("off")

    def rect(x, y, w, h, kind, lw=1.4, r=0.08, ls="-", ec=None, fc=None):
        f, e = K[kind]
        ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle=f"round,pad=0,rounding_size={r}",
                                    fc=fc or f, ec=ec or e, lw=lw, ls=ls))

    def t(x, y, s, size=9, weight="normal", color="#222222", ha="center", va="center"):
        ax.text(x, y, s, fontsize=size, fontweight=weight, color=color, ha=ha, va=va, linespacing=1.25)

    def mod(x, y, w, h, it, size=8.6):
        name, sub = it[0], (it[1] if len(it) > 1 else "")
        flag = it[2] if len(it) > 2 else None
        new = flag == "new"
        star = bool(flag) and not new
        rect(x, y, w, h, "w", lw=0.9, r=0.05)
        if star or new:
            rect(x - 0.03, y - 0.03, w + 0.06, h + 0.06, "w", lw=1.4, r=0.06, ls=(0, (3, 2)),
                 ec=NEW if new else STAR, fc="none")
            name = ("◆ " if new else "★ ") + name
        if sub:
            t(x + w / 2, y + h * 0.64, name, size, "bold")
            t(x + w / 2, y + h * 0.28, sub, size - 1.2, color="#555555")
        else:
            t(x + w / 2, y + h / 2, name, size, "bold")

    def grid(x, y, w, h, items, cols, pad=0.1, gap=0.08, size=8.6):
        if not items:
            return
        cols = max(1, min(cols, len(items)))
        rows = (len(items) + cols - 1) // cols
        cw = (w - 2 * pad - (cols - 1) * gap) / cols
        ch = (h - 2 * pad - (rows - 1) * gap) / rows
        longest = max(len(str(it[0])) for it in items)
        if cw / max(longest, 1) < 0.105:          # shrink font when names would touch the box edge
            size = max(6.8, size * cw / (longest * 0.105))
        for i, it in enumerate(items):
            r, c = divmod(i, cols)
            mod(x + pad + c * (cw + gap), y + h - pad - (r + 1) * ch - r * gap, cw, ch, it, size)

    def frame(x, y, w, h, kind, title, tag="", star=False, lw=1.8, title_size=10.5):
        rect(x, y, w, h, kind, lw=lw, r=0.1)
        if star:
            rect(x - 0.04, y - 0.04, w + 0.08, h + 0.08, "w", lw=1.6, r=0.11, ls=(0, (4, 2)), ec=STAR, fc="none")
            title = "★ " + title
        t(x + 0.12, y + h - 0.2, title, title_size, "bold", K[kind][1], ha="left")
        if tag:
            t(x + w - 0.12, y + h - 0.2, tag, 8.2, color=K[kind][1], ha="right")

    lib = cfg.get("library")
    X0 = 2.1
    cfg_up, cfg_low = cfg.get("config_upper"), cfg.get("config_lower")
    has_cfg = bool(cfg_up or cfg_low)
    XC0, XC1 = 15.0, 17.8                          # Library column
    if has_cfg:                                    # config column takes that place, Library becomes a strip
        XG1 = 17.15 if lib else 17.8
        XG0 = XG1 - 2.6
        X1 = XG0 - 0.2
        XC0 = 17.3
    else:
        X1 = 14.7 if lib else 17.8
    W = X1 - X0

    prd, plat, asil = cfg.get("product"), cfg.get("platform"), cfg.get("asil")
    cust = cfg.get("customer") if plat else None
    yA, hA = 10.62, 2.05
    yP, hP = 8.78, 1.7
    yR, hR = 8.15, 0.48
    yB0, yB1 = 2.28, 7.98
    yM, hM = 0.72, 1.42

    # left labels
    labels = [(yA + hA / 2, "产品应用层", "产品 SWC", False),
              (yP + hP / 2, "平台应用层" + (" ★" if plat and plat.get("star") else ""), "平台 SWC",
               bool(plat and plat.get("star"))),
              (yR + hR / 2, "RTE", "", False), (6.55, "服务层", "Services", False),
              (3.85, "ECU 抽象层", "ECU Abstraction", False), (yM + hM / 2, "MCAL 层", "", False)]
    for y, a, b, red in labels:
        if a.startswith("平台应用层") and not plat:
            continue
        t(1.0, y + (0.13 if b else 0), a, 11, "bold", STAR if red else "#333333")
        if b:
            t(1.0, y - 0.2, b, 8.5, color="#777777")
    zones = cfg.get("zones")
    if zones:
        for z0, z1, s in ((yP, yA + hA, zones.get("upper", "应用软件")), (yM, yB1, zones.get("lower", "底层软件"))):
            ax.plot([0.12, 0.0, 0.0, 0.12], [z1, z1, z0, z0], color="#555555", lw=1.3)
            ax.text(-0.28, (z0 + z1) / 2, s, fontsize=13, fontweight="bold", color="#444444",
                    ha="center", va="center", rotation=90)
        ax.set_xlim(-0.6, 18)
    ax.plot([1.85, 1.75, 1.75, 1.85], [yB1 - 0.03, yB1 - 0.03, yB0 + 0.02, yB0 + 0.02], color="#555555", lw=1.2)
    t(1.62, (yB0 + yB1) / 2, "BSW", 10, "bold", "#555555", ha="right")

    # SWC tiers + ASIL column
    swc_w = W * 0.83 if asil else W
    if asil:
        ax0 = X0 + swc_w + 0.12
        aw = W - swc_w - 0.12
        top = yA + hA
        bot = yP if plat else yA
        rect(ax0, bot, aw, top - bot, "w", lw=1.4, r=0.1, ls=(0, (4, 2)), ec="#C0392B", fc="#FFF7F7")
        t(ax0 + aw / 2, top - 0.25, asil.get("title", "ASIL 分区"), 10, "bold", "#C0392B")
        t(ax0 + aw / 2, (bot + top) / 2 - 0.2, asil.get("text", ""), 8.3, color="#8E3B35")
    if not plat:                                   # product tier takes both rows
        yA, hA = yP, yA + hA - yP
    if prd:
        frame(X0, yA, swc_w, hA, "prd", prd["title"], prd.get("tag", ""), prd.get("star", False))
        grid(X0, yA, swc_w, hA - 0.38, prd["modules"], prd.get("cols", 7))
    if plat:
        plat_w = swc_w * 0.72 if cust else swc_w
        frame(X0, yP, plat_w, hP, "plt", plat["title"], plat.get("tag", ""), plat.get("star", False))
        grid(X0, yP, plat_w, hP - 0.38, plat["modules"], plat.get("cols", 8))
        if cust:
            cx, cw = X0 + plat_w + 0.12, swc_w - plat_w - 0.12
            frame(cx, yP, cw, hP, "cst", cust["title"], cust.get("tag", ""), cust.get("star", False))
            grid(cx, yP, cw, hP - 0.38, cust["modules"], cust.get("cols", 1))

    # RTE
    rte_w = (XG1 - X0) if has_cfg else W           # RTE bar also splits the config column
    rect(X0, yR, rte_w, hR, "rte", lw=1.6, r=0.06)
    t(X0 + rte_w / 2, yR + hR / 2, cfg.get("rte", "RTE"), 10.5, "bold", "#6B5600")

    # BSW region: BSW stack | OS stack | CDD stack
    rect(X0, yB0, W, yB1 - yB0, "region", lw=1.8, r=0.1)
    bsw, osc, cdd = cfg.get("bsw", {}), cfg.get("os"), cfg.get("cdd")
    shares = [0.585, 0.19, 0.225] if cdd else [0.78, 0.22, 0]
    if not osc:
        shares = [shares[0] + shares[1], 0, shares[2]]
    inner = W - 0.24 - 0.12 * (sum(1 for s in shares if s) - 1)
    widths = [inner * s for s in shares]
    x = X0 + 0.12
    fy, fh = yB0 + 0.12, yB1 - yB0 - 0.24

    bx0, bw = x, widths[0]
    frame(bx0, fy, bw, fh, "std", bsw.get("title", "AUTOSAR BSW 栈"), bsw.get("tag", ""), lw=1.3)
    ys0, ys1 = 5.25, 7.5
    sv = bsw.get("services", {})
    grid(bx0, ys0, bw, ys1 - ys0, sv.get("modules", []), sv.get("cols", 3), size=8.4)
    ax.plot([bx0 + 0.1, bx0 + bw - 0.1], [ys0 - 0.06, ys0 - 0.06], color="#9BC8AE", lw=1, ls=(0, (3, 2)))
    ye0, ye1 = 2.48, 5.12
    io, ec = bsw.get("iohwab"), bsw.get("ecual", {})
    ex = bx0
    if io:
        iow = bw * (0.46 if ec.get("modules") else 1.0) - 0.1
        frame(bx0 + 0.1, ye0 + 0.1, iow, ye1 - ye0 - 0.15, "plt", io.get("title", "IoHwAb"), "",
              io.get("star", False), lw=1.2, title_size=9)
        grid(bx0 + 0.1, ye0 + 0.1, iow, ye1 - ye0 - 0.47, io.get("modules", []), io.get("cols", 2), size=8.2)
        ex = bx0 + 0.1 + iow + 0.02
    grid(ex, ye0, bx0 + bw - ex, ye1 - ye0 + 0.02, ec.get("modules", []), ec.get("cols", 2), size=8.2)
    x += bw + 0.12

    if osc:
        ox0, ow = x, widths[1]
        frame(ox0, fy, ow, fh, "ven", osc.get("title", "OS 栈"), osc.get("tag", ""), lw=1.3)
        top = 7.15
        if osc.get("adapter"):
            mod(ox0 + 0.1, 6.05, ow - 0.2, 1.1, osc["adapter"], size=9)
            top = 5.95
        ks = osc.get("kernels", [])
        if ks:
            first, rest = ks[0], ks[1:]
            if rest:
                mod(ox0 + 0.1, top - 1.5, ow - 0.2, 1.35, first, size=9)
                grid(ox0, 2.4, ow, top - 1.6 - 2.4 + 0.1, rest, len(rest), pad=0.1, size=8.4)
            else:
                mod(ox0 + 0.1, 2.5, ow - 0.2, top - 2.6, first, size=9)
        x += ow + 0.12

    if cdd:
        cx0, cw = x, widths[2]
        frame(cx0, fy, cw, fh, "cdd", cdd.get("title", "CDD 栈"), cdd.get("tag", ""), lw=1.3)
        grid(cx0, 5.95, cw, 1.3, cdd.get("server", []), 1, size=9)
        dr = cdd.get("drivers", {})
        t(cx0 + cw / 2, 5.7, dr.get("title", "CDD IF · 器件驱动 / 算法"), 8.6, "bold", "#7B52B5")
        grid(cx0, 2.45, cw, 3.05, dr.get("modules", []), dr.get("cols", 2), size=8.2)

    # MCAL ‖ AMAL
    mc = cfg.get("mcal", {})
    left, right = mc.get("left"), mc.get("right")
    mw = W * 0.63 if right else W
    if left:
        frame(X0, yM, mw, hM, "ven", left["title"], left.get("tag", ""), left.get("star", False), lw=1.6)
        mod(X0 + 0.12, yM + 0.12, mw - 0.24, hM - 0.5, left.get("content", ["", ""]), size=9)
    if right:
        frame(X0 + mw + 0.12, yM, W - mw - 0.12, hM, "plt", right["title"], right.get("tag", ""),
              right.get("star", False), lw=1.6)
        mod(X0 + mw + 0.24, yM + 0.12, W - mw - 0.36, hM - 0.5, right.get("content", ["", ""]), size=9)

    # configuration column, split at the RTE
    for part, c0, c1 in ((cfg_up, yP, 10.62 + 2.05), (cfg_low, yM, yB1)):
        if part:
            frame(XG0, c0, XG1 - XG0, c1 - c0, "xc", part.get("title", "配置"), part.get("tag", ""))
            grid(XG0, c0, XG1 - XG0, c1 - c0 - 0.38, part.get("modules", []), 1, size=9.5)

    # Library column (a narrow strip when the config column is present)
    if lib and has_cfg:
        top = 10.62 + 2.05
        rect(XC0, yM, XC1 - XC0, top - yM, "xc", lw=1.8, r=0.1)
        names = " · ".join(str(m[0]).replace("\n", " ") for m in lib.get("modules", []))
        s = lib.get("title", "Library") + (f"（{lib['tag']}）" if lib.get("tag") else "") + ("　" + names if names else "")
        ax.text((XC0 + XC1) / 2, (yM + top) / 2, s, fontsize=9.5, fontweight="bold", color=K["xc"][1],
                ha="center", va="center", rotation=90)
    elif lib:
        top = 10.62 + 2.05
        frame(XC0, yM, XC1 - XC0, top - yM, "xc", lib.get("title", "Library"), lib.get("tag", ""))
        grid(XC0, yM + 0.05, XC1 - XC0, top - yM - 0.45, lib.get("modules", []), 1, size=9)

    # legend + rule
    ly = 0.18
    items = [("prd", "产品专有"), ("plt", "平台自研·跨产品复用"), ("std", "AUTOSAR 标准 BSW"), ("cdd", "CDD 器件相关"),
             ("ven", "芯片厂商 / OS"), ("xc", "横切")]
    if has_cfg:
        items[-1] = ("xc", "配置 / 公共库")
    if cust:
        items.insert(2, ("cst", "客户适配"))
    for i, (k, s) in enumerate(items):
        rect(X0 + i * 1.95, ly, 0.3, 0.22, k, lw=1.0, r=0.03)
        t(X0 + i * 1.95 + 0.38, ly + 0.11, s, 8.4, ha="left")
    marks = [(cfg.get("star_legend"), STAR), (cfg.get("new_legend"), NEW)]
    marks = [m for m in marks if m[0]]
    for n, (s, c) in enumerate(marks):
        if len(items) == 6 and len(marks) == 1:    # single mark fits on the first legend row
            mx, my = X0 + 6 * 1.95, ly
        else:
            mx, my = X0 + n * 3.9, ly - 0.36
        rect(mx, my, 0.3, 0.22, "w", lw=1.4, r=0.03, ls=(0, (3, 2)), ec=c)
        t(mx + 0.38, my + 0.11, s, 8.4, ha="left", color=c)
    if len(items) != 6 or len(marks) > 1:
        ax.set_ylim(-0.3, 13.4)
    if cfg.get("title"):
        t(X0, 13.2 if not cfg.get("rule") else 13.55, cfg["title"], 14, "bold", ha="left")
        ax.set_ylim(ax.get_ylim()[0], 13.8)
    if cfg.get("rule"):
        t(17.8, 13.2, cfg["rule"], 8.6, ha="right", color="#555555")

    fig.savefig(out, bbox_inches="tight", facecolor="white")
    print("saved", out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("config", nargs="?", help="architecture JSON config")
    ap.add_argument("--out", help="output PNG path")
    ap.add_argument("--example", action="store_true", help="print an example config and exit")
    args = ap.parse_args()
    if args.example:
        sys.stdout.reconfigure(encoding="utf-8")
        print(json.dumps(EXAMPLE, ensure_ascii=False, indent=2))
        return
    if not args.config or not args.out:
        ap.error("need <config> and --out (or --example)")
    with open(args.config, encoding="utf-8") as f:
        draw(json.load(f), args.out)


if __name__ == "__main__":
    main()
