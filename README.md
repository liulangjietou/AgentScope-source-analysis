# AgentScope Java 源码阅读指南

上游 [agentscope-ai/agentscope-java](https://github.com/agentscope-ai/agentscope-java) · main [`bd308edb`](https://github.com/agentscope-ai/agentscope-java/commit/bd308edb170cf7c99637ed2597e25a31b4166c48) · [`2.1.0-SNAPSHOT` / Java 17](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/pom.xml#L29-L35) · 2026-12-23 核对

**一次请求跑到一半，页面断了，工具已经提交，下一次会从哪里继续？** 这份指南沿一次调用追踪消息、工具和状态，再把同一套执行逻辑放进跨进程场景。可从下面任一问题开始，链接均指向本次核对的提交。

| 你遇到的问题 | 从哪里读 | 可以核对什么 |
|---|---|---|
| 模型输出了一段话，为什么页面没显示？ | [第 6 章 · 终答审核](06-Middleware与事件流.md) | [公开事件过滤](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/FinalAnswerGateEngine.java#L163-L194)与 [审核重试测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/test/java/io/agentscope/core/agent/ReActAgentFinalAnswerGateTest.java#L1450-L1499) |
| 工具超时，重启后会不会重复执行？ | [第 11 章 · 工具恢复决策图](11-Durable持久执行与恢复.md) | [派发标记](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/TransactionalSessionBackend.java#L3603-L3624)、[已受理的原操作如何处理](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/test/java/io/agentscope/durable/ExecutionRecoveryTest.java#L113-L154) |
| 历史消息里有大量截图，如何控制上下文？ | [第 7 章 · 压缩与工作区](07-Harness工程化外壳.md) | [图片处理顺序](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/middleware/ContextImageOffloader.java#L55-L112)和[跨存储移动边界](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/filesystem/CompositeFilesystem.java#L955-L1015) |
| 配了权限规则，工具还是直接执行或反复询问 | [第 13 章 · 权限决策矩阵](13-Core权限决策与优雅停机.md) | [决策顺序](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/permission/PermissionEngine.java#L142-L181) |
| 不同用户的聊天为什么进了同一个会话？ | [第 14 章 · 渠道路由](14-Harness关键流程.md) | [`DmScope` 默认值](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/gateway/channel/DmScope.java#L38-L40) |
| 任务一直排队，或失败几次后不再恢复 | [第 15 章 · 认领状态与排查表](15-Durable调度与执行节点.md) | [认领结果](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/SessionBackend.java#L246-L255) |
| 想在本地看到一轮任务跨进程继续 | [第 12 章 · 工单 CS-0317](12-应用装配实战.md) | [两阶段脚本](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-examples/super-agent/run.sh#L9-L26)及源码测试，示例使用离线模型 |

[基线与核对记录](SOURCE_BASELINE.md)给出完整 SHA、模块计数口径、源码索引和复验方法。第 9 章的 `customer_work` 使用独立的历史快照 `17007e4a`，依赖 `2.0.3`。不同版本的行为差异见[第 10 章](10-避坑清单.md)。

## 一、这份指南怎么读

- **先看单次调用**。`agentscope-core` 的 23 个直接子包组织消息、ReAct 循环、工具、模型、9 个 Middleware 扩展点和 32 种流式事件。裸 `ReActAgent` 可以不接工作区和持久执行服务。
- **再看工作环境**。`agentscope-harness` 组合 `ReActAgent`，装配上下文预算、文件系统、沙箱、子 Agent 和日志存储。要判断一段历史来自哪里，先确认是否启用了 `ThreadJournal`，再看是否还有独立的 `AgentStateStore`。
- **最后看跨进程恢复**。`agentscope-durable` 用 Session、Thread、Turn、Run 区分会话、隔离上下文的逻辑线程、逻辑任务与执行尝试。`durable-runtime` 通过适配器驱动执行。客户端可以重连观察，外部工具能否安全重试取决于执行器能力和已保存的证据。
- **按需查扩展**。`agentscope-extensions` 默认有 26 个一级模块。递归统计为 75 个 jar，其中 74 个未配置跳过部署，包含 16 个 Spring Boot starter。详细清单见第 8 章。

## 二、章节目录

| 章 | 文件 | 主要问题 |
|---|---|---|
| 1 | [模块全景与依赖拓扑](01-模块全景与依赖拓扑.md) | 7 个顶层 Maven 模块、Core/Harness/Durable 三层边界与 23 个 core 包怎么分工？ |
| 2 | [消息与状态模型](02-消息与状态模型.md) | 10 种 `ContentBlock`、`AgentState`、`ThreadJournal` 与 `AgentStateStore` 各承担什么职责？ |
| 3 | [ReAct 主循环](03-ReAct主循环.md) | 公共入口如何进入推理/行动，`CapabilitySurface`、`AgentExecutionHost`、暂停、取消与落盘如何协同？ |
| 4 | [工具系统](04-工具系统.md) | 工具授权与请求视图、`ToolSearchMiddleware`、Schema、拦截器、进度与 MCP 2.2.1 如何连接？ |
| 5 | [模型层](05-模型层.md) | 请求级模型选择、`DocumentBlock`、协议转换、SSE、缓存和 10 个 SPI provider 如何工作？ |
| 6 | [Middleware 与事件流](06-Middleware与事件流.md) | 9 个扩展点与 `ActivePointsResolver` 如何运行，32 种流式事件在哪里发布与观测？ |
| 7 | [Harness 工程化外壳](07-Harness工程化外壳.md) | `WorkspaceThreadJournalStore`、上下文预算、沙箱、子 Agent、压缩和验证如何组合？ |
| 8 | [扩展生态](08-扩展生态.md) | 74 个可发布 jar 的能力矩阵是什么，`agentscope-durable` 的 Brain–Queue–Hands 如何运作？ |
| 9 | [customer_work 场景全景映射](09-customer_work场景全景映射.md) | 17 个历史业务场景如何使用框架，与当前 main 有哪些兼容边界？ |
| 10 | [避坑清单](10-避坑清单.md) | 历史问题在当前源码中的状态，以及 `v2.0.4` / `v2.0.5` / `v2.1.0-beta2` / `main` 如何对照升级？ |
| 11 | [Durable 持久执行与恢复](11-Durable持久执行与恢复.md) | 断线、失去租约、暂停、工具结果未知时分别如何继续？ |
| 12 | [应用装配实战](12-应用装配实战.md) | Super Agent、Personal Agent 和 Managed Agents 分别在哪里接手会话、执行和授权？ |
| 13 | [Core 权限决策与优雅停机](13-Core权限决策与优雅停机.md) | 五种权限模式怎样决定放行、询问或拒绝，停机时正在执行的调用怎样保存？ |
| 14 | [Harness 关键流程](14-Harness关键流程.md) | 渠道消息、计划模式、长期记忆、技能晋升、团队任务和后台工具各按什么规则运行？ |
| 15 | [Durable 调度与执行节点](15-Durable调度与执行节点.md) | 任务由谁唤醒，失败几次会停，本地、SSE 与 RocketMQ 执行节点怎样选择和下线？ |

## 三、全局架构图

从上往下选入口。只需单次推理时可直接使用 Core。要装配工作区可从 Harness 进入。要让任务独立于连接存活，可接入 Durable 并配置执行节点。实线表示调用与执行，虚线表示按需使用的能力。Maven 依赖方向见[第 1 章](01-模块全景与依赖拓扑.md)。

```mermaid
flowchart TB
    APP["应用"] --> DR["DurableSession<br/>提交 Turn"]
    DR --> RT["DurableRuntime<br/>认领任务、恢复进度"]
    RT --> ADA["AgentScopeAdapter"]
    APP --> HA["HarnessAgent"]
    ADA --> HA
    ADA --> RA
    APP --> RA["ReActAgent"]
    HA --> RA
    HA -.-> WS["工作区、沙箱<br/>预算与压缩"]
    RT -.-> EX["外部执行器<br/>查询与对账"]
    RA --> LIFE["调用生命周期<br/>状态、授权、准入"]
    LIFE --> LOOP["推理与行动"]
    LOOP --> FIN["终答审核或暂停"]
    FIN -->|退回重答| LOOP
    FIN -->|保存并释放| OUT["结果与事件"]
    LOOP -.-> MT["模型与工具"]
    LIFE -.-> STORE["日志或独立存储"]
    classDef durable fill:#e3efff,stroke:#4077ad,color:#133c66
    classDef harness fill:#fff0d5,stroke:#b17a22,color:#644004
    classDef core fill:#dff6ee,stroke:#29866a,color:#114b3b
    class DR,RT,ADA,EX durable
    class HA,WS harness
    class RA,LIFE,LOOP,FIN,MT,STORE core
```

以下两张全景图中，每张卡片都链接到固定提交的源码或测试。要使用内部链接，可将 SVG 文件直接用浏览器打开。GitHub 内嵌图片只作预览。

### 单次调用的五层路径

![从 call、streamEvents 到终答审核、保存和释放](images/agent-call-chain.svg)

### 持久执行的四层路径

![从任务准入、租约与执行器到恢复和重放](images/durable-architecture.svg)

## 四、customer_work 实战的使用边界

[customer_work](https://github.com/liulangjietou/customer_work/tree/17007e4a315b47c319d8eefac2f72704bb02aa14) 是业务集成对照材料。本指南保留 `17007e4a` 快照中的客服、RAG、模型路由、子 Agent、人工确认等场景；第 9 章应用侧调用图依据该快照，框架侧解释依据本次 main。

| 应用模块 | 职责与框架关系 |
|---|---|
| `customer-work-starter` | 业务 Agent 装配、模型与工具接入、会话和记忆等可复用基础设施 |
| `customer-work-app-server` | 用户对话入口，经 starter 编排应用能力 |
| `customer-channel` | 消息渠道与官方 Web starter 接入 |
| `customer-admin-server` | 管理、工作区对话与 Agent 配置，包含独立的运行时装配 |
| `customer-work-gateway` | 应用路由，不承担 ReAct 执行职责 |

阅读实战时先确认应用依赖版本；本文并未把该历史应用迁移到新的 `ThreadJournal`、`CapabilitySurface`、`HarnessContextBuilder` 或 `DurableRuntime` 接口。

## 五、框架自带的对照学习材料

- [示例聚合 POM](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-examples/pom.xml#L34-L61)默认包含 9 个模块。`documentation2` 下有 17 个直接子包。`managed-agents` 需额外激活同名 profile。
- [Durable 中文概览](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/docs/dev/zh/docs/durable/index.md#L9-L76)解释执行身份、恢复记录和适配器。[Harness 上下文文档](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/docs/dev/zh/docs/harness/context.md#L1-L28)可与第 7 章对读。
- [根目录 SKILL.md](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/SKILL.md#L1-L24)给出项目使用约定。文档、示例与 Java 实现有出入时，本指南按固定提交中的实际调用链解释。
