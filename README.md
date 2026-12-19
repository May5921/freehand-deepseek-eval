# Freehand vs Pi × DeepSeek-V4.1-Flash 公开评测仓库

用 **GitHub Actions**（公开仓库免费 runner + Docker 隔离）对比评测：
- **实验组**：[microsoft/FreeHand](https://github.com/microsoft/FreeHand)（极简单 `bash` harness）
- **对照组**：**Pi**（`@earendil-works/pi-coding-agent`）

搭配 **DeepSeek-V4.1-Flash**（或任意 OpenAI 兼容接口）跑同样的任务并生成并排对比表。

## 目录结构

- `.github/workflows/eval-freehand.yml`：仅支持手动触发（`workflow_dispatch`）的分片并发评测工作流
- `tasks/smoke.json`：3 道自带验证脚本的最小端到端冒烟题（先跑通链路、再接公开基准如 Terminal-Bench 4）
- `scripts/run_eval.py`：为每道题启动独立 Docker 容器，调用 `freehand` 执行并自动判分
- `scripts/summarize.py`：汇总各分片结果并输出 Markdown 报表

## 快速开始

### 1. 创建公开 GitHub 仓库并推送

将本目录初始化为 git 仓库并推送到你的公开 GitHub 仓库（**切勿提交任何 API Key**）：

```bash
git init
git add .
git commit -m "Initial Freehand eval scaffold"
git branch -M main
git remote add origin https://github.com/<你的用户名>/<仓库名>.git
git push -u origin main
```

### 2. 配置 GitHub Secrets

打开仓库的 **Settings → Secrets and variables → Actions → New repository secret**：

- Name: `DEEPSEEK_API_KEY`
- Value: 你的 API Key

> 公开仓库安全提示：
> - 工作流仅允许 `workflow_dispatch` 手动触发，不会因外部 PR 泄露 Secret。
> - 工作流日志对所有人可见，请勿把 Key 或隐私内容写进任务提示词。
> - Freehand 默认无命令审批，本脚本默认在独立 Docker 容器内执行，不要在无隔离的宿主机上直接跑不可信任务。

### 3. 手动触发评测

1. 打开仓库 **Actions** 页面
2. 选择 **Evaluate Freehand** → **Run workflow**
3. 按需修改参数：
   - `model`：接口上的模型 ID（请填你所用 API 提供商实际的 DeepSeek-V4.1-Flash 模型名）
   - `api_base`：OpenAI 兼容接口地址，默认 `https://api.deepseek.com/v1`
   - `tasks_file`：默认 `tasks/smoke.json`
   - `timeout_sec`：单题超时秒数（默认 `300`）
4. 跑完后：
   - 在运行摘要（Summary）页面直接看汇总表格
   - 在 Artifacts 中下载每道题的 stdout/stderr 与结果 JSON

## 接入 Terminal-Bench 4 等公开基准

冒烟测试确认 `freehand` 调用、API 鉴权、Docker 隔离和报表汇总都通了之后，可以按同样格式扩展 `tasks/*.json`，或者在工作流中新增一个 job 接入 [Terminal-Bench](https://github.com/laude-institute/terminal-bench) 的指定子集。
