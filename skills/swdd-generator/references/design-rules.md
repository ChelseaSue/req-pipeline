## 强制规范（必读，不得违反）

**生成或修改任何 SWDD 前必须先阅读并遵守：** [references/SWDD_Mandatory_Requirements.md](SWDD_Mandatory_Requirements.md)

### SWDD 正文必须由 LLM 直接编制（最高优先级）

**禁止采用“先生成脚本、再由脚本批量生成文档正文”的方式创建或重编 SWDD。** SWDD 的章节文本、Mermaid 静态图/流程图源码、PlantUML 动态图源码、数据表格、函数属性表和 Process Description，必须由 LLM 基于源码、cscope 结果和本 skill 规则逐条推理后，直接写入目标 `.md` 文档。

允许使用工具的边界：
- **允许**：源码检索、cscope 分析、格式校验、图块抽取渲染、PNG 生成、DOCX 转换、编号一致性检查等验证/转换工具。
- **禁止**：编写或运行会自动拼装 SWDD 正文、自动生成章节文本、自动生成 Mermaid/PlantUML 图源码、自动批量填表的文档生成脚本。
- 若已有生成脚本输出与本 skill 冲突，必须以本 skill 为准直接修订 `.md`，不得通过调整生成脚本后重新生成正文来替代人工推理编制。

**核心约束摘要：**
1. **正文直接编制**：不得用文档生成脚本自动生成 SWDD 正文、图源码或表格；必须由 LLM 逐条推理后直接写入 `.md`。且正文只写设计内容本身，**不写生产过程元信息**（由什么工具/脚本/cscope 生成、图源与文件来源、为何选某格式等）。
2. **禁止简化**：不得使用 Same pattern、omitted for brevity、Details omitted 等概括替代具体内容。
3. **一一对应**：每个对外/对内接口、每张图须与源码一致。
4. **2.4 静态图**：须包含本模块全部对外接口及与 Callers/下层的连线；2.4.2 表与 2.7/2.8 一致无遗漏。
5. **2.6 动态图**：须为 PlantUML 序列图；调用链完整，不得越级。
6. **2.7/2.8**：每个函数必须有完整 Mermaid 流程图。
7. **流程图分支编号**：每个判断出边必须用编号+右括号标注，格式 `-->|"1) Y"|` / `-->|"2) N"|`，禁止裸的 `"Y"`/`"N"`。**同一流程图内的所有分支必须连续编号**。
8. **流程图代码语言**：流程图中处理框/判断框必须为实际代码，禁止自然语言或概括描述。
9. **流程图与源码一一对应（重要！）**：
   - 每个流程图必须与源代码逐行对应，不得简化或编造
   - 空函数就是空函数（只有`}`），不能添加任何虚构步骤
   - 变量名、函数调用、赋值语句必须与源码完全一致
   - 禁止添加源码中不存在的操作（如"Clr Alarm"、"Set Status"等泛化描述）
10. **函数分类**：
   - External函数：被外部模块实际调用
   - Internal函数：仅被本模块函数调用

### 编写流程图前的源码分析检查清单（必须逐项完成！）

**每个状态机状态（case）编写流程图前，必须先分析源码：**

```
源码分析模板：
case IS_XXX:
    // 1. 第一个if语句
    if(条件1) {
        操作A;
        操作B;
        return/break;  // ← 关键：是否有return/break？
    }

    // 2. 第二个if语句（独立if，非if-else）
    if(条件2) {        // ← 关键：是否与第一个if互斥？
        操作C;
        操作D;
        return/break;  // ← 关键：是否有return/break？
    }

    // 3. entry & during（赋值语句）
    赋值语句1;
    赋值语句2;

    // 4. 第三个if语句
    if(条件3) {
        操作E;
        return/break;  // ← 关键：是否有return/break？
    }
    break;
```

**关键判断规则：**
| 源码结构 | 流程图绘制 | 示例 |
|---------|-----------|------|
| if后有 **return** | 该动作节点 → 直接到End | ArmingToDisarmed → End |
| if后 **无return**，后面还有代码 | 该动作节点 → 继续连接到下一个检查 | ArmingToIntDiag → ArmingExit2Check |
| if-else（互斥） | Y分支和N分支都画，但不能同时存在 | 判断框有两个分支 |
| 两个独立if（非if-else） | 两个独立的检查路径，后续if的入口需要额外连接 | ArmingExit1 → ArmingToIntDiag → ArmingExit2Check |
| **常量条件 if/while** | **只画实际可达的固定路径**：`if(1)`/`while(1)` 只连接到真路径；`if(0)`/`while(0)` 只连接到假路径；该唯一出边不标编号；禁止画不可能分支或自环 | `do {...} while(0)` 的 `while(0)?` 节点只能直接连到后续代码 |
| **ASSERT(条件)** | **必须作为判断分支**：Y分支继续正常流程，N分支连接到 "ASSERT failure" → End | 见下方 ASSERT 规则 |
| **switch-case** | **每个case和default分支都必须带编号**，格式 `-->\|"N) case值"\|`，编号与其他判断分支统一连续 | 见下方 switch-case 规则 |

