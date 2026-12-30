## 关键检查清单

### 函数分类检查
- [ ] External函数：被外部模块实际调用
- [ ] Internal函数：仅被本模块函数调用
- [ ] 死代码：未被调用或空函数（需移除）

### 调用关系检查
- [ ] **`call_graph.py --check` 没有差异**：单元划分、External / Internal、模块外调用方和源码一致；表里标 `review` / `dead` 的函数已逐个看过源码
- [ ] **手工确认时使用 cscope（非 grep）**：`cscope -dL -3 <函数名>` 查 caller，`cscope -dL -2 <函数名>` 查 callee，详见 [references/cscope_usage.md](cscope_usage.md)
- [ ] 数据库已最新构建（`cscope -bqk`）
- [ ] 明确写出具体模块名，不用"其他模块"等模糊表述

### 图表检查
- [ ] **Mermaid语法正确**
- [ ] **Mermaid源码语法检查（必做）**：
  - `flowchart TD` 或 `flowchart TB` 前不能有多余空格（必须是行首）
  - 开始/结束节点必须使用 `Start([Start])` / `End([End])`，不能是 `Start((Start))` / `End((End))`
  - 代码块必须使用 ` ```mermaid` 标记，不能缺少反引号
- [ ] **2.4 静态图必须嵌入Mermaid源码**（禁止使用PNG：`![xxx](img/xxx.png)`）
- [ ] **2.6 动态图必须嵌入PlantUML源码**（禁止使用PNG：`![xxx](img/xxx.png)`）
- [ ] **流程图分支编号（必做）**：所有判断出边必须为 `-->|"1) Y"|` / `-->|"2) N"|` 等形式，且连续编号
- [ ] **流程图代码语言（必做）**：仅使用实际代码表达式，禁止自然语言或简化描述
- [ ] **流程图双引号使用（必做）**：节点文本中包含 `[]` `()` `{}` `<>` 等特殊字符时必须用双引号包裹
- [ ] **流程图完整变量名（必做）**：使用与源码一致的完整变量名和函数名，不能简化
- [ ] **流程图与源码一致（必做）**：判断条件、调用顺序、返回值与本模块 `.c` 源文件完全一致
- [ ] **流程图嵌套结构检查（必做）**：
  - 必须对照源代码逐行检查流程图
  - 特别注意if-else if-else嵌套结构：每个分支都要完整体现
  - 检查else分支是否遗漏：例如 if(A) { if(B) {...} } else { ... } 结构，else分支也要正确连接
  - 检查嵌套if后是否还有后续代码：嵌套if结束后可能还有后续操作
  - **特别注意独立if vs if-else**：
    - 独立if：两个或多个if语句依次执行，每个if都会被检查，可能同时触发（如IS_ARMING状态的exit1和exit2）
    - if-else：互斥结构，只能选择其中一个分支执行（如IS_ARMING_INT_DIAG状态的else-if）
    - 流程图中独立if要体现为多个独立的检查路径，if-else要用互斥结构表示
    - **常见错误**：在独立if的Y分支执行完后，错误地再画一条线连接到下一个判断节点。正确做法是每个if有自己独立的分支输出（如IS_ARMED状态有两个独立的if：第一个if判断结果，第二个if判断命令，两者都会执行）
    - 验证方法：检查从判断节点出来的分支是否都有对应的编号（如 `41) Y` 和 `42) N`），如果某个分支后面多了一条无编号的线连接下一个节点，说明画错了
  - **特别注意每个判断分支的输出数量**：
    - if判断：必须有且只有两个输出（Y和N）
    - **常量条件 if/while**：`if(1)` / `while(1)` 只有一个固定真路径；`if(0)` / `while(0)` 只有一个固定假路径；唯一出边不编号、不标注 T/F/Y/N
    - switch判断：可以有多个输出（case1、case2、default等）
    - 不能遗漏任何一个分支的输出
    - 示例：错误做法 `判断 --> "Y" ...`（缺少N分支）；正确做法 `判断 --> "1) Y" ... 判断 --> "2) N" ...`
  - **特别注意编号连续性**：
    - 每个判断节点的Y和N分支必须使用**连续编号**（如39) Y和39) N）
    - 编号不能重复使用：一个编号只能用于一个判断节点的一对输出
    - 添加新分支时，必须使用下一个可用编号
    - **自检验证命令**：`grep -oE '\|"[0-9]+\) [YN]' file.mmd | sort` 检查是否有重复编号
  - **特别注意判断节点的上游连接**：
    - 判断节点（菱形框）的上游可以是矩形框（处理框）或其他判断节点
    - 独立if场景：两个独立的if语句都可能连接到同一个判断节点（如IS_ARMED状态中，UnauCheck的N分支和ArmedToTriggered都指向ArmedDisarmCheck）
    - 这是正确的，因为两个独立if会依次执行
  - **特别注意矩形框（动作框）不能有两条分支**：
    - 矩形框（动作框 `[]`）表示执行某个动作，只有一条输出
    - **常见错误**：把矩形框画成有两条分支（如 `ArmedToTriggered --> End` 和 `ArmedToTriggered --> ArmedDisarmCheck`）
    - 矩形框如果需要连接到两个不同的后续节点，说明画错了，应该检查源码逻辑
    - **验证方法**：
      - `grep -n '\[.*\] --> ' swdd/{模块名}/img/*.mmd` 查看矩形框的出边数量
      - 正常情况：矩形框只有一条出边连接到下一个节点
      - 如果矩形框有两条出边，需要检查是否错误地将两个独立if画成了if-else
      - 独立if的正确画法：第一个if的Y分支执行完后，需要额外一条线连接到第二个if的入口（如 `ArmedToTriggered --> ArmedDisarmCheck`），但这是**从第一个if的矩形框连接到第二个if的判断框**，而不是矩形框本身有两条分支
- [ ] **ASSERT 必须作为判断分支（必做）**：
  - 源码中的 `ASSERT(条件)` 必须在流程图中体现为判断菱形框
  - 判断框文本格式：`ASSERT:<br/>条件表达式`
  - Y 分支：条件成立，继续正常流程
  - N 分支：连接到 `ASSERT failure` 处理框 → End
  - 验证命令：`grep -n "ASSERT(" *_prg.c` 对照 `grep -i "ASSERT" *_Flowchart.mmd`
- [ ] **switch-case 分支必须全部编号（必做）**：
  - 每个 case 值和 default 都必须有编号，格式 `-->|"N) case值"|`
  - 判断框文本使用 `switch(变量名)` 格式
  - 编号与 if/else 判断分支统一连续递增
  - 验证命令：`grep -E '-->\|"[^0-9]' swdd/{模块名}/img/*_Flowchart.mmd`（应无输出）
- [ ] **禁止任何形式的简写/缩写（必做）**：
  - 禁止 `...` 省略前缀、参数、中间调用
  - 禁止范围简写如 `Nr1..Nr4`、`[0..3]`、`u8Index1..7`
  - 禁止概括性描述如 `Any digit > 0x09?`、`Validate BCD digits`
  - 禁止半条件省略如 `< MIN || > MAX`（两侧都要写完整变量名）
  - 验证命令：`grep -n '\.\.\.' swdd/{模块名}/img/*_Flowchart.mmd`（应无输出）
- [ ] **条件编译函数必须排除（必做）**：
  - 扫描源码中 `#ifdef` / `#ifndef` / `#if 0` 块
  - 检查宏是否在项目中 `#define`，未定义则块内函数不得写入文档
  - 验证命令：`grep -n "#ifdef\|#ifndef\|#if 0" {模块路径}/*.[ch]`
  - 对每个宏：`grep -r "#define 宏名" {项目根}/`（无输出 = 未定义 = 排除）
- [ ] **流程图不得简化或编造（必做）**：
  - 必须对照源代码逐行检查流程图
  - 空函数就是空函数，不能添加虚构步骤
  - 变量名、函数调用、赋值必须与源码完全一致
  - 禁止添加源码中不存在的操作
- [ ] **img 目录完整性**：每个模块的 `img/` 目录下必须包含所有静态图、动态图、以及每个外部/内部函数的流程图文件
- [ ] 图表下方有编号（Figure 2-X-X）
- [ ] 图表下方有Process Description

### 动态图箭头标签验证引擎（重要！）

**⚠️ 生成动态图后，必须执行此验证！**

**规则：PlantUML序列图箭头标注必须与源代码一致：**
- `上游模块 -> 本模块函数 : 上游模块的调用函数名`
- `本模块函数 -> 下游模块 : 下游模块的被调用函数名`
- `本模块函数A -> 本模块函数B : 形参（若无则不标注）`

**自动验证步骤：**

```bash
# 1. 提取PlantUML中的所有箭头标注
grep -E "^[^:]+ -> [^:]+ :" swdd/{模块名}/img/{模块名}_Dynamic_Behavior.puml > /tmp/arrows.txt

# 2. 对每个"上游模块 -> 本模块函数"，验证冒号后的函数名属于上游模块
# 例如：ABBSM -> GetAngle : ABBSM_vidMainFunction()
# 需要验证：ABBSM_prg.c 中确实调用了 AINCU_enuGetAngleDetRes，且是在 ABBSM_vidMainFunction 中
```

**手动验证清单（必须逐项检查）：**

| 箭头类型 | 示例 | 验证方法 |
|---------|------|---------|
| 上游→本模块 | `AMSG -> GetWorkSta : MSG_vidLinSleepThread()` | grep AMSG目录，确认调用了AINCU_enuGetIsWorkSta |
| 本模块→下游 | `MainFunc -> HRTE : HRTE_vidSetPortHBridge_NSleep()` | grep HRTE目录，确认此函数存在 |
| 本模块内部 | `MainFunc -> InitPwr :` | grep 本模块，确认InitPwr被MainFunc调用 |

**常见错误：**
1. ❌ 错误：`ABBSM -> GetAngle : AINCU_enuGetAngleDetRes()`
   - 原因：标注的是本模块的函数名，而不是上游模块的函数名
   - ✅ 正确：`ABBSM -> GetAngle : ABBSM_vidMainFunction()`

2. ❌ 错误：`MainFunc -> HRTE : SetPort`
   - 原因：使用了缩写而非完整函数名
   - ✅ 正确：`MainFunc -> HRTE : HRTE_vidSetPortHBridge_NSleep()`

3. ❌ 错误（内部函数调用外部模块）：`HasFault -> SRTE : SRTE_enuGetBattLowVolErrSta()`
   - 原因：内部函数（如BBSM_bHasVoltageFault、BBSM_bIsInternalTriggerActive）本身不调用任何外部函数
   - 正确做法：**参数由调用者（MainFunc）获取，然后传给内部函数**
   - ✅ 正确：`MainFunc -> SRTE : SRTE_enuGetBattLowVolErrSta()` → 获取参数
   - ✅ 正确：`MainFunc -> HasFault : enuBattLowVolt` → 传入参数给内部函数

4. ❌ 错误（内部函数调用外部模块）：`IsIntTrg -> AMSG : AMSG_enuGetToutFlgLpcLpc7LinFr01()`
   - 原因：BBSM_bIsInternalTriggerActive只是接收参数检查，不调用AMSG
   - ✅ 正确：`MainFunc -> AMSG : AMSG_enuGetToutFlgLpcLpc7LinFr01()` → MainFunc获取enuTimeoutSts
   - ✅ 正确：`MainFunc -> IsIntTrg : enuTimeoutSts` → MainFunc传给IsIntTrg检查

**验证脚本（自动执行）：**

```bash
#!/bin/bash
# verify_arrow_labels.sh - 验证动态图箭头标签

MODULE=$1
PUML_FILE="swdd/${MODULE}/img/${MODULE}_Dynamic_Behavior.puml"
SRC_DIR="BBS_K311_APP/src/Source/APP"

if [ ! -f "$PUML_FILE" ]; then
    echo "Error: $PUML_FILE not found"
    exit 1
fi

echo "=== 验证动态图箭头标签 ==="
echo ""

# 提取所有箭头
arrows=$(grep -E "^[^:]+ -> [^:]+ : .+" "$PUML_FILE")

# 对每一行箭头进行验证
echo "$arrows" | while read line; do
    # 格式: 上游 -> 本模块 : 调用函数
    caller=$(echo "$line" | cut -d':' -f1 | cut -d'>' -f1 | xargs)
    callee=$(echo "$line" | cut -d':' -f1 | cut -d'>' -f2 | xargs)
    func=$(echo "$line" | cut -d':' -f2- | xargs)

    # 检查箭头标注的函数属于哪一方
    # 如果caller是外部模块，func应该是caller的函数
    # 如果caller是本模块，func应该是callee的函数（下游）

    echo "检查: $line"
    # 这里可以添加更详细的验证逻辑
done
```

**快速验证命令（生成文档后必执行）：**

```bash
# 检查 Mermaid 语法问题
grep -n " flowchart" swdd/{模块名}/*.md          # 检查 flowchart 前多余空格
grep -n "Start((Start))" swdd/{模块名}/*.md     # 检查错误的开始节点语法
grep -n "End((End))" swdd/{模块名}/*.md         # 检查错误的结束节点语法

# 检查节点文本是否超过23字符需要换行（重要！）
# 查找没有换行的长条件表达式（>23字符不带<br/>）
grep -nE '\{[^{}]{23,}\}' swdd/{模块名}/img/*.mmd | grep -v '<br/>'
grep -nE '\[.+[^\\]{23,}\]' swdd/{模块名}/img/*.mmd | grep -v '<br/>'

# 检查独立if是否正确画法（重要！）
# 独立if的Y分支执行完后，需要额外一条线连接到下一个判断节点（因为两个if都会执行）
# 例如：UnauCheck的Y分支执行完后，应该还有一条线连接到ArmedDisarmCheck
# 检查方法：查看是否有判断节点的Y或N分支执行完后没有连接到下一个独立if的入口
# 这个需要人工检查，但可以通过以下命令列出所有Y分支的连接情况辅助判断
grep -n '") Y|"' swdd/{模块名}/img/*.mmd | head -20

# 检查矩形框是否有两条分支（重要！）⚠️
# 正常情况下矩形框应该只有一条出边，如果发现某个矩形框有多条出边，需要检查是否画错了
# 例如：Ainbox --> B 和 Ainbox --> C 表示Ainbox有两条分支，这是错误的
# 验证命令1：检查所有连接到End的节点是否有超过1条出边
for file in swdd/{模块名}/img/*.mmd; do
  echo "=== Checking $file ==="
  # 找出所有以 --> End 结尾的行，提取源节点名称
  grep '\-\-> End' "$file" | sed 's/^[[:space:]]*//' | sed 's/[[:space:]]*\-\->.*//' | sort -u | while read node; do
    # 查找该节点的所有出边
    echo "Checking node: $node"
    count=$(grep -c "^    ${node} \-\-> " "$file" 2>/dev/null || echo 0)
    if [ "$count" -gt 1 ]; then
      echo "ERROR: $node has $count outgoing edges (should be 1):"
      grep "^    ${node} \-\-> " "$file"
    fi
  done
