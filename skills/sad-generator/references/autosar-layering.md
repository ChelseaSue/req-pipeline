# AUTOSAR 项目的分层架构（→ 7.2.1 / 7.2.3 / 7.2.5 / 7.2.6）

**何时用本文件**：项目有 AUTOSAR 需求时，7.2 静态架构**一律按本文件建模**，不再用 `diagram-guide.md ①`
的通用骨架（应用/服务/HAL/复杂驱动‖基础软件/芯片抽象‖OS）。判定“有 AUTOSAR 需求”的依据（满足任一）：

- 需求侧明确：SRS/系统需求/客户需求/SOR 写明 AUTOSAR（Classic Platform）、RTE、ARXML 交付；
- 用户或平台规划明确：如“后续方案统一用 AUTOSAR”、基础软件组提供了 AUTOSAR 平台架构；
- 棕地代码已在用：`discover_inputs.py` 报出 AUTOSAR 迹象（`*.arxml`、`Rte*.c/h`、`EcuM/BswM/Com/Dcm/Dem/NvM` 目录），
  并且核实代码里确实在用（有 RTE 或成套的 BSW 配置）。

**不算依据**：只用了厂商的 MCAL、个别目录恰好同名、芯片手册写“支持 AUTOSAR”。没有依据时**默认不采用**。

判定结果属于第 2 步的**范围决定**，记入缺口清单顶部（含日期），之后不再反复追问；工作台模式下写进结果的 `platform`。

本文件里的**层名、AUTOSAR 模块名是标准术语，可直接使用**；SWC 名、器件名、信号名一律来自项目输入。
文中与脚本示例配置里的 `Prd_*`、`Plt_*`、`Cst_*`、`CDD_Dev*` 等只是占位名，**不得照抄进产出**。

同一类产品有多个项目、或要求“换硬件不改应用 / 可配置”时，**再读 `product-line-config.md`**：
客户适配层、配置包、统一诊断结果、强制控制仲裁都在那里。

---

## 1 核心设计立场（为什么不能只画“RTE 之上一层应用”）

AUTOSAR 标准架构图在 RTE 之上只有一层 SWC。照搬它，会在多产品复用上出两个问题：

1. **缺“平台应用 SWC”这一档**。电压监控、NTC/传感器采集、负载执行器（开关+诊断）、电机控制、故障聚合、
   通用 DID/安全访问回调——AUTOSAR 标准 BSW 没有，又不属于任何具体产品。图上不给位置，结果就是每个产品的
   SWC 各写一遍。
2. **安全分区被当成功能划分**。基础软件平台图常把应用层只分成 ASIL / QM 两块。ASIL/QM 回答的是
   “隔离等级”，不回答“怎么拆、能否复用”。

所以 AUTOSAR 项目的 RTE 以上**按两个正交维度**划分：

| 维度 | 取值 | 回答的问题 |
|---|---|---|
| 复用维度 | **产品应用 SWC**（产品专有，换产品即替换）/ **平台应用 SWC**（跨产品复用，参数由配置注入） | 能不能复用 |
| 安全维度 | QM 分区 / ASIL 分区（OS-Application + MPU） | 隔离到什么等级 |

有多个客户或多套通信矩阵时，RTE 之上再并列一档 **客户适配 SWC**（客户信号 ↔ 内部标准信号、故障码/DID 映射），
只依赖 RTE，与产品应用互不依赖。只有一个客户时不设。

### SWC / 模块归属判据（逐个功能过一遍）

1. 离开本产品还有意义吗？没有 → **产品应用 SWC**。
2. 有意义、AUTOSAR 标准 BSW 又没有 → **平台应用 SWC**（阈值/查表/通道由产品配置注入）。
3. AUTOSAR 标准 BSW 已有 → **直接用 BSW 模块 + 配置**，不写 SWC、不自研。
   典型：信号收发与超时（Com）、非易失（NvM）、DTC 与防抖（Dem）、故障→功能抑制（FiM）、
   启动/休眠/唤醒（EcuM/BswM/ComM/LinSM/CanSM）、看门狗监督（WdgM）、加密（Csm）。
