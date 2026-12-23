# 交付模式（swit.py release）：测试完成后整理本版本的交付文件

用户要求（2026-12-22）：集成测试完成后，按本次改动填写交付文件。调用时说明三件事：
- 版本类型：大版本 / 小版本；
- 上一个版本基于哪个分支、哪个提交；
- 签字栏不填。

## 输入

| 输入 | 说明 |
|---|---|
| `--kind` | `大版本` / `小版本`（也认 `major` / `minor`），对应模板库里的同名子目录 |
| `--templates` | 模板库：`大版本/`、`小版本/` 各放一套交付文件（已填好的实例即可）。子目录里有哪些文档，就出哪些文档。没有子目录时，用目录本身的文档 |
| `--prev-dir` | 上个版本实际交付的文件（可选）。同类文档优先以它为底稿；版本发布管理表的履历逐版累积，必须接着上一版写 |
| `--prev-ref` / `--prev-commit` | 上个版本节点。提交区间 `<提交>..HEAD` 用来提取变更、缺陷编号和改动的文件 |
| `--repo` | 代码仓库（集成分支的 worktree） |
| `--version` | 本次的软件版本号 |
| `--set` | 只写有变化的版本项：`app=`、`boot=`、`hardware=`、`customer_sw=`、`customer_part=`、`did.<名称>=`。没给的沿用上一版，并列进待确认 |
| `--file` | 发布文件（hex 等）。取它的大小、修改时间、MD5、CRC32 |
| 任务文件里的 `integration_test` / `unit_test` | 测试结论，`passed` 为真时代码评审检查单的对应项填「通过」（工作台写入） |

## 文档识别

按文件名识别，规则在 `assets/release_profile.json` 的 `kinds` 里。不按表单编号识别，表单编号会随体系文件换版而变。

| 类别 | 文件名里的词 | 处理 |
|---|---|---|
| `handover` | 移交单 / 移交通知单 / Software Handover | Word |
| `test_request` | 提测检查单 | Word |
| `register` | 版本发布管理 / 版本履历 | Excel |
| `code_review` | 评审检查单 / Review Checklist + 代码 / Code | Excel |
| `qualification` | 合格性测试 | **跳过**（SWE.6 暂不处理），在结果里列出 |

## 栏目的来源

| 栏目 | 来源 | 谁写 |
|---|---|---|
| 变更前软件 / 硬件版本号 | 上个版本的「变更后」值 | 脚本 |
| 变更后软件版本号 | `--version` | 脚本 |
| 变更后硬件版本号 | 给了新硬件版本就写它，否则沿用上一版的写法（通常是 NA） | 脚本，列进待确认 |
| 软件文件大小、最后修改时间 | 发布文件（中英文各自的写法） | 脚本 |
| CRC of data（J-Flash 读取） | 【TBD】。J-Flash 命令行之后再接，先附文件的 MD5 / CRC32 作参考 | 人 |
| SVN 版本（标签格方括号里） | 【TBD】，上传后才有 | 人 |
| 软件存放路径 | 上一版路径里的版本号换成新的 | 脚本，列进待确认 |
| 项目编号、产品名称、IC 位号、配置说明路径、项目等级、紧急程度、PPAP、外壳标签、测具、处理方式 | 沿用上一版 | 脚本，列进待确认 |
| 移交类型 | 按变更内容选：只有修复选 BUG修复；有新增或变更选变更，并替换「此处请填写变更号」；没有上个版本选首版 | agent |
| 修改前 / 修改后内容 | 按上一版的写法写本次变更，APP / BOOT 分组。提交说明里有缺陷编号就带上，没有只写内容。双语文档中英文都写 | agent |
| 必须提交 a–m | 沿用上一版的勾选和版本号，旧版本号换成新的；按 `facts.design_docs` 核对版本 | 脚本 + agent，列进待确认 |
| 履历表新行 | 序号 +1、各版本号（旧值换新值）、发布者沿用、发布时间今天、备注里的 CRC 换成 TBD；版本说明由 agent 写 | 脚本 + agent |
| 发布管理页 | 页名和产品版本换成本版本，日期今天，checksum 写 TBD；新增功能追加到功能清单 | 脚本 + agent |
| 代码评审检查项 | 按检查项文字识别：单元测试、集成测试有结论就填「通过」；合格性测试写 TBD；版本号一致按版本号在代码里能不能找到判定；其余由 AI 审查提交区间的源码改动，结果取下拉值。不通过的写发现，并在缺陷跟踪表加一行（发现阶段写预审） | 脚本 + agent |
| 评审会信息 | 评审日期、评审状态、参与人的预审时间和缺陷数清空；参与人名单、地点、类型沿用 | 脚本 |
| 缺陷跟踪表 | 上一版状态为开放的保留，关闭的去掉，新的预审发现追加 | 脚本 |
| 签字 | 不填。上一版的签字和章（Word 表格里的图片、Excel 签字区的图片）删掉；封面 logo 保留 | 脚本 |