### 常量条件 if/while 只画固定可达分支（重要！）

**规则**：源码中的 `if(1)`、`if(0)`、`while(1)`、`while(0)` 是编译期/代码固定条件，不是运行时二选一判断。流程图中必须保留判断框的实际代码表达式，但只能画实际可达的一条路径。由于没有两种及以上分支选择，这条唯一出边**不标注编号，也不标注 T/F/Y/N**。

| 源码条件 | 流程图分支 | 禁止 |
|---------|------------|------|
| `if(1)` | 只画 `-->` 到 if 体 | 禁止画 F 分支；禁止给唯一出边编号 |
| `if(0)` | 只画 `-->` 到后续代码 | 禁止画 T 分支；禁止给唯一出边编号 |
| `while(1)` | 只画 `-->` 到循环体/持续循环路径 | 禁止画 F 分支；禁止给唯一出边编号 |
| `while(0)` | 只画 `-->` 到后续代码 | 禁止画 T 分支或自环；禁止给唯一出边编号 |

**典型场景：`do { ... } while(0)`**
```mermaid
flowchart TD
    Body["actual statements in do block"] --> LoopCheck{"while(0)?"}
    LoopCheck --> Next["next statement after do-while"]
```

**错误做法**：
```mermaid
    LoopCheck{"while(0)?"}
    LoopCheck -->|"1) T"| LoopCheck
    LoopCheck -->|"2) F"| Next
```

**编号要求**：固定路径不参与全图连续编号。例如前一个真正分支编号到 `8)`，中间出现 `while(0)` 的唯一出边不编号，后续真正分支仍从 `9)` 继续。

### switch-case 分支必须全部编号（重要！）

**规则**：switch-case 语句在流程图中表示为判断菱形框，其所有分支（每个 case 值 + default）必须带编号，且与整个流程图的编号体系连续。

**错误做法**：
```mermaid
    SwitchAxis -->|"MC36XX_AXIS_X"| SetX["..."]
    SwitchAxis -->|"MC36XX_AXIS_Y"| SetY["..."]
    SwitchAxis -->|"default"| Next
```
问题：分支没有编号，且判断框文本不明确。

**正确做法**：
```mermaid
    SwitchAxis{"switch(axis)"}
    SwitchAxis -->|"1) MC36XX_AXIS_X"| SetX["_bRegData = 0x01"]
    SwitchAxis -->|"2) MC36XX_AXIS_Y"| SetY["_bRegData = 0x02"]
    SwitchAxis -->|"3) MC36XX_AXIS_Z"| SetZ["_bRegData = 0x03"]
    SwitchAxis -->|"4) default"| Next
```

**要点**：
- 判断框文本使用 `switch(变量名)` 格式，不能只写 `变量名?`
- 每个 case 值和 default 都必须有编号
- 编号与其他 if/else 判断分支连续递增（不单独编号）
- 即使 default 分支只是 break 不做任何事，也必须画出并编号

### ASSERT 必须作为流程图判断分支（重要！）

**规则**：源码中的 `ASSERT(条件)` 不是普通的赋值语句，它是一个**运行时检查**，必须在流程图中体现为判断菱形框，包含 Y/N 两个分支：
- **Y 分支**：条件成立，继续正常流程
- **N 分支**：条件不成立，进入 "ASSERT failure" 处理框 → End

**Mermaid 示例**：
```mermaid
flowchart TD
    PrevStep --> AssertChk{"ASSERT:<br/>pstrRequestSeed != NULL_PTR?"}
    AssertChk -->|"1) Y"| NextStep["正常流程继续"]
    AssertChk -->|"2) N"| AssertFail["ASSERT failure"]
    AssertFail --> End([End])
```

**错误做法**：将 ASSERT 视为普通语句放在处理框中，或直接省略不画。
**正确做法**：将 ASSERT 作为判断菱形框，标注 `ASSERT:` 前缀 + 判断条件，Y/N 分支各有编号。

