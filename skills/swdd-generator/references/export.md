### MD文档更新流程（重要！）

每次更新MD文档后，必须按以下顺序执行：

**1. 更新MD文档**
- 直接编辑MD文件中的mermaid/plantuml代码块

**2. 更新mmd/puml源文件（从MD文档提取）**
- 从MD文档的 ` ```mermaid ` 代码块提取内容，保存为 .mmd 文件
- 从MD文档的 ` ```plantuml ` 代码块提取内容，保存为 .puml 文件

```bash
# 切换到img目录
cd swdd/{模块名}/img

# 从MD文档提取并保存（手动操作）
# 静态图：复制MD中2.4.1章节的mermaid代码 → 保存为 {模块名}_Static_Diagram.mmd
# 动态图：复制MD中2.6章节的plantuml代码 → 保存为 {模块名}_Dynamic_Behavior.puml
# 函数流程图：复制各函数章节的mermaid代码 → 保存为 {模块名}_{函数名}_Flowchart.mmd
```

**3. 重新生成PNG（从mmd/puml渲染）**

```bash
# Mermaid PNG（静态图、函数流程图）
PUPPETEER_EXECUTABLE_PATH=/path/to/chrome-headless-shell \
npx @mermaid-js/mermaid-cli -i {模块名}_Static_Diagram.mmd -o {模块名}_Static_Diagram.png

# PlantUML PNG（动态图）
# ⚠️ 注意：PlantUML直接生成的PNG有大小限制（最大约4000px）
# 必须使用SVG中间格式 + cairosvg转换生成超大PNG，再填充白色背景
plantuml -tsvg -o ./ {模块名}_Dynamic_Behavior.puml
pip3 install cairosvg -q 2>/dev/null || true
python3 -c "
import cairosvg
cairosvg.svg2png(url='{模块名}_Dynamic_Behavior.svg', write_to='{模块名}_Dynamic_Behavior.png')
"
# 填充白色背景（cairosvg转换的PNG可能有透明背景）
python3 -c "
from PIL import Image
img = Image.open('{模块名}_Dynamic_Behavior.png')
if img.mode == 'RGBA':
    background = Image.new('RGB', img.size, (255, 255, 255))
    background.paste(img, mask=img.split()[3])
    background.save('{模块名}_Dynamic_Behavior.png')
    print('Added white background')
"

# 批量更新函数流程图
for func in $(ls *Flowchart.mmd 2>/dev/null); do
    PUPPETEER_EXECUTABLE_PATH=/path/to/chrome-headless-shell \
    npx @mermaid-js/mermaid-cli -i "$func" -o "${func%.mmd}.png"
done
```

**4. 更新Word文档**

```bash
python "$S/md_to_docx.py" --swdd-root ./swdd {模块名}
```

**更新原则：**
- **MD文档是源文件** - 所有图表代码的最新版本必须在MD中
- **mmd/puml是衍生文件** - 从MD文档提取并保存
- **PNG是渲染结果** - 从mmd/puml重新生成
- **Word是最终输出** - 从MD转换，使用最新的PNG

### PNG文件验证流程（重要！）

**⚠️ 动态图PNG必须使用SVG + cairosvg转换生成**
- PlantUML直接生成的PNG有大小限制（最大约4000px）
- 必须使用 `-tsvg` 生成SVG，再用 cairosvg 转换为PNG
- cairosvg转换时会自动处理背景

**如果PNG图片渲染异常，按以下步骤排查和修复：**

1. **检查PNG文件是否存在且有效**
   ```bash
   file swdd/{模块名}/img/{DiagramName}.png
   # 正常输出: PNG image data, xxx x xxx
   # 异常输出: empty 或 cannot open
   ```

2. **检查PNG文件大小**
   ```bash
   ls -la swdd/{模块名}/img/{DiagramName}.png
   # 正常PNG通常 > 1KB
   # 异常PNG可能 = 0 或很小
   ```

3. **如果PNG异常，检查对应的源文件**
   - Mermaid: `swdd/{模块名}/img/{DiagramName}.mmd`
   - PlantUML: `swdd/{模块名}/img/{DiagramName}.puml`

4. **常见的Mermaid语法错误及修复：**
   | 错误 | 原因 | 修复方法 |
   |------|------|---------|
   | `Parse error on line X` | 语法错误 | 检查该行的中文字符、特殊字符 |
   | `Expecting 'TEXT'` | 节点文本包含非法字符 | 简化文本，移除 `()` `{}` `[]` 等 |
   | `Expecting 'PIPE'` | 判断框内有多行条件 | 拆分为多个独立判断 |
   | `flowchart TD` 前有空格 | 格式错误 | 确保 `flowchart` 在行首 |
   | `Start((Start))` 错误 | 应为 `Start([Start])` | 使用正确的括号类型 |

