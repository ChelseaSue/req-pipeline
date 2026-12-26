## 各章节详细要求

### 1.1 Purpose（目的）

模板格式（`{模块名}` 替换为实际模块名）：
```
The purpose of this document is to explain the results of detailed design of {模块名} software, and provide input for unit construction by defining the internal structure, interface and dynamic behavior of components.
```

### 1.2 Scope（范围）

固定格式：
```
This strategy is applicable to the detailed design of BBS_P519_V436 project software, including the unit design of all software in all stage.
```

### 1.3 Reader（读者）

固定格式，使用编号列表：
```
1) Software developers
2) Software Testers
3) Software architects
4) QA and Assessor
```

### 1.4 Reference（参考文档）

表格格式：
```
| No. | References | Version |
|-----|------------|---------|
| 1 | BBS_P519_V436 project BBS product software requirement specification | Latest version |
| 2 | BBS_P519_V436 project BBS product software architecture design specification | Latest version |
```

### 1.5 Terminology and Abbreviation（术语和缩写）

分两个表格：

**1.5.1 Terms（术语定义）：**
```
| NO. | Terms | Definition |
|-----|-------|------------|
| 1 | BBS | Battery Backed-up System |
| 2 | LIN | Local Interconnect Network |
```

**1.5.2 Abbreviations（缩写说明）：**
```
| Abbreviations | Full spelling | Notes |
|---------------|---------------|-------|
| {模块名} | {全称} | {说明} |
```

---

### 2.1 Component Introduction（组件简介）

简要描述模块的主要职责和在系统中的作用。一段话即可。

### 2.2 Main Function Description（主要功能描述）

列出模块的主要技术要点和实现方法，使用编号列表：
```
Main technical points and implementation methods of the {模块名} module:

1. {功能点1}: {简要描述}
2. {功能点2}: {简要描述}
```

### 2.3 Component Files（组件文件）

**重要：文件清单必须通过遍历 `{模块路径}/*.c` 和 `{模块路径}/*.h` 的实际输出生成，一个文件一行，完全不对文件名做后缀假设！**

**生成步骤：**

1. `ls {模块路径}/*.c {模块路径}/*.h` 得到实际文件列表
2. 对每个文件，打开读前 50 行获取 header comment 中的 `Description:` 字段
3. 若无 header comment，根据**文件内容**描述用途（参考下表），**不以文件名后缀反推角色**

**内容驱动的描述写法（仅作为经验模板，不强制）：**

| 文件内容特征 | 推荐描述 |
|------------|---------|
| 大量函数定义 + 状态机/主循环/处理逻辑 | 主要实现逻辑（The main implementation of the component's function） |
| `extern` 声明 + typedef + 无函数体 + 被 `{模块路径}/` 之外的 `.c` 引用 | 对外接口头文件（The external interface header file） |
| `extern`/`static` 声明 + 只被 `{模块路径}/` 内部引用 | 私有头文件（The private header file, containing declarations used only within this module） |
| 大量 const 数组 / 配置表 / 标定数据 | 配置数据源文件 |
| 大量 `#define` 开关 / 功能配置宏 | 功能配置头文件 |
| 封装其他模块/驱动的适配层调用 | 适配层（子组件）实现 |

**表格格式**：

```
| No. | Filename | Description |
|-----|----------|-------------|
| 1 | <实际文件名> | <根据 header comment 或内容特征填写的描述> |
| 2 | ... | ... |
```

**输出顺序（固定，保证 docx 转换稳定）**：
1. 主实现 `.c`（通常一个；多子组件时按子组件聚类，组内主 `.c` 在前）
2. 其它 `.c`（如 `_cfg.c` 等配置数据源文件）
3. 对外 `.h`（`#include` 扫描确认被跨目录引用的）
4. 私有 `.h`（`_priv.h` / 仅本目录内 include 的）
5. 配置/功能开关 `.h`（`_cfg.h` / `_funcfg.h` 等，仅内部使用但属性是"配置"）