**验证命令**：
```bash
# 在源码中查找所有 ASSERT 调用
grep -n "ASSERT(" {模块路径}/*.c
# 在对应流程图中确认 ASSERT 作为判断框存在
grep -i "ASSERT" swdd/{模块名}/img/*_Flowchart.mmd
```

### 流程图禁止任何形式的简写/缩写（重要！）

**规则**：流程图中所有标识符、函数调用、条件表达式必须与源码**完全一致**，禁止任何形式的省略或缩写。

**禁止的简写模式：**

| 禁止模式 | 示例（错误） | 正确写法 |
|---------|------------|---------|
| `...` 省略前缀 | `Rte_Write_...BbsLpc7LinFr01_` | `Rte_Write_Cfg_Tx_LPCSystem_LPC7LIN_BbsLpc7LinFr01_` |
| `...` 省略中间路径 | `strFr02...int_mem_ok` | `strFr02.SoundrBattBackedDiag.bits.int_mem_ok` |
| `...` 省略函数参数 | `AesCmacVerify(key, ...)` | `AesCmacVerify(key, len, plain, &authLen, authData, OPT)` |
| `...` 省略中间调用 | `mc_read_regs(X_LSB) ... mc_read_regs(Z_MSB)` | 逐个列出全部6次调用 |
| 范围简写 | `Nr1..Nr4`, `[0..3]`, `u8Index1..7` | 逐个列出每次赋值/调用 |
| 概括性描述 | `Any digit > 0x09?` | `serialUnits > 0x09 \|\|<br/>serialTens > 0x09 \|\|<br/>serialHundreds > 0x09 \|\|<br/>serialThousands > 0x09?` |
| 描述性过程 | `Validate serial BCD digits` | 逐行列出实际的变量提取代码 |
| 半条件省略 | `X < MIN \|\| > MAX` | `X < MIN \|\| X > MAX`（两侧都写完整变量） |

**验证命令**：
```bash
# 检查流程图中是否存在简写
grep -n '\.\.\.' swdd/{模块名}/img/*_Flowchart.mmd
# 应该无输出。如果有 "..." 就是简写。
```

**原因**：详设文档是代码审查和测试的基准，简写会导致：
1. 审查人员无法确认是否与源码一致
2. 测试人员无法依据流程图编写完整测试用例
3. 后续维护时无法判断简写代表的具体内容

### 死代码必须排除（重要！）

**规则**：以下三类"死代码"中的函数**禁止写入 SWDD 文档**的任何位置（静态图、总览表、动态图、函数详设）：

**三类死代码：**

| 类型 | 定义 | 示例 |
|------|------|------|
| 1. 条件编译未启用 | `#ifdef MACRO` 块内且该宏未 `#define`；`#if 0` 块内 | `#ifdef DMEM_FLS_FUNCTION_ENABLE` 包裹的 `DMEM_u8BlankCheck` |
| 2. 代码被注释 | 函数体、extern 声明或调用处被 `//` 或 `/* */` 注释掉 | `// extern void ADESC_vidDisable48VOptRsnInit()` |
| 3. 定义了但无有效调用路径 | 函数存在于 .c 文件中，但**所有潜在调用路径上都缺少一环有效代码**（直接调用、函数指针/地址存入数组/结构体、通过 `section` 段被硬件间接读取 —— 任一路径需全链路均在有效编译路径中，缺一环即作废） | `DESC_vidStorNewRsn` 唯一直接调用被注释；`MCU_vidFastWkupBootAddress` 仅通过 `FastWkupBootVectorTable[1]` 间接引用，但该表写入 `DCMRWF5` 的代码被 `#if 0` 包裹 ⇒ 硬件路径作废 ⇒ 死代码 |

**检查步骤**：

**类型1 - 条件编译未启用：**
```bash
# 查找源码中所有 #ifdef / #if 0 块
grep -n "#ifdef\|#ifndef\|#if 0" {模块路径}/*.[ch]
# 检查每个宏是否在项目中定义
grep -r "#define 宏名" {项目根}/
```

**类型2 - 代码被注释：**
```bash
# 查找 int.h 中被注释掉的 extern 声明
grep -n "//.*extern" {模块路径}/*.h
```

**类型3 - 定义了但无调用方（最重要！）：**

**⚠️ 先看调用关系表里 `dead` 为 true 的函数，再按下面的方法手工确认；必须使用 cscope 而非 grep 做调用方查询。** 详细命令见 [references/cscope_usage.md](cscope_usage.md)。