5. **重新生成PNG**
   ```bash
   # Mermaid
   PUPPETEER_EXECUTABLE_PATH=/path/to/chrome-headless-shell \
   npx @mermaid-js/mermaid-cli -i {DiagramName}.mmd -o {DiagramName}.png

   # PlantUML
   plantuml -o ./ {DiagramName}.puml
   ```

6. **如果源文件损坏，从MD文档中提取修复**
   - 从MD文档中的 ` ```mermaid ` 或 ` ```plantuml ` 代码块复制到 .mmd / .puml 文件
   - 修复语法错误
   - 重新生成PNG
   - 确保MD文档中的源码与修复后的源文件一致

### MD转Word文档时的图表识别规则（重要！）

使用 `scripts/md_to_docx.py` 将MD文档转换为Word时，脚本通过以下规则识别图表：

**1. 函数流程图（Mermaid）**
- 匹配模式：`**Figure {编号}: {函数名} Flowchart**`
- PNG文件名：`{模块名}_{函数名}_Flowchart.png`
- 脚本在代码块**之后**查找Figure引用

**2. 静态图（Mermaid）**
- 识别方式：Mermaid代码块之后出现 "2.4.2" 或 "Component Overview Table"
- PNG文件名：`{模块名}_Static_Diagram.png`
- 脚本在代码块**之后**向前查找

**3. 动态图（PlantUML）**
- 识别方式：代码块之前存在 "### 2.6 Dynamic Behavior"
- PNG文件名：`{模块名}_Dynamic_Behavior.png`
- 脚本在代码块**之前**全局搜索

**编写SWDD时的注意事项：**
- **函数流程图**：必须在Mermaid代码块后紧跟或附近有 `**Figure X-Y: 函数名 Flowchart**` 格式的标题
- **静态图**：必须在2.4.1节（Mermaid代码块）之后、2.4.2节（Component Overview Table）之前
- **动态图**：必须在 "### 2.6 Dynamic Behavior" 标题之后的PlantUML代码块中

---

## img 目录文件规范（必须遵守）

每个模块的 `img/` 目录下必须包含以下文件（.mmd 源码 + .png 图片）：

**1. 模块级图表：**
| 文件名 | 说明 |
|--------|------|
| `{Module}_Static_Diagram.mmd` + `.png` | 静态图 |
| `{Module}_Dynamic_Behavior.puml` + `.png` | 动态行为时序图 |

**2. 外部函数流程图（2.7 章节）：**
每个外部函数必须有独立的流程图文件：
- `{Module}_{ExternalFuncName}_Flowchart.mmd` + `.png`
- 例如：`ABBSM_vidMainFunction_Flowchart.mmd` + `.png`

**3. 内部函数流程图（2.8 章节）：**
每个内部函数必须有独立的流程图文件：
- `{Module}_{InternalFuncName}_Flowchart.mmd` + `.png`
- 例如：`AINCU_bInclOutRange_Flowchart.mmd` + `.png`

**生成方式：**
- Mermaid (.mmd → .png):
  ```bash
  npx @mermaid-js/mermaid-cli -i input.mmd -o output.png
  ```
  或使用环境变量指定 Chrome 路径：
  ```bash
  PUPPETEER_EXECUTABLE_PATH=/path/to/chrome-headless-shell npx @mermaid-js/mermaid-cli -i input.mmd -o output.png
  ```
- PlantUML (.puml → .png):
  ```bash
  plantuml -o ./ filename.puml
  ```

**重要提醒：**
- 生成 SWDD 时，必须同步生成所有 img 目录文件
- 不得遗漏任何外部函数或内部函数的流程图
- img 目录文件应与 SWDD 文档同步更新
- 转换Word前必须验证所有PNG文件存在且有效

---

## MD转Word工具

### 转换规则

- Mermaid代码块 → 替换为对应的PNG图片
- PlantUML代码块 → 替换为对应的PNG图片
- 静态图：识别为 `{模块名}_Static_Diagram.png`
- 动态图：识别为 `{模块名}_Dynamic_Behavior.png`
- 函数流程图：识别为 `{模块名}_{函数名}_Flowchart.png`
- 表格：自动解析MD表格并转换为Word表格，会自动过滤分隔行（`---|---|`）和空行

### 表格格式要求

MD文档中的表格必须符合标准Markdown格式：
- 使用 `|` 分隔列
- 表格前后不能有空行（会变成空表格行）
- 确保没有多余的空行混入表格

### 分隔行格式（重要！）

