# 第 14 章 Harness 关键流程

> 上游 main `bd308edb170cf7c99637ed2597e25a31b4166c48`（2026-12-23，`2.1.0-SNAPSHOT`）。[第 7 章](07-Harness工程化外壳.md)讲 Harness 怎样装配、怎样管理上下文窗口和沙箱，本章沿六条运行流程看具体决策。标有“探针”的结果来自本次在 JDK 17 上的实跑，见[基线记录](SOURCE_BASELINE.md)。

把一个 `HarnessAgent` 接到企业 IM 上，Alice 和 Bob 分别私聊机器人。如果没有改过默认配置，他们会进入**同一个会话**。先从这个问题开始。

| 你遇到的问题 | 小节 |
|---|---|
| 不同用户的聊天串到了一起，或者回复发给了别人 | 14.1、14.2 |
| 计划还没批准，Agent 就开始改文件 | 14.3 |
| 对话结束了，`MEMORY.md` 却没更新 | 14.4 |
| 技能放进了仓库，模型却看不到 | 14.5 |
| Agent 自己写的技能怎样上线，谁来审 | 14.6 |
| 团队任务一直停在 pending | 14.7 |
| 工具跑得太久，或者反复失败 | 14.8 |

## 14.1 一条渠道消息进入哪个会话

`ChannelRouter` 做两件独立的事：选 Agent，以及决定会话范围。

```mermaid
flowchart TB
    MSG["InboundMessage<br/>渠道、对端、发送者、群组"] --> P{"指定了<br/>preferredAgentId？"}
    P -->|是| AG["目标 Agent"]
    P -->|否| BD{"按优先级匹配绑定<br/>peer → parentPeer → guild+roles<br/>→ guild → team → account → channel"}
    BD -->|命中| AG
    BD -->|未命中| DF["渠道默认 Agent<br/>再到全局默认"] --> AG
    AG --> SC{"消息来自？"}
    SC -->|私聊| DM["按 DmScope 生成 MsgContext"]
    SC -->|群聊| RM["group + room"]
    SC -->|话题| TH["group + room + thread"]
    DM & RM & TH --> KEY["canonicalKey()<br/>渠道|g:|r:|t:|ts:|x:agentId"]
    KEY --> SID["sessionId = gw- + SHA-256 前 6 字节"]
```

