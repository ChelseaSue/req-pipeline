---
name: swit
description: >
  汽车电子软件集成测试（SWE.5 / Software Integration and Integration Test）：输入**软件架构设计文档（SAD，
  .docx/.md）+ 组件源码**，按公司模板输出 SWE.5 全套工作产品——测试策略（AU-QR-R&D-050，
  含集成对象）、测试指南（AU-QW-R&D-56）、测试用例（052）、追溯矩阵（022）、测试记录（236）、回归测试记录（237）、
  测试报告（238）。自动判定场景：项目首次测试或 SAD 有变更时输出全套（增量更新，用例 ID 按公司配置管理指南，按产品、项目、组件分别编号，稳定不复用）；
  SAD 未变时只输出记录+报告；用户要求回归时以上一轮测试记录为输入，只输出 237+238、不输出 236。
  执行方案：宿主机 Ceedling+Unity+CMock 真实链接组件、只在边界打桩，gcc -fcallgraph-info×gcov 算函数/调用覆盖率；
  目标机构建产物（链接 map）静态核算 ROM/RAM；需开发板的执行时间/CPU 负载/中断延迟转 SWE.6（判 NA，不判 Pass）。
  无论用户说"做集成测试""SWE.5""软件集成测试用例/记录/报告""集成测试追溯矩阵""集成测试策略/指南""回归测试"
  "测组件接口/时序/状态机""调用覆盖率""software integration test from architecture"，还是问"做集成测试还缺什么输入"，
  都应使用本 skill。区分：sad-generator 产 SAD（本 skill 的输入）；swuv 是 SWE.4 单元验证（对标 SWDD）。
  另有工作台调用模式：软件研发工作台的集成测试任务按任务文件执行，不提问。
  另有交付模式（swit.py release）：测试完成后，按大版本 / 小版本，以上个版本的交付文件为底稿，按本次改动整理软件移交单、
  提测检查单、版本发布管理表、代码评审检查单（AI 预审），签字栏不填；用户说"整理交付文件""出发版文档""出移交单 / 提测单"时使用。
---

# 软件集成测试 SWE.5（SAD + 源码 → 策略/指南/用例/追溯/记录/报告）

## Windows 和 WSL2

下文 `python`、`python3` 均指当前系统的 Python 3.10+。按实际 SKILL.md 位置定位脚本，`$S` 表示同级 scripts 目录。
在 skill 目录可用 `python -m pip install -r requirements.txt` 安装 Python 依赖。配置优先使用带 `/` 的相对路径，含空格的路径加引号。
宿主测试使用当前系统的 Ruby、Ceedling、配套的 GCC/gcov 和 gcovr。WSL2 里先用 `command -v ceedling` 确认命中 Linux 版本。
跨系统使用独立的构建目录，保留用例注册表及基线。旧工程先核对手改配置，再用 `host --project "$P" yml --force` 更新 project.yml 和 swit-gcovr.cfg。
gcov JSON v1 缺少调用记录时，脚本用同一工具的文本输出补齐。工具执行失败时查看本轮日志，不复用旧轮次证据。
完整仓库的安装说明见 `tools/SWE.md`，在仓库根目录运行 `python tools/check_swe.py` 可对五个 skill 做回归验证。

## V 模型定位

```
SWE.2 软件架构设计 SAD  ←→  SWE.5 软件集成测试   ← 本 skill（对标 SAD，不对标 SRS/SWDD）
SWE.3 详细设计 SWDD     ←→  SWE.4 单元验证（swuv）
```
被测对象是**组件之间的接口与交互**：接口参数/返回值跨组件传递是否与架构一致、时序图/状态机定义的动态行为集成后是否按图发生、资源与时序约束是否满足。需求 ID 只是 SAD 带下来的继承属性。

## 模式（先跑 `swit.py status`，不要凭感觉选）