分隔行用于分隔表头和数据行，Word转换时会自动过滤。

**标准分隔行格式：**
```
|---|---|
|---|---|        # 简洁格式
|:--|           # 左对齐
|:---|          # 居中
|---:|          # 右对齐
|-------------| # 多列
```

**分隔行检测规则：**
- 分隔行每个单元格只能包含 `-`（横线）、`:`（对齐标记）、空格
- 不能包含任何字母、数字或其他字符
- 示例：
  - `|-----|` ✓ 正确
  - `|:----:|` ✓ 正确
  - `|---abc---|` ✗ 错误（包含字母）

### 表格续行格式示例（重要！）

**正确格式：**
```
| Enum Name | Member | Value | Description |
|-----------|--------|-------|-------------|
| **EnumName** | ENUM_A | 0 | Description |
| | ENUM_B | 1 | Description |
| | ENUM_C | 2 | Description |
```

**错误格式（会导致空列）：**
```
| Enum Name | Member | Value | Description |
|-----------|--------|-------|-------------|
| **EnumName** | ENUM_A | 0 | Description |
| ENUM_B | 1 | Description |  # 缺少第一列的 |
| ENUM_C | 2 | Description |  # 缺少第一列的 |
```

**续行规则：**
- 第一行：枚举名/结构体名在第一列
- 续行：**必须以 `|` 开头**（`|` 后面紧跟空格或其他内容）
- 如果续行第一个单元格为空，必须写成 `| |` 而不是只有 `|`
- 确保每行列数一致

---

## 输出文件结构

```
./swdd/{模块名}/
├── img/
│   ├── {模块名}_Static_Diagram.mmd
│   ├── {模块名}_Static_Diagram.png
│   ├── {模块名}_Dynamic_Behavior.puml
│   ├── {模块名}_Dynamic_Behavior.png
│   ├── {模块名}_{ExternalFunc}_Flowchart.mmd
│   ├── {模块名}_{ExternalFunc}_Flowchart.png
│   ├── {模块名}_{InternalFunc}_Flowchart.mmd
│   └── {模块名}_{InternalFunc}_Flowchart.png
├── {项目前缀}_{模块名}_Software_Detailed_Design_Document_EN.md
└── {项目前缀}_{模块名}_Software_Detailed_Design_Document_EN.docx
```

## 工具集成

本 skill 自带的通用脚本位于 `$S`，可在任意项目中使用。

### 自带脚本

| 脚本 | 用途 | 命令 |
|------|------|------|
| `md_to_docx.py` | MD → DOCX 转换（自动多级标题编号、嵌入 PNG 图片）；给了 `--template` 时章节、标题和表头按模板，见下 | `python "$S/md_to_docx.py" --swdd-root ./swdd [--template <037模板.doc/.docx>] [模块名]` |
| `extract_diagrams.py` | 从 MD 提取 mermaid/plantuml 并渲染 PNG | `python "$S/extract_diagrams.py" --swdd-root ./swdd --module 模块名` |
| `build_trace_matrix.py` | 按 AU-QR-R&D-042 模板输出追溯矩阵 xlsx（SAD 组件 ↔ 详设单元，正向 + 反向 + 覆盖率），读全部模块的 2.4.2 和 3.3 表 | `python "$S/build_trace_matrix.py" --swdd-root ./swdd --sad <sad.md> --template <042模板.xlsx> --out <软件详细设计追溯矩阵.xlsx>` |

### 外部工具依赖

详细安装指南见 [SETUP.md](../SETUP.md)。

| 工具 | 用途 | 环境变量 |
|------|------|----------|
| **cscope** | **C 函数定义/引用/调用关系分析（查定义、查引用、caller/callee）** | **-**（需先在项目根目录执行 `cscope -bqk` 构建数据库） |
| Java 11+ | 运行 PlantUML | - |
| PlantUML jar | 渲染 .puml → .png | `PLANTUML_JAR` |
| Graphviz (dot) | PlantUML 渲染非序列图依赖 | `GRAPHVIZ_DOT`（可选） |
| Node.js 18+ / npm | 运行 mermaid-cli | - |
| @mermaid-js/mermaid-cli | 渲染 .mmd → .png | `PUPPETEER_EXECUTABLE_PATH`（可选） |
| Python 3.10+ | 运行脚本 | - |
| python-docx, Pillow, CairoSVG, openpyxl | Python 包 | `python -m pip install -r "$S/../requirements.txt"` |

### SWDD 生成完整工作流

1. **生成 MD**：根据源码分析生成 SWDD markdown 文件
2. **提取并渲染图表**：
   ```bash
   python "$S/extract_diagrams.py" --swdd-root ./swdd --module 模块名
   ```
