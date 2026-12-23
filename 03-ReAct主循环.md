# 第 3 章 ReAct 主循环（核心的核心）

> 文件：`agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java`（8198 行）与 `agent/AgentBase.java`（1248 行）。
> 源码基线：上游 main `bd308edb170cf7c99637ed2597e25a31b4166c48`（`2.1.0-SNAPSHOT`）。正文描述该提交的当前行为；历史版本差异单独说明。

先看一张五层结构的全景图（各层细节在本章对应小节展开，点击 SVG 内节点可直达固定 SHA 源码行）：

![agent.call 宏观调用链五层全景图](images/agent-call-chain.svg)

固定提交源码入口见 [资源生命周期](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/agent/AgentBase.java#L397-L428)、[统一事件入口](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L1592-L1642)、[ThreadJournal 获取](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L969-L1059)、[坏参数隔离](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L4393-L4426)、[工具回调](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L5191)、[结构化输出分发](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L1999-L2063)。

## 3.1 类结构、并发门闩与宿主协作契约

```text
ReActAgent extends AgentBase implements AutoCloseable
 ├─ final class CallExecution                  ← 单次调用（per-call）作用域，承载完整 ReAct 循环
 │    ├─ private sealed interface LoopState           ← ReasoningStep / ActingStep / LoopDone
 │    ├─ final FinalAnswerGateEngine                  ← 审核终答、处理退回与交付
 │    ├─ private final class ModelCallBlockLifecycle  ← 流式内容块 start/end 配对状态机
 │    ├─ private final class ToolResultCallback       ← 单批次工具 start/progress/result 回调
 │    ├─ private record GrantPartition(granted, ungranted)   ← 权限门前的授权面分流（#3500）
 │    └─ private record PermissionGate(pendingAsk, autoDeniedIds)
 └─ public static class Builder
```

**`CallExecution` 是严格的单次订阅作用域**：持有本次调用的 `AgentState`、`PermissionEngine`、`RuntimeContext`、`ExecutionIdentity`、`toolRequestConfig`、加载版本号 `loadedVersion`、在途写入标记 [stateWriteInFlight 与 stateWritesClosed](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L2652-L2684)，以及本次调用专属的 `InterruptControl`。它作为非静态内部类读取外层 `ReActAgent` 的配置，当前调用通过 Reactor Context 的 `CALL_SCOPE_KEY` 找到自己的执行对象。

**串行范围是单个 Agent 实例中的同一 Thread**。[callSerializationKey](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L963-L966) 最终使用 `ThreadKey.storagePath()`。在 [serializeOnKey](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/agent/AgentBase.java#L557-L604) 中，同键调用排队执行，不同键的调用可以并行。同一业务会话的不同分支可以各自推进，跨实例互斥还要看日志的 writer 租约或应用层协调。

### AgentRun（调用方执行句柄）与 AgentExecutionHost（持久宿主边界）

当前主干有两套互补的运行控制接口，分别面向“直接调 Core 的应用”与“上层持久执行框架（如 `agentscope-durable`）”：

1. **`AgentRun` + `RunControl`（面向调用方句柄）**：`prepareRun(msgs, ctx)` / `prepareCall(msgs, ctx)` 返回单次订阅的执行句柄，支持在排队或运行中精确 `cancel()` 或 `interrupt(msg)` 当前这次 `runId`，不会误伤同一队列里排在后面的下一次请求。
2. **`AgentExecutionHost`（`agent/AgentExecutionHost.java`，2.1 新增，面向持久执行宿主）**：通过 `RuntimeContext` 注入后，Core 会在四个可恢复边界主动回调 `host.beforeBoundary(boundary, ctx, state)`：
   - `Boundary.REASONING`：每轮推理开始前（`Durable` 在此消费 `steer` / `inject` 信号注入新指令）；
   - `Boundary.MODEL`：经过 `onModelCall` 中间件后、真正发起模型请求前；
   - `Boundary.ACTING`：每轮工具执行前；
   - `Boundary.FINALIZATION`：产出终态回复后、执行 `onAgentFinish` 收尾中间件前（配合 `host.finish(ctx, result, continuation)` 支持进程崩溃后仅恢复收尾阶段而不重跑模型）。
   只要宿主在任一边界抛出轻量异常 `AgentExecutionHost.Paused`（无异常栈开销），Core 就会把本次调用视作**可恢复挂起**，不合成中断错误，而是记录 `RunOutcome(SUSPENDED, "HOST_PAUSED")` 并返回带 `GenerateReason.HOST_PAUSED` 的结果。

## 3.2 全局视角：一次 call / streamEvents 的完整生命周期

`call()` 与 `streamEvents()` 共用 `buildAgentStream`。[callInternal](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L1566-L1574) 从事件流中取最后一个 `AgentResultEvent` 的结果。下面按普通非结构化调用展开，恢复收尾分支可以跳过整段模型与工具执行。

```mermaid
flowchart TB
    CALL["call / streamEvents → buildAgentStream<br/>绑定身份，按需解析模型"]
    CALL --> ENTRY["onAgent 与 AgentStartEvent<br/>runLifecycle 按键排队"]
    ENTRY --> ACQ["usingWhen 获取资源<br/>按需打开日志、取得租约"]
    ACQ --> BE["beforeAgentExecution<br/>绑定状态、通知就绪、解析授权"]
    BE --> RESUME{"已有收尾结果？"}
    RESUME -->|"有"| FIN
    RESUME -->|"无"| PRE["notifyPreCall<br/>准备系统提示词与输入"]
    PRE --> DC["doCall → doCallInner<br/>分流、循环、终答或暂停"]
    DC --> SAVE["saveStateToSession<br/>随后 notifyPostCall"]
    SAVE --> FIN["finishInvocation<br/>宿主协调或直接执行收尾"]
    FIN --> OUT["记录结果与 RunOutcome<br/>释放资源，归还写租约"]
    OUT --> END["有值时发 AgentResultEvent<br/>正常结束发 AgentEndEvent"]
```

- [AgentBase.executeCallBody](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/agent/AgentBase.java#L450-L525) 在 `notifyPreCall` 之前读取 `host.resumeResult()`。若已有结果，跳过 `notifyPreCall → doCallFn → notifyPostCall`。普通路径中，`notifyPostCall` 在 `doCall` 保存状态之后、`onAgentFinish` 之前执行。宿主可以控制何时调用收尾 continuation。
- [resolveModelAtEntry](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L1653-L1661) 在 Agent 配置了字符串 `modelIdentity` 且本次上下文没有固定 `Model` 实例时，切到 `ModelSchedulers.requests()` 执行解析。[getModel(ctx)](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L6605-L6626) 优先读 `ctx.get(Model.class)`，再看注册表身份串或构造时提供的实例。
- **两处取消保护**。启动期若 recorder 已持有租约、`usingWhen` 尚未收到资源，[获取分支](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L1021-L1059) 会在取消或丢弃时关闭 recorder。独立存储已有写入在途时，[releaseCallExecution](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L1098-L1111) 等待 `closeStateWrites`，避免下一次同键调用读取旧状态。

## 3.3 入口分流与断点恢复

[doCallInner](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L2831-L2988) 先处理已记录的答案和工具直返，再检查本轮还有哪些工具在等待结果。

```mermaid
flowchart TB
    DCI["doCallInner"] --> MA{"有已提交的模型答案？"}
    MA -->|"有"| RET_MA["返回历史中的答案"]
    MA -->|"无"| SD["若上次停机中断则清空输入<br/>取出并清除 returnDirectTurn"]
    SD --> DIRECT{"直返标记匹配 Turn？"}
    DIRECT -->|"是"| RD["finalizeReturnDirect<br/>组装回复并按需审核"]
    DIRECT -->|"否"| RESET["新用户输入重置退回记录"]
    RESET --> P{"还有待处理的工具？"}
    P -->|"无"| NORMAL["输入入历史 → coreAgent"]
    P -->|"有，恢复行动轮次"| ASK{"存在 ASKING？"}
    ASK -->|"有"| CONF["校验确认结果并记录规则"]
    CONF --> RESUME["resumeAgent 直接行动"]
    ASK -->|"无"| REC["若允许恢复，尝试补错误结果"]
    REC -->|"已补齐"| NEXT["输入入历史，继续下一轮"]
    REC -->|"仍未补齐"| EMP{"本次传入什么？"}
    EMP -->|"无输入"| RESUME
    EMP -->|"外部结果"| VAL["校验结果与待处理 ID"]
    EMP -->|"其他"| ERR["抛 IllegalStateException"]
    VAL -->|"本次全批成功直返"| RD
    VAL -->|"尚有未决"| RESUME
    VAL -->|"已补齐，需模型处理"| ITER["继续下一轮推理"]
```

看图时可以对着 [确认与工具恢复分支](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L2890-L2927) 读。存在 `ASKING` 时先走 `validateAndAcceptConfirmResults`。通过确认才进入 `resumeAgent`，输入不合法时异常退出。没有待确认工具才考虑 `maybePatchPendingToolCalls`。这能避免孤立工具恢复逻辑替用户回答权限问题。

三条恢复路径的区别在于已经提交了哪一步。

| 可以复用的进度 | 入口与限制 | 恢复后继续做什么 |
|---|---|---|
| 宿主保存了准备收尾的回复 | `AgentBase` 先查 `host.resumeResult()` | 直接进入 `finishInvocation` |
| 日志的 `modelAnswerId` 已指向历史中的回复 | 必须有 `ModelInvocation`，同一 Turn，空输入。见 [续接校验](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/journal/InvocationRecorder.java#L925-L940) | `doCallInner` 直接返回已有消息，再走保存、PostCall 和收尾。参见 [交接后重入测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/test/java/io/agentscope/core/agent/ReActAgentFinalAnswerGateHandoffTest.java#L267-L297) |
| 全部直返工具已有成功结果，尚缺最后的助手消息 | 同一 Turn 且 `returnDirectTurn` 匹配 | 恢复工具结果与占位消息，组装候选回复，若审核要求修改则可重新推理。参见 [直返恢复与退回测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/test/java/io/agentscope/core/agent/ReActAgentFinalAnswerGateTest.java#L1780-L1868) |

通过调用参数补工具结果是另一种入口。只有[原批次全部由本次补齐且都可直返](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L2935-L2979)才会短路。分次提交或与本地执行结果混合时，先处理剩余 pending，再回模型。开启 `enablePendingToolRecovery` 也不会绕过 `ASKING` 确认，更不能替代第 2 章的未决副作用核对。

## 3.4 推理阶段：reasoning、请求编译器与流式中断

### 为什么长循环不会把每一轮都压进调用栈

[runLoop 与 runPhase](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L3529-L3599) 将普通推理和行动表示成三个状态。`Mono.defer` 在每次订阅时取出下一步，`repeat` 等当前阶段结束再订阅下一阶段，`LoopDone` 停止重复。若某阶段空完成，`defaultIfEmpty` 将它变成 `LoopDone(null)`，外层最终得到空 `Mono`。

```mermaid
flowchart TB
    E["coreAgent 或 executeIteration"] --> R["ReasoningStep，先经过 REASONING 边界"]
    R --> LIMIT{"本步检查且达到 maxIters？"}
    LIMIT -->|"是"| SUM["summarizing"] --> G
    LIMIT -->|"否"| P["模型输出经 Hook 与结束判定"]
    P -->|"需要执行工具或追加空回复提醒"| A["ActingStep，同一迭代号"]
    P -->|"gotoReasoning 或强制结构化重试"| FORCE["迭代号加一，本步跳过上限"] --> R
    P -->|"答案候选"| G{"终答审核"}
    P -->|"请求停止"| D["LoopDone"]
    RA["resumeAgent 从挂起工具继续"] --> A
    A -->|"仍需推理"| NEXT["迭代号加一，恢复上限检查"] --> R
    A -->|"整批成功直返"| G
    A -->|"暂停或停止"| D
    G -->|"未启用或通过"| D
    G -->|"退回，余量足够"| FORCE
    G -->|"审核异常或超出重试预算"| ERR["传播异常"]
```

`maxIters` 限制的是[需要检查上限的推理步骤](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L3612-L3627)。旧 Hook 的 `gotoReasoning`、合成工具未被调用时最多 3 次强制重试，以及终答审核退回后的首步都会跳过一次检查，[前两者见推理分支](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L3811-L3862)。审核退回从 `retryFromReasoning` 进入嵌套循环，另受最多 10 次退回约束，详见 [第 6 章](06-Middleware与事件流.md)。自行实现 Hook 时也要给 `gotoReasoning` 设置退出条件。

[长循环测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/test/java/io/agentscope/core/agent/ReActAgentNewLoopE2ETest.java#L476-L545) 构造两种同步序列。第一种把 `maxIters` 设为 1，通过 Hook 连续触发推理直至模型共调用 1024 次。第二种连续执行 1024 轮工具，再返回正文，逐一核对结果事件的 ID、成功状态和最终结束事件。这些数字是回归测试的输入规模，不代表线上吞吐量。

### 一次实际模型调用如何组装

`CallExecution#reasoning(iter, ignoreMaxIters)` 经过推理和模型两层中间件。[MODEL 边界](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L3944-L3957) 在 `onModelCall` 内层，随后才进入 [请求准备器](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L3985-L4018)。下图假设已配置宿主、日志与 Harness 请求准备器。

```mermaid
sequenceDiagram
    participant R as 推理循环
    participant MW as 中间件
    participant H as 执行宿主
    participant P as 请求准备器
    participant M as 模型
    R->>H: REASONING 边界
    R->>MW: onReasoning
    MW->>MW: onModelCall
    MW->>H: MODEL 边界
    MW->>P: 追加待重试信息后 prepareObserved
    P-->>MW: 返回本轮请求
    MW->>M: RecordedModels.wrap(...).stream(...)
    Note over P,M: 记录 request/prepared 与 model/dispatch
    loop 每个 ChatResponse 分片
        M-->>MW: untilInterrupted 检查中断
        MW->>MW: processChunk 累积内容
    end
    MW-->>R: 回填变换后的正文
    R->>R: 构建消息并判断下一步
    Note over R,MW: 终答通过后才记录已接受的答案
```

[reasoningStream](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L3938-L3983) 把中间件变换后的文本写回累加器。推理阶段通过 [runPostReasoningPipeline](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L3781-L3825) 决定是继续、停止还是发起终答审核。针对接管中的模型请求，[reasoningApplied](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L3915-L3923) 会在消费结果后保存 `model_result_applied` 进度。

另外还要注意两处边界。

1. **流式中断改为同步 `Flux#handle`（`#4088`）**：此前每收到一个 chunk 都要包一层异步 `concatMap(chunk -> checkInterrupted())`，高吞吐 token 流下产生大量微小 Publisher 分配；现改为 `untilInterrupted` 在 `handle` 算子内同步读取 `interruption.isInterrupted()`，[在收到分片时检查是否需要终止](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L2820-L2829)。
2. **工具清单在进入 `onReasoning` 前已按 `CapabilitySurface` 过滤**：[推理输入的组装](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L3671-L3689) 遵循授权范围，只向推理中间件提供当前调用允许使用的后端工具 Schema，结构化合成工具按需追加。

## 3.5 行动阶段：坏参数隔离、CapabilitySurface 授权门与权限门

`CallExecution#acting(iter)` 先隔离非法参数，随后依次处理应用授权、宿主工具计划和本地权限。

```mermaid
flowchart TB
    ACT["CallExecution#acting → hostBoundary(ACTING)"] --> G1["第 1 关：坏参数隔离（malformedArguments）<br/>参数非法的调用写入 INVALID_ARGUMENT 结果<br/>其余调用继续"]
    G1 --> MW["PreActing Hook → onActing 洋葱链 → actingStream"]
    MW --> G2["第 2 关：CapabilitySurface 服务端授权门（partitionByGrant, #3500）<br/>未获授权的后端工具返回 Tool not found<br/>跳过人工确认"]
    G2 -->|"还有已授权调用"| HOST["host.prepareTools 生成 ToolPlan<br/>无宿主时沿用已授权列表"]
    G2 -->|"全部未授权"| MISS["直接返回未找到工具的结果"]
    HOST --> G3["第 3 关：evaluatePermissions<br/>宿主拒绝优先，再结合本地规则与宿主确认要求"]
    G3 -->|"存在 ASKING 待确认调用"| HITL["写入 autoDenied / ungranted 结果<br/>先 recordEvent + saveStateToSession 落盘（#3699）<br/>落盘成功后再向订阅方发出 RequireUserConfirmEvent<br/>+ RequestStopEvent(PERMISSION_ASKING)"]
    G3 -->|"全部放行 / 自动拒绝"| RUN["runToolBatch：ungranted + denied 事件走 ActionObservations<br/>approved → Toolkit#callToolsWithCallback"]
    RUN --> TAIL["宿主可 normalizeToolResult<br/>完成态判定 → PostActing Hook → 保存已执行结果"]
    TAIL --> END["停止、终答审核、挂起或下一轮推理"]
```

[宿主计划](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L4582-L4629) 只接收已授权调用。假如宿主要求某次导出操作确认，而本地规则已拒绝，最终仍为拒绝。[evaluatePermissions](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L4945-L4974) 先处理 `plan.denied`，再执行本地评估。只有原状态不是 `ALLOWED` 且本地未拒绝时，`plan.confirm` 才会把结果升为 `ASK`。写入历史前，宿主还可 [normalizeToolResult](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L5556-L5579)，之后才根据 `completedState()` 定稿。

以下三个时序约束直接影响应用接入。

1. **授权（Grant）与权限确认（Permission HITL）严格分层（`#3500`）**：多租户 SaaS 中，“租户 A 根本没有购买财务退款插件”属于服务端授权边界（`CapabilityResolver` → `CapabilitySurface`），而“租户 B 拥有该工具但执行前需店长点确认”属于权限治理（`PermissionEngine`）。`partitionByGrant` 排在 `evaluatePermissions` **之前**（同时 `ToolExecutor#requireToolGranted` 在底层做纵深防御），保证模型幻觉猜中未授权工具名时，只会收到普通的 `Tool not found`，绝不会给前端弹出一个越权工具的“是否允许执行”确认框。标记了 `@Tool(system = true)` 的框架内置系统工具与调用方通过 `ToolRequestConfig` 显式自带的前端外部工具不受后端授权面裁剪。
2. **先落盘、再发确认事件（`#3699`，已回合 `2.0.5`）**：旧实现先向 SSE 流推出 `RequireUserConfirmEvent`，等到流末尾 `doCall` 退出时才异步保存 `ASKING` 状态。自动化测试或低延迟前端一收到事件立刻发回确认请求，新请求读存储时老请求的 `ASKING` 状态还没落盘，直接报状态不匹配。现在 `actingStream`（[源码](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L4604-L4618)）在识别到 `RequireUserConfirmEvent` 时，**先执行 `saveStateToSession(this)`，成功后再 `emitEvent` 推给订阅方**。若未配置日志或独立存储，保存操作只会空完成，跨实例接收确认仍需共享存储。
3. **`evaluatePermissions` 改看引擎自身上下文（`#3361`）**：`boolean useEngine = !permissionEngine.getContext().isTrivial()`（`L4954`），确保持久化会话本身没存规则、但 Builder 注入了全局规则时，依然完整走权限引擎评估。

五种权限模式的完整矩阵、规则为什么没有匹配，以及“始终允许”何时生效，见[第 13 章](13-Core权限决策与优雅停机.md)。

## 3.6 收尾、失败保存与异常/暂停分流

[usingWhen](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/agent/AgentBase.java#L415-L427) 的三个清理入口只反映响应式信号。判断任务是否完成还要看 [RunOutcome](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/agent/RunOutcome.java#L57-L74) 和 [InvocationRecorder.finish](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/journal/InvocationRecorder.java#L989-L1035)。例如超过迭代上限后可能收到一条总结消息，资源按 `completed` 清理，但 `run/end.status` 为 `failed`。

| 情形 | 状态保存与收尾 | 结果或信号 |
|---|---|---|
| 普通有值结果、HITL、外部挂起 | `doCall` 保存后走 PostCall 与收尾。`beforeCallComplete` 仅对 `COMPLETED` 标记 `finalizationStep`，有注册的 `onAgentFinish` 时串行调用 | `Msg` 的原因决定是成功、挂起还是语义失败 |
| 宿主在普通推理或行动中抛 `Paused` | `saveStateAfterCallFailure` 尝试保存并保留待重试草稿，异常跳过正常收尾，由外层错误处理器转成消息。若在 `FINALIZATION` 暂停，则已进入宿主的收尾逻辑 | `HOST_PAUSED`，语义为 `SUSPENDED` |
| 普通 `doCallInner` 异步失败，未被框架转成工具结果 | 非中断异常触发失败保存，保存异常附在原异常的 `suppressed` 列表。此处不涵盖获取资源失败、PostCall 或收尾失败 | 原异常继续传播，进入失败清理 |
| 用户协作中断 | `handleInterrupt` 补齐悬空工具、清理重试记录并尝试保存。此处保存失败记录日志后仍返回中断消息 | `INTERRUPTED`，执行正常清理 |
| 停机中断 | `saveOnInterruptObserved` 由停机管理器处理，不生成用户恢复消息 | `AgentShuttingDownException`，执行失败清理 |
| 订阅取消 | 已获取资源时按 `cancelled` 清理，日志模式执行 `finish`，独立存储等待在途写。启动期取消见 3.2 | 订阅者不再接收结果 |

对应实现见 [普通调用的保存位置](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L1971-L1979)、[失败保存](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L722-L743)、[收尾回调](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L1278-L1298)、[异常转消息](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/agent/AgentBase.java#L737-L751) 和 [两种中断处理](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L6475-L6511)。

## 3.7 结构化输出：call 与 streamEvents 双入口对齐

[doStructuredCall](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L1999-L2062) 接受 `Class<?>` 或 `JsonNode`。有可见工具时问本次模型 `supportsNativeStructuredOutputWithTools()`，没有工具时问 `supportsNativeStructuredOutput()`。不支持时改用本次调用专有的 `generate_response`。原生调用出错时还要区分以下情况。

| 场景 | 框架怎么处理 | 如何核对 |
|---|---|---|
| 外部工具尚未返回 | [保留原始 TOOL_SUSPENDED 消息并保存状态](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L2096-L2115)，避免把暂停消息当作 JSON 去解析 | [挂起测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/test/java/io/agentscope/core/agent/ReActAgentStructuredOutputExternalToolTest.java#L101-L135) 核对工具 ID、事件以及挂起前的模型调用次数 |
| 原生回复无法包装 | 普通错误会走合成工具兜底，`wrapStructuredResult` 解析 JSON，并在启用校验时检查 Schema | [包装代码](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L2261-L2300) 与 [原生失败后仍经过审核的测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/test/java/io/agentscope/core/agent/ReActAgentFinalAnswerGateTest.java#L2982-L3010) |
| `AgentExecutionHost.Paused` 或审核链抛出 `GateError` | 传播暂停信号或审核原始错误，避免兜底重新生成绕过审核 | [原生审核异常测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/test/java/io/agentscope/core/agent/ReActAgentFinalAnswerGateTest.java#L2897-L2928) |
| 合成工具完成后，审核器替换答案 | 替换消息仍要满足结构化契约，不能把任意说明文字作为结构化返回值 | [certifyFallbackCompletion](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L2214-L2246) 与 [非法替换测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/test/java/io/agentscope/core/agent/ReActAgentFinalAnswerGateTest.java#L2863-L2895) |

**分批回传示例**。[测试里的查档流程](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/test/java/io/agentscope/core/agent/ReActAgentStructuredOutputExternalToolTest.java#L138-L181) 先执行一个本地工具，并挂起两个外部查询。只交回 `lookup-1-42` 时继续等待 `lookup-1-43`，模型调用数仍为 1。重建 Agent 后交回第二个结果，模型调用数变为 2，本地工具仍只执行过 1 次。用例分别覆盖内存快照和内存日志，不能据此推断外部业务操作天然幂等。

1. **流式入口**。`streamEvents(msgs, Class<?>, ctx)` 与 `streamEvents(msgs, JsonNode, ctx)` 允许调用方消费工具进度。收到 `AgentResultEvent` 后先分辨挂起和终态，再检查 `hasStructuredData()`。合成工具经过强制重试仍没被调用时，框架可能返回普通文本。
2. **默认不再强塞 `strict: true`（`#2608`，已回合 `2.0.5`）**：部分 OpenAI 兼容网关遇到带可选字段但标了 `strict: true` 的 `response_format` 会直接拒单；现在框架生成的结构化输出 Schema 默认不强加 `strict: true`，需要严格模式的端点可通过 `OpenAIChatModel.builder().strictJsonSchema(true)` 按模型开启。
3. **混合批次清理不误删业务工具历史（`#4078`、`#4086`）**：兜底路径在模型同一轮同时调用了业务工具与 `generate_response` 时，`compressStructuredOutputContext` 只折叠合成的 `generate_response` 调用对，完整保留同批次的真实业务 `tool_use / tool_result` 记录，并保留原始消息 id、时间戳与聚合 `ChatUsage`（`#3032`）。

## 3.8 customer_work 实战

> 本节保留 customer_work `17007e4a`（依赖框架 `2.0.3`）的历史应用快照，不表示该应用已迁移至当前 `main`。

- **会话锁的范围由配置决定**。[流式入口](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/service/CustomerServiceService.java#L959-L983)用 `withSessionLockFlux`，锁键由记忆主体的 scopeId 与会话 ID 组成。[锁装配](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/infra/lock/DistributedLockConfig.java#L43-L61)默认使用进程内锁，选择 Redis 模式才构造 `RedissonSessionLock`。框架本身的串行队列也只管当前实例。
- **流式消费统一走 `streamEvents`**：`chatStream` 消费 `TextBlockDeltaEvent` 并以 `AgentResultEvent` 兜底无增量场景；若升级至当前 `main`，意图识别等既要流式事件又要结构化结果的场景可直接改用新增的 `streamEvents(msgs, IntentResult.class, ctx)`。
- **HITL 规则持久化改进**：[生产配置](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-app-server/src/main/resources/application-prod.yml#L106-L111)把 `submitRefund` 和 `transferToHuman` 列为 ASK，DENY 列表为空。[`PermissionConfig`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/infra/config/PermissionConfig.java#L36-L52)按实际配置生成规则。在 `2.0.3` 上曾受“老会话加载后忽略 Builder 新增规则”的限制；在 `2.0.5` 与当前 `main`（`#3361`、`#3377`）上，当前实例首次激活槽位时可用 Builder 指定的权限替换初始值。确认附带的规则会随状态保存，重建实例时还要检查新的 Builder 是否再次覆盖存档。