| 模式 | 触发 | 必需输入 | 输出 |
|---|---|---|---|
| `full` | 工作区无基线（项目首次） | SAD、源码、`swit_project.json` | 050 策略（含集成对象）、056 指南、052 用例、022 追溯、236 记录、238 报告 |
| `sad-change` | SAD 锚点内容与基线不同（ingest 后 diff），或纳入集成的组件变了 | 同上 + 基线 | 增量更新 050/056/052/022（保留 ID；新增续号；修改标 stale 需复核；删除标 Obsolete）+ 236 + 238，各文档修订记录自动写变更摘要 |
| `execute` | SAD 未变（或仅格式变化） | 源码 + 用例库 | 236 + 238 |
| `regression` | **用户明确要求回归** | **上一轮 236/237 xlsx** + 可选代码变更范围/缺陷清单 | 237 + 238，**不输出 236**；检测到 SAD 锚点变化时提示改走 sad-change |

**测什么跟着架构设计走**（2026-12-31 用户确定，架构设计了什么就测什么，不看代码是谁写的）：

| 架构文档里的写法 | 集成测试 |
|---|---|
| BSW / MCAL、外购件，只写选型、配置、用到的接口（接口状态全是「未改变」，没有新建、修改的 API） | 不纳入，在边界打桩 |
| BSW / MCAL、外购件，有「修改」「新建」的接口 | 纳入，只给新建和修改的接口派生用例 |
| 其余组件，包括沿用的平台组件（存储管理、任务调度等） | 纳入 |

- `ingest` 读出每个组件的类型、层、对应需求和 `design`（`config` / `changed` / `own` / 空 = 架构没写），脚本据此派生用例，**不要自己增减**。要改范围：`scope.components` 写明纳入的组件，
  `scope.exclusions` 加 `{"component": 简称, "reason": 原因}` 排除。
- 不纳入的组件自身没有用例，`check` 不算缺用例；我们的组件调用它们的顺序、参数和错误处理照常测。策略的「集成对象」、追溯矩阵的备注和报告结论由脚本写明未纳入的组件、原因和对应需求。
- 范围变了（SAD 没变）`status` 判 `sad-change`：不再需要的用例标 Obsolete、编号保留，重新纳入时恢复原编号和文本。

不单独输出 test objects 文档——集成对象（组件/接口/动态行为/性能/资源四类清单）写进 050 策略的「集成对象」章节。

## 第 0 步 — 输入确认（缺什么就停下来问，不静默降级）

1. **SAD**：Word 编写的 `.docx` 或 sad-generator 的 `.md`，条目带 SAD 自己的编号（按公司配置管理指南 `<产品缩写>-SWAD-<项目>-<组件或 SYS>-00001`；旧 SAD 的 C- / IF- / DB- / RC- / PR- 也认，见 `references/sad-ingest.md`）；`.doc` 自动转换。没有 SAD → 用 AskUserQuestion：先跑 sad-generator（推荐）或停止。不得从源码反推架构锚点冒充 SAD。
2. **项目配置** `swit_project.json`（`swit.py init` 生成骨架；完整示例 `assets/examples/demo_p001.swit_project.json`）：项目名/版本/作者、SAD 路径、模板目录、组件↔源码目录、include、目标机 map、环境差异说明、KPI。
3. **模板目录**：按**文档名称**识别（`scripts/doc_names.py`：软件集成测试用例 / Software Integration Test Cases、软件集成测试记录、回归测试记录、测试报告、追溯矩阵、测试策略、测试指南等，中英文名都认），不按公司文件编号——编号会随体系文件换版而变。同一类找到多份（如两个版本并存）时停下来报出文件名，由人在 `templates.files.<key>` 里指定用哪份，不猜版本。旧配置里的 `templates.patterns.<key>`（通配符）仍然有效。`.doc/.xls` 经 Word/WPS COM 或 LibreOffice 自动转换。
4. **回归**：必须拿到上一轮测试记录 xlsx；可选 `--svn r1:r2` / `--git a..b` / `--changed-files` 与缺陷清单。
5. **语言**：`content_language` en / zh / bilingual，按公司实例惯例（示例项目为英文）。

## 工作流