3. **生成 DOCX**：
   ```bash
   python "$S/md_to_docx.py" --swdd-root ./swdd 模块名
   python "$S/md_to_docx.py" --swdd-root ./swdd --template <037模板.doc/.docx> [--version V0.1] 模块名   # 按模板出
   ```
   **模板优先（`--template`）**：Word 的章节、顺序、标题和表的列都跟模板走，封面（标题去掉"模板"，加一行文档标题）、
   修订页（第一行填本稿）、目录、页眉页脚、logo 和标题样式也用模板的，删掉示例正文。页眉的「版本」写 `--version`（草稿 0.Y，默认 V0.1），
   「编制日期 / 日期」写生成当天，「文件编号」留空，封面的发布 / 实施日期写 XXXX-XX-XX，由发布的人填（`doc_fields.py`，与其他 skill 的同名文件一致）。
   没有「组件设计」一章的模板适配不了，报告原因，退出码 3，不出文件。

   动笔前先看，写完核对：
   ```bash
   python "$S/template_diff.py" <模板> --show             # 逐章列出要求、表头、示例；标出 skill 的结构没有、要补写的章节
   python "$S/template_diff.py" <模板> --added            # 只列要补写的章节（JSON）
   python "$S/template_diff.py" <模板> --check <swdd.md>  # errors：没写的章节、表里缺的列；notes：和模板示例一字不差的内容
   ```
   **分清三样**：
   - 要求：逐条照做，和本 skill 的写法不同时听模板的。
   - 格式：标题、表头、表的行名、图的画法照模板。
   - 示例（示例、示例行、示例图）：只说明要写哪些方面、写到多细。里面的名称、数值、判断条件是别的项目的，换成从源码、SAD 和补充资料里得来的内容；
     本模块没有的方面就不写，不为了和示例对齐补一行「NA」，编写要求明确说要写明不适用的除外。拿不准时打开模板看原文和图。

   **Markdown 怎么写**：编号仍按 [强制规范](SWDD_Mandatory_Requirements.md) 的结构，追溯矩阵、调用关系核对和单元验证靠 2.4.2、2.7、2.8、3.3 读取；
   生成 Word 时 `swdd_layout.py` 按模板重排，正文里引用的章节号跟着改。所以：
   - 模板有、本 skill 没有的小节（常见的有单元接口、配置项设计、命名规则、其他）写在所属章的最后（2.8 之后的 `### 2.9 …`，3.4 之后的 `### 3.5 …`），
     多出的章写在文末（`## 4 …`），标题照模板原文。Word 里会放到模板的位置。
   - 模板的表有的列，对应的表一列不少，缺的列补在表里；本 skill 要用的列（Unit ID 等）保留，Word 里排在模板的列后面。
   - 函数的表在 Word 里按模板的行名排列。模板要的行（如参数说明、注意事项）在函数小节里要有内容。
   - 没有依据的写 `【TBD-待补充：具体缺什么】`，不留空，不照抄编写说明。
   - 模板没有的小节（如单元验证准则）不删，Word 里放在该章最后。

   生成 Word 时脚本逐行打印（`  - …`）模板要而文档没有的、文档有而模板没有的内容，交付时告诉用户。
   `template_shell.py` 与 srs-generator、sad-generator 的同名文件必须一致；公司模板不随 skill 发布。

### 新项目启动检查清单

在新项目/新电脑使用前，先跑渲染工具自检 —— 它按当前系统的方式逐个探测，
Windows 与 Linux 通用，不必自己记两套命令：

```bash
python "$S/extract_diagrams.py" --check-tools
```

全部就绪时退出码为 0；缺哪个工具会直接给出该系统对应的安装/配置命令。典型输出：

```
platform: Linux
  mermaid-cli : /usr/bin/mmdc
  chrome      : /home/<user>/tools/chrome-headless-shell-linux64/chrome-headless-shell
  plantuml    : /usr/bin/plantuml
  python pkgs : cairosvg, Pillow OK
all renderers available
```

cscope 与 DOCX 转换不在该自检范围内，另外确认：

```bash
cscope --version                                  # cscope（必须）
python -c "import docx; import PIL; print('OK')"  # python-docx / Pillow
```

**首次使用前必做 — 构建 cscope 数据库**（在项目根目录执行）：
```bash
# Linux / macOS / Git Bash / WSL / MSYS2
find BBS_K311_APP/src BBS_K311_APP/MCAL -type f \( -name "*.c" -o -name "*.h" \) > cscope.files
cscope -bqk
```
Windows PowerShell 版本及完整说明参见 [references/cscope_usage.md](cscope_usage.md)。源码变更后必须重建。