4. 与外挂器件绑定或时序苛刻（FOC、SPI 预驱、SBC）→ **CDD 栈**。
5. 板级 IO（ADC/DIO/电源轨/功率通道）→ **IoHwAb**（ECU 抽象层），SWC 经 RTE 访问。

信号处理（滤波、消抖、有效性判断）和执行器约束属于 RTE 之上的平台应用 SWC，相当于 AUTOSAR 的传感器/执行器 SWC，
**不属于 BSW 服务层**；板级换算（ADC→物理量、查表）在 IoHwAb。评审方若按“应用 / 服务 / ECU 抽象 / MCU 抽象”
通用四层模型，会把“服务层不做信号处理”判成偏差。SAD 的架构图读图说明里要写一句：平台应用层组件是平台应用 SWC，
文中“服务层”专指 BSW 服务层。

**不要在 AUTOSAR 项目里自研信号总线/事件总线、OS 适配服务、通信/存储/模式服务**——这些由 RTE 与标准 BSW
承担；自研只会形成第二套机制，和 RTE 抢职责。
（采购的 BSW 栈缺少某些模块、或没有 RTE 生成器时的过渡做法见 2.5、2.6。）

---

## 2 层模型（层名照用，保证 `layer_check.py` 与下游 `code-generator` 口径一致）

| 层（写进组件表“层”列的名字） | 内容 | 平级关系 |
|---|---|---|
| 产品应用层 | 产品应用 SWC | — |
| 平台应用层 | 平台应用 SWC | — |
| 客户适配层（可选） | 客户适配 SWC：通信适配、诊断适配 | 与平台应用层并列 |
| 运行时环境层 | RTE（含 SchM 生成物） | — |
| 服务层 | EcuM/BswM/ComM/xxSM/WdgM、Com/PduR、Dcm/Dem/FiM/Det、NvM、Csm（按项目取用） | — |
| ECU抽象层 | IoHwAb、LinIf/LinTp/LinTrcv、CanIf/CanTp/CanTrcv、MemIf/Fee、CryIf、WdgIf | — |
| 复杂驱动服务层 | CDD Server：对 RTE 暴露端口的 CDD 服务 | 与服务层+ECU抽象层并列（CDD 栈） |
| 复杂驱动接口层 | CDD IF：外挂器件驱动、实时算法核 | 同上 |
| MCAL层 | AUTOSAR MCAL；或 AMAL（把厂商 SDK 包装成 MCAL 接口） | 与操作系统层平级 |
| 操作系统层 | OS 栈：AOAL（AUTOSAR OS 接口适配）+ 内核（FreeRTOS / AUTOSAR OS / 自研 OS） | 与 MCAL层平级 |
| 横切层 | Library（E2E/CRC/队列/Std_Types）、产品配置 ARXML、板级配置 ARXML | 任意层可用 |

**RTE 是应用软件与底层软件的分界线**：之上由应用团队开发并用项目配置裁剪，之下主要由原厂工具配置。

项目用不到的层/模块直接不画（无外挂器件就没有 CDD 栈；芯片有 AUTOSAR MCAL 就没有 AMAL），但**不要改层名**。

### 2.1 分层规则表（7.2.1 必附，按项目补“现状违反实例”列）

