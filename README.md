# 智能出行 Agent 助手

根据根目录的 21 页实战 PDF 开发，使用 LangGraph 管理多轮对话，通过 MCP 连接真实天气、地图和会话文件工具，提供中文聊天界面、FastAPI 和 CLI。聊天模型按要求使用 **DeepSeek `deepseek-flash`**，知识库使用 **硅基流动 `BAAI/bge-m3` + 本地 Milvus**。

PDF 原示例没有使用向量数据库；本项目的文档导入、相似检索和引用回答是根据本次要求增加的知识库功能。功能验证范围和外部依赖状态见 [验收记录](docs/ACCEPTANCE.md)，需求与分工见 [开发计划](docs/IMPLEMENTATION_PLAN.md)。

## 规划、修改和确认

在网页或 CLI 输入「北京 3 天预算 3000 元带老人，每天活动和交通合计不超过 5 小时」。Planner 可以调用只读查询工具，拆出逐日活动、交通时间和费用。Critic 用代码逐项加总并检查已识别的天数、总预算、每日预算、每日时长或单段交通上限。引用已查路线时采用工具返回的分钟数。超限或草案结构无效时最多自动重规划两次。大纲列出识别到的约束，金额和未查证的耗时为估算。

大纲出现后图会暂停。直接输入「预算改为 2400 元」等修改意见即可生成新版本。网页可以点击「确认并导出 Markdown」或「取消规划」，CLI 可以回复「确认导出」或「取消规划」。确认后保存的 Markdown 是当次展示的大纲。单次 CLI 可通过 `--session-id` 继续。普通天气或地点查询保留直接调用工具的流程。

API 的聊天结果和 SSE 的 `done` 事件包含 `review_id`，等待确认时有值。刷新页面可通过会话详情重新获取。客户端提交修改或确认时带回同一 `session_id` 和 `review_id`，过期版本会被拒绝。SSE 的 `plan_check` 事件展示每轮校验结果及超限原因。

模型每次调用读取经过裁剪的历史，按 UTF-8 字节给消息内容和工具参数设置约 24 KB 的预算。系统提示词和工具定义另计。优先保留当前用户问题、最近的完整工具问答和早期用户要求摘录。天气、地点、路线和资料命中先筛选字段，再写入图状态。超长的工具调用和结果可退化为标记为数据的摘录。

## 环境与启动

在 PowerShell 中运行：

```powershell
Set-Location E:\Code\llm\agent-mcp-traval
conda activate langchain1.2
python -X utf8 -m pip install -r requirements.txt
python -X utf8 api_server.py --host 127.0.0.1 --port 8000
```

若当前终端未初始化 Conda，可直接使用已经存在的解释器：

```powershell
& 'D:\conda_envs\langchain1.2\python.exe' -X utf8 api_server.py --host 127.0.0.1 --port 8000
```

