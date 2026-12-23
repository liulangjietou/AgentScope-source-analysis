# 第 15 章 Durable 调度与执行节点

> 上游 main `bd308edb170cf7c99637ed2597e25a31b4166c48`（2026-12-23，`2.1.0-SNAPSHOT`）。标有“探针”的结果来自本次在 JDK 17 上的实跑，见[基线记录](SOURCE_BASELINE.md)。[第 11 章](11-Durable持久执行与恢复.md)沿一次工具调用解释恢复语义，本章回答部署时的问题：任务由谁唤醒，几个节点怎样分工，失败几次会停，执行节点上线和下线时做什么。

线上有三个运行节点。用户提交了一个 Turn，页面显示“排队中”，十秒后仍没有动静。可能的原因包括：没有节点收到唤醒，租约还被一个已经崩溃的节点占着，正在等重试时间，或者当前没有节点注册了这个 Agent 版本。这几种情况在后端有不同的状态，本章按顺序说明怎样区分。

## 15.1 两个角色与两种唤醒方式

`DurableRuntime`（官方文档称 Brain）推进 Turn，负责模型调用和决策。`WorkerRuntime`（Hands）执行外部工具。两者可以在同一个进程里，也可以分开部署。

```mermaid
flowchart TB
    API["提交 Turn"] --> DB[("会话后端<br/>Turn、租约、事件")]
    DB --> W{"wakeups 是<br/>TurnScheduler？"}
    W -->|"否：本地或 PostgreSQL 通知"| SC["订阅通知 + 定时扫描<br/>默认每 100ms"]
    W -->|"是：RocketMQ"| MQ["TurnDispatch 消息<br/>不启动定时扫描"]
    SC --> RT["DurableRuntime.offer"]
    MQ --> ADV["advance(dispatch)"] --> RT
    RT --> CL["认领租约"]
    CL --> EXE["恢复状态并执行 Agent"]
    EXE --> TOOL["外部工具请求"]
    TOOL --> HD["WorkerRuntime<br/>本地 / SSE / RocketMQ"]
    HD --> DB
    classDef brain fill:#e3efff,stroke:#4077ad,color:#133c66
    classDef hands fill:#fff0d5,stroke:#b17a22,color:#644004
    class RT,ADV,CL,EXE brain
    class HD hands
```