| 编号 | 规则 | 判定方法 |
|---|---|---|
| R1 | **SWC 只经 RTE 通信**：SWC 源文件只 include `Rte_<Swc>.h`，不得 include BSW/IoHwAb/CDD/MCAL 头文件 | 静态检索 include |
| R2 | **产品→平台单向**：产品 SWC 可连接平台 SWC 端口；平台 SWC 不得引用任何产品 SWC 的接口或数据类型 | 合法边表无“平台应用层→产品应用层” |
| R3 | **同档 SWC 只用 S/R 或 C/S 端口协作**，不共享全局变量 | ARXML 端口连接 + 评审 |
| R4 | **RTE 以下按 AUTOSAR 分层**：服务层→ECU抽象层→MCAL层；服务层直连 MCAL 仅限 AUTOSAR 规范许可的情形（如 EcuM→Mcu） | 合法边表 |
| R5 | **CDD 栈两级**：RTE 只访问 CDD Server；CDD IF（器件驱动）只被 CDD Server 或 IoHwAb 使用 | 合法边表 |
| R6 | **OS 访问收口**：SWC 只经 RTE 事件/任务映射用 OS；BSW/IoHwAb/CDD 只经 SchM 临界区用 OS；内核差异由 AOAL 屏蔽 | 合法边表 + 内核头文件只出现在 AOAL |
| R7 | **MCAL ‖ OS 平级**、互不依赖；AUTOSAR MCAL 与 AMAL 按芯片二选一 | 合法边表无平级边 |
| R8 | **服务层同层网关**：Com/PduR 与 NvM 所在组件可被同层 Dcm/Dem/BswM 依赖（AUTOSAR 标准接口） | `--same-layer-allow <这两个组件的ID>` |
| R9 | **横切零逻辑**：Library 只含库函数与类型；配置只含 ARXML 生成的常量表 | 横切组件依赖列为空 |
| R10 | **平台 SWC 不含产品常数**：阈值、通道、查表、故障表一律由产品配置注入 | 检索产品信号名前缀只出现在产品 SWC 与产品配置 |
| R11 | **Callout 不手写**：BSW→SWC 的回调走服务端口，由 RTE 生成；不在 BSW 目录手写调用应用函数 | 目录检查 |
| R12 | **客户适配隔离**（设了客户适配层时）：与产品应用层、平台应用层互不依赖，只经 RTE 交换内部标准信号；客户信号名只出现在客户适配层与客户配置 | 合法边表 + 关键字检索 |

### 2.2 合法结构边表（7.2.1 必附，直接复制；`layer_check.py` 以此为输入）

| 源层 | 目标层 | 用途 |
|---|---|---|
| 产品应用层 | 平台应用层 | 端口连接（经 RTE 实现，编译期体现为 `Rte_<Swc>.h`） |
| 产品应用层 | 运行时环境层 | Com 信号端口、NvM/Dcm/Dem/FiM/BswM 服务端口 |
| 平台应用层 | 运行时环境层 | IoHwAb、CDD Server、NvM/Dem 服务端口 |
| 客户适配层 | 运行时环境层 | Com 信号、Dcm/Dem、加密端口；内部标准信号（不设客户适配层时删除本行） |
| 运行时环境层 | 服务层 | 服务端口实现、Com 信号映射 |
| 运行时环境层 | ECU抽象层 | **仅 IoHwAb** C/S 端口 |
| 运行时环境层 | 复杂驱动服务层 | CDD Server 端口 |
| 运行时环境层 | 操作系统层 | Runnable→任务映射、事件 |
| 服务层 | ECU抽象层 | LinIf/CanIf、MemIf、CryIf、WdgIf |
| 服务层 | MCAL层 | **仅 AUTOSAR 规范许可的直连**（EcuM→Mcu 等） |
| 服务层 | 操作系统层 | SchM 临界区、EcuM 启动 OS |
| ECU抽象层 | 复杂驱动接口层 | IoHwAb 经器件驱动访问外挂功率级 |
| ECU抽象层 | MCAL层 | 片上外设 |
| ECU抽象层 | 操作系统层 | **仅 SchM 临界区** |
| 复杂驱动服务层 | 复杂驱动接口层 | CDD Server 组合器件驱动/算法 |
| 复杂驱动接口层 | MCAL层 | SPI/DIO/PWM/ADC/触发单元 |
| 复杂驱动接口层 | 操作系统层 | **仅 SchM 临界区** |

**组件表“依赖”列的写法**：SWC 写 RTE 组件的 ID + 它所连接的平台 SWC（表示端口连接，不是 include）；
同档 SWC 之间经 RTE 协作，**不写进依赖列**（写了就是同层耦合，`layer_check.py` 会报）。
RTE 的依赖列写它转发到的 BSW 服务组件、IoHwAb 组件、CDD Server 组件和 OS 组件。

### 2.3 依赖关系 PlantUML（7.2.1 必附，层间箭头与 2.2 表一致）

