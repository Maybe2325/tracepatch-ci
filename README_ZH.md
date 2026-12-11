# TracePatch CI（中文说明）

**基于 [Sentry Agent Tracing](https://docs.sentry.io/platforms/python/tracing/instrumentation/custom-instrumentation/ai-agents-module/)（`sentry-sdk` 3.1.0）端到端追踪的 CI 构建失败根因诊断与沙箱自动验证补丁 Agent**

> **[Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02)** 参赛项目 · [English README](./README.md) · [技术架构说明](./docs/ARCHITECTURE.md) · [Sentry 云端实测与截图指南](./docs/SENTRY_SCREENSHOT_GUIDE.md) · [AI 辅助研发披露](./docs/AI_DISCLOSURE.md)

---

## 项目解决的核心痛点

真实的 CI 构建失败日志往往包含 **30 KB 以上的依赖安装刷屏、ANSI 颜色控制符以及容器内绝对路径堆栈**（如 `/github/workspace/src/...`）。传统朴素 Agent（本项目中的 **`v1-baseline`**）在未接入 Span 级可观测性时存在三大隐蔽故障：

1. **严重的输入 Token 浪费（Bonus: Spotting Wasted Tokens）**：每轮直接将 32 KB 原始日志与整文件代码塞入 Prompt，单轮消耗近 `9,000` 输入 Token；
2. **工具路径解析崩溃与盲目回退（Bonus: Broken Tool Calls）**：未归一化 `/github/workspace/...` 容器路径导致 `inspect_repo_source` 抛出 `ToolPathResolutionError`（在 Sentry 瀑布流中触发红色 `error` Span 并自动关联 Sentry Issue）；
3. **多轮追问重复全量扫描（Bonus: Conversations）**：当开发者追加约束（如“保持向后兼容，不改动公开函数签名”）时，`v1` 再次全量吞入原始日志；而 **`v2-remediated`** 基于 `sentry_sdk.ai.set_conversation_id()` 会话状态复用首轮诊断结论，将第 2 轮输入 Token 缩减 **93%–95%+**。

---

## 快速本地启动（免密钥开箱即用）

```bash
git clone https://github.com/Maybe2325/tracepatch-ci.git
cd tracepatch-ci

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e .

# 运行 11 项完整自动化测试（Sentry 3.1.0 Span 树、PII 脱敏、4 套故障沙箱回归）
pytest -v

# 启动全栈 FastAPI 引擎与中英双语可视化诊断工作台
uvicorn tracepatch.server:app --host 127.0.0.1 --port 8080
```

浏览器访问 `http://127.0.0.1:8080`，右上角支持一键切换 **English / 中文** 及 **深色 / 浅色** 主题。

---

## 接入真人 Sentry 云端与国内直连开源权重模型

复制 `.env.example` 为 `.env`（已被 `.gitignore` 忽略，绝不会提交密钥），填入你的 `SENTRY_DSN` 以及任意 OpenAI 兼容开源模型（支持 **DeepSeek-V3**、**阿里云百炼 Qwen2.5-Coder**、**硅基流动 SiliconFlow** 或本地 **Ollama**）：

```bash
cp .env.example .env
# 编辑 .env 填入 SENTRY_DSN 与 OPENAI_API_KEY 后执行：
python scripts/run_live_traces.py \
  --mode live \
  --markdown-report artifacts/live_sentry_metrics.md
```

详细截图步骤与 90 秒演示视频分镜脚本请查阅 **[docs/SENTRY_SCREENSHOT_GUIDE.md](./docs/SENTRY_SCREENSHOT_GUIDE.md)**。

---

## 开源许可

本项目采用 **[MIT License](./LICENSE)** 开源发布。
