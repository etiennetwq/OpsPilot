# Dify Workflow 接入指南（OpsPilot + LLM Security Audit Gateway）

本指南说明如何在企业常用的 **Dify** 平台中，将你的两个自研服务无缝接入业务工作流：

## 1. 将安全网关接入 Dify 模型供应商（透明安全代理）
1. 启动本地安全网关：`uvicorn main:app --host 0.0.0.0 --port 8000`
2. 在 Dify 控制台进入 **设置 → 模型供应商 → OpenAI-API-compatible**：
   - **API Endpoint URL**：`http://host.docker.internal:8000/v1`
   - **API Key**：网关签发的测试密钥（如 `test_token_123`，服务端以 SHA-256 哈希校验）
   - **Model Name**：`deepseek-chat`
3. 接入后，Dify 内所有 LLM 节点流量自动经过网关的 **L0/L1/L2 Prompt 注入检测、Token 配额限流、SSE 流式 PII 脱敏与 SQLite/PostgreSQL 审计**。

## 2. 将 OpsPilot 导入 Dify 自定义工具（Custom Tool）
1. 启动 OpsPilot：`python -m opspilot.cli serve`（监听 `8765`）
2. 在 Dify 进入 **工具 → 自定义 → 创建自定义工具**，直接粘贴 [dify_opspilot_openapi.json](dify_opspilot_openapi.json) 中的 OpenAPI 3.1 Schema。
3. 在 Dify **Chatflow / Workflow** 中编排节点：
   - `开始节点（用户故障描述）`
   - `HTTP 请求节点 → 安全网关 POST /v1/scan`（前置安全筛查，高危直接分支拦截）
   - `Agent / 工具节点 → 调用 OpsPilot diagnoseIncident / searchLogsLiteral / getLogStats`
   - `LLM 回答节点`（基于返回的行号与文档引用生成中文排障报告）