```plantuml
@startuml
skinparam backgroundColor #FFFFFF
package "产品应用层" as PAPP {
  [产品 SWC]
}
package "平台应用层" as PLAT {
  [平台 SWC]
}
package "客户适配层" as CST {
  [客户适配 SWC 可选]
}
package "运行时环境层" as RTE {
  [Rte]
}
package "服务层" as SRV {
  [模式管理 通信 诊断 存储 加密]
}
package "ECU抽象层" as ECUAL {
  [IoHwAb 总线If MemIf CryIf WdgIf]
}
package "复杂驱动服务层" as CDDS {
  [CDD Server]
}
package "复杂驱动接口层" as CDDI {
  [CDD 器件驱动 算法核]
}
package "MCAL层" as MCAL {
  [AUTOSAR MCAL 或 AMAL]
}
package "操作系统层" as OS {
  [AOAL 加 内核]
}
PAPP ..> PLAT
PAPP ..> RTE
PLAT ..> RTE
CST ..> RTE
RTE ..> SRV
RTE ..> ECUAL
RTE ..> CDDS
RTE ..> OS
SRV ..> ECUAL
SRV ..> MCAL
SRV ..> OS
ECUAL ..> CDDI
ECUAL ..> MCAL
ECUAL ..> OS
CDDS ..> CDDI
CDDI ..> MCAL
CDDI ..> OS
@enduml
```

### 2.4 版面图（7.2.1 正文主图）

PlantUML 的 package 排不出“三栈并列、MCAL‖OS、Library 竖条、ASIL 分区竖条”的版面，**主图用配置驱动脚本出**：

```bash
python3 scripts/draw_autosar_arch.py <arch.json> --out 软件架构/sad_images/layered_arch_autosar.png
python3 scripts/draw_autosar_arch.py --example > arch.json     # 先导出示例配置再按项目改
```

配置里列出每一档的模块（名称 + 一行说明 + 是否补充项 `star`）、各栈的分期/来源标签（一期/二期/外购/自研）。
版式与常见的基础软件平台架构图一致（左侧层标签、BSW 区内 BSW 栈 / OS 栈 / CDD 栈并列、底部 MCAL‖AMAL、
右侧 Library），便于和基础软件组对图评审。`star` 用来标出相对基础软件平台方案的补充项（红虚线框 + ★）。
画完必须看图：名字是否贴边、框是否重叠。

可选项（示例配置里都有，不需要就删掉对应键）：

| 键 | 作用 |
|---|---|
| `customer` | 在平台应用层右侧并列画客户适配层（需同时有 `platform`） |
| `config_upper` / `config_lower` | 右侧配置栏，以 RTE 为界分成“应用配置”和“硬件配置”；设了它，Library 自动收成最右侧窄条。某一侧不归本项目配置就省略那个键 |
| `zones` | 左侧标出“应用软件 / 底层软件”两段 |
| 模块第三个元素 `"new"` | 画成 ◆ 青色虚线框，表示相对上一版新增或修改，图例文字写在 `new_legend` |

`star`（★）与 `"new"`（◆）含义不同：前者相对平台组方案，后者相对本文档上一版，不要混用一个标记。
平台组已给定 RTE 以下的架构图时，**该部分按原图照画**（模块、文字、标注），差异写在图下说明，不要自行重排。

---

### 2.5 RTE 的形态：完整 RTE 还是轻量 RTE

先看项目实际有什么，再定形态，并写进 6.4 架构选择：

| 形态 | 适用 | 说明 |
|---|---|---|
| 完整 AUTOSAR RTE | 有商用 RTE 生成器，SWC 端口与任务映射进了 ARXML | 按标准使用 |
| 轻量 RTE（生成） | 只买了 BSW 栈，生成的 `Rte.c` 仅做 Com/NvM/Dcm 对接，没有 SWC 间端口和任务映射 | 由配置生成 `Rte_<Swc>.h`，按 AUTOSAR 命名（`Rte_Read_/Rte_Write_/Rte_Call_`，返回 `Std_ReturnType`） |

