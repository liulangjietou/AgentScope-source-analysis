# 第 7 章 Harness 工程化外壳（核心）

> 源码位于 `agentscope-harness/src/main/java/io/agentscope/harness/agent/`。框架基线为 agentscope-java main `bd308edb170cf7c99637ed2597e25a31b4166c48`（2026-12-23 核对，`2.1.0-SNAPSHOT`）。
> 顺着一个问题读本章。Agent 在沙箱里完成测试后，模型因上下文过长拒绝下一次请求，框架会重跑测试吗？要回答它，需要分清 **一次调用的沙箱租约、一次推理的重试、跨调用的历史和验收证据**。跨进程接管另见[第 11 章](11-Durable持久执行与恢复.md)。渠道路由、计划模式、记忆、技能、团队和后台工具的运行流程见[第 14 章](14-Harness关键流程.md)。

## 7.1 一次调用持有多久的资源

`HarnessAgent implements Agent, AutoCloseable`，内部持有 `ReActAgent delegate`。以显式传 `RuntimeContext` 的重载为例，`ensureSessionDefaults` 在会话 ID 为空时用 Agent 名称补齐，并按需注入文件系统和沙箱上下文。多用户应用应主动传入身份，避免不同请求落进相同的默认会话。[会话默认值](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L1320-L1354) · [可取消的 prepareRun / prepareCall](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L1008-L1027)

`wrappedCall` 与 `wrappedStreamEvents` 分别用 Reactor 的 `Mono.using`、`Flux.using` 包住委托执行。授权解析在沙箱启动前完成，供技能文件投影使用。未配置解析器时保留继承的 `CapabilitySurface`。配置后返回 `null` 表示 `ALLOW_ALL`，抛出异常会终止调用。这两种结果对接权限服务时要明确区分。[调用资源与授权解析](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L1211-L1311)

```mermaid
flowchart TB
    API["call / streamEvents，带 RuntimeContext"] --> AUTH["补齐身份并解析 CapabilitySurface"]
    AUTH --> START["按需获取沙箱并绑定本次 RuntimeContext"]
    START --> CORE["委托 ReActAgent 执行"]
    CORE --> REASON["onReasoning 内层链"]
    REASON --> PREP["HarnessContextBuilder.prepare"]
    PREP --> MODEL["Model.stream"]
    MODEL -->|"返回工具调用"| ACT["权限检查与执行工具，结果入历史"]
    ACT --> REASON
    MODEL -->|"窗口溢出且满足恢复条件"| RETRY["强制压缩最新历史，同一步仅重试一次"]
    RETRY --> PREP
    MODEL -->|"完成或错误向外传播"| ENDING["结束调用，按策略释放沙箱及租约"]
    CORE -.->|"订阅取消"| ENDING
```

**上例中，已执行的工具无需重跑。** 启用了压缩且具备可用模型时，Builder 会注册 `CompactionMiddleware.overflowRecovery()`，不依赖 `journalEnabled`。所以日志开启或关闭时，`call` 与 `streamEvents` 均能在 `ON_REASONING` 内恢复。组件优先使用配置的摘要模型，重建请求时保留最新历史，只有压缩产生变化且原历史未被改写才再次调用 `next`。这个重试沿用当前 Run，若有日志写租约也一并沿用。