```bash
# Bash，替换两个占位路径。PowerShell 用 $S="..." 和 $P="..." 赋值。
S="<skill目录>/scripts"
P="<项目>/swit/swit_project.json"
python "$S/swit.py" status  --project "$P"            # 判定模式与应出交付物
python "$S/swit.py" ingest  --project "$P"            # SAD -> ws/sad/arch_model.json（+ 与基线 diff）
python "$S/swit.py" design  --project "$P"            # 锚点 -> 用例注册表 ws/cases/cases.json
#   模型：写 ws/cases/case_text.json -> python "$S/cases/apply_text.py" --project "$P"
python "$S/swit.py" docs    --project "$P"            # 起草 050/056 内容 JSON（模型复核措辞、补项目理由）
python "$S/swit.py" host    --project "$P" yml        # 以及 standins / boundary / probe / skeleton
#   模型：probe 无错后写测试（每个测试函数上方 /* SWIT: SWIT-xxxxx */）
python "$S/swit.py" run     --project "$P" --round 1 --ceedling
python "$S/swit.py" build   --project "$P" --mode full --round 1
python "$S/swit.py" check   --project "$P" --mode full --round 1
```
回归：`regress --previous <上一轮记录.xlsx> --round R1 [--svn ...]` → `run --round R1 --selection --ceedling` → `build --mode regression --rounds 1 R1` → `check --mode regression --rounds 1 R1`。

### 1. ingest（SAD 解析）
`--summary` 看五类锚点计数与告警。规则按**双语章节标题**匹配（不按章节号），默认规则 `assets/sad_profiles/aspice_sad.json`，项目差异放 `sad.extra_anchors` / `sad.profile_overrides`（示例配置里的 BSW、SW Design Limitations、Watchdog、Memory 即为示例）。
- 架构 ID 原样取自 SAD；没有 ID 的条目报 `NO-ID`，**绝不编造**。
- RTE/胶水头里的 `#define 别名 真名` 自动解析，否则跨组件调用会被误判为外部调用。
- **图优先读源码**：PlantUML/Mermaid 源码直接解析；只有图片时（`IMAGE-ONLY`）由模型读 `ws/sad/images/*.png` 与 `diagram_hints`（Visio 形状文字）转写到 `ws/sad/arch_supplement.json`（格式见 assets），`verified:false` 直到人工确认；并建议上游 SAD 附带图源码。
详见 `references/sad-ingest.md`。

### 2. design（用例派生）+ 用例文本
每接口 ≥1 接口测试；每条时序/模式 1 条、每条状态转移 1 条功能测试；资源/性能按处置规则：宿主机节拍用例 / 目标机静态核算 / 集成检查 / 转 SWE.6。
脚本给的是骨架；**具体输入数值、观察点、期望值是模型的工作**：从 SAD 约束表与源码常量取真实数字，等价类与边界写进步骤，`design_method` 只写方法名。`apply_text.py --list-pending` 列出 draft/stale。草稿用例不进交付物（`build` 拒绝，`--allow-drafts` 只出 `_DRAFT` 版式预览）。

### 3. host（宿主机集成环境）
`yml` 生成 project.yml（真实组件进 `:source`）；`standins` 为范围外组件生成**同名替身头**（只含 SAD 原型，support/ 在包含路径最前，遮蔽真实头，由 CMock 打桩）；`probe` 逐文件 `gcc -fsyntax-only` 找缺头/缺类型——循环到无错；`boundary` 列出范围外调用及 SAD 签名；`skeleton` 生成带标记的占位测试。
判据是"使用方拿到的 == 提供方给出的"，不在测试里重算转换公式之外的东西；数值期望取自 SAD/配置。详见 `references/host-integration.md`。

### 4. run（执行与采集）
`check_resources.py` 用被测版本的目标机 map 核算各组件 ROM/RAM 对比 SAD 预算；`collect.py` 按标记把测试结果归到用例（全部测试通过才算通过；TEST_IGNORE/无测试 = 未执行），算函数覆盖、跨组件调用覆盖，列出边界调用与**SAD 未定义的公开函数**（架构漂移）。

### 5. build / check
`build` 按模式出交付物：xlsx 克隆模板（按表头文字定位列、下拉值取模板数据验证）、docx 按标题替换章节正文并复用模板表格；活文档（050/056/052/022）在上一版上更新并追加修订记录。`check` 是发布门禁：草稿、【TBD】/人工填写残留、锚点无用例、NA 误用、SWE.6 用例判 Pass、回归轮输出了 236 等都会 FAIL。full/sad-change 正式构建成功后自动冻结基线。

