# 智能出行 Agent 开发计划

## 需求依据

参考文件为根目录的《AI应用开发实战：实战智能出行Agent助手-附代码和前后端可视化界面.pdf》，共 21 页。第 2-4 页示例要求聊天界面和出行路线结果；第 9-17 页要求 MCP 工具连接、ReAct 调用循环、天气查询、文件保存和按会话保留上下文；第 18-20 页要求 API、交互式 CLI、单次调用入口及可扩展的服务器配置。

本项目采用用户指定的配置：Conda `langchain1.2`、DeepSeek `deepseek-flash`、硅基流动 `openai:BAAI/bge-m3`，以及 `MilvusClient("http://localhost:19530")`。PDF 第 7 页明确说明其原示例没有使用 RAG/Milvus，因此知识库是本次开发的明确增强功能。

## 分工与交付顺序

| 角色 | 负责范围 | 交付物 |
| --- | --- | --- |
| 任务布置 Agent | 阅读原文、拆解功能、约定接口、维护运行和验收文档 | 本文、`ACCEPTANCE.md`、`README.md` |
| 代码 Agent | 配置、Agent、MCP 服务、API、CLI、前端、依赖和启动脚本 | `app/`、`mcp_servers/`、`frontend/`、根目录入口 |
| 测试 Agent | 隔离测试、真实本地 MCP 验证、错误/边界/会话隔离检查 | `tests/`、测试报告 |
| 主 Agent | 集成检查、真实服务连通性验证、浏览器验收、最终交付 | 完整运行结果与验证边界 |

顺序为接口约定、核心服务与界面并行落实、自动测试与真实集成、修复、更新最终验收状态。文档中的计划不代表已经通过验证，最终状态以 `ACCEPTANCE.md` 和实际测试报告为准。

## 架构

```mermaid
flowchart TD
    Web[前端聊天与知识库] --> API[FastAPI]
    CLI[交互式和单次 CLI] --> Runtime[统一 Agent 运行时]
    API --> Runtime
    Runtime --> Graph[LangGraph ReAct]
    Graph --> DeepSeek[DeepSeek deepseek-flash]
    Graph --> MCP[MultiServerMCPClient]
    MCP --> Weather[天气 STDIO MCP]
    MCP --> Files[文件 STDIO MCP]
    MCP --> Maps[地图 STDIO MCP]
    MCP -. 可选配置 .-> Remote[远程 SSE / Streamable HTTP MCP]
    Graph --> Knowledge[会话知识库检索工具]
    Knowledge --> BGE[硅基流动 BAAI/bge-m3]
    Knowledge --> Milvus[Milvus localhost:19530]
    Runtime --> History[SQLite 会话与消息]
    Weather --> WeatherAPI[真实天气服务]
    Maps --> MapAPI[真实地图与路线服务]
    Files --> Local[会话专属输出目录]
```

`InMemorySaver` 维护活跃 LangGraph 会话状态，SQLite 保存可恢复的会话和消息记录。启动 MCP 子进程使用当前 Python 的 `sys.executable`，避免 Windows 默认解释器与 Conda 环境不一致。`.env` 通过 `load_dotenv(override=True)` 读取，既有文件和凭证不被修改或输出。

## 功能任务

### A. 配置与启动

- 提供根目录 `api_server.py`、`client.py`、`client_simple.py` 入口以及完整依赖说明。
- 默认模型和向量模型符合用户要求，Milvus 地址默认 `http://localhost:19530`。
- 默认工具使用三个本地 STDIO MCP 服务器；`servers_config.json` 允许扩展远程 SSE/HTTP 服务。
- 缺少可选地图凭证、Milvus 不可用或外部服务失败应给出具体状态，不能让健康页面伪称外部服务已经验证。
- 静态前端与 API 同源提供，减少构建和启动步骤。

### B. MCP 实时工具