打开 [聊天界面](http://127.0.0.1:8000)、[API 文档](http://127.0.0.1:8000/docs) 或 [状态接口](http://127.0.0.1:8000/api/health)。启动入口自动使用当前解释器启动 MCP 子进程，无需另开三个 MCP 终端。

也可运行 `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/start.ps1`。前端采用同源静态 HTML/CSS/JavaScript，无需 Node.js 构建或额外启动前端服务。当前 Conda 环境的应用依赖已验证存在，`pip check` 没有发现依赖冲突。

系统默认面向本机单用户使用，会话 ID 用来区分上下文和文档。若要面向公网提供服务，需另加用户认证与用户级授权。

## 配置

程序从项目根目录的 `.env` 读取配置，调用 `load_dotenv(override=True)`。现有 `.env` 保持原样，不应将文件或真实 Key 提交到仓库。

| 环境变量 | 用途 / 默认值 |
| --- | --- |
| `DEEPSEEK_API_KEY` | DeepSeek API Key，聊天所需 |
| `DEEPSEEK_BASE_URL` | 已有 DeepSeek 兼容服务地址 |
| `SILICONFLOW_API_KEY` | 硅基流动 API Key，知识库所需 |
| `SILICONFLOW_BASE_URL` | 默认 `https://api.siliconflow.cn/v1` |
| `MILVUS_URI` | 默认 `http://localhost:19530` |
| `MILVUS_TOKEN` | 可选 Milvus 认证信息，本地无认证部署留空 |
| `MILVUS_COLLECTION` | 默认 `travel_knowledge_bge_m3` |
| `AMAP_API_KEY` | 可选高德 Web 服务 Key；兼容 `AMAP_MAPS_API_KEY` |
| `DATA_DIR` | 默认项目 `data/`，保存会话与文档元数据 |
| `EXPORT_DIR` | 默认项目 `exports/`，保存按会话隔离的文件 |
| `MCP_CONFIG` | 默认根目录 `servers_config.json` |

模型固定为 `deepseek:deepseek-flash`，嵌入固定为 `openai:BAAI/bge-m3`，向量维度为 1024。状态接口中的 `configured` 仅表示相关配置存在；实际调用结果与服务连通性应分别判断。

默认天气使用无需 Key 的 Open-Meteo。未配置高德时，地图工具使用公开地点查询和 OSRM 驾车路线服务；其估计时长不包含实时交通。外部服务不可达时会返回错误，不生成替代天气、路线或虚假的数据库结果。

## 使用界面

1. 新建旅程，在当前会话中发送请求，例如“查询北京天气，给我今天出门的建议”。
2. 查询路线时写清起点、终点和出行方式，例如“查询广州到深圳的驾车路线”。
3. 需要文件时明确要求保存，例如“把刚才的路线和天气整理成 Markdown 并保存”。
4. 在知识库区域上传 TXT、Markdown 或 PDF，然后在当前会话中提问；也可以通过 API 直接导入文字。每个会话只检索自己的文档。
5. 工具调用记录展示实际调用和结果；文件区域提供当前会话输出的下载入口。

外部 API 有请求限制，首次聊天需要初始化模型和发现 MCP 工具。对话与工具执行失败时，界面显示可读错误，可以修改问题或重试。

## Milvus 与知识库

程序使用 `MilvusClient("http://localhost:19530")` 对应的本地服务，未连接成功时知识库功能会显示不可用状态。聊天和非知识库 MCP 工具不依赖 Milvus。

本次开发已经复用并启动本机原有的 **Milvus 3.0.2** 服务，`pymilvus 2.6.12` 连接后成功读取了服务版本和集合列表。已有服务占用 19530 端口时直接使用它，无需再创建第二套 Milvus。

根目录 `docker-compose.yml` 仅用于没有现成 Milvus 的新环境。确认 19530 端口空闲且 Docker 引擎运行后，执行 `docker compose up -d`；用 `docker compose ps` 检查服务。该备用部署固定 Milvus 2.6.3、etcd 和 MinIO 版本，使用项目独立命名卷，仅向本机暴露 19530/9091。不要与当前已有数据库同时启动。配置已通过 `docker compose config --quiet`，本轮没有启动第二套数据库或删除既有卷。

Milvus 集合保存 1024 维 BGE-M3 向量，使用 COSINE 相似度，附带文档和会话信息。导入流程为解析文档、分块、调用硅基流动嵌入、写入 Milvus、保存元数据；搜索和删除均由服务端约束当前会话。

TXT/Markdown 请使用 UTF-8。PDF 使用文本提取，纯扫描 PDF 需要先做 OCR，暂不支持加密 PDF。单个上传默认限制 10 MiB、PDF 200 页、提取文字 400,000 字符；超出限制、空内容和格式不支持时会给出错误。

首次使用会创建默认集合。若已有同名集合的维度或 schema 不兼容，使用新的 `MILVUS_COLLECTION` 名称或先备份并自行处理旧集合，避免混用不同模型的向量。

## API 示例

PowerShell 新建会话并发起聊天：

```powershell
$session = Invoke-RestMethod -Method Post `
  -Uri 'http://127.0.0.1:8000/api/sessions' `
  -ContentType 'application/json; charset=utf-8' `
  -Body '{"title":"北京出行"}'

$body = @{
  session_id = $session.id
  message = '查询北京今天的天气'
} | ConvertTo-Json

Invoke-RestMethod -Method Post `
  -Uri 'http://127.0.0.1:8000/api/chat' `
  -ContentType 'application/json; charset=utf-8' `
  -Body $body
```

`/api/chat` 返回 `session_id`、`thread_id`、`content`、`tool_calls` 和 `sources`。省略会话 ID 会创建新会话。`/chat` 是兼容路径，`thread_id` 是 `session_id` 的兼容字段。若要继续对话，请重复使用实际返回的 UUID，不要用任意的 `"1"` 字符串作为会话 ID。

| 方法 | 接口 | 用途 |
| --- | --- | --- |
| GET | `/api/health`、`/api/tools` | 服务状态、可用工具 |
| POST / GET | `/api/sessions` | 新建 / 列出会话 |
| GET / DELETE | `/api/sessions/{session_id}` | 获取历史 / 删除会话 |
| POST | `/api/chat`、`/api/chat/stream` | 普通响应 / SSE 响应 |
| POST | `/api/knowledge/documents` | multipart 上传，字段 `session_id`、`file` |
| POST | `/api/knowledge/text` | JSON 导入，字段 `session_id`、`title`、`text` |
| POST | `/api/knowledge/search` | JSON 检索，字段 `session_id`、`query`、可选 `k` |
| GET | `/api/knowledge/documents?session_id=...` | 列出当前会话文档 |
| DELETE | `/api/knowledge/documents/{document_id}?session_id=...` | 删除文档及其向量 |
| GET | `/api/files?session_id=...` | 列出当前会话文件 |
| GET | `/api/files/{session_id}/{filename}` | 下载文件 |

SSE 提供 `session`、`tool_start`、`tool_end`、`plan_check`、`token`、`done` 和 `error` 事件。规划时每次约束校验都会发出 `plan_check`，大纲随 `done` 返回。

## CLI

```powershell
python -X utf8 client.py
python -X utf8 client_simple.py '查询北京天气'
python -X utf8 client_simple.py --session-id '实际返回的会话UUID' --json '继续规划我的行程'
```

CLI 与 Web 使用同一套 Agent、MCP 和持久化会话组件。完整参数和会话选项运行 `python -X utf8 client.py --help` 或 `python -X utf8 client_simple.py --help` 查看。

CLI 可独立运行，无需先启动 API。交互命令为 `/new`、`/sessions`、`/use UUID`、`/help`、`/quit`。CLI 的帮助入口与 Python 编译检查已通过；真实 CLI 聊天尚未在本轮最终验证。

## 扩展 MCP

`servers_config.json` 中的 `mcpServers` 维护服务列表。默认 `{python}` 会替换为当前 Conda 解释器，三个本地服务以 STDIO 运行。新增本地工具时，在 `mcp_servers/` 中用 `FastMCP` 和 `@mcp.tool()` 注册函数，再添加相应 `-m` 模块配置。

如需连接自己的远程 SSE 服务，在现有 `mcpServers` 内增加一个条目，并填入实际可访问地址：

```json
"extra-service": {
  "transport": "sse",
  "url": "https://your-service.example/sse"
}
```

Streamable HTTP 服务使用 `"transport": "streamable_http"` 和其实际 MCP URL。配置是标准 JSON，不能包含注释。修改配置后重启应用，通过 `/api/tools` 确认工具已发现；不同服务请使用不同工具名。PDF 中的演示远程地址未被直接复用。

## 项目结构

```text
app/
  config.py            配置与模型默认值
  errors.py            对外错误与敏感信息清理
  storage.py           SQLite 会话和文档元数据
  knowledge.py         分块、嵌入和 Milvus 检索
  mcp_gateway.py       MCP 发现与适配
  agent.py             LangGraph、记忆与工具编排
  api.py               FastAPI 和 SSE
  cli.py               CLI 共用入口
mcp_servers/
  weather.py           天气 MCP
  files.py             文件 MCP
  maps.py              地图 MCP
frontend/              中文可视化界面
tests/                 自动测试
docs/                  开发计划与验收记录
api_server.py          Web/API 启动入口
client.py              交互式 CLI
client_simple.py       单次 CLI
servers_config.json    MCP 配置
agent_prompts.txt      系统提示词
requirements.txt       Python 依赖
```

`data/travel.sqlite3` 保存会话记录、文档元数据和最近已提交的检查点 ID。`AsyncSqliteSaver` 把图状态与暂停点写入 `data/travel.checkpoints.sqlite3`。Web 和 CLI 可以在进程重启后继续待确认的大纲。旧会话首次继续时从历史记录导入，之后使用原生检查点。

## 验证与排查

```powershell
& 'D:\conda_envs\langchain1.2\python.exe' -X utf8 -m pytest -q
# 可选：安装测试依赖（当前环境已经具有 pytest）
& 'D:\conda_envs\langchain1.2\python.exe' -X utf8 -m pip install -r requirements-dev.txt
# 离线前端行为检查，仅测试时需要 Node.js
node --test tests/test_frontend.cjs
```

隔离测试可验证本地行为与错误分支；真实 DeepSeek、嵌入、天气、地图、Milvus 和浏览器流程的结果见 [验收记录](docs/ACCEPTANCE.md)。

开发临时脚本、提取图片、测试数据库和缓存已清理；正式测试与报告保留。运行中的服务日志及 PID 位于 `tmp/`，后续测试会重新生成自己的临时目录。

2026-10-13 初版验收通过 **86 项 Python 测试和 4 项离线前端测试**，并通过真实模型、天气/路线 MCP、文件下载、BGE 与 Milvus 的 7 项 HTTP 应用链路检查。高级规划使用单独的离线模型回归和浏览器验证，见[测试报告](docs/TEST_REPORT.md)。

初版验收保留了明确标记的测试会话和资料。完整响应式视觉验收、最终版本的线上模型复验和正向 PDF 入库验收仍待补充。

| 现象 | 检查方法 |
| --- | --- |
| `ModuleNotFoundError` | 检查 `python -c "import sys; print(sys.executable)"` 是否为 `langchain1.2`，然后安装本项目依赖 |
| 中文或 Emoji 编码报错 | 用 `python -X utf8` 启动；MCP 子进程也使用 UTF-8 |
| 模型认证或连接错误 | 检查 `.env` 中对应 Key 与 Base URL，状态中的配置存在不能代表请求已经成功 |
| Milvus 无法连接 | 检查本机服务和 19530 端口，确认 Docker 引擎和相关容器已运行 |
| 天气/地图失败 | 检查外网与代理；公开服务可能限流，稍后重试或配置高德 |
| PDF 没有文字 | 先 OCR 扫描件，再导入文本型 PDF |
| MCP 工具发现失败 | 检查 `servers_config.json`、实际解释器和 stderr 日志，确认脚本路径有效 |

## 技术参考

- [LangChain MCP adapters](https://reference.langchain.com/python/langchain-mcp-adapters/client)
- [MilvusClient 创建集合](https://milvus.io/api-reference/pymilvus/v2.6.x/MilvusClient/Collections/create_collection.md)
- [Open-Meteo 地理查询 API](https://open-meteo.com/en/docs/geocoding-api)
- [OSRM 路线 API](https://project-osrm.org/docs/v5.24.0/api/)
