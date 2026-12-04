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
`coverage.json` 用 swuv 的 `collect_coverage.py` 生成，不要手写或改写：编排程序要用其中逐文件的已覆盖 / 未覆盖行和逐行分支数据。

## 判定范围：本次改动的代码

编排程序按本次改动的代码判定（用 git diff 算出本分支新增和修改的行），不按整个模块：

- 覆盖率：本次改动的可执行行和这些行上的分支要达到 `coverage_targets`；改动的源文件必须纳入单元测试构建（在 `ut_spec.json` 的 `source_dirs` 范围内）。
- MISRA mandatory、圈复杂度：只看本次改动的行和函数。
- 模块里没有改动的代码，覆盖率不足、原有的 MISRA 违规、原有的超复杂度函数都不算不通过，也不要为了它们去补测试或写缺陷；如实报告在结果文件里即可，值得提醒的写进 `notes`。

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
  - `statement` / `branch`：`coverage.json` 里整个模块的覆盖率，取 0～1 的小数（只作参考）；
  - `misra_mandatory`：MISRA mandatory 违规数；`ccn_ok`：圈复杂度是否不超限；
  - `coverage_gaps`：本次改动的代码里没有覆盖到的行或分支，逐条写明位置和不可达理由；改动的源文件无法纳入测试构建时也写在这里，写明文件名和原因；没有则为空列表；
  - `defects`：本次改动的代码里的缺陷，或本次改动引出的缺陷（哪个用例、期望与实际、怀疑的代码位置），没有则为空列表；与本次改动无关的原有问题写进 `notes`；
  - `defaults_used`：`ut_spec.json` 中按默认值填写的项，没有则为空列表。
- `design_deviation`：{{deviation_field}}
- `notes`：不影响判定、但值得人看到的说明（与方案原文不同但与 SAD 一致的地方、单模块分析造成的误报等）；没有则为空列表。
- `passed`：按上面的判定范围，全部模块都满足判定（用例全过、本次改动的代码覆盖率达标或缺口已说明、本次改动的代码没有 MISRA mandatory 违规、改动的函数圈复杂度不超限）且没有设计偏差时为 true。
- `defect_report`：不通过时给开发步骤看的缺陷报告，只写开发步骤需要修的问题（汇总所有模块）；通过时为空字符串。