## 工作台调用模式（验证任务）

**适用**：软件研发工作台「验证 → 软件集成测试」的任务（IT-xxx）。调用方给出任务文件（路径写在提示里），字段：
- `project_file`：`swit_project.json`，工作台已写好 `project`（名称、版本、人员、ID 规则 `id_scheme`、文档版本 `doc_version`）、`sad.path`、`templates.dir`、`sources.root`、
  `sources.component_dirs`（脚本匹配 + 人工选择）、`scope.components`、`scope.exclusions`（带 `component` 的项：不纳入的组件、原因、对应需求）、`target.map_file`、`content_language`、`workspace`、`output.dir`；
- `mode`：工作台用 `status` 判定的模式，回归时为 `regression`；`deliverables_due`：本模式应出的交付物；
- `regression`：回归时的 `previous`（上一轮 236 / 237 记录）、`range`（git 区间，可为空）、`defects`（缺陷清单，可为空）；
- `build_command`：工程编译命令；`out_of_scope`：本次不纳入集成、在边界打桩的组件。

与上面工作流的区别：
- **第 0 步不提问**：输入已由人在工作台确认。工作台写好的键不要改；`include_dirs` / `defines` / `environment_difference` / `kpi`
  等按工程实际补全（编译参数从 `build_command` 或工程文件取）。缺的人工决策项照常写【TBD】，在 `notes` 里列出。
- 先跑 `status` 核对模式：与任务文件不同时以 `status` 为准（回归除外），在 `notes` 里说明。
- 按模式跑完工作流直到 `build` 和 `check`；不修改被测源码和 SAD，工作区以外的文件都不要改。
- 用例文本、测试代码照常由你写；测试失败如实记录，不要为了通过修改期望值。

**完成后**按调用方给的 JSON 返回：`mode`、`rounds`（build / check 用到的轮次）、`summary`、`cases`
（total / executed / passed / failed / na）、`function_coverage`、`call_coverage`（0～1，没有采集给 null）、`resources`、
`failures`、`na`（`id` / `title` / `why`）、`notes`。工作台随后自己检查交付物是否齐全，并重跑一次 `check`。

## 交付模式（测试完成后整理交付文件）

**适用**：集成测试完成后整理本版本的交付文件；工作台集成板块的「整理交付文件」步骤也调用它。调用时要说明三件事：
- 版本类型：大版本 / 小版本；
- 上一个版本基于哪个分支、哪个提交；
- 签字栏不填。

详细规则见 `references/release.md`。

- **文档集**：由模板库 `大版本/`、`小版本/` 子目录里有哪些文档决定，按文件名识别（`assets/release_profile.json`），不按表单编号识别。合格性测试（SWE.6）的记录和报告暂不处理，识别出来后跳过并列出。
- **底稿**：每份文档以上个版本的同类文档为底稿（`--prev-dir`）。版本发布管理表的履历逐版累积；上一版没交付的类别用模板库里的那份。
- **分工**：
  - 脚本：能算的栏目，包括版本号前后对应、文件大小和时间、履历序号、旧版本号换新；
  - 沿用上一版：人决定的栏目（项目编号、IC 位号、勾选项等），列进待确认；
  - agent：变更内容、移交类型、代码评审预审，即草稿里的 `【待填：…】`；
  - 人：CRC of data（J-Flash）、SVN 版本，写 `【TBD】`。
- **缺陷编号**：只从 `上个版本提交..HEAD` 的提交说明里取（`release_facts.json` 的 `defect_ids`）。有就写上，没有只写变更内容。
- **签字**：上一版的签字和章删掉，签字栏留空。

```bash
python "$S/swit.py" release init  --job-dir W --kind 小版本 --version V… --prev-ref B --prev-commit C --templates <模板库> \
       [--prev-dir <上版交付目录>] --repo <仓库> --file <hex> [--set app=A… --set did.F195=0207]
python "$S/swit.py" release facts --job W/release_job.json     # 事实 + 内容草稿 release_content.json
#   模型：只把草稿里的【待填：…】写完（事实在 release_facts.json），其余值不改
python "$S/swit.py" release build --job W/release_job.json     # 填进底稿，存回原格式，文件名换成新版本号
python "$S/swit.py" release check --job W/release_job.json     # 门禁：待填、旧版本号残留、签字图片、履历序号…
```