```bash
# 查找某函数的所有调用者（caller）
cscope -dL -3 函数名
# 无输出 = 没有调用方 = 死代码候选
# 注意：必须追踪完整的 RTE 宏链！
# 例如 HPWM_vidPwmInit → DRTE_vidPwmInit → HRTE_vidPwmInit → SRTE_vidPwmInit → SMIC_vidPwmInit
# 逐层 cscope -dL -3 向上追踪，直到链条末端仍无调用方，才算死代码
```

**⚠️ `cscope -3` 只有定义行的判定规则（重要！）：**

`cscope -dL -3 函数名` 查询 caller 时，如果：
- 无输出；或
- 只有一条输出，且该输出是函数自身定义行/声明附近的伪 caller

则不能视为存在实际调用方，应按“无直接调用方”处理，并继续执行：

```bash
cscope -dL -0 函数名
```

`-0` 结果判定规则：
- 只包含 `extern` 声明和函数定义 → 死代码候选
- 唯一取地址/注册点在 `//`、`/* */`、`#if 0`、未启用 `#ifdef` 中 → 死代码候选
- 找到有效 callback 表、函数指针表、section 表注册点 → 继续追踪该注册点是否被有效使用，不能直接判死代码

**典型模式**：某个诊断服务回调、通信回调、定时器通知或其他 callback 函数虽然仍有源码定义，但它唯一的 callback/DCM/函数指针配置表注册点被 `//`、`/* */` 注释掉，或被 `#if 0` / 未启用 `#ifdef` 屏蔽，则该函数没有有效运行路径，应按不可达函数处理。

**⚠️ 调用方有效性验证（极其重要！）：**
- cscope 找到调用方后，**必须检查调用方所在的上下文是否有效**：
  - 调用方在 `#if 0` 块内 → 无效（如 `ADESC_u8GetDvLinGroup` 唯一调用在 LinIf.c 的 `#if 0` 块内）
  - 调用方在 `#ifdef MACRO` 块内且宏未定义 → 无效
  - 调用方被 `//` 或 `/* */` 注释掉 → 无效
  - 只有调用方在正常编译路径中才算有效调用
- **验证方法**：cscope 输出中已附带文件路径和行号（格式 `<文件> <函数> <行号> <源码>`），用 Read 工具打开对应位置前后 5~10 行，人工确认不在条件编译/注释块内。cscope 本身不理解 `#if 0` 等非启用分支。

**注意**：
- 始终编译的函数（`#ifdef` 块外面的）且有调用方的正常写入
- RTE 宏链（DRTE→HRTE→SRTE→SMIC）必须追踪到底，不能只看直接调用
- **间接调用路径**（函数指针数组、地址存入 `section` 段被硬件读取、callback 注册表等）同样要求**全链路在有效编译路径中**：cscope 找到的取地址点（`-0` 查所有引用）必须逐一追踪到最终激活点（寄存器写入/硬件段配置/注册函数调用），任一环节被 `#if 0` / 注释 / 未定义宏打断，该路径作废；所有路径均作废 ⇒ 死代码。`section(...)` + linker `KEEP` 只保证 bytes 留在 flash，不代表运行时可达。

### 静态图必须展开所有函数，禁止通配符分组（重要！）

**规则**：2.4.1 Static Diagram 中必须列出**每一个**函数的独立节点，禁止使用通配符（`*`）或分组简写。

**禁止的简写模式：**

| 禁止模式 | 示例（错误） | 正确写法 |
|---------|------------|---------|
| 通配符分组 | `ADESC_vidReadDid_*` | 逐个列出每个 ReadDid 函数节点 |
| 斜杠分组 | `ADESC_vid/u16 SupplierID/FunctionID` | 分别列出 vidSetSupplierID, u16GetSupplierID, vidSetFunctionID, u16GetFunctionID |
| 范围分组 | `ADESC_bolLinDrv*Flg` | 逐个列出每个 LinDrv 标志函数 |

**正确做法**：
- 静态图节点数量必须与 2.4.2 Component Overview Table 的函数数量一致
- 用 `subgraph` 按功能分组保持可读性（如 "DID Read (FD00-FD09)"、"LIN Driver Flags" 等）
- 外部调用方应精确标注（如 `Rte.c`、`LinIf`、`SMIC` 等），不要用模糊的 "DCM" 或 "LIN Driver"
- 通过 SRTE 宏映射的调用应标注 `(via SRTE)`