例（DSPI）：`DSPI_prg.c` → `DSPI_cfg.c` → `DSPI_int.h` → `DSPI_priv.h` → `DSPI_cfg.h`。

**示例（AINCU, APP 惯例命名）**：
| No. | Filename | Description |
|-----|----------|-------------|
| 1 | AINCU_prg.c | 主要实现逻辑 |
| 2 | AINCU_int.h | 对外接口头文件 |
| 3 | AINCU_priv.h | 私有头文件 |
| 4 | AINCU_cfg.h | 配置头文件 |
| 5 | AINCU_cfg.c | 配置数据源文件 |

**示例（ADIAP, bl_desc* 命名）**：12 个文件全部列出，每个都根据内容给出描述，不假设任何命名对应关系。

**禁止**：
- 不得跳过目录里实际存在的文件
- 不得把不在目录里的文件（基于惯例想象）填进表
- 不得按文件名后缀机械推断描述（如看到 `_prg.c` 就写"主实现"，而忽略实际内容）

---

### 2.4 Static Diagram（静态图）

#### 2.4.1 Static Diagram Picture

**插入Mermaid源码**（不是PNG图片），包含以下子图：
- **External Modules**：调用本模块的外部模块
- **Module External Functions**：本模块的外部接口函数
- **Module Internal Functions**：本模块的内部函数
- **Lower Modules**：本模块调用的下层模块

**语法要求**：
- 开始/结束节点：使用 `Start([Start])` / `End([End])`

**关键要求：**
- 通过 **cscope**（非 grep）确认每个函数的调用者：`cscope -dL -3 <函数名>` 列出 caller；`cscope -dL -2 <函数名>` 列出 callee。详见 [references/cscope_usage.md](cscope_usage.md)
- 移除死代码（空函数、未被调用的函数）
- 外部模块必须与本模块函数有连线
- **双向检查**：外部模块→本模块，本模块→外部模块
- **宏定义函数必须追踪完整调用链（重要！）**：
  - 如果函数是宏定义（如 `#define HPWM_vidPwmInit DRTE_vidPwmInit`），必须沿 RTE 宏链向上追踪到实际调用者
  - 追踪路径：DRTE→HRTE→SRTE→SMIC_cfg.h→SMIC_prg.c（或其他实际调用点）
  - 静态图中必须画出"实际调用者 --> 宏函数"的连线
  - 示例：`SMIC_vidPwmInit()` → `SRTE_vidPwmInit` → `HRTE_vidPwmInit` → `HPWM_vidPwmInit`，静态图中画 `SMIC --> vidPwmInit`
  - **不能因为函数是宏就省略上游调用连线**

#### 2.4.2 Component Overview Table

```
| Component ID | Unit ID | Unit name | External/Internal Function | SW unit description | ASIL level |
|--------------|---------|-----------|---------------------------|-------------------|------------|
| {模块名} | {单元ID前缀}00001 | 函数名 | External | 功能描述 | QM |
```

- 新建时 Unit ID 按序分配。更新时允许缺号，已发布编号冻结
- 与2.4.1和2.7/2.8一致

---

### 2.5 Data Design（数据设计）

#### 2.5.1 Global Data（全局数据）

**只列出本模块定义的全局/静态变量**

表格格式：
```
| Name | Scope | Type | Range | Unit | Accuracy | Error | Offsets | Initial | Description |
|------|-------|------|-------|------|----------|-------|---------|---------|-------------|
```

- Scope：extern（全局）或static（静态）
- Unit列：只有物理单位才填（s/ms/A/V等），计数值填`-`

#### 2.5.2 Data Structure（数据结构）

只列出本模块定义的结构体，**不是本模块使用的**

表格格式：
```
| Data Type | Member | Description |
|-----------|--------|-------------|
| **StructName** | type member1 | Description |
| | type member2 | Description |
```

#### 2.5.3 Enum（枚举）

只列出本模块定义的枚举