`【待填：…】` 由 agent 写；`【TBD-待补充：…】` 留给人。

## 步骤

```bash
S="<skill目录>/scripts"
python "$S/swit.py" release init  --job-dir <工作目录> --kind 小版本 --version V… --prev-ref <分支> --prev-commit <提交> \
       --templates <模板库> [--prev-dir <上版交付目录>] --repo <仓库> --file <hex> [--set app=A…] [--out <输出目录>]
python "$S/swit.py" release facts --job <工作目录>/release_job.json     # release_facts.json + release_content.json（草稿）
#   agent：把 release_content.json 里的【待填：…】写完（其余值不要改）
python "$S/swit.py" release build --job <工作目录>/release_job.json
python "$S/swit.py" release check --job <工作目录>/release_job.json     # 门禁，失败就回到上一步改
```

用 `--project <swit_project.json> --version V…` 代替 `--job` 时，工作目录是 `ws/release/<版本>/`。

## release_content.json 的格式

```json
{"docs": {
  "test_request": {"fields": {"transfer_type": {"checked": ["变更"], "replace": {"此处请填写变更号": "REQ-003"}},
                              "content_after": ["修改后内容：", "APP:", "修复内容：", "1.DEF-12 风扇堵转不报故障"],
                              "file_size": {"zh": "511 KB (523,914 字节)", "en": "511 KB (523,914 bytes)"},
                              "submissions": {"a": {"yes": true, "version": "V261126207"}}}},
  "register": {"history_row": {"no": 13, "notes": "APP:\n修复内容：\n1.…"}, "manage_title": "【软件版本发布管理V…】",
               "manage": {"app_internal": "A…", "checksum": "【TBD-待补充：…】"},
               "functions_add": [{"no": "FN5", "group": "…", "item": "…", "degree": "全部实现"}]},
  "code_review": {"fields": {"review_version": "V…", "review_date": null}, "clear_meeting": true,
                  "checks": {"1": {"result": "Y-通过adopt", "finding": ""}},
                  "defects_add": [{"reviewer": "预审（AI）", "location": "fan.c:42", "stage": "预审",
                                   "description": "…", "severity": "一般Normal", "status": "开放/Open"}]}},
 "carried": [{"doc": "test_request", "field": "ic", "label": "软件烧录的IC位号", "value": "U9"}],
 "notes": []}
```

- 选项（`choice`）写要勾选的选项名；双语表格的英文选项通过 `choice_aliases` 对应，不用另写。
- 某栏中英文不同时写 `{"zh": …, "en": …}`。
- 多行栏目写行的列表；格内的软回车也按行拆开。

## 门禁（release check）

以下情况判 FAIL：
- 还有 `【待填】`；
- 生成时出了问题；
- 文档缺失；
- 「变更后」类栏目、文件名、页名里残留上个版本的版本号；
- 签字图片没删；
- 履历表序号不连续，或没有追加本版本的一行；
- checksum 还是上个版本的值；
- 评审结果不是下拉值。

TBD、沿用上一版的栏目、跳过的文档只列出，不判失败。

## 实现要点（踩过的坑）

- **转换**：.doc / .xls 先转成 .docx / .xlsx（Word / Excel COM，或 LibreOffice），用 python-docx / openpyxl 填写，再存回原格式。存不回去（WSL 上没有 LibreOffice）时输出 .docx / .xlsx，并在结果里说明。Word 在同一进程里打开第二个文档会报 RPC 错误，每个文件用一个新的 Office 进程。
- **按标签定位**：标签去掉空格后比对（「移 交 类 型」等于「移交类型」），取同一行的下一个**去重后的**单元格。python-docx 按网格列编号，有合并单元格时和 Word 的逻辑单元格对不上。
- **勾选框有两种写法**：字符 `■ □ ☑ ☐`，或 Wingdings 符号（`<w:sym w:font="Wingdings 2" w:char="0052"/>` 是勾选，`00A3` 是未选）。改的时候保持原来的写法。
- **按字符改**：每一处修改都按字符映射改在原来的 run 上，格式不变。「必须提交」清单按条目（`a：`、`j  是否有`、`b：Is there`）切分，英文的「Is there」不是 i 项。
- **按上一版的类型写 Excel**：上一版是文本日期（「2026/11/19」）就写同样格式的文本，是日期就写日期并保留数字格式，是数字就写数字。openpyxl 写入日期时会改单元格格式，导致显示成「####」。
- **合并单元格**：功能清单追加时跳过上一组的合并区。写合并区一律写左上角的单元格。
- **英文表的栏目名**：可能和中文不对应（「修改后内容」的英文是「Revised content」），新模板第一次跑时核对 facts 里每个栏目都读到了。
