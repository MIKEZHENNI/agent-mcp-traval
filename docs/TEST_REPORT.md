# 测试报告

## 2026-12-05 规划与确认

- 2026-12-06 全量复测通过 91 项 Python 测试和 4 项前端测试。Python 测试耗时 38.11 秒，有 1 条 Starlette 测试客户端依赖的弃用提示。新增的 5 项 Python 回归覆盖预算及耗时超限、重规划次数上限、暂停后修改与确认、重启恢复、修改失败后按最新意见重试，以及长对话裁剪。
- 真实 Chrome 无头浏览器经 FastAPI 和 SSE 提交三天行程。离线模型首次生成超预算草案，重新规划后待审总价为 2100 元。刷新恢复待审状态，将预算改为 1000 元再确认，实际下载的 Markdown 总价为 900 元。
- 单次 CLI 与交互式 CLI 分别初始化运行时，后者通过同一会话 ID 恢复大纲并导出。浏览器与 CLI 检查均使用临时 SQLite 和真实文件导出，模型使用确定性替身。
- 在 `tests/test_planning.py` 的 20 轮中文合成对话中，历史消息正文和工具调用参数按 UTF-8 计量，由 109945 字节减少到 17228 字节。测量不含系统提示词、工具定义和提供商协议开销。线上模型的 Token 用量及费用尚未实测。

## 2026-10-13 初版验收

验收日期：2026-10-13（北京时间）。测试基于用户提供的 21 页项目说明，并按用户要求使用 Conda `langchain1.2` 环境。

清理说明：按用户要求，开发临时探测脚本、JSON/JUnit 产物、PDF 提取图片与测试数据库已删除；下文相关 `tmp/` 路径仅记录原验收时的位置。正式 `tests/` 完整保留，可重新运行命令生成测试产物。运行中的服务日志和 PID 文件继续保留。

## 自动回归结果

最终完整命令（PowerShell，在项目根目录执行）：

```powershell
& 'D:\conda_envs\langchain1.2\python.exe' -X utf8 -m pytest -q --tb=short --junitxml=tmp/pytest-results.xml
```

实际结果：**86 passed，0 failed，0 errors，0 skipped；41.73 秒**。JUnit 证据：`tmp/pytest-results.xml`，运行时间为 `2026-10-13T13:35:59+08:00`。

其中 **83 项为不访问真实外部服务的行为测试，3 项为真实本地 MCP STDIO 集成测试**。离线模型、嵌入、Milvus 与 HTTP 替身明确写在测试代码中，不能据此推断 DeepSeek、硅基流动或真实 Milvus 的健康状态。

| 测试文件 | 通过数量 | 实际验证范围 |
| --- | ---: | --- |
| `tests/test_agent_memory.py` | 4 | 真实 LangGraph 执行与 SQLite 持久化；同会话记忆、跨会话隔离、进程级服务对象重建后的上下文回填；工具 SSE 只显示一次开始/结束；并发执行下模型伪造 session_id 不能越权；失败轮次回滚后可重试。使用本地确定性模型与本地工具。 |
| `tests/test_api.py` | 25 | 真实 FastAPI 路由与生命周期；请求长度、空值、UUID、额外参数、k 类型；`/chat` 与 thread_id 兼容；SSE JSON 帧、完成与异常终止；会话历史过滤；知识库上传/检索/删除隔离；超限上传；删除失败保留可重试；文件下载边界；状态不暴露测试密钥。模型、嵌入和 Milvus 使用替身。 |
| `tests/test_chunking.py` | 8 | 中文文档分块大小上限、连续内容完整覆盖、空白文本、非法 overlap/size 参数。 |
| `tests/test_external_providers.py` | 10 | 中文城市标准化、来源/时间保留、HTTP 503、超时、非 JSON、异常 JSON 结构、高德业务失败、路线单位转换与不支持交通方式。全部通过 httpx.MockTransport，不访问真实天气或地图。 |
| `tests/test_file_sandbox.py` | 21 | 正反斜杠目录穿越、绝对路径、Windows ADS、保留设备名、不允许后缀、尾点/空格、非法会话、UTF-8 内容、禁止覆盖、双会话文件隔离。使用真实隔离测试目录。 |
| `tests/test_knowledge.py` | 15 | 分块后导入/检索/来源/删除；严格会话过滤；错误维度与非有限数值拒绝；已有集合维度不兼容；Milvus 不可用；删除失败保留记录；格式、UTF-8、大小、损坏 PDF、空扫描 PDF。使用真实解析及服务逻辑，嵌入与 Milvus 使用替身。 |
| `tests/test_mcp_transport.py` | 3 | 真实启动文件、天气、地图 MCP 子进程并 initialize/list_tools/call_tool；文件通过协议实际落盘、目录穿越拒绝、列表一致；验证文件 MCP 子进程已退出。天气调用季节提示，地图调用不支持方式，均无需外部网络。 |