表格格式：
```
| Enum Name | Member | Value | Description |
|-----------|--------|-------|-------------|
| **EnumName** | ENUM_A | 0 | Description |
| | ENUM_B | 1 | Description |
```

#### 2.5.4 Constant（常量）

- 宏定义常量（#define数值）
- const变量

表格格式：
```
| Name | Value | Description |
|------|-------|-------------|
| CONST_NAME | 100 | Description |
```

#### 2.5.5 Calibration（标定参数）

固定内容：
```
Reference to "BBS_SPA3 Calibration Parameter Table"
```

---

### 2.6 Dynamic Behavior（动态行为）

**必须插入PlantUML源码**（不是PNG图片）

⚠️ **禁止使用 `![xxx](img/xxx.png)` 格式插入动态图，必须使用代码块嵌入PlantUML源码**

**⚠️ 重要：函数调用完整性要求**
- **必须逐行扫描本模块的所有 `.c` 源文件**（`ls {模块路径}/*.c` 枚举，不限命名；单子组件模块常为一个 `.c`，多子组件模块可能多个 `.c`）
- 确保所有函数调用（对外部模块、内部函数、下层BSW的调用）都要体现在动态图中
- 不能遗漏任何实际被编译执行的函数调用
- **宏定义的External函数也必须在动态图中体现（重要！）**：
  - 如果函数通过宏链被外部模块调用（如 SMIC → SRTE → HRTE → HPWM_vidPwmInit），动态图中必须画出该调用
  - 检查方法：遍历 Component Overview Table 中所有 External 函数，逐一确认每个函数在动态图中都有对应的调用场景
  - 特别注意 Init/DeInit 类宏函数，它们通常在 System Initialization 阶段被调用，容易遗漏

**⚠️ 忽略未被编译的代码**
- 条件编译 `#if`、`#ifdef`、`#ifndef` 等不生效的分支不需要体现
- 只体现实际会被编译执行的代码路径

**Legend（表格格式，放在图上方）：**
```
| Color | Description |
|-------|-------------|
| Blue (#a8d4ff) | 本模块外部函数 |
| Green (#98FB98) | 本模块内部函数 |
| Yellow (#FFEB99) | 外部模块函数 |
```

**节点要求：**
- 本模块所有External + Internal函数（与2.4.2组件表一致）
- 外部模块函数（调用本模块的 + 本模块调用的）

**箭头标签规则：**
- 外部模块→本模块：写**调用者函数名**
- 本模块内部调用：写**调用者的形参**（无形参则不写）
- 本模块→外部模块：写**被调用者函数名**

**状态分隔符：** `== 状态名 ==`

**生命周期（activate/deactivate）要求：**
- 每个被调用函数必须有 `activate` 和 `deactivate` 标记其生命周期
- activate 放在函数被调用后，deactivate 放在函数返回前
- 外部模块调用本模块时，本模块函数需要 activate/deactivate
- 本模块调用内部函数或下层模块时，被调用者需要 activate/deactivate
- ⚠️ **特别注意**：主函数（如 AINCU_vidMainFunction）的生命周期必须贯穿整个状态机，不能在中间某个状态后就结束！deactivate 应该在整个函数执行完毕后才出现
- ⚠️ **不要使用 `return` 关键字**：PlantUML 的 return 会终止整个生命周期，导致后续状态无法显示
- ✅ **void函数返回规则（重要！）**：
  - 如果被调用函数的返回类型是 **void**，**不需要画返回箭头**
  - 例如：`HRTE_vidSetPortHBridge_NSleep()` 是 void 函数，调用时只需 `activate` / `deactivate`，不需要 `--> return`
  - 只有**非void函数**（有返回值）才需要画返回箭头
- ⚠️ **同一状态内的多个条件分支必须使用 `alt/else/end` 结构**，不能使用多个独立的 `alt/end`，否则会导致生命周期线显示不正确
- ⚠️ **不要把数据数组误认为外部模块**：例如 "Calibration" 通常只是从 Calibration_Data_Array 读取数据的内部操作，不是外部模块。必须通过 grep 源代码确认是否有实际的外部模块调用
- 示例：
  ```
  MainFunc -> IntDiag :
  activate IntDiag
  IntDiag -> HRTE : HRTE_vidXxx()
  activate HRTE
  HRTE --> IntDiag : return
  deactivate HRTE
  deactivate IntDiag
  ```