中断、`JournalException`、非窗口溢出、没有可压缩历史、第二次仍溢出均不会在这层循环重试。该保证只覆盖同一推理步骤内的溢出恢复，进程崩溃或业务重新提交请求另谈。[装配条件](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L3215-L3250) · [恢复分支](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/middleware/CompactionMiddleware.java#L231-L328) · [工具只调一次的八组参数化用例](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/HarnessAgentOverflowRecoveryTest.java#L154-L200) · [专用摘要模型测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/HarnessAgentCompactionModelRecoveryTest.java#L54-L77)

## 7.2 Builder 装配与状态迁移

[Builder.build](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L2856-L2898) 串行构建实例，把 `inner.copy()` 传给 `buildInstance`。后者[复制工具集并检查互斥配置](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L2916-L2933)，本地、远程和沙箱文件系统最多选一种。构建失败时恢复自动注入的状态存储、远程存储、快照与执行保护配置。`Builder.fromAgent` 复制能读取到的配置，包含已有的状态存储和部分上下文策略。模型按 `agent.getModel(null)` 取构建时的实例，迁移依赖动态选型的应用时需重新核对。[配置复制与模型取值](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L1781-L1822) · [中间件过滤和任务列表重建](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L1867-L1887)

下面按 [Harness 的注册位置](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L3146-L3313) 列出主要组件。未开启的能力会跳过。Core 在各切点只调用参与者，按 [order() 降序](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L8158-L8164)、同值按注册顺序执行，用户自定义顺序可能改变嵌套位置。

```text
ContextConventionsMiddleware（order = Integer.MAX_VALUE - 1000，重置本轮材料）
用户预先注册的默认 order = 1 中间件
SandboxLifecycleMiddleware → AgentTraceMiddleware
WorkspaceContextMiddleware → AtPathExpansionMiddleware
MemoryFlushMiddleware → MemoryMaintenanceMiddleware
CompactionMiddleware.overflowRecovery() → RepeatedFailureGuard
InboxMiddleware → TeamsMiddleware
DynamicSubagentsMiddleware 或 SubagentsMiddleware
AsyncToolMiddleware → PlanModeMiddleware
SkillUsageMiddleware → SkillCuratorMiddleware → HarnessSkillMiddleware
HarnessToolBindings
```

普通压缩和大结果驱逐在 [HarnessContextBuilder](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L3235-L3250) 中处理。`overflowRecovery()` 专门处理异常。`journalEnabled` 默认开启，决定状态如何跨调用恢复。

| 场景 | 实际路径 |
|---|---|
| 未指定 `ThreadJournalStore` | [默认构建 WorkspaceThreadJournalStore](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L3093-L3096)。日志开启且未禁用记忆工具时才[注册 ThreadHistoryTool](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L3340-L3344) |
| 独立运行的 `main` 线程 | [注入显式状态存储或默认 JSON 存储](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L3000-L3005)。现有日志无法还原状态、旧存储有值时才[导入 2.0 基线](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L883-L899)。走 `saveStateToSession` 时先 checkpoint，再[镜像回主线程状态槽](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L625-L673)，二者是先后写入 |
| 非 `main` 线程或有 `AgentExecutionHost` 的托管调用 | 不满足 `usesStandaloneMainStateStore`，跳过上述旧状态导入和镜像。托管任务的写入边界见[第 11 章](11-Durable持久执行与恢复.md) |
| `journalEnabled(false)` | 使用 `AgentStateStore` 与 `StateStoreActionObserver`。远程文件系统配本地状态存储会在[构建时拒绝](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L3007-L3019)，安装了 `ModelInvocation` 宿主的调用[要求原生日志](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L969-L975) |

默认 JSON 状态路径为 `~/.agentscope/state/<agentId>/`，可用系统属性 `agentscope.state.home` 改变根目录。工作区的线程发现则按 `agents/<agent>/sessions/<user>/<session>/threads/<thread>/head.json` 识别编码后的路径，先限定文件系统命名空间，再过滤用户。单个会话隔离下的枚举无法跨会话找回全部历史。[状态目录](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L1382-L1400) · [日志枚举和打开](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/journal/WorkspaceThreadJournalStore.java#L60-L135)

### 从症状定位子包

```mermaid
flowchart TB
    HA["HarnessAgent 与 HarnessAgentBuilderSupport"]
    HA --> REQ["context / middleware<br/>材料选择、预算与压缩入口"]
    HA --> JOURNAL["journal<br/>WorkspaceThreadJournalStore"]
    JOURNAL --> CORE["Core ThreadJournal 与 InvocationRecorder"]
    HA --> FS["workspace / filesystem<br/>命名空间、项目层与写入层"]
    HA --> SB["sandbox / skill<br/>沙箱租约与技能投影"]
    HA --> MEM["memory / memory.compaction<br/>记忆整理与历史摘要"]
    HA --> TASK["subagent / team / bus<br/>任务仓库、团队与消息投递"]
    HA --> GW["gateway / tool / tools<br/>渠道路由、工具实现与装配"]
    HA --> VER["observation / verification<br/>动作证据与确定性验收"]
```

- 文件检索结果和预期不同时先看 [LocalFilesystemSpec](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/filesystem/spec/LocalFilesystemSpec.java#L57-L77)。它默认选 `LocalFsMode.ROOTED`，`SANDBOXED` 与 `UNRESTRICTED` 是同一枚举的其他取值。`PathPolicy` 另行维护允许的根目录集合。[命名空间隔离测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/filesystem/LocalFilesystemProjectEnumerationBoundaryTest.java#L55-L83)专门检查项目层枚举是否混入工作区子树。
- 沙箱重用时技能文件未更新，先核对 [启动前技能预置](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L3564-L3571)和[工作区投影重放](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/sandbox/AbstractBaseSandbox.java#L524-L547)。新建工作区即使投影哈希没变也必须重新下发材料，保留的工作区则可能跳过。见[冷启动与保留实例的对照用例](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/sandbox/WorkspaceProjectionRevocationTest.java#L236-L290)。

## 7.3 最终请求如何装进上下文窗口

一次推理里，模型能看到的材料多于要保存的对话。`HarnessContextBuilder` 把系统指令、技能目录、工作区知识、历史与本轮任务投影合并后再计算预算。优先省略可选材料，再考虑压缩历史。

```mermaid
flowchart TB
    IN["prepare：候选消息、实际模型、工具 Schema"] --> MAT["收集材料，快照任务、计划和原始历史"]
    MAT --> EVICT["按需驱逐大工具结果，保留引用"]
    EVICT --> OMIT["推理请求超限时依次省略可选材料"]
    OMIT --> PRICE["扣除固定输入，计算历史可用预算"]
    PRICE --> LIMIT["启用压缩时，先按 maxImages 处理较早的图片"]
    LIMIT --> COMP["按需裁剪工具输出或生成摘要"]
    COMP --> CHECK{"工具配对正确且最终预算足够？"}
    CHECK -->|"否"| BAD["记录 invalid_tool_pairs 或 budget_exceeded 并失败"]
    CHECK -->|"是"| SAME{"原历史、任务版本与计划仍匹配？"}
    SAME -->|"否"| ABORT["报告冲突，保留已变化的状态"]
    SAME -->|"是"| DONE["仅更新变化的候选历史，返回含临时投影的请求"]
```

- **顺序影响可复用前缀。** 常规顺序为系统消息、技能目录、工作区知识、历史、待交付结果、状态、参考材料。稳定指令和动态状态同时存在时拆成两个系统文本块。若末条仍是 assistant 消息，优先把工作区知识移到末尾，缺知识时用技能目录收尾，避免被理解为预填回复。实际缓存命中还取决于模型服务。[请求布局](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/context/HarnessContextBuilder.java#L562-L678) · [尾部 assistant 测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/context/HarnessContextBuilderTest.java#L1180-L1209)
- **预算不足时先看删了什么。** 推理请求默认按 memory、knowledge、其他材料的顺序省略可选项，必选项和 SYSTEM 位置材料不能作为候选。推理与达到轮次上限后的 SUMMARY 都可走驱逐和压缩，但 SUMMARY 不引入常规任务投影。[省略策略](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/context/ContextSelectionPolicy.java#L26-L44) · [准备与估算](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/context/HarnessContextBuilder.java#L264-L364) · [知识材料随预算恢复](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/context/HarnessContextBuilderTest.java#L1007-L1038)
- **失败时查同一 callId 的 ContextManifest。** 工具调用和结果不配对优先报错，之后检查总量。异步准备期间任务、计划或历史变化会产生 `state_conflict` 或 `history_conflict`，拒绝覆盖新数据。[校验和写回](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/context/HarnessContextBuilder.java#L364-L456) · [压缩失败保留历史](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/context/HarnessContextBuilderTest.java#L357-L397)
- **摘要也有输入边界。** 合成消息同时带有 `Msg.METADATA_SYNTHETIC=true` 和 `agentscope.compaction.exclude_from_model_input=true` 时可排除在压缩摘要和压缩前的记忆刷写输入之外，普通推理仍可能收到它。该标志不承担敏感数据隔离。[双标记判断](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/memory/compaction/ConversationCompactor.java#L719-L733) · [辅助模型输入测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/memory/compaction/ConversationCompactorTest.java#L60-L98)
- **长期记忆单独控制体量。** 刷写时 `MEMORY.md` 取开头，当日日记取末尾，各按 32,000 字符限制。整理输出遇到截断、工具调用、空白或超长就保留旧内容。写后读回不一致时不推进进度，下次可以重试。[刷写输入](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/memory/MemoryFlushManager.java#L110-L152) · [记忆整理提交条件](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/memory/MemoryConsolidator.java#L246-L298)

### 为什么还没生成摘要，旧截图就变成了路径

`CompactionConfig.builder().maxImages(1)` 限制对话保留的图片张数，默认 `0` 不限，负数会报错。启用压缩后，`prepareCandidate` 先分出系统消息与本次请求投影，再按对话顺序统计 `ImageBlock` 和可识别为图片的 `DataBlock`，包括嵌套工具结果。**先处理超出的旧图，再判断是否生成摘要**。窗口溢出强制压缩时也沿用此配置。[配置校验](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/memory/compaction/CompactionConfig.java#L430-L437) · [分离投影](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/middleware/CompactionMiddleware.java#L420-L429) · [执行顺序与写回条件](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/middleware/CompactionMiddleware.java#L473-L528) · [图片识别](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/middleware/ContextImageOffloader.java#L156-L215)

假设用户先发一张 Base64 截图，工具又返回一张 URL 图片，用户最后再发一张截图。上限为 1 时，最后一张保留，前两张按来源处理。

| 超限旧图 | `ContextImageOffloader` 如何处理 |
|---|---|
| 有文件系统的 Base64 图片 | 解码并上传到当前工作区的 `large_tool_results/context-images/`，以内容摘要和扩展名命名，同批相同路径只上传一次。文字提示保留路径 |
| URL、提供商文件 ID，或未提供文件系统 | 替换为无路径提示，不取回引用指向的文件。替换工具输出时保留调用 ID、状态和其他输出块 |
| 常规解码或上传失败 | 放弃本批全部图片替换，让原对话继续参与常规压缩。之前成功的上传没有在此处回滚。中断或日志异常直接向外传播 |

[替换与失败分支](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/middleware/ContextImageOffloader.java#L66-L146)和[部分上传失败测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/context/HarnessContextBudgetTest.java#L611-L696)解释了为什么不能把张数配置当成请求的硬保证。另看[两种请求与嵌套图片的用例](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/context/HarnessContextBudgetTest.java#L504-L546)、[按用户隔离的落盘测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/HarnessAgentTest.java#L701-L760)。如果 Hook 已改写本次输入，图片限额可以作用于模型请求，但不能据此覆盖原历史，见[请求副本测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/context/HarnessContextBudgetTest.java#L698-L711)。

## 7.4 沙箱释放后，日志和工作区还在吗

这里有三个独立对象。**线程日志**用来恢复对话，**沙箱状态**记录分配信息和快照标识，**工作区快照**用来恢复文件。保留运行中的容器无法替代持久快照。

```mermaid
flowchart TB
    ACQ["SandboxManager.acquire"] --> EXT{"调用者直接传入沙箱实例？"}
    EXT -->|"是"| OWNER["实例由调用者管理，框架不 stop 或 shutdown"]
    EXT -->|"否"| CHECK["检查 RETAIN 支持，按显式状态或隔离键恢复或新建"]
    CHECK --> START{"sandbox.start 成功？"}
    START -->|"否"| DISCARD["discard 清理本次分配，处理失效状态并关闭租约"]
    START -->|"是"| RUN["绑定调用上下文，执行 Agent"]
    RUN --> STOP["SDK 管理的实例尝试 stop 保存工作区"]
    STOP -->|"DELETE 默认"| DEL["尝试 shutdown"]
    STOP -->|"RETAIN"| KEEP["保留实例，stop 成功才执行 onRetained"]
    DEL --> SAVE["尝试持久化沙箱状态，然后关闭租约"]
    KEEP --> SAVE
    RUN -.->|"默认线程日志独立写入"| LOG["宿主文件系统或共享存储"]
```

1. **日志去向。** 沙箱模式下有显式 `threadJournalStore` 时优先使用它。默认路径中，配置了共享 `distributedStore` 或继承共享日志绑定时使用远程后端，否则走宿主文件系统。`SandboxBackedFilesystem` 将日志操作委托给这个独立后端。换一台主机还要能访问同一存储并使用相同身份。[后端选择](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L3039-L3059) · [文件系统代理](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/filesystem/sandbox/SandboxBackedFilesystem.java#L74-L87) · [同机重开和跨主机测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/HarnessSandboxJournalTest.java#L60-L113)
2. **并发边界。** 框架按隔离键管理实例时，`RETAIN` 要求后端支持且有稳定的键。USER 作用域下执行保护键含 Agent 身份，避免同一用户的父子 Agent 互相等待。显式传入沙箱状态的路径直接恢复，跳过这把锁。构建时未提供有效保护器会使用 `noop()`，多实例部署应核对实际注入的实现。[获取优先级](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/sandbox/SandboxManager.java#L112-L160) · [默认保护器](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L3072-L3085) · [父子隔离测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/sandbox/SandboxManagerIsolationTest.java#L354-L389)
3. **生命周期。** `DELETE` 和 `RETAIN` 都尝试 `stop()`。后者省去 `shutdown()`，提供方仍可能回收实例。启动失败先 `discard` 清理本次分配，保留策略下还要写回失效标志。正常结束时，释放或持久化出错可能只记录日志，收到 Agent 回复不足以证明快照已保存。[启动异常与释放顺序](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/middleware/SandboxLifecycleMiddleware.java#L219-L311) · [策略分支](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/sandbox/SandboxManager.java#L264-L321) · [快照与失败清理测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/sandbox/SandboxRetentionTest.java#L216-L283)
4. **并发改文件。** `BaseSandboxFilesystem.edit` 在 JVM 内对编辑加锁，原生脚本还对目标文件使用建议锁并复核打开的文件是否仍对应当前路径。获取文件锁失败时拒绝无锁回退。不要把仅有传输回退能力的后端视为具有跨进程排他保护。[原生脚本](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/filesystem/sandbox/BaseSandboxFilesystem.java#L309-L325) · [编辑入口](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/filesystem/sandbox/BaseSandboxFilesystem.java#L419-L479) · [锁失败测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/filesystem/sandbox/BaseSandboxFilesystemTest.java#L538-L562)

### 为什么能列出目录，却不能整体移动

混合工作区的 [RemoteFilesystemSpec](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/filesystem/spec/RemoteFilesystemSpec.java#L258-L298) 用本地文件系统作默认后端，给共享路径装配覆盖层。`CompositeFilesystem` 按[最长匹配前缀](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/filesystem/CompositeFilesystem.java#L153-L220)选路。假设只给 `docs/private/` 挂载远端目录，本地没有 `docs`，根目录仍可显示 `docs/`。若本地随后也创建了 `docs/ordinary.md`，整体移动 `docs` 会同时影响两条路由。

```mermaid
flowchart TB
    P["访问 docs，子目录 docs/private/ 已挂载"] --> OP{"操作类型"}
    OP -->|"ls"| L["合并默认后端可见条目与挂载目录"]
    L --> VIS["可见 private/，本地父目录可以不存在"]
    OP -->|"移动或删除，普通路径"| CHECK{"受影响子树触及其他路由<br/>或移动两端路由不同？"}
    CHECK -->|"是"| FAIL["写入前返回失败，原文件保持不变"]
    CHECK -->|"否"| EXEC["交给匹配的后端执行"]
    OP -.->|"后端要求兼容重放"| LEG["沿用历史变更顺序与收据"]
```

- **读目录时合并可见项。** [scopedLs](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/filesystem/CompositeFilesystem.java#L438-L484) 可容忍默认后端的目录缺失，其他读取错误仍会返回。挂载项按当前层级显示并去重，见[父目录可见性测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/filesystem/CompositeFilesystemRoutingTest.java#L63-L93)。
- **改目录前检查整棵子树。** 常规路径中，`docs → archive`、`incoming → docs` 和递归删除 `docs` 都会失败。只比较源和目标目录本身的后端会漏掉内嵌挂载。跨路由先复制再删除还可能删掉其他实例刚写的新版本。[子树判断](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/filesystem/CompositeFilesystem.java#L349-L376) · [删除与移动](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/filesystem/CompositeFilesystem.java#L940-L990) · [移动失败断言](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/filesystem/CompositeFilesystemRoutingTest.java#L95-L127) · [删除失败断言](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/filesystem/CompositeFilesystemRoutingTest.java#L286-L300)
- **恢复旧操作时看存储契约。** [DurableWorkspaceStore](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-adapters/durable-adapter-harness-agentscope/src/main/java/io/agentscope/durable/agentscope/DurableWorkspaceStore.java#L125-L130) 显式要求兼容重放，收尾时每个变更位置要复用原收据 ID。[目录移动恢复测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-adapters/durable-adapter-harness-agentscope/src/test/java/io/agentscope/durable/agentscope/DurableWorkspaceStoreTest.java#L290-L336)覆盖了只完成部分写入的情形。普通远程文件系统如何分页列键与批量取值，见[第 8 章](08-扩展生态.md)。

## 7.5 子 Agent 完成后，谁来唤醒父会话

`agent_spawn` 检查下一级深度，上限为 3。非宿主管理的子状态会先接收计划模式和父级拒绝规则。模型指定的等待时间默认 30 秒，上限 600 秒。宿主可以通过 `CTX_FORCE_SYNC` 强制同步并另设等待时间。[深度与超时常量](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/tool/AgentSpawnTool.java#L121-L123) · [有效超时](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/tool/AgentSpawnTool.java#L2267-L2314) · [父级规则与任务分流](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/tool/AgentSpawnTool.java#L2417-L2476)

```mermaid
flowchart TB
    SPAWN["agent_spawn / agent_send"] --> TIME{"实际等待时间为零？"}
    TIME -->|"是"| BG["提交本地或远端任务，返回 task_id"]
    TIME -->|"否"| WAIT{"等待结束"}
    WAIT -->|"按时完成"| RESULT["返回结果"]
    WAIT -->|"本地超时，允许转后台"| ADOPT["接管已有 future，返回 timeout_promoted"]
    WAIT -->|"本地超时，强制同步"| CANCEL["中断执行并返回 timeout"]
    WAIT -->|"远端超时，允许后台运行"| REMOTE["返回 timeout 和远端 task_id"]
    BG --> TASK["TaskRepository 管理任务结果"]
    ADOPT --> TASK
    TASK -->|"启用回调且接入消息总线"| HINT["发送完成或失败提示"]
    HINT -->|"wake_on_completion 为 false"| LATER["留待后续调用读取"]
    HINT -->|"默认回调允许唤醒"| ROUTE["按拥有者路由到父 Agent 与会话"]
```

- 本地等待超时可把原 future 交给 `AdoptedTaskRunSpec`，不会再次启动同一任务。远端分支已拿到远端任务标识，返回状态和本地提升路径不同。[本地等待](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/tool/AgentSpawnTool.java#L1696-L1729) · [远端超时](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/tool/AgentSpawnTool.java#L2139-L2158) · [接管测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/tool/AgentSpawnToolPromotionTest.java#L109-L151)
- `wake_on_completion=false` 控制是否主动唤醒。默认回调仍交付提示，若宿主需自行消费结果，还要区分 `SUPPRESS_COMPLETION_CALLBACK`。[网关按拥有者路由](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/gateway/HarnessGateway.java#L714-L759)，明确指定了未知拥有者会报错，缺失拥有者时才走默认路由。[完成回调](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/middleware/SubagentsMiddleware.java#L324-L374) · [回调契约](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/subagent/task/TaskRepository.java#L156-L180) · [拥有者路由测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/gateway/HarnessGatewayWakeupRoutingTest.java#L79-L133) · [失败与抑制测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/middleware/SubagentTaskSettledHintTest.java#L126-L195)
- 等待多项结果时向 `wait_async_results` 传 `task_ids` 或 `wait_all=true`。两者都省略时，任意收件箱消息就可能解除等待。提示中的失败类别也不能充当原始错误，诊断时继续查 `task_output`。[等待语义](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/tool/WaitAsyncResultsTool.java#L42-L53) · [交付与错误测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/middleware/SubagentDeliveryTest.java#L154-L227)
- 使用文件系统队列时，[WorkspaceMessageBus](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/bus/WorkspaceMessageBus.java#L45-L77) 先写 `.payload` 再发布 `.ready`，消费时用 `.ready.claim` 认领。认领没有自动过期，进程在认领后崩溃可能需要人工处理。发布报错也不一定代表不可见，见[标记写失败仍能消费的测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/bus/WorkspaceMessageBusTest.java#L258-L295)。
- 跨部署执行另有入口。[HarnessAgent.Definition](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L1356-L1375) 声明名称、版本、Builder 工厂及不可重名的 [AsyncSubagent](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/subagent/AsyncSubagent.java#L23-L50)。[AgentScopeAdapter.forHarness](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-adapters/durable-adapter-harness-agentscope/src/main/java/io/agentscope/durable/agentscope/AgentScopeAdapter.java#L364-L407) 将这些声明组装为 Durable 模块，单独调用 `agent_spawn` 并不会启用跨主机恢复。

## 7.6 确定性验证与实用工具

例如验收条件要求测试命令返回 0。模型复述“测试通过”缺少证据，应用可把 `requirementId`、`actionId` 和 `ShellExitCodeVerifier` 交给 [VerificationService.verify](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/verification/VerificationService.java#L61-L127)。它要求已确认的验收条件和固定的任务对象版本，从当前日志的 `action/end` 或动作观察存储读取证据，核对用户、会话与版本。

| 现场证据 | 验证结论 |
|---|---|
| 完整的匹配命令结果，退出码符合预期 | 可以通过这项条件，不自动宣告整个任务完成 |
| 完整的命令结果，预期 0 实际 2 | `FAILED` |
| 退出码缺失，或返回内容已截断 | `UNKNOWN` |
| 验证器运行时抛异常 | `ERROR` |
| 证据来自其他会话或已过期版本 | 拒绝使用，不能给当前任务附上旧证据 |

结果先提交到日志或存储，再按任务快照版本附加到任务。可对照[身份、版本与提交顺序](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/verification/VerificationService.java#L194-L276)、[过期证据测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/verification/VerificationServiceTest.java#L133-L218)、[退出码和异常用例](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/verification/VerificationServiceTest.java#L272-L335)以及[版本冲突和取消用例](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/verification/VerificationServiceTest.java#L336-L449)。

其他常用入口如下。

- [交付文件](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/tool/ArtifactDeliveryTool.java#L73-L179)需要配置 `Builder.artifactDeliveryTarget(...)`。`deliver_artifact` 按纯文件名交付，默认不覆盖已有产物。
- [文件工具](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/tool/FilesystemTool.java#L41-L52)中 `grep_files` 默认 100 项、`glob_files` 默认 200 项，上限均为 1000。`read_file` 以 Unicode 码点分页，默认应用上限 32,000。
- [MCP 注册](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/tools/McpServerRegistrar.java#L54-L119)允许经 `mcpServerRegistrationListener` 观察各服务的成功、失败和跳过状态。必需服务注册失败会关闭 MCP 客户端并抛出异常，可选服务则可继续处理后续配置。[必需服务失败与监听器异常用例](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/tools/McpServerRegistrarTest.java#L308-L352)
- `HarnessAgent` 直接转发 `clearContext`、`clearStateCache`、`replacePermissionContext` 等操作。[按会话清理缓存与替换权限测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/HarnessAgentTest.java#L332-L372)
- 无需工作区的轻量对话可以直接用 `ReActAgent`。需要文件、技能、记忆、压缩或沙箱时选择 `HarnessAgent`。需要跨进程恢复与排队时，再对照[第 8 章](08-扩展生态.md)选择 Durable 后端。

## 7.7 customer_work 实战（历史应用快照）

> 这里保留 customer_work `17007e4a`（依赖 AgentScope `2.0.3`）的历史装配，不代表已升级或已完成兼容性验收。

`HarnessAgentFactory#createHarnessAgent` 基于 `HarnessAgent.Builder.fromAgent(innerReActAgent)` 按 `customer-work.harness.*` 配置组合工作区、压缩、长期记忆、大结果驱逐、技能治理、Plan Mode、专家子 Agent 与 Local/Docker 沙箱。后台借助 `MybatisTaskRepository implements TaskRepository` 供管理台查询任务，`customer-channel` 经 `fromAgent` 接入钉钉 Stream、飞书与企业微信。

升级前应分别核对主线程旧状态导入的身份条件、自定义任务仓库能否传递失败状态与唤醒策略、以及不同主机是否能读取同一份日志。只检查应用能否构建成功会漏掉这三类运行时问题。
