# 第 11 章 Durable 持久执行与恢复

> 上游 main `bd308edb170cf7c99637ed2597e25a31b4166c48`（2026-12-23，`2.1.0-SNAPSHOT`）。[第 8 章](08-扩展生态.md)列出可选模块，本章沿一次外部工具调用追到故障恢复。[第 12 章](12-应用装配实战.md)展示应用装配。任务怎样被唤醒、失败几次会停、执行节点怎样部署和下线，见[第 15 章](15-Durable调度与执行节点.md)。

假设客服发出一笔退款申请，页面断线，执行节点随后重启。最重要的三个问题是，原请求有没有入队，钱有没有退，恢复后的 Agent 是否已经看到了结果。这里用退款说明风险，源码测试使用受控工具，不涉及真实资金。

| 要确认的事实 | 查什么 | 不能据此推断什么 |
|---|---|---|
| 用户重发了同一次请求 | 在同一 Thread 以相同 `requestId` 和相同内容提交，后端比较摘要并复用原收据。换内容会冲突 | 收据只证明准入，不能证明外部动作成功 |
| 工具是否已经发出 | 用 `turn.getToolCall(callId)` 或 `getToolExecution(executionId)` 查执行记录，区分派发标记、结果状态和 `applied` | 派发标记写完后进程就可能崩溃，外部请求是否到达仍待核实 |
| 用户看到的结果能否重放 | 读取已提交事件、快照与游标，另查 `turn.status()` | 预览分片、客户端等待超时和连接中断都不足以判定 Turn 终态 |