**PlantUML换行符规则（重要！）：**
- PlantUML 序列图中的消息标签换行必须用 `\n`，**禁止使用 `<br/>`**
- `<br/>` 在 PlantUML 中会被当作纯文本渲染出来
- Mermaid flowchart 中换行仍使用 `<br/>`（Mermaid 语法正确支持）
- 示例：`A -> B : funcName(param1,\nparam2,\nparam3)` ✅
- 错误：`A -> B : funcName(param1,<br/>param2,<br/>param3)` ❌

**PlantUML样式设置（必须在图开头添加）：**
```
@startuml
skinparam backgroundColor #FFFFFF
skinparam participantPadding 10
skinparam boxPadding 10
skinparam sequenceArrowThickness 2
skinparam roundcorner 10
skinparam SequenceGroupBodyBackgroundColor transparent
skinparam SequenceGroupBackgroundColor transparent
...
```

**⚠️ alt/opt/group 框必须透明背景**：上面两条 `SequenceGroup*BackgroundColor transparent` 是**强制的**。PlantUML 默认会给 alt/opt/group 框体填白色、给标签头填浅灰（#EEEEEE），这会**遮盖下方的状态色块**（黄 #FFEB99 / 蓝 #A8D4FF / 绿 #98FB98），导致动态图里看不出当前调用属于哪个状态分区。设为 transparent 后，alt 框体只剩边框，状态色块能透过来。**生成新 puml 时必须包含这两条；改老 puml 也要补上。**

**⚠️ 强制检查清单（必须完成所有项才能编写动态图）：**

- [ ] 已完整阅读本模块所有 `.c` 源文件（`ls {模块路径}/*.c`，从第一行到最后一个函数，多子组件时逐个文件完整读一遍）
- [ ] 已识别所有状态机（switch-case语句）的所有case分支
- [ ] 已识别所有if-else if-else条件分支
- [ ] 已对照每个状态/分支的实际代码，列出所有函数调用及位置（行号）
- [ ] 已忽略 `#if`/`#ifdef` 条件编译中不生效的代码
- [ ] 已将所有实际调用的函数添加到动态图中
- [ ] 已确保每个被调用者都有对应的 activate/deactivate 标记
- [ ] 已交叉验证：动态图中的调用与源代码一一对应
- [ ] **已验证函数调用关系**：特别检查内部函数（如bbs_func）是否有错误调用
  - 如果调用链是：MainFunc → SRTE获取参数 → MainFunc → bbs_func(参数)
  - 动态图中应体现为：MainFunc → SRTE → MainFunc → bbs_func
  - **不能错误画成**：MainFunc → bbs_func → SRTE（这样就变成了bbs_func调用SRTE）
  - 检查方法：在源码中确认参数是调用者获取后传入的，还是被调用者内部获取的

**⚠️ 特别注意：**
- **switch-case**：每个case分支都要单独体现，包括所有代码路径
- **if-else if-else**：每个分支都要单独体现，不能遗漏
- **嵌套结构**：嵌套的if/switch内部的所有调用都要体现

**函数调用提取步骤：**
1. 对 `ls {模块路径}/*.c` 列出的每个 `.c` 文件，依次打开阅读（不限命名）
2. **从头到尾完整阅读一遍**，理解整体逻辑
3. 找到所有状态机（switch-case），标记每个case
4. 对每个case，逐一检查内部的if-else if-else分支
5. 对每个if/else分支，记录其中的所有函数调用（包括行号）
6. 将所有函数调用按状态/分支添加到动态图中
7. 确保每个被调用者都有对应的 activate/deactivate 标记
8. **完成后再次对照源代码检查是否有遗漏**