轻量 RTE 的约定：每个数据元素只有一个提供者，存 RTE 缓存，跨任务访问加临界区；C/S 端口生成为直接函数调用；
调度表决定 Runnable 的周期与顺序；原厂生成的 `Rte.c` 保留并只由轻量 RTE 转接，文件名不得相同。
它是**生成物**，不是自研信号总线：没有运行期注册、广播或消息中枢，以后可换成商用 RTE 而不改 SWC。

### 2.6 目标完整栈与现状要分开写

架构图可以画目标完整栈，但组件表的职责列要用【现状】注明项目真正集成了哪些模块。

- **以实现文件为准，不以目录或头文件为准**：BSW 目录里常只有 `*_Types.h`、`*_Cbk.h` 之类的接口头文件，
  或只有一个回调桩；要看到该模块的 `.c` 或库文件，且被初始化/周期调用，才算已集成。
- 多个项目时逐个核对，LIN 与 CAN 项目集成的模块通常不同。
- 尚未集成的职责（常见为 BswM/WdgM/FiM/xxSM）先由平台 SWC 承接（系统模式、故障聚合与抑制），
  并写明“集成后在组件内部改为调用 BSW，产品应用不变”。图上两处同时出现时，必须有这句说明，否则评审会认为职责重复。

---

## 3 组件定义表（7.2.3）在 AUTOSAR 项目的列

`组件ID | 组件名/实现模块 | 层 | 复用属性 | 职责描述 | 端口/服务 | 依赖 | 实现需求`（需要时加 `ASIL`、`分期/来源` 列）

- **复用属性**取值：产品专有 / 平台通用 / 平台通用·产品可配 / AUTOSAR 标准 / 器件相关 / 第三方。
- **组件 ID 的需求名**建议区分档位（ID 规则见 `template-structure.md`「条目编号」）：产品 SWC 直接用缩写（`BTN`），
  平台 SWC 加 `PLT_`（`PLT_NVM`），客户适配加 `CST_`，BSW 加 `BSW_`，ECU 抽象层加 `IOHWAB_` / `ECUAL_`，CDD 加 `CDD_`；
  例：`HODM-SWAD-GEN-DEMOFW-PLT_NVM-00001`。
- **BSW 组件粒度**：按职责组（模式管理 / 通信 / 诊断 / 存储 / 加密）各一个组件即可，不必一个模块一行；
  通信组与存储组是服务层同层网关（R8）。
- **CAN/LIN 变体、AMAL 等本产品不用但平台保留的组件**：可以列入，实现需求列写 `【预留-xxx 变体】`。
- 使能型组件（RTE、BSW、IoHwAb、Library、配置）的实现需求列写“服务于 …”，不要留空。

## 4 通信机制（7.2.5）在 AUTOSAR 项目的写法

| 方向 | 机制 | 适用场景 |
|---|---|---|
| SWC ↔ SWC（同档或产品→平台） | RTE S/R 端口（状态共享）/ C/S 端口（命令） | 每个 S/R 数据元素唯一提供者 |
| SWC ↔ 总线信号 | RTE ↔ Com 信号映射；接收超时用 Com 超时监控 | 收发帧 |
| SWC → 标准服务 | RTE 服务端口 | NvM、Dem、FiM、Dcm、BswM、ComM、Csm |
| SWC → 硬件 | RTE → IoHwAb C/S | 模拟/数字/电源/功率通道 |
| SWC → 外挂器件/算法 | RTE → CDD Server | 电机、预驱等 |
| BSW → SWC（回调） | 服务端口回调（Dcm DID/RID、NvM 通知、BswM 模式通知），由 RTE 生成 | 诊断读写、存储完成、模式切换 |
| ISR → 上层 | 驱动/CDD 置标志，Runnable 周期取 | ISR 中不跑业务 |

**不设自研总线**，并在本节写明理由：同层协作与状态上行由 RTE 承担。第 9 章时序图把 RTE 画成一个
participant，SWC 之间的箭头经 RTE 中转。

**任务映射**：给出 OS 任务槽（ISR / 1ms / 5ms / 10ms / 100ms / 后台，按项目调整）与 Runnable、BSW
MainFunction 的映射表。任务槽由平台统一定义，产品只在配置里决定“哪个 Runnable 放进哪个槽、以什么顺序”。