[路由入口](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/gateway/channel/ChannelRouter.java#L82-L118)即使消息已经指定了 Agent，仍会使用命中绑定的 `sessionScope`。绑定的七个层级按[固定顺序](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/gateway/channel/ChannelRouter.java#L124-L152)匹配，同一层内取配置中的第一条。

### 私聊默认共用一个会话

[`canonicalKey()`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/gateway/MsgContext.java#L77-L103) 不包含 `userId`。私聊时，对端标识是否进入这个键由 [`DmScope`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/gateway/channel/ChannelRouter.java#L198-L211) 决定。探针用同一渠道的 Alice 和 Bob 测了四种取值：

| `DmScope` | Alice 的键 | Bob 的键 | 是否同一会话 |
|---|---|---|---|
| `MAIN`（[默认](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/gateway/channel/DmScope.java#L38-L40)） | `feishu\|x:agentId=main` | `feishu\|x:agentId=main` | **是**，均为 `gw-de428f5b500a` |
| `PER_PEER` | `feishu\|r:alice\|…` | `feishu\|r:bob\|…` | 否 |
| `PER_CHANNEL_PEER` | 与 `PER_PEER` 完全相同 | 与 `PER_PEER` 完全相同 | 否 |
| `PER_ACCOUNT_CHANNEL_PEER` | `feishu\|g:acct1\|r:alice\|…` | `feishu\|g:acct1\|r:bob\|…` | 否 |

`MAIN` 适合只服务一个人的个人助理。面向多个用户时，至少选择 `PER_PEER`。同一渠道接入多个机器人账号时，用 `PER_ACCOUNT_CHANNEL_PEER`。

> `PER_PEER` 和 `PER_CHANNEL_PEER` 目前生成相同的键，因为两者都带渠道名。需要跨渠道合并同一个人的会话时，这两个选项都做不到，应由应用传入统一的会话标识。

## 14.2 网关怎样排队、带身份、送回复

```mermaid
sequenceDiagram
    participant C as 渠道适配器
    participant G as HarnessGateway
    participant T as SessionTurnGate
    participant A as HarnessAgent
    C->>G: run(MsgContext, messages, replyTo)
    G->>G: gateKey → sessionId
    G->>G: 保存 sessionId 的回复地址
    G->>G: 合并 RuntimeContext
    G->>T: acquire(gateKey)
    alt 获得执行权
        T-->>G: TurnLease
        G->>A: call(messages, runtimeContext)
        A-->>G: Msg
        G->>T: close()
        G-->>C: 回复
    else 抛出 TurnBusyException
        T-->>G: 忙
        G-->>C: 空结果，只有 debug 日志
    end
```

- **身份由网关决定**。[合并顺序](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/gateway/HarnessGateway.java#L294-L331)是调用方上下文、解析器返回值、网关字段。解析器返回非空时整体替换调用方上下文，`sessionId`、`msgContext` 和非空的 `userId` 最后由网关写入。
- **回复地址跟着会话走**。每次调用都会[更新会话的回复地址](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/gateway/HarnessGateway.java#L222-L226)。在 `MAIN` 下，Alice 发起的后台任务完成时，如果 Bob 刚发过消息，这条唤醒结果会沿 Bob 的地址发出（源码推断，未做端到端验证）。
- **默认串行方式是阻塞等待**。[`LocalSessionTurnGate`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/gateway/LocalSessionTurnGate.java#L30-L55) 为每个键准备一个公平信号量，等待发生在 `boundedElastic` 线程上。自定义实现可以抛出 `TurnBusyException`，但调用方只会得到[空结果](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/gateway/HarnessGateway.java#L817-L837)，需要自己提示用户“正在处理”。

### 多副本部署时，两种入口的装配不同

| 能力 | `HarnessAgent` 内置网关 | `GatewayBootstrap` |
|---|---|---|
| 子 Agent 登记表使用分布式存储 | [是](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L823-L826) | [是](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/gateway/GatewayBootstrap.java#L347-L353) |
| 会话键与回复地址写入 `BaseStore` | [是](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L827) | 构建过程未调用 `setBaseStore` |
| 使用 `DistributedStore.sessionTurnGate()` | [非空时使用](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L828-L832) | 构建过程未调用 `setSessionTurnGate` |

仓库中 `SessionTurnGate` 只有单进程实现。用 `GatewayBootstrap` 部署多个副本时，需要自行取出 `gateway()`，调用 [`setBaseStore`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/gateway/HarnessGateway.java#L462-L476) 和 `setSessionTurnGate`，或在上游用会话粘滞保证同一会话只到一个副本。

## 14.3 计划模式：批准之前只能调查

```mermaid
stateDiagram-v2
    [*] --> BUILD
    BUILD --> PLAN: plan_enter 或 enterPlanMode()
    PLAN --> PLAN: plan_write 保存计划
    PLAN --> ASKING: 模型调用 plan_exit
    ASKING --> BUILD: 用户批准
    ASKING --> PLAN: 用户拒绝，继续修改
    BUILD --> [*]
```

计划模式不修改工具列表，而是在[行动阶段拦截](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/middleware/PlanModeMiddleware.java#L204-L269)。每个调用按下面的条件判断：

| 工具 | 结果 |
|---|---|
| `plan_enter`、`plan_write`、`plan_exit`、`todo_write` | 放行 |
| `agent_spawn`、`agent_send`、`agent_list`、`task_output`、`task_list` | 放行，见下文 |
| 声明为只读的工具，以及 Builder 额外允许的工具 | 放行 |
| 其他工具 | 写入 `DENIED` 结果，提示模型先完成计划 |

- **模式提示每次模型调用都会刷新**。中间件同时激活[系统提示词和模型调用两个扩展点](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/middleware/PlanModeMiddleware.java#L148-L180)，同一轮中途进入计划模式，下一次请求就会带上约束。
- **子 Agent 会继承计划模式**。放行 `agent_spawn` 不等于让子 Agent 随意写文件，复用已有子会话前会[重新应用父会话的模式](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/tool/AgentSpawnToolPlanModeTest.java#L51-L93)。
- **计划文件默认是 `plans/PLAN.md`**，由 [`PlanModeManager`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/workspace/plan/PlanModeManager.java#L42-L58) 写入工作区。批准后，系统提示词会提醒模型计划文件的位置。
- **是否只读取决于工具自己的声明**。自定义工具忘记声明 `readOnly = true` 会被拦下，错误地声明为只读则会绕过计划模式。

`plan_exit` 的确认依赖权限引擎的普通 ASK。[第 13 章](13-Core权限决策与优雅停机.md)的探针显示，`BYPASS` 模式下它会自动通过，`DONT_ASK` 模式下会被拒绝。需要人工批准计划时，不要与这两种模式同时使用。

## 14.4 记忆什么时候写入，为什么有时没更新

一次对话结束后，有两个后台任务处理长期记忆。

```mermaid
flowchart TB
    END["一次调用的事件流正常完成"] --> F{"FlushTrigger"}
    F -->|"ALWAYS（默认）"| EX["模型提炼要点"]
    F -->|"THROTTLED 且未到间隔<br/>或 NEVER"| SK["跳过"]
    EX --> CK{"结果可用？"}
    CK -->|"空、NO_REPLY、<br/>截断或含工具调用"| DROP["不写入"]
    CK -->|可用| DAY["追加 memory/YYYY-MM-DD.md"]
    END --> M{"距上次整理<br/>超过 30 分钟？"}
    M -->|否| SK2["跳过"]
    M -->|是| ARC["90 天前的日记<br/>移到 memory/archive/"]
    ARC --> CON["模型合并新日记与 MEMORY.md"]
    CON --> OK{"完整、非空、不超长<br/>且读回一致？"}
    OK -->|是| WM["更新 MEMORY.md<br/>推进水位"]
    OK -->|否| KEEP["保留旧内容和水位<br/>下次重试"]
    classDef good fill:#dff6ee,stroke:#29866a,color:#114b3b
    classDef skip fill:#eeeeee,stroke:#777777,color:#333333
    class DAY,WM good
    class SK,SK2,DROP,KEEP skip
```

- **写入在调用返回之后**。[提炼任务](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/middleware/MemoryFlushMiddleware.java#L171-L187)在流完成时才排队，调用方拿到回复时，日记通常还没写完。测试或进程退出前要等待后台任务结束。只有事件流正常完成才会触发，抛错和取消都不触发。
- **后台任务会合并**。同一隔离范围的提炼串行执行，[排队期间每个会话只保留最新一次](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/middleware/MemoryFlushMiddleware.java#L216-L242)。连续快速对话时，任务次数会少于对话次数，但最后一次能看到完整上下文。
- **整理失败不会破坏旧记忆**。[整理流程](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/memory/MemoryConsolidator.java#L246-L309)遇到截断、工具调用、空输出、超长或读回不一致时，保留旧文件并且不推进水位。日志中会有对应的说明。
- **默认值**在 [`MemoryConfig`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/memory/MemoryConfig.java#L54-L61)：整理目标 4000 token，最小间隔 30 分钟，日记保留 90 天。

所以“对话结束了，`MEMORY.md` 没更新”通常是正常现象：先看 `memory/` 下当天的日记有没有内容，再看距离上次整理是否已满 30 分钟，最后查整理日志。

## 14.5 技能放进仓库后，怎样出现在模型面前

[`HarnessSkillMiddleware`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/middleware/HarnessSkillMiddleware.java#L308-L366) 在组装系统提示词时，为本次调用重新计算技能目录：

```mermaid
flowchart TB
    R["依次读取各仓库<br/>同名时后面的覆盖前面的"] --> V["SkillVisibilityFilter<br/>环境、灰度、白名单"]
    V --> S["SkillFilter<br/>Builder 设置叠加本次请求"]
    S --> C["CapabilitySurface<br/>服务端授权"]
    C --> ST["市场技能落盘<br/>.skills-cache/范围/来源/技能"]
    ST --> CAT["写入本次请求的 SkillCatalog"]
    CAT --> PR["系统上下文只放名称和描述"]
    PR --> LD["模型调用 load_skill_through_path<br/>按需读取 SKILL.md 和资源"]
    LD --> CK{"再次检查授权"}
    CK -->|通过| TXT["返回内容"]
    CK -->|未授权| NF["Skill not found"]
```

排查“模型看不到技能”时，按图从上到下检查。其中三处失败时的行为不一样：

| 环节 | 出错时 | 影响 |
|---|---|---|
| 某个仓库加载失败 | [记录警告并跳过](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/middleware/HarnessSkillMiddleware.java#L455-L482) | 该仓库的技能全部消失，其他仓库正常 |
| 可见性过滤器抛异常或返回 `null` | [当作不过滤](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/middleware/HarnessSkillMiddleware.java#L484-L516) | **所有技能都可见**，灰度限制失效 |
| 未授权的技能 | [读取时再次拒绝](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/skill/runtime/SkillLoadTool.java#L227-L228) | 模型得到“找不到技能”，不会得知它存在 |

因此，可见性过滤器用于灰度和分环境展示，不能当作权限边界。需要限制谁能使用某个技能，应使用 [`CapabilitySurface`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/middleware/HarnessSkillMiddleware.java#L427-L433)。

市场技能落盘时，[`MarketplaceStager`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/skill/runtime/MarketplaceStager.java#L137-L188) 按内容哈希只写变化的文件，删除多余文件，并为脚本[补上执行权限](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/skill/runtime/MarketplaceStager.java#L396-L447)。目录按用户或会话分开，不同来源的同名技能也分开存放。不再使用的目录在 [30 分钟宽限期](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/skill/runtime/MarketplaceStager.java#L92)后清理。

## 14.6 Agent 自己写的技能怎样上线

启用 `enableSkillManageTool` 后，Agent 可以创建和修改技能。默认先进草稿目录，人工晋升后才进入主目录。[装配代码](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L3449-L3524)显示，技能整理功能依赖这个开关。

```mermaid
flowchart TB
    CR["skill_manage create<br/>或 propose_skill"] --> W["写入 skills/_drafts/"]
    W --> S1{"安全扫描"}
    S1 -->|危险| RB["回滚"]
    S1 -->|通过| DR["草稿"]
    DR --> PM["promoteSkill()"]
    PM --> S2{"再次扫描"}
    S2 -->|危险| REJ["REJECTED"]
    S2 -->|通过| GATE{"SkillPromotionGate"}
    GATE -->|Defer| DEF["DEFERRED<br/>留在草稿"]
    GATE -->|Reject| REJ
    GATE -->|Approve| MAIN["移到 skills/<br/>记录环境与审计日志"]
    MAIN --> CU["SkillCurator<br/>30 天未用标记 stale<br/>90 天未用归档"]
```

### 不配置审批门时，晋升总是被推迟

没有调用 `enableSkillPromotionGate` 时，使用的是 [`RejectAllGate`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L3497-L3506)。它返回的不是拒绝，而是[推迟 24 小时](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/skill/curator/RejectAllGate.java#L42-L48)，提示信息写着“需要显式调用 `promoteSkill`”。但 [`HarnessAgent.promoteSkill`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L377-L386) 走的也是同一个门，所以显式调用仍会得到 `DEFERRED`，与[上游测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/skill/curator/SkillPromoterTest.java#L73-L95)一致。要让技能上线，必须配置能返回 `Approve` 的审批门。`NotifyAndWaitGate` 只写审批请求和发送通知，也始终返回推迟。

### 审批人能看到什么

探针用真实的草稿仓库执行晋升，在审批门中打印收到的内容，得到两个需要留意的结果：

| 草稿内容 | 扫描结论 | 审批门收到的脚本预览 | 结果 |
|---|---|---|---|
| `scripts/ok.sh`，内容无害 | SAFE | **空** | 审批通过 |
| `scripts/a.sh`，下载并执行远程脚本 | DANGEROUS | 未到审批门 | REJECTED |
| `scripts/deep/a.sh`、`scripts/.hidden.sh`、`assets/a.sh`，内容同上 | DANGEROUS | 未到审批门 | REJECTED |
| `extra/a.sh`，内容同上 | **SAFE** | **空** | **随技能晋升到主目录** |

1. **扫描只覆盖四个目录**。[资源加载](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/skill/curator/SkillPromoter.java#L237-L268)只读取 `scripts`、`references`、`templates`、`assets`。`skill_manage` 工具只允许写这四个目录，但通过 Shell、文件工具或人工放入其他目录的文件不会被扫描，也不会出现在报告中。
2. **审批候选中看不到脚本**。[候选信息](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/skill/curator/SkillPromoter.java#L182-L208)取自草稿对象自带的资源，而工作区仓库加载草稿时没有填充这部分，因此 `supportFilePaths` 和 `scriptFiles` 都是空的。

自定义审批门时，不要依赖候选对象里的脚本列表。应直接读取草稿目录，列出全部文件，并拒绝四个标准目录以外的内容。

### 扫描与清理的默认行为

- **扫描结论的处理**：[信任级别](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/skill/curator/SkillSecurityScanner.java#L293-L304)决定是否放行。Agent 创建的技能只拦截 DANGEROUS，CAUTION 会放行。扫描基于正则规则，适合拦截明显的风险，不能代替人工审查。
- **修改时先写后扫**：`edit`、`patch`、`write_file` 写入文件后再扫描，不通过时[回滚](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/tool/SkillManageTool.java#L558-L602)。写入和回滚之间存在短暂窗口，其他并发请求可能读到这个版本。
- **清理第一次只登记时间**：[`SkillCurator`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/skill/curator/SkillCurator.java#L159-L185) 默认每 7 天运行一次，第一次触发只写状态。它只处理由 Agent 创建且没有固定的技能，合并建议默认只生成报告。
- **灰度没有爬坡**：`CanaryFilter` 的 `rampUpDays` 目前[只保存参数](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/skill/curator/CanaryFilter.java#L29-L46)，比例不会随时间增加。

## 14.7 团队任务为什么一直停在 pending

团队由一个 lead 和多个成员组成，共用一块任务看板。

```mermaid
stateDiagram-v2
    [*] --> pending: createTask
    pending --> in_progress: claimTask<br/>前置任务全部 completed
    in_progress --> completed: completeTask
    in_progress --> failed: failTask
    pending --> failed: failTask
    in_progress --> pending: unclaimTask
    in_progress --> failed: 成员本轮结束仍未提交结果
    completed --> [*]
    failed --> [*]
```

- **前置任务失败后，后续任务不会自动解锁**。[可认领判断](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/team/TeamTask.java#L50-L78)要求 `blockedBy` 全部为 `completed`。探针让第一个任务失败，再认领依赖它的第二个任务，得到 `TeamConflictException: task still blocked`，可认领列表也为空。lead 收到失败通知后，需要新建一个不依赖它的任务，或重做失败的部分。
- **成员必须在本轮内提交结果**。成员一轮结束时，[框架会把他仍在执行的任务标记为失败](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/middleware/TeamsMiddleware.java#L311-L360)，原因取最后一段助手文本。需要多轮完成的工作，应先把任务交还（`unclaim`）或拆小。
- **认领是幂等的**。[重复认领自己的任务](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/team/LocalTeamClient.java#L127-L175)返回当前状态。状态变更都通过版本比较写入，冲突时抛出 `TeamConflictException`，重新读取后再试。

### 多进程共用存储时，消息会互相覆盖

[`LocalTeamClient`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/team/LocalTeamClient.java#L346-L371) 的消息编号来自进程内计数器，从 1 开始，存储键就是这个编号。探针让两个客户端实例共用一个 `InMemoryStore`：第一个客户端写入 3 条消息后，第二个客户端再写 3 条，最后列表里只剩第二个客户端的 3 条。

| 操作 | 看板消息数 |
|---|---|
| 客户端 1 创建、认领并标记失败一个任务，产生 2 条系统通知 | 2 |
| 客户端 1 发送 1 条消息 | 3 |
| 客户端 2（新实例，同一存储）发送 3 条消息 | **3**，编号 1～3 全部来自客户端 2 |

进程重启等同于新建实例，会出现同样的覆盖。任务编号不受影响，它从存储中现有的最大编号递增。`LocalTeamClient` 也不支持动态增减成员和计划审批，[这些方法](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/team/LocalTeamClient.java#L407-L419)会抛出 `UnsupportedOperationException`。跨进程团队应实现自己的 `TeamClient`，使用存储端生成的唯一编号。

## 14.8 工具太慢或反复失败

### 超时转后台

同时配置消息总线和 [`asyncToolTimeout`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L3310-L3313) 后，整批工具超过时限会转到后台：

```mermaid
sequenceDiagram
    participant M as 模型
    participant A as AsyncToolMiddleware
    participant T as 工具批次
    participant B as MessageBus
    participant W as WakeupDispatcher
    M->>A: 一批工具调用
    A->>T: 开始执行
    Note over A: 到达 asyncToolTimeout
    A-->>M: 整批写入“后台运行中”的占位结果
    M-->>M: 先处理其他工作或结束本轮
    T-->>A: 后台执行完成
    A->>B: inboxPush 真实结果
    A->>B: enqueueWakeup
    B->>W: 会话空闲时唤醒
    W->>M: 下一次推理读到收件箱
```

- **时限按整批计算**。[占位结果](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/middleware/AsyncToolMiddleware.java#L195-L248)会写给批次中的每个调用，包括已经完成的。探针同时调用 `fast`（10 毫秒）和 `slow`（1.5 秒），时限 400 毫秒。模型第二次请求中，`fast` 的同一个调用编号对应两条结果，先是占位，后是真实结果。`slow` 的结果随后进入收件箱。模型厂商是否接受重复编号本次未测，慢工具最好单独一批调用。
- **后台抛出异常时不会唤醒**。工具把失败作为结果返回时，正常进入收件箱。如果执行流本身抛出异常，[只更新登记表](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/middleware/AsyncToolMiddleware.java#L128-L149)。配置了 `AsyncToolRegistry` 时，[收件箱中间件](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/middleware/InboxMiddleware.java#L134-L162)会在超过 10 分钟后提示“没有完成”。
- **唤醒只针对空闲会话**。[`WakeupDispatcher`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/gateway/WakeupDispatcher.java#L171-L220) 发现会话正在运行时会丢弃这次唤醒，由当前运行读取收件箱。

### 重复失败提醒

模型用同样的参数反复调用一个已经失败的工具，是常见的空转原因。[`RepeatedFailureGuard`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/middleware/RepeatedFailureGuard.java#L104-L127) 默认安装，观察每个会话最近 8 次失败：

| 参数 | 值 |
|---|---|
| 同类失败触发提醒 | 3 次，可重试的失败为 5 次 |
| 每轮最多提醒 | 2 次，第二次至少再失败 3 次 |
| 跟踪的会话数 | 最多 128 个 |

“同类”由工具名、失败类型和范围共同决定。提醒只加入本次模型请求，不写入会话历史，也不会代替模型重试或中止任务。不需要时在 Builder 中调用 `disableRepeatedFailureGuard()`。要强制停止，应在自己的中间件中判断，或限制最大迭代次数。

## 14.9 接入检查清单

| 场景 | 检查 |
|---|---|
| 多用户渠道 | `DmScope` 不使用 `MAIN`，用两个真实用户核对会话编号 |
| 多副本网关 | 确认 `BaseStore` 与 `SessionTurnGate` 都已设置，或启用会话粘滞 |
| 计划模式 | 逐个检查自定义工具的 `readOnly` 声明，权限模式不使用 `BYPASS` |
| 长期记忆 | 进程退出前等待后台任务，监控整理日志中的“keeping existing” |
| 技能灰度 | 限制使用权限时用 `CapabilitySurface`，不依赖可见性过滤器 |
| 技能审批 | 审批门自行读取草稿目录，检查标准目录以外的文件 |
| 团队协作 | 跨进程时替换 `LocalTeamClient`，为失败的前置任务准备处理方式 |
| 后台工具 | 慢工具单独调用，同时配置 `AsyncToolRegistry` |

## 14.10 在固定提交上复验

```bash
mvn -pl agentscope-harness -am \
  -Dtest='HarnessGateway*Test,PlanModeMiddlewareTest,MemoryFlushMiddleware*Test,MemoryMaintenance*Test,HarnessSkillMiddlewareGrantTest,SkillPromoterTest,SkillSecurityScannerTest,TeamsMiddlewareTest,LocalTeamClientTest,AsyncToolMiddlewareTest,RepeatedFailureGuardTest' \
  -Dsurefire.failIfNoSpecifiedTests=false test
```

先读 [`HarnessGatewayTurnGateTest`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/gateway/HarnessGatewayTurnGateTest.java#L133-L202) 理解排队，再读 [`LocalTeamClientTest`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/test/java/io/agentscope/harness/agent/team/LocalTeamClientTest.java#L30-L59) 理解认领。本章的探针覆盖了这些测试没有直接断言的组合，包括四种 `DmScope` 的键、标准目录以外的脚本、失败的前置任务、两个客户端共用存储和混合快慢的工具批次。

← [第 13 章](13-Core权限决策与优雅停机.md) | [返回目录](README.md) | [第 15 章](15-Durable调度与执行节点.md) →