---

### 2.7 External Function（外部函数）

每个External函数一个章节（2.7.1, 2.7.2...）

**函数属性表：**
```
| Attribute | Value |
|-----------|-------|
| Prototype | void func(void) |
| Location | xxx.c |
| Function Description | 功能描述 |
| Complexity | 1-5（见下方复杂度定义表） |
| Importance | 1-5（见下方重要度定义表） |
| Priority | (计算值 = Complexity × Importance) |
| Calls Func | 本函数调用的所有函数（逗号分隔） |
| Calling Func | 调用本函数的所有函数/位置（逗号分隔） |
| Storage alloc | 本函数的变量/数组存储分配说明（类型、大小、作用域） |
| constraint | 本函数运行中所受到的限制条件（调用顺序、前置依赖、中断上下文等） |
| Non-function | 本函数的非功能性需求（执行时间、重入性、中断安全等） |
| Branch No | 分支数量（判断分支总数，0表示无分支的顺序执行） |
| Verification Criteria | Unit Verification |
```

**部分字段填写说明：**

| 字段 | 填写要求 | 示例 |
|------|---------|------|
| **Calls Func** | 列出本函数体内直接调用的所有函数名，用逗号分隔；宏函数写宏名并标注实际映射（如 `SMIC_vidGptInit (macro -> Gpt_Init)`）；无调用写 `None` | `vidBistModeInit, vidNominalModeInit, vidRecoveryModeInit` |
| **Calling Func** | 列出项目中调用本函数的所有位置，用逗号分隔；通过宏链调用需标注（如 `SMIC_vidCallModesManagement (via SMIC_vidASPUInit macro)`）；从 main.c 调用写 `main.c`；从中断调用写 `GPT ISR` | `SMIC_vidCallStdInit` |
| **Storage alloc** | 列出本函数使用的局部变量和修改的全局变量，标注类型和大小；无变量写 `None` | `u8 u8IndexTaskLoc (local, 1 byte loop counter)` |
| **constraint** | 说明调用顺序约束、前置条件、中断上下文限制等 | `Must be called after MCAL init; called from interrupt context` |
| **Non-function** | 说明执行时间、重入性、中断安全性、循环次数等非功能性要求 | `Loop execution time proportional to TASK_NUMBER; interrupt-safe via critical section` |
| **Branch No** | 统计函数中的判断分支数，0 表示纯顺序执行。计数规则与流程图出边编号一致：一个 if/else（含 for/while/`? :` 条件）计 **1**；`else if` 链每个条件各计 1；switch 的 **N 个 case（含 default）计 N**——即 Branch No 等于该函数流程图里带编号的判断框数量，但 switch 判断框按其出边数计。swuv 的 `parse_swdd.py --summary` 会按这条规则复核，不一致会被打回 |

**单元重要程度定义（Importance）：**

| 重要度 | 描述 |
|--------|------|
| 5 | 如果此单元发生错误将引起程序崩溃、无法启动；或引起重要功能流程无法贯通；或引起数据丢失、或导致错误的数据 |
| 4 | 如果此单元发生错误将导致重要功能不可用；或将导致功能实现不符合需求 |
| 3 | 如果此单元发生错误，影响主要功能不可用；或功能项与需求将产生重大偏差 |
| 2 | 如果此单元发生错误，功能项与需求将产生误差；或造成错误反馈引起用户理解歧义，导致错误操作 |
| 1 | 如果此单元发生错误，将产生提示上的误差 |

**单元复杂程度定义（Complexity）：**

| 复杂度 | 描述 |
|--------|------|
| 5 | 单元分支 >= 5 个；或代码嵌套层次 >= 3 |
| 4 | 单元分支 4 个；或存在 3 层嵌套 |
| 3 | 单元分支 3 个；或存在 2 层嵌套 |
| 2 | 单元分支 2 个 |
| 1 | 单元分支 1 个（含无分支的顺序执行） |

