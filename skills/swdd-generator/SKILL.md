---
name: swdd-generator
description: 软件详细设计文档（SWDD）生成工具：根据嵌入式 C 模块源码生成、评审或增量更新符合 ASPICE / ISO 26262 的软件详细设计，包括函数接口、静态图、时序图、流程图、External / Internal 函数设计、037 文档与 042 组件到单元追溯矩阵。用户要生成软件详细设计文档、模块设计文档、函数接口设计，画静态图、时序图、流程图，按模块增量更新 SWDD，或出 SAD 组件到详设单元的追溯矩阵时使用。另有增量更新模式（调用方指定模块，未改动函数编号不变）、工作台调用模式、工作台验收修改模式和工作台追溯整理模式（只照抄已写明的单元与所属组件）。
---

# 软件详细设计

## Windows 和 WSL2

下文 `python`、`python3` 均指当前系统的 Python 3.10+。按实际 SKILL.md 位置定位脚本，`$S` 表示同级 scripts 目录。
在 skill 目录可用 `python -m pip install -r requirements.txt` 安装 Python 依赖。配置优先使用带 `/` 的相对路径，含空格的路径加引号。
渲染前可运行 `python "$S/extract_diagrams.py" --check-tools`。有图未渲染时脚本删除旧 PNG 并返回 1。WSL2 使用 Linux 版 Node、浏览器、Java 和 Cairo。
Windows 可把 PlantUML JAR 完整路径放入 PATH，优先使用 `PLANTUML_JAR`。切换系统或源码路径后重建 cscope 索引。
完整仓库的安装说明见 `tools/SWE.md`，在仓库根目录运行 `python tools/check_swe.py` 可对五个 skill 做回归验证。

## 按任务选择流程

以任务文件明确的范围、输入、输出及已有决定为准。以下各模式的字段和交付约定见 [工作台及增量流程](references/workbench.md)，只读对应章节。

- 工作台追溯整理模式（`trace_job.json`）只转录现有关系，不改原文、不推断、不生成新编号。完成后停止。
- 工作台验收修改模式（`revise_job.json`）仅落实意见和必要的一致性修改，不改无关内容。
- 工作台调用模式（`design_job.json`）按指定模块处理，只写输出目录内的 Markdown 和图源。已有文档走增量规则。
- 增量更新模式使用调用方指定的模块、路径及文档前缀，不重新搜索或重复确认。
- 独立新建时读 [模块发现](references/discovery.md)。单独渲染或转换时直接读 [导出](references/export.md)。

## 生成与修改

1. 阅读 [强制规范](references/SWDD_Mandatory_Requirements.md) 和 [设计规则](references/design-rules.md)。按章节查 [字段、图例与示例](references/chapters.md)。用户给了软件详细设计模板时先运行 `python "$S/template_diff.py" <模板> --show`，**以模板为准**：章节、标题、表的列和编写要求与本 skill 的规则不同的，照模板写（做法见 [导出](references/export.md) 的「模板优先」）。模板里的示例只说明写哪些方面、用什么格式，不照搬内容。示例中的产品名、文件路径和模块名不代表实际工程。
2. 对照编译宏、源码、回调注册和调用者，区分生效分支、停用代码及未能确认的路径。调用关系按 `call_graph.py` 生成的调用关系表写（用法见 [cscope 说明](references/cscope_usage.md)，工作台给了表就直接用），只对表里标了 `review` 和 `dead` 的函数读源码确认。cscope 是必需工具：没有时停止，不用文本搜索代替；独立使用时先请用户安装，非交互模式写明原因返回。
3. 逐函数推导设计并直接编写正文、图源和表格。脚本只用于分析、校验及转换。核对 SAD 中组件归属、接口方向、时序及约束，设计差异按当前模式记录。修改后检查调用者、关联图和追溯表。
4. 依据 [交付检查](references/verification.md) 验证本次范围。2.4.2 单元与 2.7/2.8 函数应双向一致，分支出边在各自函数内连续编号。若同级 swuv 已安装，运行 `python "$S/../../swuv/scripts/parse_swdd.py" <文档.md> --summary` 回读。记录失败或未验证的项。
5. 单独请求交付文档时按导出指南执行，工作台渲染和套壳由调用方完成。写完运行 `call_graph.py --check` 核对单元划分和静态图。矩阵用 `build_trace_matrix.py`，不把“已引用”写成“设计已验证”。

## 编号与历史

按公司配置管理指南使用 `ids.prefix` 和 5 位序号，旧项目沿用旧格式。以当前发布版为冻结起点，不恢复更早的编号。章节及图号可以调整，存活函数 Unit ID 保持不变。删除只停用，新增从同前缀历史最大号之后分配。确认同一对象改名时保留 ID。未改动函数的分支编号保持不变。

更新和验收前保留原文快照，在允许的工作目录核对候选稿，成功后再替换。仅修改 SWDD 时可执行以下命令。确认改名用 `--rename Old=New`，可重复给出。

```sh
python "$S/check_units.py" baseline.md candidate.md --record
python "$S/check_units.py" baseline.md candidate.md
```

脚本将停用 ID 存入候选 Markdown 末尾的隐藏注释，Word 导出忽略该注释。只读评审省略 `--record`。遇到存量引用损坏、歧义或缺少基线，报告差异及待核事项，不静默重编。只整理矩阵时不写登记信息。