**验证命令**：
```bash
# 检查静态图是否有通配符
grep '\*\|\.\.\./' swdd/{模块名}/img/*Static_Diagram*.mmd
# 应该无输出
# 对比函数数量
grep -c '^\|' swdd/{模块名}/{文档前缀}_*_EN.md | head -5  # 表格行数
grep -c '"\w' swdd/{模块名}/img/*Static_Diagram*.mmd  # 节点数
```

### 经验教训：赋值语句不重复原则 ⚠️

**问题描述**：在状态机流程图中，entry/during阶段的赋值语句（如设置LIN信号）只在状态开始时执行一次。Stay节点表示"所有条件都不满足后break"，不应该再包含已执行过的赋值语句。

**错误示例**：
```
源码:
case IS_ARMING:
    strBbsLpc7LinFr02.SoundrSnsrInclnArmSts = AlrmSts_DisarmedArming;  // entry赋值，只执行一次
    if(exit1条件) { ... }
    if(exit2条件) { ... }  // 两个独立if
    break;

错误流程图:
    ArmingSetStatus[...] --> ArmingExit1  (包含赋值语句 ✓)
    ArmingExit2Check -->|"12) N"| ArmingStay["strBbsLpc7LinFr02..."]  (错误！重复赋值)

正确流程图:
    ArmingExit2Check -->|"12) N"| ArmingStay[Remain in IS_ARMING]  (正确！不重复赋值)
```

**验证命令**：
```bash
# 检查Stay节点是否包含赋值语句（应该只有"Remain in XXX"）
grep 'Stay\[' swdd/{模块名}/img/*.mmd
# 正常应该全部是: Stay[Remain in XXX]
```

**验证方法：编写完流程图后，必须执行以下检查：**
```bash
# 检查所有连接到End的节点，确认它们只有一条出边
grep '\-\-> End' swdd/{模块名}/img/*.mmd | sed 's/:[[:space:]]*/ /' | sed 's/[[:space:]]*\-\-> End.*//' | sort -u | while read node; do
  total=$(grep "^    ${node} \-\-> " swdd/{模块名}/img/*.mmd 2>/dev/null | wc -l)
  if [ "$total" -gt 1 ]; then
    echo "ERROR: $node has $total outgoing edges but connects to End!"
  fi
done
```

---

## 函数关系分析工具 — cscope（独立生成）

**先用脚本生成调用关系表**：`scripts/call_graph.py` 用 cscope 查出每处使用，再判断条件编译是否生效、沿宏链找到真正的调用方、
查出函数表和回调的登记处，并给出 External / Internal。按表写，只对标了 `review` / `dead` 的函数按下面的规则手工确认。
用法见 [cscope_usage.md](cscope_usage.md)。工作台已给出表时不用再生成。没有 cscope 时先安装，不用文本搜索代替。

**规则**：所有函数定义查找、引用查找、调用关系（caller/callee）分析必须使用 `cscope`，**禁止用 `grep -rn "函数名"` 做调用分析**。grep 仅用于非 C 语义的搜索（markdown/mmd/puml 格式校验、`#ifdef` 宏名扫描等）。

**前置条件**：项目根目录必须存在最新的 cscope 数据库（`cscope.out`）。源码变更后必须 `cscope -bqk` 重建。

**核心命令速查**（全平台一致）：
- `cscope -dL -1 <函数>` 查定义
- `cscope -dL -2 <函数>` 查 callee（本函数调用了谁）
- `cscope -dL -3 <函数>` 查 caller（谁调用了本函数）
- `cscope -dL -0 <符号>` 查所有引用

**必须人工补救的 cscope 限制**：
1. cscope **不理解 `#if 0` / `#ifdef`** 未启用分支 —— 找到 caller 后必须 Read 上下文确认是否在有效编译路径内
2. **宏函数链/适配层链**（如 API alias→RTE wrapper→HAL wrapper→实际调用点）必须手动沿链逐层 `-3` 追踪
3. **函数指针 / 回调**需通过注册点手动关联

**详细使用说明**（数据库构建跨平台脚本、完整命令表、SWDD 用例、跨平台细节）：见 [references/cscope_usage.md](cscope_usage.md)。安装步骤见 [SETUP.md](../SETUP.md) 第 6 节。

---

## 文档结构

**标题层级与章节清单是唯一权威，见：** [references/SWDD_Mandatory_Requirements.md § 1 总体原则](SWDD_Mandatory_Requirements.md#1-总体原则)

下方 "各章节详细要求" 仅说明每一节应填什么内容，**不再重复层级定义**。若层级与 Mandatory Requirements 冲突，以 Mandatory Requirements 为准。

---