[启动代码](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableRuntime.java#L726-L760)根据后端提供的 `Wakeups` 选择驱动方式：

| | 扫描驱动 | 消息驱动 |
|---|---|---|
| 触发条件 | `Wakeups` 不是 `TurnScheduler` | `Wakeups` 实现了 `TurnScheduler`，仓库内为 RocketMQ |
| 平时怎样发现任务 | 通知提示，加上[定时查询数据库](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableRuntime.java#L955-L967) | 消费 `TurnDispatch` 消息 |
| 通知丢失怎么办 | 下一次扫描会发现 | 发布修复任务补发，见 15.4 |
| 数据库压力 | 每个节点按扫描间隔持续查询 | 主要由消息触发，另有周期修复查询 |

单机或少量节点可以直接用扫描驱动。节点增多、扫描成为负担时再引入 RocketMQ。

## 15.2 同一个 Thread 不会被两个节点同时推进

节点收到唤醒后先在本地排队，再去后端认领租约。

- **本地**：[`offer`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableRuntime.java#L857-L903) 保证每个 Thread 同时只有一次活动调用。普通提示到达时，如果正在运行，就记录“结束后再看一次”。消息驱动时保留代次最新的一条等待派发。
- **跨节点**：[`claimForExecution`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/TransactionalSessionBackend.java#L1918-L2004) 在一个事务里检查并写入租约，每次成功认领都会让 `epoch` 加一。旧节点之后的写入因 `epoch` 不符被拒绝（`FENCED`）。

认领结果直接说明任务为什么没有推进：

| [`ClaimStatus`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/SessionBackend.java#L246-L255) | 含义 | 排查方向 |
|---|---|---|
| `ACQUIRED` | 新获得租约，开始执行 | 正常 |
| `REUSED` | 本节点仍持有有效租约 | 正常，常见于重复通知 |
| `NO_WORK` | 当前没有需要推进的 Turn | 已经完成，或提交未成功 |
| `LEASE_HELD` | 其他节点持有未过期的租约 | 该节点可能刚崩溃，最多等一个租约时长（默认 30 秒） |
| `NOT_DUE` | 还没到重试时间 | 查看 `recovery.retryAt` |
| `WAITING` | 等待审批、暂停或外部结果 | 查看交互、暂停状态和工具执行记录 |
| `STALE_DISPATCH` | 消息对应的派发已经过期 | 正常，新派发会接手 |

开头的例子还有一种情况不在表里。消息驱动时，如果节点没有注册 Turn 绑定的 Agent 定义版本，[`advance`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableRuntime.java#L792-L806) 会返回 `false`，让消息重新投递给其他节点。滚动发布时，旧版本的 Turn 仍需要能处理旧版本的节点，或者注册可以处理多个版本的解析器。

## 15.3 拿到租约之后做什么，失败几次会停

```mermaid
flowchart TB
    C["认领成功"] --> HB["后台续租<br/>间隔 max(25ms, 租约/3)"]
    HB --> F["读取恢复帧"]
    F --> P{"正在暂停？"}
    P -->|是| REL["释放租约"]
    P -->|否| T["处理未完成的外部工具"]
    T --> CX{"已请求取消？"}
    CX -->|是| ST["工具全部结束后<br/>标记 CANCELLED"]
    CX -->|否| RS{"恢复已停止？"}
    RS -->|是| FA["工具全部结束后<br/>标记 FAILED"]
    RS -->|否| WT{"仍在等待条件？"}
    WT -->|是| REL
    WT -->|否| EX["harness.execute"]
    EX -->|成功| REL
    EX -->|异常| RF["recordFailure"]
    RF --> RT{"可重试且<br/>次数未超限？"}
    RT -->|是| BK["WAITING<br/>1s、2s、4s…最多 30s"]
    RT -->|否| FA
    classDef bad fill:#fde4e1,stroke:#b3463a,color:#6b1f17
    class FA bad
```

流程见[处理主体](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableRuntime.java#L1083-L1182)和[异常处理](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableRuntime.java#L1183-L1242)。几个影响线上行为的细节：

1. **消息在拿到租约时就确认了**。[认领成功后立即完成派发回调](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableRuntime.java#L1085-L1096)，RocketMQ 随即收到确认。之后节点崩溃，恢复依靠数据库里的租约到期，不依靠消息重投。
2. **续租失败会中断执行**。[心跳](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableRuntime.java#L1101-L1117)发现租约丢失或收到取消请求时，中断正在运行的线程。外部请求可能已经发出，结果由工具恢复流程确认。
3. **失败次数在整个 Turn 内累计**。[默认策略](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableTypes.java#L146-L166)允许 3 次重试，延迟从 1 秒起翻倍，上限 30 秒。[失败记录](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/TransactionalSessionBackend.java#L2122-L2194)每次在原计数上加一，中间完成了步骤也不会清零。探针让适配器每次先提交一个已完成的步骤，再抛出 `UNAVAILABLE`：执行 4 次后，`failures=4`，Turn 变为 `FAILED`。因此，一个运行数小时的 Turn 即使一直有进展，累计遇到 4 次短暂网络错误也会停止。长任务应通过 [`DurableSettings.recoveryPolicy`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableSettings.java#L63-L75) 放宽次数。
4. **崩溃次数单独计算**。节点连续丢失租约且没有完成任何步骤时，[累计超过重试上限就停止恢复](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/TransactionalSessionBackend.java#L1959-L1984)，错误信息为 `Repeated ownership loss without completed execution progress`。只要有步骤完成，这个计数会清零。反复出现时，应先检查节点是否因内存不足被杀。

### 哪些异常会重试

| 异常 | 默认处理 |
|---|---|
| `DurableException` 且代码为 `UNAVAILABLE` 或 `CONFLICT` | 重试 |
| `IOException`、`UncheckedIOException`、`TimeoutException` | 重试 |
| `DurableException` 且代码为 `INCOMPATIBLE` | 不记录失败，等待兼容的节点 |
| `FENCED` | 直接退出，由新持有者处理 |
| 其他异常，包括大多数业务 `RuntimeException` | 不重试，Turn 进入失败收尾 |

[判断逻辑](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableRuntime.java#L1283-L1294)会沿异常原因链查找。模型 SDK 抛出的自定义异常如果没有包装 `IOException`，默认不会重试。需要重试时，在 Builder 中提供自己的 `retryableFailure`。

### 限制单个 Turn 的用量

`maxModelCallsPerTurn` 和 `maxTokensPerTurn` 可以限制一个 Turn 的模型调用次数和 token 数，但要求适配器[支持模型计量](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableRuntime.java#L1175-L1178)，否则直接报错。[剩余额度](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableSettings.java#L52-L61)按已知 token 计算，厂商没有返回用量的调用不计入，因此 token 限额是近似的。需要硬性上限时同时设置调用次数。

## 15.4 RocketMQ 驱动：消息丢了怎么办

数据库提交和消息发送不在同一个事务中，任何一步之间都可能崩溃。RocketMQ 调度用“预约、发送、确认、修复”处理。

```mermaid
sequenceDiagram
    participant S as 提交方
    participant DB as 会话后端
    participant P as 发布队列
    participant MQ as RocketMQ
    participant R as 运行节点
    S->>DB: 提交 Turn，预约派发<br/>有效期 5 秒
    S->>P: 入队 TurnDispatch
    P->>MQ: 发送到 turn-ready
    P->>DB: confirmDispatch
    MQ->>R: 投递
    R->>DB: 认领租约
    alt 已接手或任务已过期
        R-->>MQ: 确认
    else 暂时无法处理
        R-->>MQ: 抛出 UNAVAILABLE，等待重投
    end
    loop 每 2 秒
        DB->>P: 找出预约过期且未确认的派发
        P->>MQ: 补发
    end
```

- **派发带有代次**。`TurnDispatch` 包含 Thread、Turn 和代次，消息键就是派发标识，[消费者会核对](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-extensions/agentscope-extensions-durable-rocketmq/src/main/java/io/agentscope/extensions/durable/rocketmq/RocketMqTurnScheduler.java#L607-L623)。补发造成的重复消息会在认领时被识别为 `STALE_DISPATCH` 或 `REUSED`。
- **修复扫描负责补发**。[修复任务](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-extensions/agentscope-extensions-durable-rocketmq/src/main/java/io/agentscope/extensions/durable/rocketmq/RocketMqTurnScheduler.java#L760-L785)同时处理未送达的子线程结果和未确认的派发。[测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-extensions/agentscope-extensions-durable-rocketmq/src/test/java/io/agentscope/extensions/durable/rocketmq/RocketMqTurnSchedulerTest.java#L1287-L1320)确认到期重试由定时器发出，不依赖修复扫描。
- **取消信号直接发给持有者**。取消请求按租约持有者的标识发到单独的主题，节点[核对目标](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-extensions/agentscope-extensions-durable-rocketmq/src/main/java/io/agentscope/extensions/durable/rocketmq/RocketMqTurnScheduler.java#L596-L606)后立即中断。信号丢失时，下一次心跳仍会读到取消状态。

### 需要提前创建的主题

[`RocketMqTopology`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-extensions/agentscope-extensions-durable-rocketmq/src/main/java/io/agentscope/extensions/durable/rocketmq/RocketMqTopology.java#L88-L110) 固定了命名规则，默认命名空间为 `durable`：

| 用途 | 主题 | 消费组 | 类型 |
|---|---|---|---|
| 唤醒 Turn | `durable-turn-ready` | `durable-turn-ready-runner` | NORMAL |
| 观察者提示、子线程结果 | `durable-turn-signal` | `durable-turn-signal` | LITE |
| 定向给持有者的控制信号 | `durable-turn-owner` | `durable-turn-owner` | LITE |
| 下发工具执行 | `durable-<执行器>-commands` | `durable-<执行器>-worker` | LITE |
| 取消工具 | `durable-<执行器>-controls` | `durable-<执行器>-worker-controls` | LITE |
| 执行结果 | `durable-<执行器>-updates` | `durable-<执行器>-brain` | LITE |

类型和消费组见官方的 [Topic 与消费组](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/docs/dev/zh/docs/durable/deployment/sse-and-mq.md#L127-L159)说明，Broker 需要支持 LiteTopic。上线前应在测试环境完整跑通一次提交和取消。

| [调度参数](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-extensions/agentscope-extensions-durable-rocketmq/src/main/java/io/agentscope/extensions/durable/rocketmq/RocketMqTurnScheduler.java#L244-L282) | 默认值 | 作用 |
|---|---|---|
| `publicationRepairInterval` | 2 秒 | 修复扫描间隔 |
| `republishAfter` | 5 秒 | 预约有效期，过期后允许补发 |
| `dispatchCacheSize` | 64 | 消费端派发容量 |
| `signalCacheSize` | 64 | 信号缓存，1～1024 |
| `receiveWait` | 1 秒 | 长轮询等待，最小 1 毫秒 |

## 15.5 执行节点怎样处理一个工具请求

`WorkerRuntime` 有启动和恢复两条线程池，恢复旧任务不会被大量新任务堵住。

```mermaid
stateDiagram-v2
    [*] --> READY: 准入，写入执行记录
    READY --> DENIED: authorizeStart 拒绝
    READY --> CANCELLED: 启动前已请求取消
    READY --> OBSERVING: begin 写入派发标记<br/>调用执行器启动
    OBSERVING --> OBSERVING: 仍在运行，稍后查询
    OBSERVING --> SUCCEEDED: 得到成功结果
    OBSERVING --> FAILED: 得到失败结果
    OBSERVING --> DEFERRED: 结果 UNKNOWN，退避
    DEFERRED --> OBSERVING: 到达重试时间
    DEFERRED --> PARKED: 累计 8 次 UNKNOWN
    PARKED --> SUCCEEDED: 人工对账
    PARKED --> FAILED: 人工对账
    SUCCEEDED --> [*]
    FAILED --> [*]
    DENIED --> [*]
    CANCELLED --> [*]
```

图中 `OBSERVING` 和 `PARKED` 是为说明流程起的名称。统计接口使用 `READY / LEASED / AWAITING_PROVIDER / DEFERRED / SETTLED`，见[阶段判断](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-worker/src/main/java/io/agentscope/durable/worker/TransactionalExecutionStore.java#L817-L835)。

1. [认领并续租](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-worker/src/main/java/io/agentscope/durable/worker/WorkerRuntime.java#L504-L525)。续租间隔按观察租约（租约与 6 秒取较小值）的三分之一计算。
2. [检查授权](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-worker/src/main/java/io/agentscope/durable/worker/WorkerRuntime.java#L526-L533)。只对从未派发过的任务执行，拒绝后写入 `DENIED`。已经派发的任务恢复时不再询问，避免丢失结果。
3. [写入派发标记](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-worker/src/main/java/io/agentscope/durable/worker/TransactionalExecutionStore.java#L933-L943)，再调用执行器。恢复时怎样判断能否再次启动，见[第 11 章](11-Durable持久执行与恢复.md)的 11.2 节。
4. [仍在运行的任务会离开线程](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-worker/src/main/java/io/agentscope/durable/worker/WorkerRuntime.java#L409-L438)，按轮询间隔重新查询，不会一直占用启动名额。
5. 结果与发件箱事件在同一事务中写入，再由发布线程通知 Brain。

### 连续 UNKNOWN 之后需要人工处理

`UNKNOWN` 表示外部操作可能已经发生。[每次收到 UNKNOWN 都会计数](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-worker/src/main/java/io/agentscope/durable/worker/TransactionalExecutionStore.java#L970-L1014)，按 `pollInterval` 的 1 倍、2 倍、4 倍递增间隔重试，默认累计 [8 次](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-worker/src/main/java/io/agentscope/durable/worker/TransactionalExecutionStore.java#L140)后停止自动恢复，并把错误改为 `external reconciliation required`。收到明确的运行状态会让计数清零。

**默认配置只能容忍十几秒的外部故障。** `pollInterval` 为 100 毫秒时，7 次等待合计约 12.7 秒。探针让执行器始终返回 `UNKNOWN`，7 次查询分别发生在约 0.2、0.4、0.9、1.7、3.3、6.7 和 13.1 秒，随后停止自动恢复，启动只发生过一次。外部系统可能中断几分钟时，应在创建 [`TransactionalExecutionStore`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-worker/src/main/java/io/agentscope/durable/worker/TransactionalExecutionStore.java#L151-L153) 时提高 `unknownLimit`。上限在任务准入时写入记录，之后修改配置不影响已有任务。

停止后，后台扫描不再处理这条记录。运维人员向外部系统核实结果后，用执行请求显式认领，再调用 [`reconcile`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-worker/src/main/java/io/agentscope/durable/worker/TransactionalExecutionStore.java#L1050-L1089) 写入结论。对账只接受已经派发且结果为 `UNKNOWN` 的记录，相同的对账请求标识可以安全重发，换内容会报冲突。请求取消也会重新触发一轮查询。[计数跨节点保留](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-worker/src/test/java/io/agentscope/durable/worker/WorkerRuntimeTest.java#L660-L687)和[只有显式操作才能重新打开](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-worker/src/test/java/io/agentscope/durable/worker/WorkerRuntimeTest.java#L689-L714)两个测试本次已实跑通过。

监控上，`UNKNOWN` 数量和停放的执行应当告警。它们不会自行恢复，对应的 Turn 会一直等待。

### 容量设置

| [参数](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-worker/src/main/java/io/agentscope/durable/worker/WorkerRuntime.java#L733-L738) | 默认值 | 说明 |
|---|---|---|
| `parallelism` | 4 | 启动线程数，0 表示不限 |
| `recoveryParallelism` | 2 | 恢复和查询线程数，0 表示不限 |
| 每条通道的等待队列 | [256](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-worker/src/main/java/io/agentscope/durable/worker/WorkerRuntime.java#L108) | 超出后等下一次扫描 |
| `leaseDuration` | 30 秒 | 执行租约 |
| `pollInterval` | 100 毫秒 | 查询外部状态的间隔 |
| `retryMaximum` | 30 秒 | `UNKNOWN` 退避上限 |

外部系统按查询次数计费或限流时，应提高 `pollInterval`。按默认值计算，每个运行中的任务每秒最多查询约 10 次。这个参数同时是 `UNKNOWN` 退避的起点，提高后可容忍的故障时间也会变长。

## 15.6 三种执行节点怎样选

| | `LocalWorkerExecutor` | `SseHandsWorker` | `RocketMqWorker` |
|---|---|---|---|
| 部署位置 | 与 Brain 同进程 | 可在内网，只需能访问 Brain | 能访问 RocketMQ |
| 连接方向 | 进程内 | [Worker 主动建立出站连接](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-worker/src/main/java/io/agentscope/durable/worker/SseHandsWorker.java#L152-L192) | Worker 连接消息集群 |
| 收到命令后 | 写入本地执行记录 | [先落库，再 POST 回执](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-worker/src/main/java/io/agentscope/durable/worker/SseHandsWorker.java#L205-L223) | [先批量落库，再确认消息](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-extensions/agentscope-extensions-durable-rocketmq/src/main/java/io/agentscope/extensions/durable/rocketmq/RocketMqWorker.java#L221-L271) |
| 结果返回 | 直接查询 | [按序 POST 事件](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-worker/src/main/java/io/agentscope/durable/worker/SseHandsWorker.java#L230-L259) | 发送到 `updates` 主题 |
| 断线恢复 | 不涉及 | 空闲 30 秒断开重连，退避最多 5 秒 | 消息重投，加上 2 秒发布修复 |
| 默认并行 / 恢复 | 4 / 2 | [16 / 8](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-worker/src/main/java/io/agentscope/durable/worker/SseHandsWorker.java#L380-L382) | [4 / 2](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-extensions/agentscope-extensions-durable-rocketmq/src/main/java/io/agentscope/extensions/durable/rocketmq/RocketMqWorker.java#L487-L501) |
| 授权 | 可选 | 可选 | [`authorize` 必填](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-extensions/agentscope-extensions-durable-rocketmq/src/main/java/io/agentscope/extensions/durable/rocketmq/RocketMqWorker.java#L330-L334) |

执行节点在客户内网、不能开放入站端口时，优先选择 SSE。已经有 RocketMQ 且工具请求量大时，选择 RocketMQ。

- SSE 的服务地址[必须以 `/` 结尾](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-worker/src/main/java/io/agentscope/durable/worker/SseHandsWorker.java#L384-L402)，不能带查询参数、片段或用户名密码。
- 命令可能重复送达。相同的执行 ID 和内容返回原记录，[内容不同则报冲突](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-worker/src/main/java/io/agentscope/durable/worker/TransactionalExecutionStore.java#L396-L410)。
- 实时输出预览只供界面显示，队列满时会丢弃，不能作为结果依据。

### 一次请求执行多个工具

[`BatchExecutor`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-worker/src/main/java/io/agentscope/durable/worker/BatchExecutor.java#L47-L63) 把多个调用合并成一次执行。默认按顺序逐个执行，可以改为并行，上限 128。子执行器必须支持幂等启动和按 ID 查询，否则构造时就会报错。

[汇总规则](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-worker/src/main/java/io/agentscope/durable/worker/BatchExecutor.java#L184-L254)如下：有任意子任务未知，整体为 `UNKNOWN`；全部结束后只要有一个不成功，整体为 `FAILED`；全部成功才是 `SUCCEEDED`。整体失败时，结果中仍有每个子任务的状态，不要把 `FAILED` 理解为所有子任务都没有执行。

## 15.7 滚动发布怎样下线节点

先停止接收新任务，再等待正在处理的任务交接完，最后关闭。

| 步骤 | `DurableRuntime` | `SseHandsWorker` | `RocketMqWorker` |
|---|---|---|---|
| 1. 停止接收 | [`drain`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableRuntime.java#L937-L953) 停止接收并停止消费派发 | [`drain`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-worker/src/main/java/io/agentscope/durable/worker/SseHandsWorker.java#L303-L326) 断开命令流 | [`drain`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-extensions/agentscope-extensions-durable-rocketmq/src/main/java/io/agentscope/extensions/durable/rocketmq/RocketMqWorker.java#L423-L436) 停止消费 |
| 2. 等待 | 活动调用结束 | 准入和任务交接完成 | 准入、任务交接完成 |
| 3. 清空发件箱 | 不涉及 | 等待事件全部送达 | 等待事件全部发送 |
| 4. 关闭 | `close` | `close` | `close` |

`drain(timeout)` 返回 `false` 表示没有在时限内完成。此时仍可以关闭节点，未完成的任务会在租约到期后由其他节点接手。代价是接手前要等一个租约时长，外部操作可能需要再次查询。

`DurableRuntime.close` 会[中断活动调用，最多等待 5 秒](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableRuntime.java#L1444-L1503)。直接关闭而不先排空，会把正常发布变成一次故障恢复。容器平台的宽限期要大于 `drain` 时限加上关闭时间。

## 15.8 按现象排查

| 现象 | 先看什么 | 常见原因 |
|---|---|---|
| Turn 一直排队 | 认领状态、节点注册的 Agent 版本 | 没有兼容的节点，或唤醒未配置 |
| 每次恢复都延迟约 30 秒 | 是否先调用 `drain` | 节点直接退出，租约要等到期 |
| Turn 进入 `WAITING` 且有 `retryAt` | `recovery` 中的次数和错误 | 临时失败，正在退避 |
| 第 4 次失败后停止 | 整个 Turn 的失败记录 | 次数按 Turn 累计，长任务需要放宽 |
| 错误为 `Repeated ownership loss…` | 节点重启与内存 | 每次执行到同一位置就崩溃 |
| 外部系统恢复后，工具仍是 `UNKNOWN` | 错误是否含 `external reconciliation required` | 默认约 13 秒后已停止自动恢复，需要对账 |
| 工具已完成，Turn 没有继续 | Worker 的发件箱积压 | 事件发布失败或 `updates` 主题不可用 |

执行节点可以调用 [`statistics(limit)`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-worker/src/main/java/io/agentscope/durable/worker/TransactionalExecutionStore.java#L763-L807) 查看各阶段数量、未发布事件和最长等待时间，适合接入监控。

## 15.9 在固定提交上复验

```bash
mvn -pl agentscope-durable/durable-runtime,agentscope-durable/durable-worker,agentscope-extensions/agentscope-extensions-durable-rocketmq -am \
  -Dtest=DurableRuntimeTest,ExecutionRecoveryTest,WorkerRuntimeTest,BatchExecutorTest,RocketMqTurnSchedulerTest,RocketMqWakeupsTest \
  -Dsurefire.failIfNoSpecifiedTests=false test
```

本次这六个测试类共 71 个用例全部通过。`RocketMqTurnSchedulerTest` 使用模拟客户端，不需要真实集群，因此没有覆盖网络分区、主题配置错误和真实消息堆积。`RocketMqExecutionTest`、`RocketMqLoopTest` 以及需要 Docker 的回归脚本本次未运行。生产验收时，应额外做三件事：在工具执行期间强制结束节点，在提交后立即断开消息集群，以及让外部系统返回不确定结果，再对照 15.8 检查状态。

官方文档中的[调度设计](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/docs/dev/zh/docs/durable/internals/turn-scheduling.md#L1-L80)、[提交与租约](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/docs/dev/zh/docs/durable/internals/commits-and-leases.md#L1-L77)和 [SSE 与 MQ 部署](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/docs/dev/zh/docs/durable/deployment/sse-and-mq.md#L1-L256)可以作为补充阅读。

← [第 14 章](14-Harness关键流程.md) | [返回目录](README.md)