> **注意**：Complexity 应与 Branch No 字段一致。Branch No 是具体分支数，Complexity 是按上表映射后的等级。例如 Branch No = 7 → Complexity = 5。

**Parameters：**
- 无参数：`No input parameters and no return value`
- 有参数：**必须使用参数表**。
- 参数表表头固定为：

```
| Name | Type | Direction | Range | Unit | Accuracy | Error | Offsets | Initial |
|------|------|-----------|-------|------|----------|-------|---------|---------|
```

- 每个函数参数/返回值（若有）单独一行，`Name` 与 `Type` 必须从函数原型逐项拆分：
  - `bl_Buffer_t *buffer` → `Name = buffer`，`Type = bl_Buffer_t *`
  - `const bl_Buffer_t *key` → `Name = key`，`Type = const bl_Buffer_t *`
  - `bl_u32_t delay_value` → `Name = delay_value`，`Type = bl_u32_t`
- 函数返回值行填写规则：
  - 非 `void` 返回值必须单独列一行
  - 返回值行 `Name` 固定填写 `Return`
  - 返回值行 `Type` 填函数原型中的返回类型
  - `void` 返回值不在参数表中单独列行
- `Direction` 填写规则：
  - 函数形参 → `Input`
  - 即使形参是输出指针或输入/输出缓冲区指针（如 `respSize`、`Result`、`buffer`、`pu32flag`），也按函数形参统一填写 `Input`
  - 函数返回值 → `Output`
- `Range`：若源码/宏定义或项目 typedef 有明确范围，填写具体范围；基础类型范围必须按项目编译器/typedef 定义填写（如 `uint8_t`、`bl_u16_t`、`int` 等），不能确认时填 `-`。
- `Unit`：只有物理单位才填写（如 `ms`、`V`），无单位填 `-`。
- `Accuracy`、`Error`、`Offsets`：无明确设计约束时填 `-`。
- `Initial`：若函数原型存在默认实参则填写默认值；C 函数通常没有默认实参，填 `-`。


**Mermaid流程图语法（必须遵守）：**

- **开始/结束节点**：使用圆角矩形 `Start([Start])` / `End([End])`
  - ❌ 错误：`Start((Start))`、`End((End))`
  - ✅ 正确：`Start([Start])`、`End([End])`

- **分支编号格式**：`-->|"1) Y"|`、`-->|"2) N"|`
  - **统一格式**：只使用 `数字+右括号+Y/N` 格式（如 `1) Y`、`2) N`、`3) Y`、`4) N`），禁止使用圆圈数字（如 ①②③）
  - **常量条件例外**：`if(1)`/`while(1)`/`if(0)`/`while(0)` 只有一个固定路径，不标注编号，也不标注 T/F/Y/N
  - **连续编号**：同一流程图内的所有分支必须连续编号（1→2→3→4...），每个判断的Y/N分支接着上一个判断的编号
  - 示例：
    - 第1个判断：Y分支编号 `1) Y`，N分支编号 `2) N`
    - 第2个判断：Y分支编号 `3) Y`，N分支编号 `4) N`
    - 以此类推...

- **代码表达式要求（重要！）**：
  - ✅ 必须使用完整的代码表达式，与源码逐行对应
  - ❌ 禁止使用自然语言或简化描述（如"Get flag"、"Reset timer"、"Check status"）
  - ✅ 使用完整变量名：`bAccelerationChangeFlagLoc`（不是`bFlag`）
  - ✅ 使用完整函数名：`HRTE_bGetAccelerationChangeFlag()`（不是`GetFlag`）
  - ✅ 使用完整赋值表达式：`u16PeriodTime += AINCU_u8TASK_PERIOD_MS`
  - ✅ 使用完整函数调用：`as16InclineAngleNew[MC36XX_AXIS_X] = HRTE_s16GetInclineAngle(MC36XX_AXIS_X)`