## 回归依据

SAD 相同仍按 execute 执行当前测试；明确要求回归时使用 regress 选择范围并保留 reasons。Git 或 SVN 查询失败应修复版本范围后重查，不能按无变更处理，也不使用旧轮次选择结果。交叉检查无法映射到组件的改动、公共头、构建宏、接口及桩配置。必要时用 `regress/select.py --include` 补充关联用例，说明证据与纳入理由。记录实际构建版本与本轮结果，区分文档检查、测试通过和未执行项。

## 硬性规则

- **ID**：架构锚点 ID 只取自 SAD；用例 ID 按公司配置管理指南 `<产品缩写>-SWIT-<项目>-<组件或 SYS>-<5 位数>`，产品缩写和项目段取自 `swit_project.json` 的 `project.id_scheme`（`product` / `project`），每个组件各自从 00001 编，跨组件的用例（资源、性能等）用 `SYS`；没有 `id_scheme` 时用旧格式 `SWIT-` + 5 位数字（已有用例注册表保持原格式）。都由注册表分配，永不复用。
- **不伪造结果**：未执行就是"未执行"，不填 0/100%；执行率/通过率分母如实。
- **转 SWE.6 的用例判「用例不适用NA」**并写依据与 SWE.6 引用，不计入执行率/通过率分母，022 中视为已追溯；**绝不判 Pass**。
- **缺陷只由失败的测试或可复现证据确认**，不凭读代码下结论（读代码时注意：过滤注释行的命令会把以 `*` 开头的指针赋值行一起删掉——本 skill 开发时就因此误判过两次"缺陷"，测试一跑即被推翻）。
- 宿主机墙钟时间不作判据：时序以调度节拍计数判定；执行时间/CPU 负载/中断延迟转 SWE.6。
- ROM/RAM 核算必须用**被测软件版本**的目标机构建 map（Debug 与 Release 差异大；map 比源码旧会告警）。
- 人工决策项（组织、进度、样件阶段、ASIL 理由、235 集成记录结论）写【TBD】交给用户，不替人决定。
- 通用性：任何只对某个项目成立的内容进 `swit_project.json` 或 profile，不写进脚本。

## 常见坑（摘要，详见 references）

- MinGW 自带 `adc.h`（ADSI）在大小写不敏感的 Windows 上与 MCAL `Adc.h` 撞名 → 报 `CLSID/GUID` 未知类型：support/ 放 `Adc.h` 替身。
- LIB/驱动头直接 include MCAL/寄存器头（如 `LBTY_int.h`→`Tspc_Port_Ip.h`）：替身只给类型，并记为架构发现。
- 只有头文件的宏组件（如 HSYS/HMEM）在 map 中没有目标文件，按 0 字节计，不是失败。
- 模板数据行的合并单元格可能吞掉一列（238 第 4 节 F:G）：构建器会拆分跨越多个表头列的合并。
- SAD 签名笔误（`Void`、`HSYS_ vidX`）由替身生成器自动修正，修不了的注释掉并列为 SAD 发现。
- 状态转移名来自 `TRANS_A_TO_B` 标签时按首个 `_TO_` 切分，名字可能与图中写法略不同，写用例文本时以图为准。

## 参考资料（按需读）

| 文件 | 内容 |
|---|---|
| `references/sad-ingest.md` | SAD 格式/规则 profile、条目编号规则、读图转写流程、图源码约定 |
| `references/host-integration.md` | Ceedling 集成工程、替身头、标记注释、probe 循环、覆盖率算法、坑 |
| `references/deliverables.md` | 七份交付物的数据来源、计数口径、模板定位、docx 内容 JSON 格式 |
| `references/regression.md` | 回归选择规则、输入记录格式、轮次命名 |
| `references/review-checklist.md` | 发布前自检项与过程规范对应 |
| `references/release.md` | 交付模式：栏目来源、底稿规则、内容 JSON 格式、门禁、勾选框 / 签字图片 / Excel 类型等实现要点 |
| `assets/` | 配置默认值/骨架/示例项目、case_text / arch_supplement / defects 示例、host 头 |
