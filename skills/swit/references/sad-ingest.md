# SAD 解析（scripts/sad/）

## 流程

`extract.py`（docx/md → `sad_ir.json`：标题/段落/表格/代码块/图片顺序块）→ `model.py`（IR + profile 规则 → `arch_model.json`）→ `diff.py`（与基线比对）。

## 条目编号（SAD 自己的稳定编号，不来自 ALM 工具）

不再使用 CodeBeamer（2026-12-20）：SAD 条目的 ID 是 SAD 自己写的稳定编号（sad-generator 生成；手写 Word 照同样规则），
022 追溯矩阵的接口 / 动态行为 / 资源 / 性能 ID 列取的就是它们。编号一经发布冻结，废弃不复用；章节号不能当 ID（插章节就变）。

格式按公司配置管理指南的 ID 规则：`<产品缩写>-SWAD-<平台/客户+项目>-<需求名>-<5 位数>`（如 `HODM-SWAD-GEN-DEMOFW-BTN-00001`）。
需求名是组件缩写，跨组件的条目用 `SYS`；每个需求名各自从 00001 编。旧 SAD 的 `C-XXX` / `IF-001` / `DB-001` / `RC-001` / `PR-001`
同样能读（profile 的 `id_regex` 两种都认）。

| 条目 | 需求名 | 写在哪里 | swit 怎么读 |
|---|---|---|---|
| 组件 | 组件缩写，组件本身是 `00001` | 第 8 章组件小节标题末尾、组件定义表首列 | 标题里按 `id_regex` 找；ID 的需求名段作组件简称（旧格式用整个 `C-XXX`） |
| 接口 | 提供该接口的组件 | 组件 API 表首列「接口ID」（7.2.4 接口设计表同） | API 表里表头为 ID / 编号 / 接口ID 的列 |
| 动态行为 | 所属组件，或 `SYS` | 5.3 / 5.4 状态机、第 9 章各时序的标题末尾 | 标题 |
| 资源消耗 | `SYS`（组件独占的用该组件） | 5.5 共享资源、共享资源保护、7.3 内存消耗的标题末尾 | 标题 |
| 性能需求 | `SYS` | 进程识别、时基识别、中断、循环任务、最坏 CPU 负载、内存大小的标题末尾 | 标题 |

层 / 子系统（第 8 章的二级标题）不需要编号。没有编号的条目 ID 为空、报 `NO-ID`，不编造。
接口按「原型/签名」列（横向 API 表）或 `Syntax:` 行（纵向表）识别，不按标题层级。

## 锚点分类（全部按双语标题正则，见 `assets/sad_profiles/aspice_sad.json`）

- 模块 = 「软件组件 / Software Components」章的子标题；组件 = 模块的子标题，标题前可以写类型（`COTS：…`、`复用：…`）。沿用旧模板、单独叫 Standard / Reused Components 的汇总小节不是组件
- 组件的类型和层 = 标题前缀、组件定义表的「类型」列、所属模块；`design` 由它们和接口状态得出（`model.py` 的 `design_of`），决定集成测试范围，见 `SKILL.md`
- 接口状态 = 「使用的 APIs」服务表的「状态」列（未改变 / 修改 / 新建）；写在「新建/修改 APIs」里的算新建或修改。两处写同一接口时合并成一个
- 接口 = 组件子树里带 `Syntax:`/`原型` 行的表（纵向），或表头含「原型/签名」的横向 API 表
- 使用方 = 各组件「外部接口(依赖) / External Interface(Dependencies)」表第一列里的函数名，经 RTE 别名解析后对到提供方
- 动态行为 = 软件运行模式、软件功能模式（状态机）+ 「时序管理」下的叶子标题（时序）
- 资源消耗 = 共享资源、共享资源保护、内存消耗 + 各组件「资源约束」按模块聚合（`Component Resource Constraint - <模块>`，ID 取模块 ID）
- 性能需求 = 进程识别、时基识别、实时架构下的中断、循环任务、最坏 CPU 负载、内存大小

项目差异：`sad.extra_anchors` 追加规则（`title_regex` / `within_regex` / `in_components` / `aggregate` / `leaf` / `kind`），`sad.profile_overrides` 覆盖任意键。

## 图：源码优先，图片兜底

1. PlantUML（`@startuml…@enduml`，md 代码块或 docx 中连续段落）与 Mermaid（```` ```mermaid ```` 或以 `sequenceDiagram`/`stateDiagram` 开头的段落）直接解析为消息序列/状态转移。
2. 状态转移表：表头含「起始/跳转/条件」或 `[TRANS_A_TO_B] | 条件` 形式的两列表。
3. 只有图片（含 Visio OLE 对象的 EMF/PNG 预览，EMF 自动转 PNG）→ `IMAGE-ONLY`：
   - Claude 读 `ws/sad/images/img_xxx.png`，参考 `arch_model.json` 里该锚点的 `diagram_hints`（嵌入 Visio 的形状文字：生命线、调用名）
   - 按 `assets/arch_supplement.example.json` 写 `ws/sad/arch_supplement.json`（键 = 锚点 ID），`verified: false`
   - 重新 `swit.py ingest`；人工核对后改 `verified: true`
   - 在报告/沟通中建议上游 SAD 附带 PlantUML/Mermaid 源码（推荐写法：图下方放源码代码块，或附录）

## 告警含义

| 代码 | 处理 |
|---|---|
| `NO-ID` | SAD 条目没有编号：按上表补编号（sad-generator 生成的 SAD 自带）；矩阵里显示 NO-ID |
| `DUP-INTERFACE` / `NAME-CASE` | 同一接口出现多次 / 大小写不同写法：先修 SAD |
| `IMAGE-ONLY` / `UNVERIFIED` | 读图转写 / 人工确认 |
| `NO-DIAGRAM` | 动态行为无图无表：只能按文字派生，用例文本要特别说明依据 |
| `NO-COMPONENT-CHAPTER` | 找不到组件章：调整 `components_chapter_regex` |

## 变更比对

`diff.py` 按锚点 key 比较内容哈希（接口：名称/签名/描述/参数/返回/使用方；其余：名称/正文/图/转移；接口状态和组件的 `design` 也比）。解析规则升级后（`model.py` 的 `PARSER`）旧基线会重新比对一次。只改格式不改内容时 status 判 execute。