## 测试驱动修复及回归

以下缺陷均先被实际测试复现，再由代码 Agent 修复，并已在完整 86 项回归中通过：

1. 天气服务 HTTP 200 但 JSON 缺少必需字段时抛出原始 `KeyError`。现转换为受控 `AppError` / 503，错误不反射上游内容或凭证；地图异常数据结构也受相同保护。
2. 明确提交空 `session_id` / `thread_id` 会意外新建会话并丢失上下文。现拒绝该请求并返回 422，省略 ID 仍可创建新会话。
3. 包装 MCP / LangChain 工具后，SSE 同一逻辑调用出现两组开始与结束，内部注入参数也可能进入界面。现仅发布最外层逻辑工具事件，隐藏 `session_id`；并发越权输入仍由服务端 ContextVar 覆盖。

## 真实外部联调证据

以下由主 Agent 使用当前 `.env` 与真实服务独立执行，**不计入上述 86 项测试**：

- DeepSeek `deepseek-flash` 真实 HTTP 200；精确 LangChain 初始化、`bind_tools`、应用多轮记忆、跨会话隔离通过。
- 硅基流动 `BAAI/bge-m3` 真实输出 **1024 维**嵌入。
- `MilvusClient("http://localhost:19530")` 连通本机 Milvus **3.0.2**；真实 `KnowledgeService` 导入两份测试资料、AUTOINDEX / 1024 维建表、带来源检索、跨会话过滤、逐文档删除通过。证据脚本：`tmp/verify_knowledge_live.py`。
- 真实 Open-Meteo 城市定位与北京天气 / 3 日预报通过；真实 Nominatim + OSRM 广州至深圳返回 **141.48 km / 95 分钟**估计路线。路线不包含实时交通。
- `tmp/verify_api_live.py` 与 `tmp/live_api_result.json` 记录真实 HTTP 应用链路的 7 项检查：状态和 7 工具发现、多轮兼容与隔离、天气→文件 SSE→实际下载、multipart→嵌入→Milvus→Agent 引用、路线工具及请求边界。

真实 HTTP 初轮发现的重复工具 SSE 事件已修复，并通过离线真实 LangGraph 回归；实际服务重启后的再次验收和浏览器结果以主 Agent 的最终记录及 `docs/ACCEPTANCE.md` 为准。

## 执行环境与验证边界

- Windows 限制沙箱内，默认 pytest 临时目录创建失败，纯 `asyncio.run()` 也会在进入协程前阻塞。测试数据现由 `tests/conftest.py` 写入每轮独立的 `workspace/tmp/pytest-UUID`；完整异步与本地 MCP 测试在已授权的沙箱外执行。最初环境阻塞不作为应用失败，留下的三个测试进程已按本次具体命令匹配后停止。
- 未安装 `pytest_asyncio`；测试使用 `asyncio.run` 与 FastAPI `TestClient`，无需新增依赖。
- 本轮有 31 条弃用提示：LangGraph `create_react_agent` 的迁移提示，以及 Starlette 的 anyio `BlockingPortal` 别名提示。当前指定环境执行成功，未将警告当作失败。
- 可选高德真实服务与用户自定义远程 MCP SSE / Streamable HTTP 地址没有在本轮测试中验证；默认 OpenStreetMap / OSRM 和本地 MCP 的真实证据已单独列出。
- 浏览器交互、响应式布局与最终运行服务状态由主 Agent 负责，未用 API 测试代替浏览器验收。

## 最终补充检查

主 Agent 在原 86 项 Python 回归之后完成了交付收尾，新增 CLI、依赖和启动脚本；核心后端未再修改。前端修复异步会话切换旧响应覆盖，并执行：

```powershell
node --check frontend/app.js
node --test tests/test_frontend.cjs
```

结果为 **4 passed，0 failed**（216.89 ms）。范围：固定 DOM ID 一致、实际 Markdown 函数转义 HTML/拒绝危险链接、文档与文件旧响应隔离、旧会话选择响应隔离。全部为离线检查，不访问网络，不替代真实浏览器。

此外，两个 CLI `--help`、Python `compileall`、PowerShell 启动/测试脚本语法和备用 Compose 配置校验通过。`.env` 最终 SHA256 与初始值一致。

实际 API 重启日志确认监听成功；最后的真实重启模型复验请求被自动审批系统因账户使用额度限制拒绝，命令未执行。没有绕过审批。浏览器、CLI 真实聊天和正向 PDF 入库仍缺实测证据，已在 `ACCEPTANCE.md` 中明确记录。
