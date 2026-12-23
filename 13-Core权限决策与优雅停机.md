# 第 13 章 Core 权限决策与优雅停机

> 上游 main `bd308edb170cf7c99637ed2597e25a31b4166c48`（2026-12-23，`2.1.0-SNAPSHOT`）。[第 3 章](03-ReAct主循环.md)的 3.5 节说明权限门在行动阶段的位置，本章展开它内部怎样得出结论，再看进程停机时正在运行的调用怎样收尾。标有“探针”的结果来自本次在 JDK 17 上的实跑，代码与输出摘要见[基线记录](SOURCE_BASELINE.md)。

给 `write_file` 加一条 `/etc/*` 的 DENY 规则，再把模式设成 `BYPASS`。模型请求写 `/etc/passwd` 时，权限引擎给出的结论是 **ALLOW**。规则存进去了，也按工具名找到了，只是内容从来没有匹配上。这一章先解释这类结果从哪里来。

## 13.1 不是每次调用都会进入权限引擎

`evaluatePermissions` 先看上下文是否“平凡”。[`isTrivial()`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/permission/PermissionContextState.java#L106-L113) 要求模式为 `DEFAULT`，工作目录和三类规则全部为空。

| 上下文 | 走哪条路 | 普通工具没有自己的意见时 |
|---|---|---|
| 平凡（什么都没配） | 只调用工具自己的 [`checkPermissions`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L5014-L5029) | 直接执行 |
| 配了任意一条规则、任意工作目录或非 `DEFAULT` 模式 | 进入 [`PermissionEngine`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L5003-L5012) | 默认 `ASK`，会暂停等待确认 |

容易误判的地方在第二行。只为一个工具加了一条 DENY，**其他没有写规则的工具也会从直接执行变成等待确认**。要保持原来的行为，需要给它们补 ALLOW 规则。

还有两种情况会跳过评估。[调用状态已经是 `ALLOWED`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L4993-L5001)（用户刚确认过）直接放行，不是 `ToolBase` 的工具也直接放行。

## 13.2 一次决策的完整顺序

```mermaid
flowchart TB
    IN["checkPermission(tool, input)"] --> D{"命中 DENY 规则？"}
    D -->|是| DENY["DENY"]
    D -->|否| A{"命中 ASK 规则？"}
    A -->|是| ASK["ASK<br/>附带建议规则"]
    A -->|否| M{"当前模式？"}
    M -->|"EXPLORE"| RO{"工具只读？"}
    RO -->|是| ALLOW["ALLOW"]
    RO -->|否| DENY
    M -->|"ACCEPT_EDITS<br/>且工具只读"| ALLOW
    M -->|"其他情况"| SELF["工具自己的 checkPermissions"]
    SELF -->|DENY| DENY
    SELF -->|ALLOW| ALLOW
    SELF -->|"ASK 且理由含 safety"| ASK
    SELF -->|"PASSTHROUGH<br/>或普通 ASK"| R{"命中 ALLOW 规则？"}
    R -->|是| ALLOW
    R -->|否| B{"BYPASS？"}
    B -->|是| ALLOW
    B -->|否| N{"DONT_ASK？"}
    N -->|是| DENY
    N -->|否| ASK
    classDef ok fill:#dff6ee,stroke:#29866a,color:#114b3b
    classDef stop fill:#fde4e1,stroke:#b3463a,color:#6b1f17
    classDef wait fill:#fff0d5,stroke:#b17a22,color:#644004
    class ALLOW ok
    class DENY stop
    class ASK wait
```

对应源码是[主流程](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/permission/PermissionEngine.java#L142-L181)、[工具检查之后的兜底](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/permission/PermissionEngine.java#L183-L205)和[两种模式的提前判断](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/permission/PermissionEngine.java#L232-L266)。两个细节决定了最终结果：

1. **普通 ASK 可以被绕过**。工具返回的 ASK 只有在 `decisionReason` 含有 `safety` 时才会[立即生效](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/permission/PermissionEngine.java#L168-L177)。便捷方法 [`PermissionDecision.ask(message)`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/permission/PermissionDecision.java#L105-L107) 不设置理由，因此会继续往下走，遇到 ALLOW 规则或 `BYPASS` 就变成放行。
2. **ALLOW 规则排在工具自检之后**。工具自己返回 DENY 时，写再多 ALLOW 规则也不会执行，见[工具 DENY 优先于 BYPASS 的测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/test/java/io/agentscope/core/permission/PermissionEngineTest.java#L268-L283)。

## 13.3 五种模式的实测结果

下表由探针直接调用 `PermissionEngine.checkPermission` 得到，没有配置任何规则，也没有真正执行工具。

| 工具 | `DEFAULT` | `ACCEPT_EDITS` | `EXPLORE` | `BYPASS` | `DONT_ASK` |
|---|---|---|---|---|---|
| 只读，自检无意见 | ASK | ALLOW | ALLOW | ALLOW | DENY |
| 可写，自检无意见 | ASK | ASK | DENY | ALLOW | DENY |
| 可写，自检返回普通 ASK | ASK | ASK | DENY | **ALLOW** | DENY |
| 可写，自检 ASK 且理由含 safety | ASK | ASK | DENY | ASK | **ASK** |
| 可写，自检返回 DENY | DENY | DENY | DENY | DENY | DENY |
| 可写，自检返回 ALLOW | ALLOW | ALLOW | DENY | ALLOW | ALLOW |
| Harness 的 `write_file` | ASK | **ASK** | DENY | ALLOW | DENY |
| Harness 的 `plan_exit` | ASK | ASK | DENY | **ALLOW** | **DENY** |

三处加粗的结果需要在接入时处理：

- **`plan_exit` 用的是普通 ASK**。[工具源码](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/tool/PlanModeTools.java#L186-L192)希望每次都由用户批准计划，但在 `BYPASS` 下会自动通过，在 `DONT_ASK` 下则永远退不出计划模式。[`McpTool` 的写工具确认](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/tool/mcp/McpTool.java#L254-L266)也是普通 ASK，会受同样影响。
- **`DONT_ASK` 仍可能返回 ASK**。只要工具给出 safety 理由，或命中了 ASK 规则，就不会被转成 DENY。无人值守的任务仍要处理暂停。
- **`ACCEPT_EDITS` 不会自动放行写文件**。见下一节。

## 13.4 规则内容为什么没有匹配

规则由工具名和可选的 `ruleContent` 组成。内容为空时对该工具的所有调用生效，不为空时交给 [`tool.matchRule`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/permission/PermissionEngine.java#L313-L319) 判断。而[基类默认实现](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/tool/ToolBase.java#L296-L298)只有一行：`return ruleContent == null`。

也就是说，普通 `@Tool` 方法和 MCP 工具都不认识带内容的规则。探针在 `write_file` 上的结果如下，请求路径均为 `/etc/passwd`：

| 规则 | 模式 | 结论 |
|---|---|---|
| DENY，内容为空 | `BYPASS` | DENY |
| DENY，内容 `/etc/*` | `BYPASS` | **ALLOW** |
| DENY，内容 `/etc/passwd` | `BYPASS` | **ALLOW** |
| ALLOW，内容 `/etc/passwd` | `DEFAULT` | ASK |

DENY 规则不匹配时没有任何日志，放行又看不出异常，这种失败比 ALLOW 不匹配更难发现。要按参数控制权限，有两种可行做法：

- 继承 `ToolBase` 并覆写 `matchRule` 和 `generateSuggestions`。上游示例 [`RefundOrderTool`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-examples/documentation/src/main/java/io/agentscope/examples/documentation2/copilotkit/workbench/RefundOrderTool.java#L93-L107) 用订单号匹配，同时给出“只放行这一单”和“放行全部”两条建议规则。
- 在工具自己的 `checkPermissions` 里检查参数，返回 DENY，或返回理由含 `safety` 的 ASK。这两种结论都不受 `BYPASS` 影响。

### 官方文档与当前源码的差异

[官方权限文档](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/docs/dev/zh/docs/building-blocks/permission-system.md#L86-L106)的部分描述在本基线上没有对应实现。下表按源码和探针结果列出：

| 官方文档的说法 | 当前源码 | 探针结果 |
|---|---|---|
| `ACCEPT_EDITS` 自动放行工作目录内的文件操作 | 引擎只放行[只读工具](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/permission/PermissionEngine.java#L253-L264)，不读取 `workingDirectories` | 工作目录内调用 `write_file` 仍为 ASK |
| 危险路径检查[不可绕过](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/docs/dev/zh/docs/building-blocks/permission-system.md#L259-L263)，`BYPASS` 下也强制 ASK | [`isDangerousPath`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/tool/ToolBase.java#L315-L332) 有实现，但生产代码没有调用方。`@Tool` 的 `dangerousFiles` [只被保存](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/tool/ReflectiveFunctionTool.java#L153-L158) | `.bashrc`、`.git/config` 和注解声明的 `secret.txt` 均被识别为危险路径，`BYPASS` 下仍为 ALLOW |
| 内置[危险命令列表](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/tool/ToolDangerousPathConstants.java#L67-L79) | 生产代码没有引用 | 未测 |

> 本表只比较权限引擎的结论。文件系统自身的路径边界、沙箱隔离是另外的检查，见[第 7 章](07-Harness工程化外壳.md)。上线前请用自己的工具清单重复这组测试，不要把 `BYPASS` 当成仍有路径保护的模式。

## 13.5 用户点了“始终允许”，规则什么时候生效

工具需要确认时，本轮以 `PERMISSION_ASKING` 停下。前端收到的 [`RequireUserConfirmEvent`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/event/RequireUserConfirmEvent.java#L42-L58) 只有 `replyId` 和待确认的工具调用。引擎虽然[算出了建议规则](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/permission/PermissionEngine.java#L201-L205)，但 [`ReActAgent` 只取了决策行为](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L5003-L5012)，建议规则没有随事件发出。界面要提供“始终允许”，需要自己构造 `PermissionRule`，放进 [`ConfirmResult`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/event/ConfirmResult.java#L42-L57) 的 `rules` 字段。

[确认处理](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L3173-L3193)收到规则后写两处：当前引擎的规则表，以及会话状态里的权限上下文。之后是否生效，取决于引擎何时按新上下文重建。[配了状态存储时每次调用都会重建](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L932-L940)，没配时同一个 Agent 实例一直复用旧引擎。

探针使用两个工具：`asker` 每次自检都返回普通 ASK，`plain` 没有意见。用户在第一次确认 `asker` 时附带一条“允许 `asker`”的规则，之后的结果如下：

| 装配方式 | 再次调用 `asker` | 调用 `plain` | 换新实例后调用 `asker` |
|---|---|---|---|
| 没有状态存储，没有预置权限 | **仍要确认** | 直接执行 | 未测 |
| 有状态存储，没有预置权限 | 直接执行 | **变成要确认** | 直接执行 |
| 有状态存储，Builder 预置了 `plain` 的 ALLOW | 直接执行 | 直接执行 | **又要确认** |

- **第一行**：引擎持有的还是最初的平凡上下文，`useEngine` 为假，新规则没有机会参与判断。
- **第二行**：规则让上下文不再平凡，其他工具随之进入引擎，得到默认 ASK，与 13.1 的提醒一致。
- **第三行**：Builder 设置了 `permissionContext` 时，每个进程[第一次加载会话](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L923-L931)都会用预置值覆盖会话里保存的上下文，用户之前确认的规则因此丢失。

需要长期保留用户授权时，把授权记录存到自己的业务表，在构造 Agent 时合并进 `permissionContext`，不要只依赖会话状态。

## 13.6 进程停机时，正在运行的调用怎么办

发布新版本时，Kubernetes 向 Pod 发送 `SIGTERM`。此刻可能有一次推理正在流式输出，也可能有一个工具执行到一半。Core 在创建 [`GracefulShutdownManager`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/shutdown/GracefulShutdownManager.java#L78-L84) 单例时[注册 JVM 钩子](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/shutdown/AgentScopeJvmShutdownHook.java#L43-L69)，流程如下：

```mermaid
sequenceDiagram
    participant OS as 操作系统
    participant H as JVM 停机钩子
    participant M as GracefulShutdownManager
    participant R as 正在运行的调用
    participant N as 新请求
    OS->>H: SIGTERM
    H->>M: performGracefulShutdown()
    M->>M: RUNNING → SHUTTING_DOWN
    N->>M: ensureAcceptingRequests()
    M-->>N: 抛出 AgentShuttingDownException
    R->>R: 当前推理或工具批次执行完
    R->>M: 到达安全点 interruptIfShuttingDown
    M->>R: 保存状态，以 SYSTEM 来源中断
    opt 配置了 shutdownTimeout 且已超时
        M->>R: 发出超时信号，工具执行以错误结束
        M->>R: 保存状态并强制中断
    end
    R->>M: unregisterRequest
    M->>M: 无活动请求 → TERMINATED
    H->>H: 关闭 HTTP 传输
```

- **安全点只有两处**。[停机中间件](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/shutdown/GracefulShutdownMiddleware.java#L66-L99)激活 `ON_REASONING` 和 `ON_ACTING`，在一个阶段正常完成之后才检查。停机开始不会打断正在流式输出的模型调用。
- **排队的请求也会被拒绝**。同一会话串行执行，排在后面的调用拿到执行权后才检查 [`ensureAcceptingRequests`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/agent/AgentBase.java#L397-L409)，此时会收到 `AgentShuttingDownException`。
- **超时检查每秒一次**。[监控线程](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/shutdown/GracefulShutdownManager.java#L265-L308)达到时限后先发出信号，让[工具执行以错误返回](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/tool/ToolExecutor.java#L924-L934)，再保存状态并中断。

| 配置 | 默认值 | 影响 |
|---|---|---|
| `shutdownTimeout` | [`null`](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/shutdown/GracefulShutdownConfig.java#L48-L49)，不限时 | 钩子一直等到所有请求结束。容器平台的宽限期先到时，进程会被 `SIGKILL`，来不及保存 |
| `partialReasoningPolicy` | `SAVE` | 被中断的推理把已收到的文本写入历史。`DISCARD` 只在[停机中断](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L3747-L3763)时丢弃，用户主动中断仍会保留 |

设置了时限后，钩子的等待时间是[时限加 5 秒](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/shutdown/AgentScopeJvmShutdownHook.java#L53-L61)，这 5 秒留给被中断的调用收尾。因此平台宽限期应大于 `shutdownTimeout + 5s`，再加上应用自身的关闭时间。

### 重启后，用户的下一句话去哪了

被停机中断的会话会带上 `shutdownInterrupted` 标记。新进程加载到这个标记时，会[清除它并丢弃本次输入](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L2841-L2845)，继续先前没做完的任务。框架假设这次输入是客户端对同一请求的重发。

如果前端在重启后发送的是一句新消息，这句话不会进入模型。应用应在收到 `AgentShuttingDownException` 或连接中断后重发原请求，并在恢复完成后再发送新内容。需要跨进程、按请求标识去重时，使用[第 11 章](11-Durable持久执行与恢复.md)的 Durable 入口。

## 13.7 接入检查清单

| 检查项 | 做法 |
|---|---|
| 加了第一条规则之后，其他工具是否开始要求确认 | 列出全部工具，逐个用真实上下文调用引擎，记录结论 |
| 带内容的规则是否真的匹配 | 为每条 DENY 规则写一个应被拒绝的用例。没有覆写 `matchRule` 的工具只能用整工具规则 |
| 是否依赖 `BYPASS` 下的安全确认 | 工具返回 DENY，或给 ASK 设置含 `safety` 的理由 |
| 无人值守任务遇到 ASK 怎么处理 | `DONT_ASK` 之外仍要处理 `PERMISSION_ASKING` 返回 |
| 停机时限是否短于平台宽限期 | 显式设置 `shutdownTimeout`，并在预发环境发送一次 `SIGTERM` 验证 |

## 13.8 在固定提交上复验

```bash
mvn -pl agentscope-core -Dtest=PermissionEngineTest,GracefulShutdownTest \
  -Dsurefire.failIfNoSpecifiedTests=false test
```

`PermissionEngineTest` 覆盖规则优先级、模式和工具自检，可以从[默认 ASK 与建议规则](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/test/java/io/agentscope/core/permission/PermissionEngineTest.java#L322-L346)开始读。它使用自定义的测试工具，没有覆盖“真实 `write_file` 加带内容规则”这个组合，这也是 13.4 需要探针补测的原因。`GracefulShutdownTest` 的[超时强制中断](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/test/java/io/agentscope/core/shutdown/GracefulShutdownTest.java#L462-L500)和[停机期间拒绝调用](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/test/java/io/agentscope/core/shutdown/GracefulShutdownTest.java#L578-L593)对应 13.6 的两条路径。

← [第 12 章](12-应用装配实战.md) | [返回目录](README.md) | [第 14 章](14-Harness关键流程.md) →