- **双引号使用规则（重要！）**：
  - Mermaid节点文本中如果包含方括号 `[]`、圆括号 `()`、花括号 `{}`、大于小于号 `<>` 等特殊字符，**必须用双引号包裹**
  - 示例：
    - ✅ `["bAccelFlag = HRTE_bGetAccelFlag()"]` - 圆括号需要双引号
    - ✅ `["arr[i] = func(x)"]` - 方括号和圆括号需要双引号
    - ✅ `{arr[i] > threshold?}` - 判断框中方括号需要双引号
    - ❌ `[arr[i] = func(x)]` - 没有双引号会导致解析错误
  - **注意**：一旦某个节点使用了双引号，其他有特殊字符的节点也必须用双引号，否则会导致渲染不一致

- **长文本换行规则（重要！）**：
  - **触发条件**：当节点内文本（矩形框 `[]` 或菱形框 `{}`）超过约 **23个字符** 时，需要换行
  - **拆分位置**：在以下逻辑边界处换行
    - `.` (成员访问符)：`obj.member1.member2` → `obj.member1.<br/>member2`
    - `||` / `&&` (逻辑运算符)：`cond1 || cond2` → `cond1 ||<br/>cond2`
    - `==` / `!=` / `>` / `<` (比较运算符)：长条件表达式可在运算符处换行
  - **拆分示例**：
    - 矩形框：`["strBbsLpc7LinFr02.SoundrSnsrInclnArmSts = AlrmSts_Disarmed<br/>INCU_vidExitIsDisarmed()"]`
    - 菱形框：`{AINCU_strRxLpcLpc7LinFr01.<br/>SoundrSnsrInclnArmCmd<br/>== ArmReq_Disarm?}`
  - **注意事项**：
    - 必须与源码一致，不能自行简化变量名、函数名、表达式

- **变量声明**：在Start后添加LocalVar节点，列出所有局部变量
  - 示例：`LocalVar["u16PeriodTime, u8AlarmRetryCnt, bAccelFlagLoc, u8IndexTire"]`

- **判断框**：使用完整的条件表达式
  - 示例：`CheckPeriod{"u16PeriodTime >= AINCU_u16ANGLE_DETECTION_PERIOD_MS?"}`

**Figure编号 + Process Description**

---

### 2.8 Internal Function（内部函数）

格式同2.7

---

### 3 Appendix（附录）

**3.1 Design Methods**
```
It is recommended to use the following tools for static block diagrams, interface information (block definition diagrams and internal block diagrams in SysML), dynamic interactions (sequence diagrams, activity diagrams, state machines in SysML), and Simulink modeling for unit construction.
```

**3.2 Design Guidelines**
```
The coding specification adopts the "Coding Specification for Handwritten Code (C Language)" compiled by Shenzhen H&T Automotive Electronics Technology Co., Ltd.
```

**3.3 Traceability and Consistency Requirements**
```
Establish bidirectional traceability relationships between software architecture elements and software detailed design units through Rectify. The above linking relationships are implemented through model/code names and IDs of software detailed design units.

| SAD Component ID | SAD Component Name | Unit ID | Unit Name |
|------------------|--------------------|---------|-----------|
| {SAD 组件ID} | {SAD 组件名} | {单元ID前缀}00001 | {函数1} |
| {SAD 组件ID} | {SAD 组件名} | {单元ID前缀}00002 | {函数2} |

**Consistency Requirements:**
- Linking relationships: The links described in the above traceability relationships are available and correct
- Version matching: The versions of reviewed software requirements specifications, architecture design specifications, detailed design specifications, models, and code are correct and match
```

**3.4 Unit Verification Criteria**
```
| Verification Method | Verification Description | Success Criteria |
|--------------------|------------------------|------------------|
| Static Analysis | Use Polyspace static analysis tool for static analysis | All issues found by static analysis are fixed, or sufficient justification is provided for unfixed issues |
| Code Review | Organize code review meetings based on code review checklist items | All issues found in review are fixed, review passed |
| Dynamic Testing | Use Tessy tool for unit testing | Statement Coverage 100%, Branch Coverage 100% |
```

**注意：不需要 Document Revision History 部分**

---
