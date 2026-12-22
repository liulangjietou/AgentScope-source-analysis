# 第 9 章 customer_work 场景全景映射（实战）

本章用 17 个场景区分业务代码、框架调用和可选配置。先跟一条客服请求走到消息落库，再看知识检索、专家会诊和退款审批如何分工。

> **业务实例**固定在 [customer_work `17007e4a`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/pom.xml#L27-L36)（2026-10-02，JDK 17、AgentScope `2.0.3`）。应用路径里 `starter/` 指向 `customer-work-starter/src/main/java/com/richard/fyoung/customerwork/`，`admin/` 指向 `customer-admin-server/src/main/java/com/richard/fyoung/customeradmin/`。
>
> **框架对照**固定在官方 main `bd308edb170cf7c99637ed2597e25a31b4166c48`（2026-12-23 核对，`2.1.0-SNAPSHOT`）。第 9.6 节说明迁移前需验证的行为。下文的业务调用链取自历史源码，未在当前框架上运行该应用。

## 9.0 项目模块与请求流向

```mermaid
flowchart LR
    subgraph FRONT["前端"]
        H5["customer-work-app (H5, 5175)"]
        ADMIN_W["customer-admin-web (Vue3, 5174)"]
    end
    GW["customer-work-gateway :8888<br/>Spring Cloud Gateway + Nacos"]
    subgraph BACK["后端"]
        APP["customer-work-app-server :8080<br/>客服应用 HTTP/SSE/WS"]
        CH["customer-channel :8081<br/>钉钉/飞书/企微/微信 + 官方三套 Web 端"]
        ADM["customer-admin-server :8082<br/>后台管理 + 工作区对话 + VibeCoding"]
    end
    STARTER["customer-work-starter<br/>共享 Agent 工厂、工具和治理能力<br/>（CustomerWorkAutoConfiguration 自动装配）"]
    H5 --> GW --> APP
    ADMIN_W --> GW --> ADM
    CH -->|"渠道消息调用管理端 API"| ADM
    APP --> STARTER
    CH -->|"排除默认自动装配，按需复用"| STARTER
    ADM -->|"排除默认自动装配，按需复用"| STARTER
```

[渠道配置](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-channel/src/main/resources/application.yml#L1-L14)与[管理端配置](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-admin-server/src/main/resources/application.yml#L1-L24)分别排除了 `CustomerWorkAutoConfiguration`。例如钉钉消息由[渠道管道](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-channel/src/main/java/com/richard/fyoung/customerchannel/access/ChannelMessagePipeline.java#L38-L74)按 `serialKey` 串行转给管理端，管理端有自己的 [Agent 装配入口](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-admin-server/src/main/java/com/richard/fyoung/customeradmin/workspace/runtime/AdminAgentInstanceFactory.java#L480-L505)。

## 9.1 场景速查表

| # | 业务场景 | AgentScope 能力 | 入口 | 详见 |
|---|---|---|---|---|
| 1 | 客服同步 HTTP | 从流中提取唯一的 `Completed` | [`ChatTurnService#chat`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/service/ChatTurnService.java#L25-L34) | 第 3 章 |
| 2 | 流式回复（SSE） | `ReActAgent#streamEvents` 事件流 | [`ChatTurnService#stream`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/service/ChatTurnService.java#L36-L52) → `CustomerServiceService#chatStream` | 第 3、6 章 |
| 3 | 结构化意图识别 | `call(prompt, Class, ctx)` 结构化输出 + 专用轻量 Agent | [`CustomerServiceService#classifyIntent`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/service/CustomerServiceService.java#L676-L704) | 第 3 章 3.7 |
| 4 | 知识库检索 / RAG | `Knowledge` + `RAGMode.AGENTIC`（标记将删除）+ 自研注入 middleware | `starter/data/rag/KnowledgeProvider` | 本章 9.2、第 8 章 |
| 5 | 七域业务工具 | `Toolkit` 分组 + `@Tool` + 后端 SPI | [`ToolRegistrar`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/tool/ToolRegistrar.java#L129-L172) | 第 4 章 |
| 6 | MCP / AI 网关 | `McpClientBuilder` + `HigressMcpClientBuilder` | [`McpToolkitConfigurer`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/tool/McpToolkitConfigurer.java#L84-L116) | 第 4 章 |
| 7 | 三层会话记忆 | StateStore（L1）+ `LongTermMemory`（L2，标记将删除）+ 自研 FactLog（L3）+ Compaction | [`FactLogConfig`，无持久化实现时可退回空操作](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/memory/FactLogConfig.java#L26-L40) | 第 2、7 章 |
| 8 | 多 Agent 编排 | 多 `ReActAgent` + Reactor 手工编排 + subagent 注册 | `starter/core/agent/MultiAgentOrchestrator` | 本章 9.3 |
| 9 | Harness 高级能力 | `HarnessAgent.Builder.fromAgent` + Compaction / Sandbox / Subagent | [`HarnessAgentFactory`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/agent/HarnessAgentFactory.java#L84-L111) | 第 7 章 |
| 10 | 人机协作 | 工具调用权限、退款审批、人工转接 | `PermissionConfig`、`PendingApprovalService`、`HumanHandoffTools` | 本章 9.4 |
| 11 | 多渠道接入 | harness `Channel` + `DingTalkStreamClient` 复用 | [`DingTalkStreamConnector`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-channel/src/main/java/com/richard/fyoung/customerchannel/access/dingtalk/DingTalkStreamConnector.java#L63-L116) | 第 7、8 章 |
| 12 | AG-UI 协议 | `AguiAgentAdapter` + `AguiEventEncoder` | [`AguiService`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/agent/AguiService.java#L60-L103) | 第 8 章 |
| 13 | A2A 对外导出 | `AgentScopeA2aServer` + 自定义 `AgentRunner` | [`A2aController`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-admin-server/src/main/java/com/richard/fyoung/customeradmin/a2a/A2aController.java#L89-L112) | 第 8 章 |
| 14 | 定时任务驱动 Agent | `XxlJobAgentScheduler` / 同步 `Agent#call` | [`XxlJobSchedulerConfig`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/infra/config/XxlJobSchedulerConfig.java#L67-L95)、[管理端定时任务](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-admin-server/src/main/java/com/richard/fyoung/customeradmin/aiconfig/scheduledtask/service/ScheduledTaskService.java#L236-L288) | 第 8 章 |
| 15 | VibeCoding 编码助手 | HarnessAgent workspace + `agent_spawn` + 自研 `TaskRepository` | [`VibeCodingService#stream`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-admin-server/src/main/java/com/richard/fyoung/customeradmin/workspace/vibecoding/service/VibeCodingService.java#L184-L233) | 第 7 章 |
| 16 | 可观测与调用日志 | `OtelTracingMiddleware` + 自研 `Tracer` + 框架 Hook `JsonlTraceExporter` + 打点 middleware | [治理装配](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/agent/AgentGovernanceAssembler.java#L85-L115)、[追踪导出](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/agent/CustomerServiceAgentFactory.java#L410-L425) | 第 6 章 |
| 17 | 配置热更新 | Nacos 提示词 + `MutableDelegatingModel#swap` | [`NacosPromptService`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/infra/config/NacosPromptService.java#L73-L93)、[`RuntimeConfigApplier`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/infra/config/RuntimeConfigApplier.java#L139-L182) | 第 5 章 |

### 主客服 Agent 的装配

[`CustomerServiceAgentFactory#createAgent`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/agent/CustomerServiceAgentFactory.java#L220-L288)从当前配置组装客服 Agent。意图分类用[另一个工厂方法](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/agent/CustomerServiceAgentFactory.java#L316-L327)，它保留治理中间件，省略对话状态存储和业务工具。请求身份在[`contextFor`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/agent/AgentGovernanceAssembler.java#L128-L155)中确定，`userId` 由租户解析器生成，`sessionId` 独立传入。

| Builder 调用 | 作用 | 对应章节 |
|---|---|---|
| `.toolkit(buildToolkit(sessionId))` | `ToolkitConfigs.sequentialWith(...)`：[串行执行](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/tool/ToolkitConfigs.java#L59-L74)，[默认超时 15 秒、只尝试一次](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/infra/config/properties/ToolExecutionProperties.java#L19-L39)；业务工具按域分组注册，可选 Meta-Tool、MCP、Higress | 第 4 章 |
| `.stateStore(stateStore).defaultSessionId(sessionId)` | 会话状态外置到 StateStore，按 `(userId, sessionId)` 加载/持久化 | 第 2 章 |
| `.permissionContext(permissionContext)` | 权限引擎：`PermissionConfig` 为配置里的敏感工具逐个 `addAskRule` / `addDenyRule` | 第 3 章 3.5 |
| `.maxIters(...)`、`.enablePendingToolRecovery(...)` | 推理轮数上限；中断后恢复待执行工具 | 第 3 章 |
| `.enableTaskList()` | 框架内置 `TodoTools` 与 `TaskReminderMiddleware` | 第 4、6 章 |
| `governanceAssembler.applyTo(builder)` | 统一挂载并发冲突策略、生命周期门禁、风控脱敏、审计与计量中间件 | 第 6 章 |
| `.hook(traceExporter())` | 框架遗留 Hook `JsonlTraceExporter`，JSONL trace 落盘 | 第 6 章 |
| `.longTermMemory(...).longTermMemoryMode(BOTH)` | 2.0.0 起标记将删除的长期记忆接口 | 第 8 章 |
| `.knowledge(...).ragMode(RAGMode.AGENTIC)` | 2.0.0 起标记将删除的原生 RAG 接口 | 第 8 章 |
| `.skillBox(...)`、`.skillCodeExecutionEnabled(true)` | 技能库与代码执行技能开关 | 第 7 章 |

### 场景 1～3　同步 HTTP、SSE 与意图识别

**同步 HTTP 也会经过 `chatStream`。** [Controller](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-app-server/src/main/java/com/richard/fyoung/customerworkapp/controller/CustomerServiceController.java#L62-L100)把两种对话请求交给 [`ChatTurnService`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/service/ChatTurnService.java#L25-L52)。`chat` 在内部调用 `stream` 并只提取一条完成事件。另一个同名方法 [`CustomerServiceService#chat`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/service/CustomerServiceService.java#L362-L419)确实能走 `callAgent`，这里的 HTTP 同步入口没有调用它。

```mermaid
flowchart TD
    A["POST /chat"] --> B["ChatTurnService.chat"]
    B --> S["ChatTurnService.stream"]
    C["POST /chat/stream"] --> S
    S --> Q{"CustomerServiceService.chatStream<br/>配额检查"}
    Q -->|"拒绝或降级缺少备用模型"| D["配额提示"]
    Q -->|"可继续"| K{"语义缓存命中？"}
    K -->|是| H["缓存文本分块与出站过滤"]
    K -->|"未命中或未配置"| R["resolveAgent → 会话锁 → streamEvents"]
    R --> F["筛选主 Agent 正文，必要时补全文<br/>敏感词过滤"]
    D --> O["累积实际输出，发出 Delta"]
    H --> O
    F --> O
    O -->|"正常完成"| P["ChatTurnFinalizer.complete<br/>保存助手消息与证据"]
    P -->|"成功"| E["Completed 含真实 messageId"]
    P -->|"失败"| X["传播错误，无 Completed"]
    E --> J["同步请求只取 Completed"]
    E --> T["SSE 发出 done"]
    O -.->|"SSE 逐片"| M["message"]
```

- [配额与缓存](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/service/CustomerServiceService.java#L468-L510)先于模型调用。流式路径即使没调用模型，也可能产出文本。[Agent 分派](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/service/CustomerServiceService.java#L890-L915)取决于 Harness 配置和工厂能否取得。
- [事件过滤](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/service/CustomerServiceService.java#L559-L608)忽略子 Agent 事件和思考内容。有非空 `TextBlockDeltaEvent` 时只累计增量，没收到正文增量时才用 `AgentResultEvent` 补全文。流正常完成后才尝试[写语义缓存](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/service/CustomerServiceService.java#L543-L550)。[`ReplyFinish`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/service/ReplyFinish.java#L39-L69)要求最终原因是 `MODEL_STOP` 或 `STRUCTURED_OUTPUT`，未降级，已挂接转人工观察且本轮未转人工。
- [`ChatTurnFinalizer`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/service/ChatTurnFinalizer.java#L24-L34)把正文和同一份证据交给 `appendAnswer`。历史[成功与持久化失败测试](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/test/java/com/richard/fyoung/customerwork/core/service/ChatTurnServiceTest.java#L73-L110)分别检查保存后的消息 ID 和失败时不能发出虚假终态。**业务消息保存、框架状态保存、语义缓存写入是三个独立动作。**
- [`/intent`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/service/CustomerServiceService.java#L676-L711)单独创建 `intent:` 会话，使用 `Mono.using` 管理分类 Agent，标记本轮为 `unattended`，调用 `call(prompt, IntentResult.class, ctx)`。缺结构化结果或抛异常时退回 `other`。

## 9.2 场景 4　客服和后台工作台如何查知识库

```mermaid
flowchart TB
    C["主客服，开启 RAG"] --> K["KnowledgeProvider.get<br/>复用已建实例"]
    K --> B["knowledge + RAGMode.AGENTIC"]
    B --> T["由模型决定是否调用检索工具"]
    A["管理端 AdminAgentInstanceFactory"] --> I["KnowledgeRetrievalMiddleware.onReasoning"]
    I --> R{"调用上下文已有该 Agent 的召回块？"}
    R -->|有| L["复用召回块"]
    R -->|无且有查询| Q["在 boundedElastic 检索并记录结果"]
    Q --> L
    L -->|非空| M["复制消息列表，追加合成消息"]
    L -->|空| N["保留原输入"]
```

[主客服工厂](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/agent/CustomerServiceAgentFactory.java#L264-L268)使用 [`KnowledgeProvider`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/data/rag/KnowledgeProvider.java#L107-L150)，支持 memory、simple、bailian、dify 和 managed，未知配置抛错。后台工作台则在[管理端工厂](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-admin-server/src/main/java/com/richard/fyoung/customeradmin/workspace/runtime/AdminAgentInstanceFactory.java#L487-L499)挂载[子类](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-admin-server/src/main/java/com/richard/fyoung/customeradmin/aiconfig/knowledgebase/runtime/KnowledgeRetrievalMiddleware.java#L25-L31)。父类[按调用上下文复用检索结果](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/data/rag/search/KnowledgeInjectionMiddleware.java#L108-L146)，同一轮多步推理能复用已检索的内容。只有 `MISS` 触发该处知识缺口记录，异常转为 `DEGRADED`。[追加合成消息](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/data/rag/search/KnowledgeInjectionMiddleware.java#L171-L197)改动的是本次 `ReasoningInput` 的副本。

## 9.3 场景 8：多 Agent 编排（快中慢三车道 + 并行会诊 + reduce）

```mermaid
flowchart TB
    IN["CustomerServiceController#consult"] --> ORCH["MultiAgentOrchestrator#consult"]
    ORCH --> EN{"multi-agent.enabled ？"}
    EN -->|"否"| DIS["DISABLED_REPLY"]
    EN -->|"是"| BS["buildSpecialists：按 toolGroups 逐个构建专家 ReActAgent"]
    BS --> MODE{"mode = sequential ？"}
    MODE -->|"是"| SEQ["sequential 专家依次调用"]
    MODE -->|"否"| ROUTE{"已启用路由？"}
    ROUTE -->|"否"| ALL["选择全部专家"]
    ROUTE -->|"是"| FAST{"快车道：规则唯一定位一类意图？"}
    FAST -->|"命中"| PICK["expertsForIntent 按意图挑专家"]
    FAST -->|"未命中"| JEV{"中车道：JevDecisionService 高置信度路由"}
    JEV -->|"采信"| PICK
    JEV -->|"未采信"| ROUTER["慢车道：routerAgent 结构化分诊 IntentResult"]
    ROUTER -->|分诊成功| PICK
    ROUTER -->|分诊失败| ALL
    ALL --> FAN
    PICK --> FAN["fanout：flatMap(..., maxConcurrency) + 单专家超时隔离"]
    FAN --> RED["reduce：多专家由 reducerAgent 归纳统一口径"]
    RED --> SET["settle：统一处理本轮转人工请求"]
    SEQ --> SET
    SET --> CLOSE["doFinally → closeAgents"]
```

从 [`consult`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/agent/MultiAgentOrchestrator.java#L290-L322) 和[专家筛选](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/agent/MultiAgentOrchestrator.java#L355-L425)可见，串行分支跳过路由与归纳，两种模式都执行 [`settle`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/agent/MultiAgentOrchestrator.java#L331-L347)。它在本轮有转人工理由且存在服务时尝试一次转接，创建失败仍然返回已追加说明的文本。

## 9.4 场景 10　退款需要哪一次“同意”

| 决策 | 主体和标识 | 能从源码确认的结果 |
|---|---|---|
| 允许调用某个工具吗 | 框架按工具调用 ID 区分待确认项 | [权限配置](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/infra/config/PermissionConfig.java#L36-L52)可以添加 ASK 和 DENY 规则。应用注册的 [`HumanApprovalMiddleware`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/agent/AgentGovernanceAssembler.java#L97-L101)做观测。当前主干对 `ConfirmResult` 的校验见 [ReActAgent](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L3020-L3086) |
| 允许执行这张申请吗 | 业务审批人按审批单 ID 操作 | [审批接口](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-app-server/src/main/java/com/richard/fyoung/customerworkapp/controller/ApprovalController.java#L90-L121)调用 `approve` 或 `deny`，与框架确认消息分开 |
| 本轮是否转人工 | 客服域依据会话查找活动工单 | [转人工工具](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/tool/HumanHandoffTools.java#L49-L66)调用 [`HandoffService#create`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/capability/handoff/HandoffService.java#L126-L146)，常规路径复用或创建工单，再请求转接。工具也有兜底文案，应查询工单验证实际状态 |

```mermaid
flowchart TD
    T["售后工具 submitRefund 获准执行"] --> B["backend.submitRefund 返回结果"]
    B --> C{"注入审批服务？"}
    C -->|无| S["返回后端结果"]
    C -->|"有，且有真实会话"| P["提交 PENDING 审批单"]
    P --> D{"人工决策能否写入？"}
    D -->|已决策| X["拒绝重复决策"]
    D -->|拒绝| N["DENIED"]
    D -->|批准| A["APPROVED"]
    A --> L{"取得执行租约？"}
    L -->|否| W["本次不调用执行器"]
    L -->|是| H["执行器使用审批单号作幂等键"]
    H --> R{"凭本次令牌写回执行结果"}
    R -->|令牌过期| F["拒绝旧执行者写回"]
    R -->|执行成功| V["EXECUTED"]
    R -->|"异常或缺少执行器"| E["EXECUTE_FAILED"]
    E -.->|"符合巡检重试条件"| L
```

[`AfterSalesTools#submitRefund`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/tool/AfterSalesTools.java#L63-L98)在后端返回后恢复入口身份与租户，再按配置登记申请。表单另有[独立提交路径](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-app-server/src/main/java/com/richard/fyoung/customerworkapp/controller/RefundFormController.java#L62-L91)。[审批服务](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/capability/approval/PendingApprovalService.java#L99-L137)先持久化审批决定，再申请执行租约。执行失败仍可同时看到 `APPROVED` 和 `EXECUTE_FAILED`。巡检[复用审批单号、换用新令牌](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/capability/approval/PendingApprovalService.java#L139-L166)，旧令牌防止过期执行者回写本地状态，外部去重仍需执行方配合。

核查时可对照[缺失执行器、并发审批和重试测试](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/test/java/com/richard/fyoung/customerwork/capability/approval/PendingApprovalServiceTest.java#L84-L173)。这组历史测试的断言只覆盖应用协议。跨进程接管工具时还要核对[第 11 章](11-Durable持久执行与恢复.md)的结果未知与对账分支。

## 9.5 渠道、协议、定时与热更新链路（场景 11 / 12 / 13 / 14 / 17）

```mermaid
flowchart LR
    subgraph S11["场景 11：钉钉渠道生产线"]
        D1["DingTalkStreamConnector#start<br/>复用 DingTalkStreamClient"] --> D2["ChannelMessagePipeline#submit<br/>按 serialKey 串行"] --> D3["AdminOpenApiClient#chat"]
    end
```

```mermaid
flowchart LR
    subgraph S12["场景 12：AG-UI"]
        A1["CustomerServiceController#agui"] --> A2["AguiService#run"] --> A3["AguiAgentAdapter#run"] --> A4["ChatTurnFinalizer + AguiEventEncoder → SSE"]
    end
    subgraph S13["场景 13：A2A 导出"]
        B1["A2aController#jsonRpc"] --> B2["AgentScopeAgentExecutor#execute"] --> B3["AdminAgentRunner#streamEvents → ReActAgent 或 HarnessAgent"]
    end
```

```mermaid
flowchart LR
    subgraph S14["场景 14：定时任务"]
        T1["ScheduledTaskService#execute"] --> T2["分配独立 sessionId"] --> T3["ReActAgent / HarnessAgent#call"]
    end
    subgraph S17["场景 17：热更新（先校验、再替换）"]
        H1["Nacos 监听变更"] --> H2["RuntimeConfigApplier#apply<br/>构建新模型链，准备 MCP 和 Agent 配置"] --> H3["MutableDelegatingModel#swap + flushHotAgents"]
    end
```

[AG-UI 的 `finalizeEvent`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/agent/AguiService.java#L81-L103)在 `RunFinished` 前按消息 ID 找到回复并复用 `ChatTurnFinalizer`。[A2A 的 `AdminAgentRunner`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-admin-server/src/main/java/com/richard/fyoung/customeradmin/a2a/AdminAgentRunner.java#L73-L92)在订阅时装配身份与会话。这两条链路分别使用应用侧和管理侧的 Agent 工厂。[配置热更新](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/infra/config/RuntimeConfigApplier.java#L139-L196)在同一个实例上同步应用，新链构建成功后依次替换模型并清理热缓存。撤销配置则先关闭访问再清缓存，不能由此推断多进程同时生效。

## 9.6 将历史业务接到当前主干前要重验什么

1. **会话恢复**。旧工厂[传入状态存储](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/agent/HarnessAgentFactory.java#L84-L96)。当前 Harness [默认启用日志](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L1453-L1459)并在没有显式实现时[构建工作区日志存储](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L3087-L3103)。只有已配置独立状态存储、线程为 `main` 且没有 `AgentExecutionHost` 时才走[兼容镜像](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L625-L673)。先验证空日志导入、重启读回和跨实例写冲突，见[第 2 章](02-消息与状态模型.md)和[第 7 章](07-Harness工程化外壳.md)。
2. **工具和权限**。旧 [`DefaultActiveGroupsToolkit`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/tool/DefaultActiveGroupsToolkit.java#L39-L69)忽略空激活组，且 `copy()` 返回自身。当前框架用[构建期激活组初始化新状态](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L607-L620)。迁移时分别测试新会话、用户主动清空分组和多租户隔离。服务端能力范围还要看[第 3 章](03-ReAct主循环.md)的 `CapabilitySurface`。
3. **终答和流式体验**。旧工厂可选 [`FinalAnswerFilterMiddleware`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/agent/AgentGovernanceAssembler.java#L109-L114)，它按模型轮次过滤文本。接入当前 [`onFinalAnswer` 审核](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/middleware/FinalAnswerFilterMiddleware.java#L35-L59)后，要检查首次正文到达时间、替换后的答案、存档和语义缓存是否一致，见[第 6 章](06-Middleware与事件流.md)。
4. **请求预算**。旧工作台把检索块加到本轮输入。升级时还要计入系统材料和工具 Schema，用 [`HarnessContextBuilder#prepare`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/context/HarnessContextBuilder.java#L155-L187)核查长对话时的取舍。压缩和溢出重试会影响模型实际收到的内容。