done

# 验证命令2：更简单直接 - 检查所有出边数量
# 找出所有连接到End的节点，检查它们是否只有一条出边（指向End）
grep '\-\-> End' swdd/{模块名}/img/*.mmd | sed 's/:[[:space:]]*/ /' | sed 's/[[:space:]]*\-\-> End.*//' | sort -u | while read node; do
  total=$(grep "^    ${node} \-\-> " swdd/{模块名}/img/*.mmd 2>/dev/null | wc -l)
  if [ "$total" -gt 1 ]; then
    echo "ERROR: $node has $total outgoing edges (should be 1):"
    grep "^    ${node} \-\-> " swdd/{模块名}/img/*.mmd
  fi
done

# 验证命令3：检查是否所有出边都只连向一个目标（排除指向End的情况）
# 这个命令会列出所有有两条以上出边的节点
for file in swdd/{模块名}/img/*.mmd; do
  echo "=== Detailed check for $file ==="
  # 提取所有节点名称（第一列）
  grep '^\s.*-->' "$file" | sed 's/^[[:space:]]*//' | sed 's/[[:space:]]*\-\->.*//' | sort -u | while read node; do
    # 统计该节点的出边数量
    count=$(grep -c "^    ${node} \-\-> " "$file" 2>/dev/null || echo 0)
    if [ "$count" -gt 1 ]; then
      echo "WARNING: $node has $count outgoing edges:"
      grep "^    ${node} \-\-> " "$file"
    fi
  done
done

# 检查动态图函数调用关系（重要！）⚠️
# 常见错误：把调用者的调用画成被调用者的调用
# 例如：MainFunc调用SRTE获取参数后传给内部函数bbs_func，内部函数bbs_func并不调用SRTE
# 检查方法：
# 1. 先在源码中找到被调用函数的定义，确认它是否调用其他函数
# 2. 检查PlantUML中该函数的调用关系，确认箭头方向是否正确
# 3. 特别关注有参数传递的函数，参数是调用者获取后传入的，不是被调用者内部获取的
grep -n "Func -> InternalFunc :" swdd/{模块名}/*.md | head -20

# 检查内部函数是否错误调用外部模块（重要！）⚠️
# 典型错误：HasFault -> SRTE、BBSM_bIsInternalTriggerActive -> AMSG
# 这是错误的！因为内部函数（如BBSM_bHasVoltageFault、BBSM_bIsInternalTriggerActive）本身不调用任何外部函数
# 参数是由MainFunc获取后传给他的
# 检查PlantUML中是否有 "内部函数 -> 外部模块" 的调用
grep -nE "HasFault -> SRTE|HasFault -> AFAULTM|IsIntTrg -> AMSG|IsIntTrg -> SRTE" swdd/{模块名}/img/*.puml
# 如果找到上述错误调用，检查源码确认内部函数是否真的调用了外部模块
# 正确做法应该是：MainFunc -> SRTE/AFAULTM/AMSG 获取参数，然后 MainFunc -> 内部函数 传入参数

# 检查 PlantUML 源码问题（必须使用源码，不能用PNG）
grep -n "!\[.*Dynamic.*\](img/.*.png)" swdd/{模块名}/*.md  # 检查是否错误使用PNG
grep -n "```plantuml" swdd/{模块名}/*.md         # 确认 PlantUML 源码存在

# 检查静态图源码问题
grep -n "!\[.*Static.*\](img/.*.png)" swdd/{模块名}/*.md   # 检查是否错误使用PNG
grep -n "```mermaid" swdd/{模块名}/*.md        # 确认 Mermaid 源码存在

# 检查箭头标签（确保不是自然语言描述）
grep -n "calibration parameter" swdd/{模块名}/*.md  # 检查是否有错误的标签

# 检查 img 目录文件完整性
ls -la swdd/{模块名}/img/*.png | wc -l  # 统计PNG文件数量
ls -la swdd/{模块名}/img/*.mmd | wc -l  # 统计Mermaid文件数量
ls -la swdd/{模块名}/img/*.puml | wc -l  # 统计PlantUML文件数量

# 检查MD文档结构是否符合转换要求
grep -n "Figure.*Flowchart" swdd/{模块名}/*.md        # 确认函数流程图标题格式正确
grep -n "2.4.1\|Static Diagram" swdd/{模块名}/*.md   # 确认静态图位置正确
grep -n "2.6 Dynamic Behavior" swdd/{模块名}/*.md     # 确认动态图位置正确
grep -r $'\r' swdd/{模块名}/*.md                      # 检查是否有CRLF行尾（不应有）
file swdd/{模块名}/*.md                                 # 确认文件为ASCII/UTF-8 text

# 检查表格格式（确保分隔行格式正确）
grep -n "^|.*|$" swdd/{模块名}/*.md | grep -v "|--"   # 检查是否有无效的表格行

# 检查动态图是否有生命周期（activate/deactivate）
grep -c "activate" swdd/{模块名}/*.md                  # 确认有activate标记
grep -c "deactivate" swdd/{模块名}/*.md                # 确认有deactivate标记
```

---