## 5 子系统（7.2.6）：多产品复用与安全分区

必须给两张表：

**① 换产品时改什么**——行：产品应用 SWC / 产品配置 ARXML / 平台应用 SWC / RTE / 服务层 BSW / ECU 抽象层 /
CDD 栈 / MCAL层 / 操作系统层 / 板级配置 ARXML；列：换产品 / 换驱动芯片 / 换总线（LIN↔CAN）/ 换 MCU / 换 OS。
目标形态：换产品只替换产品 SWC 与产品配置；平台应用 SWC 零修改。

**② ASIL/QM 分区**——行：产品应用 SWC / 平台应用 SWC / 前提条件；列：QM 分区 / ASIL 分区。前提条件写清：
ASIL 分区需要支持 OS-Application + MPU 的 OS；ASIL 分区使用的 BSW/MCAL/OS 须具备相应等级或做免干扰论证；
跨分区通信用 E2E。项目本期不涉及功能安全时，所有 SWC 放 QM 分区并注明。

若项目有基础软件组/平台组提供的 AUTOSAR 平台方案，另加一张**“与平台方案的关系”**表：哪些部分全部采纳、
哪些是本设计的补充（与版面图的 `star` 标记一一对应）。

## 6 常见错误（评审高频）

| 错误 | 后果 | 正确做法 |
|---|---|---|
| RTE 以上只画一层应用 | 通用能力散落在各产品 SWC，无法复用 | 拆产品应用 SWC / 平台应用 SWC 两档 |
| ECU 抽象层只有总线 If，没有 IoHwAb | SWC 或 CDD 直连 MCAL | IoHwAb 承载板级 IO，SWC 经 RTE 访问 |
| 只画 CAN 栈 | LIN 产品无处落位 | 总线 If 按项目列 LIN/CAN，另一种作变体 |
| 不画模式管理链路 | 休眠唤醒、电压降级没有归属 | 服务层列 EcuM/BswM/ComM/xxSM/WdgM |
| RTE 直接访问 CDD 器件驱动 | 器件差异漏到 RTE 接口 | 经 CDD Server |
| 在 AUTOSAR 项目里自研信号总线/OS 适配服务 | 两套机制并存 | 用 RTE 与 AOAL |
| 故障降级矩阵写进 SWC 代码 | 换产品要改代码 | 优先 FiM 配置，SWC 只处理 FiM 表达不了的组合逻辑 |
| 平台 SWC 引用产品信号名/数据类型 | 平台被产品污染 | 平台接口用平台数据类型，产品在配置中映射 |
| 看到 BSW 目录就认定模块已集成 | 架构依赖了不存在的模块 | 核对 `.c`/库文件与调用点，用【现状】注明 |
| 配置栏画成横跨所有层 | 看不出谁配、用什么工具配 | 以 RTE 为界分应用配置与硬件配置，见 `product-line-config.md` |
| 只按 ASIL/QM 划分应用 | 不说明能否复用 | 复用维度与安全维度两张表并列 |
| 没写明平台应用 SWC 与 BSW 服务层的区别 | 评审按通用四层模型判信号处理“放错层” | 读图说明写明平台应用层组件是传感器/执行器 SWC，“服务层”专指 BSW |
| 架构图标注与正文组件表不一致 | 评审按图提出不存在的问题 | 出图后逐个核对组件说明与组件表职责列 |

## 7 棕地项目从非 AUTOSAR 代码迁移时的对账要点

用户要求做架构对账时，第 4.5 步对账表的“目标组件”列按本文件的组件档位填写，并重点识别：
现状自研的消息中枢/宏重定向（→ RTE）、自研 OS 封装（→ AOAL）、手写 BSW Callout（→ RTE 生成的服务端口）、
混有客户信号与业务逻辑的通信模块（→ 客户适配 SWC + 产品 SWC）、混有产品语义的板级/负载封装（→ IoHwAb + 平台 SWC + 产品配置）、直接调 MCAL/器件驱动的应用模块（→ 经 RTE）。