依据见[准入去重](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/TransactionalSessionBackend.java#L1071-L1093)、[工具查询和等待](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableTurn.java#L63-L119)、[等待超时测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/test/java/io/agentscope/durable/DurableRuntimeTest.java#L53-L110)。

## 11.1 一个 Turn 可以跨多个 Run

`Session` 组织会话，`Thread` 隔离上下文和任务队列，`Turn` 是一次准入的逻辑任务，`Run` 是一次执行尝试，`Step` 标记尝试中的步骤。前端重连应保留原 Session、Thread 和 Turn 标识。跨 Run 排查同一工具时，再保留工具调用 ID 和外部执行 ID。

`DurableRuntime` 可以通过远端公开操作接口访问已有服务。执行节点另需配置后端与适配器并启动调度。下图选取本地后端、直接执行器和 AgentScope 适配器的路径，省略批量发件箱的单独投递流程。

```mermaid
sequenceDiagram
    participant U as 客户端
    participant S as 会话后端
    participant B as DurableRuntime
    participant A as AgentScopeAdapter
    participant E as 外部执行器
    U->>S: Thread.submit(requestId, input)
    S-->>U: 返回 Turn 标识
    B->>S: claim 并读取恢复帧
    S-->>B: lease + Frame
    B->>A: execute(context)
    A->>S: 提交日志与工具意图
    Note over S,B: 后续认领发现尚未完成的工具
    B->>S: beginDispatch 写入派发标记
    B->>E: 使用稳定 executionId 请求执行
    alt 结果已知
        E-->>B: 返回执行结果
        B->>S: acceptResult
        Note over S,B: 此刻重启仍有已接收的结果
        B->>S: 重新加载并检查未应用结果
        B->>A: 恢复原生调用
        A->>S: 提交应用结果后的状态
    else 状态未确认
        B->>S: 记录 UNKNOWN，保留已有句柄
        Note over B,E: 依据执行器能力查询或对账
    end
    U->>S: 按游标读取已提交事件
```

1. [构建约束](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableRuntime.java#L314-L327)和[启动](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableRuntime.java#L726-L756)将远端访问与执行节点区分开来。[调度主体](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableRuntime.java#L1083-L1189)拿不到租约就返回。拿到租约后，后台续租，装入恢复帧，先处理未完成工具，再检查取消、暂停、等待条件和模型限额。存在未应用且未终结的工具时，不会直接进入 `harness.execute`。
2. [适配器路由](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-adapters/durable-adapter-harness-agentscope/src/main/java/io/agentscope/durable/agentscope/AgentScopeAdapter.java#L527-L536)要求工具已经具备 Schema，缺失时返回 `INCOMPATIBLE`。`routeExternally` 改变执行位置。[宿主准备与结果规整](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-adapters/durable-adapter-harness-agentscope/src/main/java/io/agentscope/durable/agentscope/AgentScopeExecutionHost.java#L373-L410)仍检查委托限制，未对账的原生调用会暂停。[工具 Hook 放行仍需原生确认的测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-adapters/durable-adapter-harness-agentscope/src/test/java/io/agentscope/durable/agentscope/AgentScopeAdapterTest.java#L4562-L4600)说明了两个检查的关系。
3. [日志提交](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-adapters/durable-adapter-harness-agentscope/src/main/java/io/agentscope/durable/agentscope/BackendThreadJournal.java#L430-L480)将原生执行接入宿主。[暂停后换节点的测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-adapters/durable-adapter-harness-agentscope/src/test/java/io/agentscope/durable/agentscope/AgentScopeAdapterTest.java#L1626-L1708)可以重点看工具启动次数与 Run 数量。[跨进程测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-adapters/durable-adapter-harness-agentscope/src/test/java/io/agentscope/durable/agentscope/HarnessExternalToolProcessRecoveryTest.java#L62-L101)另起进程恢复等待中的 Turn，并验证对已应用结果的重复提交处理。

## 11.2 工具超时，能否再调用一次

先看一个容易读反的细节。[`beginDispatch`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/TransactionalSessionBackend.java#L3603-L3624)先取 `previous = tool.view()`，再写 `attempted = true` 和 `tool.dispatching`，返回的是**写入前的视图**。所以第一次进入 [`ExecutionRecovery.resolve`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/ExecutionRecovery.java#L41-L122) 时 `attempted=false`，而同一工具在崩溃后被重新认领时通常为 `true`。两次走不同分支的原因就在这里。

```mermaid
flowchart TD
    A{"已有终态？"} -->|有| Z["复用结果"]
    A -->|无| B{"曾尝试派发？"}
    B -->|否| C{"已请求取消？"}
    C -->|是| X["CANCELLED<br/>未触达外部"]
    C -->|否| S["用原 ID 启动"]
    B -->|是| D{"已请求取消？"}
    D -->|是| Y["先查终态<br/>再按能力取消"]
    D -->|否| Q{"按 ID 可查或已有句柄？"}
    Q -->|否| I{"支持幂等启动？"}
    Q -->|是| L["恢复或查询原操作"]
    L --> M{"查无记录且<br/>此前无句柄？"}
    M -->|是| I
    M -->|否| R["保留观测与句柄<br/>仍缺失则记未知"]
    I -->|是| S
    I -->|否| U["UNKNOWN<br/>等待证据"]
    classDef known fill:#dff6ee,stroke:#29866a,color:#114b3b
    classDef uncertain fill:#fff0d5,stroke:#b17a22,color:#644004
    class S,Z,X known
    class U,R,Y uncertain
```

- **有句柄时**，即使另一个节点查不到原操作，仍要保留这个已受理的证据。查询抛出运行时异常也会转成 `UNKNOWN`。对 `PENDING / UNKNOWN` 且可查询的操作，先尝试 `recoverPrepared`。见[查询、幂等重启与句柄保留测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/test/java/io/agentscope/durable/ExecutionRecoveryTest.java#L104-L164)。
- **取消与完成竞态**中，查到终态就保留它。查询失败时，如果执行器独立支持取消，仍会尝试取消。见[取消测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/test/java/io/agentscope/durable/ExecutionRecoveryTest.java#L59-L103)与[派发前取消](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/test/java/io/agentscope/durable/ExecutionRecoveryTest.java#L166-L172)。
- **结果接收和应用分开**。[直接派发分支](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableRuntime.java#L1366-L1412)用 Thread 和执行 ID 接收终态，非终态更新携带租约。[批量执行器](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableRuntime.java#L1306-L1365)有自己的派发路径。原生工具结果未知时还要看[等待证据测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-adapters/durable-adapter-harness-agentscope/src/test/java/io/agentscope/durable/agentscope/AgentScopeAdapterTest.java#L4979-L5018)，单独使用 Core 则看[第 2 章](02-消息与状态模型.md)的 `ThreadRecovery.reconcileOne`。

回到退款案例。建议把框架执行 ID 与外部系统可查询的业务单号关联，分别记录请求、受理、最终结果。执行器声明的幂等能力必须由真实下游支持。仅靠本地日志无法推断支付机构已经做了什么。

## 11.3 重连、继续、审批和回到历史位置

| 场景 | 入口 | 要检查的条件 |
|---|---|---|
| 断线后补事件 | [`listEvents`、`streamEvents` 或 `subscribeEvents`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableSession.java#L110-L164) | 有游标用 `after(cursor)`。首次建立视图用 `fromSnapshot()`。二者互斥。消费端收到 `reset` 时以快照替换本地视图 |
| 修改还没开始的输入 | [`editQueuedInput / convertQueuedToSteer`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableThread.java#L133-L168) | 校验排队任务与版本，避免把一次输入同时当新任务和当前任务的引导 |
| 主动暂停后恢复 | [`pause / resume`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableTurn.java#L220-L229) | [后端校验](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/TransactionalSessionBackend.java#L4434-L4446)要求状态为 `PAUSED` 且 `expectedRevision` 一致。读到旧版本先重新查询 |
| 用户回答审批或回填工具 | [`answerableInteractions / respond / respondTool`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableTurn.java#L203-L250) | 区分交互 ID、命令请求 ID 和等待信号，审批应答不要另建一个 Turn |
| 查看或还原历史 | [`checkpointHistory / restore / fork / forkSession`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableThread.java#L199-L246) | [候选资格](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/TransactionalSessionBackend.java#L5094-L5117)区分受限、未结清、绑定不兼容和候选。原地恢复携带预期位置，分叉创建新的目标。历史状态变更无法撤销外部副作用 |

[`EventStreamOptions`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/EventStreamOptions.java#L25-L106)默认不订阅实时预览。若显式开启消息、思考或工具分片，预览没有持久游标，慢消费者可能丢掉预览。[流的接收接口](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/SessionEventStream.java#L36-L56)还会为过滤掉的事件推进游标。只在文本更新时记位置会造成重复扫描。对照[连接级预览测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/test/java/io/agentscope/durable/SessionStreamEventTest.java#L53-L103)和[慢消费者测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/test/java/io/agentscope/durable/SessionStreamEventTest.java#L274-L298)。

## 11.4 哪些信息随任务保存

- **业务状态**。用 [`ThreadState<T>`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/ThreadState.java#L22-L65)声明名称、定义版本、类型和初值。[提交时](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/TransactionalSessionBackend.java#L2773-L2797)校验定义版本及修订号。前者变化报 `INCOMPATIBLE`，后者过时报 `CONFLICT`，成功则递增修订号并产生 `x.state.changed`。这与模型看到的消息历史是两份数据。
- **异步子任务**。从 [`getJob / listJobs / commandJob`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableThread.java#L104-L117)跟踪后台作业，再从 [`taskGraph`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableTurn.java#L76-L93)定位关联任务。拿到回执时子任务可以还没开始，见[父任务在新节点被唤醒的测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-adapters/durable-adapter-harness-agentscope/src/test/java/io/agentscope/durable/agentscope/AgentScopeAdapterTest.java#L3642-L3698)。
- **模型用量**。[`DurableUsage`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableUsage.java#L36-L123)分别累计逻辑调用、物理请求和重试。[重试计量测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-adapters/durable-adapter-harness-agentscope/src/test/java/io/agentscope/durable/agentscope/AgentScopeAdapterTest.java#L662-L712)展示一次逻辑调用可能产生多次厂商请求。`knownTokens()` 对未知项按 0 求和，核算时同时检查 `complete`，否则会把缺失统计误作零消耗。

## 11.5 在固定提交上复验

在上游根目录用 JDK 17 执行。`-am` 会带上依赖模块，`failIfNoSpecifiedTests=false` 允许依赖模块没有指定测试，仍需检查目标类的 Surefire 报告。

```bash
mvn -pl agentscope-durable/durable-runtime,agentscope-durable/durable-adapters/durable-adapter-harness-agentscope -am \
  -Dtest=ExecutionRecoveryTest,SessionStreamEventTest,AgentScopeAdapterTest,HarnessExternalToolProcessRecoveryTest \
  -Dsurefire.failIfNoSpecifiedTests=false test
```

先读 `ExecutionRecoveryTest` 的“有句柄但查询缺失”和“无句柄、明确缺失且支持幂等启动”两个用例，再读 `pausedHandsResultIsAppliedByANewRunWithoutStartingTheToolAgain`。前两者定位是否允许重新启动，最后一个验证恢复如何消费已接收结果。真实外部系统的幂等、取消和查询能力需单独验收。
