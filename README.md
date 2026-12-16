# req-pipeline · 研发自动化工作流 V1.0

需求 / 问题 → 双方案设计（问题为根因分析）与交叉评审 → 人工审核 → 按需更新 SRS/SAD → 编码 → 编译门禁
→ SWDD 与单元验证 → 按任务的选择合入当期开发分支，或保留在临时分支上（默认）。

- **安装和使用**：见 [docs/安装与使用说明.md](docs/安装与使用说明.md)（双击 `install.cmd` 安装，桌面"软件开发工作台"使用）。
- **流程设计**：见 `docs/workflow/`：工作流说明、流程图（`.drawio`）、落地实施步骤（含经验与改进总表）。
- **Claude Code skill 入口**：本目录的 `SKILL.md`（安装时挂到 `~/.claude/skills/req-pipeline`）。

## 目录

| 位置 | 内容 |
|---|---|
| `orchestrator/` | 编排程序：状态机（`machine`）、agent 调用（`agents`）、各步骤（`steps`）、git 与编译门禁（`gitops`、`executor`）、软件开发工作台网页（`web`）、项目识别（`projects`）、安装与打包（`setup`、`doctor`、`package`） |
| `prompts/`、`schemas/` | 每个 agent 步骤的提示词模板和要求返回的 JSON Schema |
| `config/` | 配置模板 `projects.example.yaml`；需求 / 问题字段 `req_fields.yaml`、`bug_fields.yaml` |
| `skills/` | 领域 skill 的唯一来源（srs / sad / swdd / swuv），`req setup` / `req skills sync` 安装到 agent |
| `docs/` | 安装与使用说明 |
| `tests/` | pytest |
| `req.py`、`install.cmd`、`install.ps1` | 命令入口（自动使用本目录的 `.venv`）；一键安装 |

程序目录只放代码，升级时整体替换。运行数据在**工作目录**（`--home` 或 `REQ_PIPELINE_HOME`，默认 `~/.req-pipeline`）。

## 开发

```bat
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m pytest -q                 :: 全部测试（不调用真实 agent）
.venv\Scripts\python req.py doctor                :: 环境自检
.venv\Scripts\python req.py package               :: 打安装包到 ..\release\（只含已提交的文件，先提交再打包）
.venv\Scripts\python req.py package --dir ..\release\req-pipeline   :: 不打 zip，同步到发布用的 git 仓库，在那里检查后自己提交
```

改动 `skills/` 后运行 `req skills sync` 同步到 agent。版本号在 `orchestrator/__init__.py`。
