# 任务：按已批准的设计实现代码

{{context}}
## 设计依据（以此为准）

1. {{doc_basis}}
2. **选定方案 {{selected}}**（见下文），审核意见：

   > {{review_comment}}

3. **评审要求开发时必须处理的问题**：

{{must_fix}}

**审核意见代表需求方的决定**：评审意见中要求"需求方确认"或"需求基线化"的事项，审核通过并给出意见即视为已确认，不要再列为 `deferred`。只记录编码本身无法完成的事项。

{{sad_rule}}

<选定方案>
{{proposal}}
</选定方案>
{{feedback}}
{{kind_note}}## 要求

1. 先读{{read_first}}，再动手修改。
2. 改动只限于实现本需求所必需的范围，不顺手重构无关代码。
3. 新增或修改的函数、宏、变量要有与现有代码一致的注释。
4. {{self_build}}

## 输出字段

- `summary`：一句话概括本次代码改动，不超过 80 字（会用作提交信息）。
- `changes`：每个改动文件一项：`file`（相对路径）和 `description`（改了什么）。
- `must_fix`：逐条对应上面"必须处理的问题"：`item`（问题摘要）、`status`（`done` / `not_applicable` / `deferred`）、`note`（怎么处理的，或为什么不处理）。没有问题时为空列表。
- `self_build`：`ran`（是否运行了编译）、`passed`（是否通过）、`note`（警告情况等）。
- `build_command`：{{build_field}}
- `deviations`：与 SAD / 方案不一致、或设计未写到而自行决定的地方；发现文档本身的问题也写在这里。没有则为空列表。
