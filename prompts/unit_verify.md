# 任务：为本次改动的模块更新详细设计（SWDD），并完成单元验证

{{context}}
## 本次改动的模块（编排程序根据 git diff 算出）

{{modules}}

- SWDD 输出根目录：`{{swdd_dir}}`；文档前缀：`{{prefix}}`
- 单元测试根目录：`{{ut_root}}`（每个模块一个子目录 `{{ut_root}}/<模块名>/`）
- {{build_info}}
- Excel 交付物：{{deliverables}}
- 需求的 ASIL 等级：{{asil}}（写入各模块 `ut_spec.json` 的 `asil`，覆盖率目标按 swuv 的规则随 ASIL 确定；已有 `ut_spec.json` 的 ASIL 更高时保留更高的）

## 步骤

对上面每个模块依次执行：

1. {{swdd_step}}
2. 使用 `swuv` skill，按其中的"非交互模式"以刚生成的 SWDD 为输入完成单元验证：派生用例、静态验证、执行单元测试并采集覆盖率、对账、生成 HTML 报告、自检。

`static.json`、`coverage.json`、`cases.json` 必须生成在 `{{ut_root}}/<模块名>/` 下，编排程序会读取它们核对结果。

{{kind_note}}## 设计依据

{{basis}}只针对单个模块做静态分析造成的 MISRA advisory 误报（例如函数在别的编译单元被调用），也写进 `notes`。

选定方案 {{selected}}，审核意见：

> {{review_comment}}

<选定方案>
{{proposal}}
</选定方案>

## 输出字段

- `summary`：一句话概括本步结果，不超过 80 字（会用作提交信息）。
- `modules`：每个模块一项：
  - `module`、`swdd_path`（SWDD 文件相对路径）、`swdd_changes`（新增 / 修改 / 删除了哪些单元）；
  - `cases` 用例数，`executed` / `passed` / `failed` 测试函数执行数、通过数、失败数；
  - `statement` / `branch`：覆盖率，取 0～1 的小数；
  - `misra_mandatory`：MISRA mandatory 违规数；`ccn_ok`：圈复杂度是否不超限；
  - `coverage_gaps`：未达到覆盖率目标的缺口及不可达理由，没有则为空列表；
  - `defects`：发现的缺陷（哪个用例、期望与实际、怀疑的代码位置），没有则为空列表；
  - `defaults_used`：`ut_spec.json` 中按默认值填写的项，没有则为空列表。
- `design_deviation`：{{deviation_field}}
- `notes`：不影响判定、但值得人看到的说明（与方案原文不同但与 SAD 一致的地方、单模块分析造成的误报等）；没有则为空列表。
- `passed`：全部模块都满足判定（用例全过、覆盖率达标或缺口已说明、MISRA mandatory 为 0、圈复杂度不超限）且没有设计偏差时为 true。
- `defect_report`：不通过时给开发步骤看的缺陷报告（汇总所有模块的问题）；通过时为空字符串。