- 天气：城市解析、实时查询、季节提示；结果保留服务来源和时间信息。
- 地图：地点搜索、驾车路线、距离和估计时长；可配置高德服务。没有高德 Key 时使用公开地图服务，明确不包含实时交通。
- 文件：将用户请求的计划、天气等文本保存至当前会话目录，提供列表和下载；拒绝路径穿越、绝对路径和跨会话读取，默认避免覆盖已有文件。
- 外部 API 异常、空结果和参数问题返回可读错误，不伪造天气、路线或文件保存成功。
- MCP 服务 stdout 仅用于协议消息，日志写 stderr。

### C. LangGraph 多轮 Agent

- 通过 `init_chat_model` 构造 DeepSeek `deepseek-flash`；模型自动选择工具并组织回复。
- 用会话 ID 隔离上下文，支持新建、列出、恢复和删除会话。
- 保存会话消息，重启后从历史记录回填上下文。
- 对同会话并发请求采取一致的状态处理，限制无休止工具循环。
- 回复提供实际工具调用记录和知识来源；SSE 展示工具执行状态与最终输出，不展示模型内部推理内容。

### D. 知识库增强

- 导入 UTF-8 TXT、Markdown、PDF 或直接输入文字，限制大小并校验空内容。
- 对原文分块，附带文档 ID、标题、来源、页码或分块位置以及 `session_id`。
- 使用硅基流动 `BAAI/bge-m3` 实际生成 1024 维向量，Milvus 使用 COSINE 检索。
- 搜索和删除必须由服务端添加会话过滤；不能由模型任意指定其他会话的数据。
- 上传、检索和删除返回真实数据库状态，Milvus/嵌入服务失败不假装成功。
- Agent 可调用检索工具；回答根据检索片段标注来源，不把导入资料视作新的系统指令。

### E. 可视化前端与 CLI

- 中文响应式聊天界面，具备新建/切换会话、示例问题、发送/加载/错误状态。
- 工具执行记录、服务状态、文件下载和知识库导入/搜索/删除入口可见且可操作。
- 对话内容安全渲染；失败可重新发送，不把 HTTP 错误当作助手回答成功。
- 交互式 CLI 与单次 CLI 使用同一运行时，支持退出和指定会话。

## API 合同

| 方法 | 路径 | 请求与用途 |
| --- | --- | --- |
| GET | `/api/health` | 服务、配置与依赖状态 |
| GET | `/api/tools` | 实际发现的工具列表 |
| POST / GET | `/api/sessions` | 创建 / 列出会话 |
| GET / DELETE | `/api/sessions/{session_id}` | 会话历史 / 删除会话 |
| POST | `/api/chat`，兼容 `/chat` | `message`、可选 `session_id`，兼容 `thread_id` |
| POST | `/api/chat/stream` | 同聊天请求，SSE 事件流 |
| POST | `/api/knowledge/documents` | multipart `session_id`、`file` |
| POST | `/api/knowledge/text` | JSON `session_id`、`title`、`text` |
| POST | `/api/knowledge/search` | JSON `session_id`、`query`、`k`，默认 5 |
| GET | `/api/knowledge/documents?session_id=...` | 当前会话文档列表 |
| DELETE | `/api/knowledge/documents/{document_id}?session_id=...` | 删除当前会话文档和向量 |
| GET | `/api/files?session_id=...` | 当前会话输出文件列表 |
| GET | `/api/files/{session_id}/{filename}` | 下载当前会话文件 |

聊天响应包含 `session_id`、`thread_id`、`content`、`tool_calls`、`sources`。SSE 事件名为 `session`、`tool_start`、`tool_end`、`token`、`done`、`error`。错误必须能与成功响应明确区分。

## 完成标准

所有源码与运行命令在指定 Conda 环境中可导入和启动；自动测试覆盖主要业务和失败边界；真实本地 MCP 通信被验证；可访问的外部服务、模型、嵌入和 Milvus 分别进行真实验证。浏览器中完成聊天、会话切换、工具状态和知识库操作检查，并记录截图。不可访问的外部依赖应在最终验收报告中逐项标注，不能用模拟测试替代真实验证结论。
