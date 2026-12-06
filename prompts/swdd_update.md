# 任务：为本次改动的模块更新详细设计（SWDD）

{{context}}
## 本次改动的模块（编排程序根据 git diff 算出）

{{modules}}

- SWDD 输出根目录：`{{swdd_dir}}`；文档前缀：`{{prefix}}`
- **本任务按设置跳过 SWE.4，不做单元验证**：不要调用 `swuv` skill，不要编写或运行测试，不要在 `{{ut_root}}/` 下创建或修改文件。

## 步骤

对上面每个模块依次执行：{{swdd_step}}

## 设计依据

{{basis}}

选定方案 {{selected}}，审核意见：

> {{review_comment}}

<选定方案>
{{proposal}}
</选定方案>

## 输出字段

- `summary`：一句话概括本步结果，不超过 80 字（会用作提交信息）。
- `modules`：每个模块一项：`module`、`swdd_path`（SWDD 文件相对路径）、`swdd_changes`（新增 / 修改 / 删除了哪些单元）。
- `design_deviation`：{{deviation_field}}
- `notes`：不影响判定、但值得人看到的说明（与方案原文不同但与 SAD 一致的地方等）；没有则为空列表。
- `passed`：没有设计偏差时为 true。
- `defect_report`：有设计偏差时给开发步骤看的说明（要怎么改代码才与 SAD 一致）；没有偏差时为空字符串。
