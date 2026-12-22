# 第 6 章 Middleware、Hook 与事件流（核心）

> 本章讲框架的三套横切机制：2.x 核心扩展机制 **`MiddlewareBase`（9 个扩展点）**、兼容保留的遗留 `Hook`，以及面向消费端的 **32 种细粒度事件 `AgentEvent`**。
> 路径前缀：`agentscope-core/src/main/java/io/agentscope/core/`
> 源码基线：上游 main `bd308edb170cf7c99637ed2597e25a31b4166c48`（`2.1.0-SNAPSHOT`）。正文描述该提交的当前行为；历史版本差异单独说明。

固定提交源码入口见 [MiddlewareBase 的 9 个切点](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/middleware/MiddlewareBase.java#L114-L123)、[请求准备契约](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/middleware/ModelRequestPreparer.java#L28)、[请求准备调用](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L3985-L4018)、[事件生产边界](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L3312-L3339)、[工具回调](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L5191)、[日志对事件的筛选](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/journal/InvocationRecorder.java#L1060-L1084)。

## 6.1 MiddlewareBase 的 9 个扩展点

`ExtensionPoint` 定义了 4 个包裹执行过程的切点、1 个系统提示词管道、3 个生命周期通知或收尾切点和 1 个终答审核切点。选择时先判断你要改模型输入、控制最终交付，还是观察调用过程。

| 扩展点枚举 | 方法签名模式 | 触发时机与语义边界 |
|---|---|---|
| `ON_AGENT` | 洋葱：`AgentInput → Flux<AgentEvent>` | 包裹整次调用（含全部 ReAct 轮次与转发上来的子 Agent 事件） |
| `ON_REASONING` | 洋葱：`ReasoningInput → Flux<AgentEvent>` | 包裹单轮推理（输入组装 → 模型调用 → 流式解码） |
| `ON_ACTING` | 洋葱：`ActingInput → Flux<AgentEvent>` | 包裹单批次工具执行（注意：工具事件在链内已发布，见下文） |
| `ON_MODEL_CALL` | 洋葱：`ModelCallInput → Flux<AgentEvent>` | 包裹单次模型 API 调用（改写 `TextBlockDeltaEvent` 会回灌进最终消息） |
| `ON_SYSTEM_PROMPT` | 管道：`String → Mono<String>` | `seedSystemMsg` 阶段按 `order()` 从外向内顺序变换系统提示词 |
| `ON_AGENT_STATE_READY` | 同步通知：`void onAgentStateReady(agent, ctx, state, inputMsgs)` | `beforeAgentExecution` 刚绑定好 `AgentState` 时调用一次；可就地修改本次私有 `inputMsgs` 副本；**抛异常直接中止整次调用** |
| **`ON_AGENT_EVENT`（2.1 新增）** | 同步只读观测：`void onAgentEvent(agent, ctx, event)` | 在 `recordEvent` 生产边界（绑定 `ExecutionIdentity` 之后、入缓冲或外发之前）同步调用，不依赖下游订阅者背压拉取；记录并忽略 `Exception`，同步耗时仍会影响主流程 |
| **`ON_FINAL_ANSWER`** | 决策回调 `onFinalAnswer(ctx, input) → Mono<FinalAnswerDecision>` | 终答候选写入会话之前，允许通过、替换或退回给模型再答。激活后会改变实时内容的发布时机 |
| **`ON_AGENT_FINISH`（2.1 新增）** | 异步收尾：`Mono<Void> onAgentFinish(agent, ctx, result)` | 在 `beforeCallComplete` 中、终态 `Msg` 已产出且首次保存已完成，但**最终 journal `finish` 与 writer 租约释放之前**串行执行（如 Harness 的记忆刷盘与技能使用统计），仍持有活跃的 `RuntimeContext` |

下面按普通调用展开，恢复、中断和异常出口见 [第 3 章](03-ReAct主循环.md)。

```mermaid
flowchart TB
    subgraph OA["ON_AGENT（包裹整次调用事件流）"]
        SR["acquireCallExecution → beforeAgentExecution<br/>触发 ON_AGENT_STATE_READY（同步就地调整输入）"] --> OSP["seedSystemMsg → ON_SYSTEM_PROMPT 顺序管道"]
        OSP --> ROUND
        subgraph ROUND["ReAct 循环，经过 recordEvent 的事件会通知 ON_AGENT_EVENT"]
            subgraph OR["ON_REASONING"]
                subgraph OMC["ON_MODEL_CALL"]
                    PREP["ModelRequestPreparer（可选）"] --> M["RecordedModels → Model#stream"]
                end
            end
            subgraph OACT["ON_ACTING"]
                T["授权裁剪 → 宿主计划 → 权限确认 → 工具执行"]
            end
            OR -->|"需调用工具"| OACT
            OACT -->|"下一轮"| OR
            OR -->|"终答或上限总结"| GATE["ON_FINAL_ANSWER 可选审核"]
            OACT -->|"成功直返"| GATE
            GATE -->|"退回"| OR
        end
        GATE -->|"通过或未启用"| FIN["保存 → PostCall → 宿主收尾或 beforeCallComplete<br/>串行执行 ON_AGENT_FINISH"]
        OACT -->|"等待确认或外部结果"| FIN
        FIN --> REL["releaseCallExecution（recorder.finish 释放租约）"]
    end
```

### 排序规则与 `ContextConventionsMiddleware` 特例（`#3846`）

[Builder 在构建时按 order 降序稳定排序](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L8161)，数值越大越靠外，同值按注册顺序。默认值为 [1](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/middleware/MiddlewareBase.java#L189-L191)。

例如在系统提示词中添加工作区资料前，Harness 的 [ContextConventionsMiddleware](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/middleware/ContextConventionsMiddleware.java#L62-L95) 会先重置本次工作区资料快照。它的优先级是 `Integer.MAX_VALUE - 1000`。自定义中间件如果更早添加资料，重置时可能被清空。应让负责补充资料的中间件排在它之后。

### `activePoints()` 与 `ActivePointsResolver` 自动推断（`#3579`）

Agent 构造时用 [groupByPoint](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/middleware/ActivePointsResolver.java#L180-L196) 固定每个切点的列表。排查某个中间件为何没运行时，用 `agent.middlewaresAt(point)` 查看实际列表。[resolve](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/middleware/ActivePointsResolver.java#L108-L123) 的规则如下。

- 返回 `null` 是默认行为。通过 `ClassValue` 缓存反射判断，启用该类实际实现的回调，包含从父类继承的实现。
- 显式返回集合时以声明范围为准，空集表示全部关闭。例如继承 [TaskReminderMiddleware](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/middleware/TaskReminderMiddleware.java#L81-L83) 后若增加另一个回调，仍须把该切点加入返回集合。
- `ON_FINAL_ANSWER` 还有一道检查。声明包含它但没有实际实现 `onFinalAnswer` 时，框架会将它剔除。这样旧代码使用 `EnumSet.allOf(...)` 不会意外切换交付模式。反过来，实际覆写方法但显式集合不含这个切点，也不会启用。参见 [声明与实现组合测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/test/java/io/agentscope/core/middleware/ActivePointsResolverTest.java#L169-L234)。

### 在不同切点改写事件流的真实效果边界

下表以未开启终答审核的普通推理为例。打开审核后，实时文本还受后面的发布规则约束。

| 切点 | 改写 `TextBlockDeltaEvent` 是否进入 `AgentState` 历史 | 改写/追加事件能否被下游 `streamEvents` 消费者看到 | 原因 |
|---|---|---|---|
| `ON_MODEL_CALL` | 可进入（推理轮由 `replaceAccumulatedText` 回灌累加器，仍受后续 Hook 等处理） | 能 | 位于累加器最终定稿之前、外层 `publishEvent` 之前 |
| `ON_REASONING` | 否（累加器在内层已定稿） | 能（链外通过 `finalAnswerGateEngine.publishEvent` 发布） | 适合注入面向前端的瞬态 `HintBlockEvent` |
| `ON_AGENT` | 否 | **能（且唯一能同时看到父 Agent 与子 Agent 转发事件的切点）** | 包裹在最外层 sink 出口 |
| `ON_ACTING` | 否 | **不能**（仅 `RequestStopEvent` 会被外层识别） | `actingStream` 在链内已直接调用 `publishEvent`，脱敏或打标请放 `ON_AGENT` 或工具返回值 |

### 最终请求准备器：`ModelRequestPreparer`

在 `ON_MODEL_CALL` 洋葱链最内层、真正调用模型前，还可挂载唯一一个 `ModelRequestPreparer`（Harness 用它挂载 `HarnessContextBuilder`）：它在所有中间件改写完成后做最终的 Token 预算裁剪、压缩触发与系统分段拼装，并发出 `CustomEvent("context_build", ...)` 及 `ModelCallStartEvent.metadata["contextManifest"]`。因此启用 Harness 后，`onModelCall` 看到的还不是发给厂商 HTTP 接口的最终字节载荷，[request/prepared](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/journal/InvocationRecorder.java#L1229-L1247) 记录模型名、消息、工具和经日志策略处理的选项。厂商 formatter、SDK 或 HTTP 传输层还可能继续转换请求，日志中没有原始 HTTP 报文的保证。

### 任务清单为什么有时需要重新注入

第 4 章介绍了 `todo_write` 的简短回执。假设压缩后回执还在，原来的工具参数却已被裁掉，模型仅靠回执无法知道具体有哪些任务。这时需要把当前清单重新投影到请求中。

1. [TaskReminderMiddleware](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/middleware/TaskReminderMiddleware.java#L93-L112) 先检查请求准备器是否声明 `handlesTaskProjection()`。如果准备器接管了投影，中间件直接转发，避免同一轮重复拼装。
2. [TaskContextProjection](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/middleware/TaskContextProjection.java#L39-L106) 检查 `todo_write` 版本和结果状态。对于 `receipt` 回执，要按工具 ID 找到配对调用，校验已解析的 `todos` 摘要。若有原始 JSON，里面的参数也必须匹配。旧式 `full` 回执则与当前清单渲染文本比较。
3. [构建请求](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/middleware/TaskContextProjection.java#L130-L184) 时先移除旧的合成 `todo_state`。当前清单不可见且有任务或已有修订时，追加最新投影。即使清单可见，已启用的需求或验证结果也可能独立触发注入。对照 [配对丢失](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/test/java/io/agentscope/core/middleware/TaskContextProjectionTest.java#L177-L223) 和 [原始 JSON 变化](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/test/java/io/agentscope/core/middleware/TaskContextProjectionTest.java#L266-L288) 两组测试。

### 终答审核如何影响实时交付

假设客服回复里出现了未经工具确认的配送日期。展示端希望先显示“正在核对”，等日期得到核实后再显示答案。仅在 `ON_AGENT_FINISH` 检查已经太晚，正文可能已被消费者读取。可以在 `onFinalAnswer` 检查候选答案，要求模型根据已有证据重答，或直接换成可交付的助手回复。

[FinishReason](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/middleware/FinishReason.java#L18-L45) 将候选来源分为普通终答 `FINAL_ANSWER`、超过迭代预算后的总结 `MAX_ITERATIONS`、工具直返 `RETURN_DIRECT`。HITL 挂起和普通 Hook 停止跳过审核，合成工具 `generate_response` 成功产生的结构化结果则按 `FINAL_ANSWER` 审核。[FinalAnswerInput](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/middleware/FinalAnswerInput.java#L22-L41) 还包含当前候选、已兑现的重试次数，以及本次调用累计的用量，模型未报告用量时可为空。

```mermaid
flowchart TB
    C["候选回复"] --> G{"存在有效审核回调？"}
    G -->|"无"| P["沿用普通流式交付"]
    G -->|"有"| REVIEW["发布 final_answer.reviewing"]
    REVIEW --> CONSULT["按 order 降序依次询问每个审核器<br/>替换稿传给后续审核器，退回意见按顺序合并"]
    CONSULT -->|"回调异常"| FAIL["调用失败，不发布未通过的候选正文"]
    CONSULT -->|"全部返回"| VETO{"有任意退回？"}
    VETO -->|"没有"| ACCEPT["通过必要的结果转换后写入状态<br/>记录本轮结果并发布通过的内容块"]
    VETO -->|"有"| BUDGET{"已经兑现 10 次重试？"}
    BUDGET -->|"是"| FAIL
    BUDGET -->|"否"| RETRY["发布 final_answer.retry<br/>保留原稿和意见，重新推理"]
    RETRY -->|"下一个候选"| C
```

[决策工厂](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/middleware/FinalAnswerDecision.java#L79-L145) 与 [顺序执行逻辑](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/FinalAnswerGateEngine.java#L256-L336) 有三点值得结合看。

1. `accept()` 或 `Mono.empty()` 通过当前稿件，`accept(Msg)` 用 `ASSISTANT` 消息替换。后续审核器看到上一位的改稿。
2. `retry(Msg)` 或 `retry(List<Msg>)` 接受 `USER` 反馈。退回不会跳过后面的审核器。只要有一位要求重答，本轮所有意见合并，交给模型的是原稿与反馈。即便最后一位同意了改稿，前面的退回仍然有效。见 [多个退回与改稿测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/test/java/io/agentscope/core/agent/ReActAgentFinalAnswerGateTest.java#L1333-L1430)。
3. [重试上限](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/FinalAnswerGateEngine.java#L126-L136) 以 Turn 为单位。前 10 次退回可以重试，第 11 次退回在本轮审核器都返回后失败。审核器抛出异常也会结束调用。重试时 [把草稿和意见写入 finalAnswerRetry](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/FinalAnswerGateEngine.java#L529-L595)，同一次任务挂起再恢复仍会累计次数。[上限测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/test/java/io/agentscope/core/agent/ReActAgentFinalAnswerGateTest.java#L1450-L1499) 同时核对失败信号和未发布文本。

**一个最小示例**。下面这个中间件只处理纯文本中的配送日期占位符。首次看到占位符就退回，第二次仍未消除就换成确定的提示。示例把自己的重试预算设为一次。实际配送日期是否正确，仍须和业务查询结果核对。

```java
import io.agentscope.core.agent.RuntimeContext;
import io.agentscope.core.message.AssistantMessage;
import io.agentscope.core.message.UserMessage;
import io.agentscope.core.middleware.FinalAnswerDecision;
import io.agentscope.core.middleware.FinalAnswerInput;
import io.agentscope.core.middleware.MiddlewareBase;
import reactor.core.publisher.Mono;

final class DeliveryDateGate implements MiddlewareBase {
    @Override
    public Mono<FinalAnswerDecision> onFinalAnswer(
            RuntimeContext ctx, FinalAnswerInput input) {
        if (!input.candidate().getTextContent().contains("{{delivery_date}}")) {
            return Mono.just(FinalAnswerDecision.accept());
        }
        if (input.retryCount() == 0) {
            return Mono.just(FinalAnswerDecision.retry(
                    new UserMessage("删除日期占位符。没有已核实的配送日期时，请说明尚未确认。")));
        }
        return Mono.just(FinalAnswerDecision.accept(
                new AssistantMessage("配送日期尚未确认。")));
    }
}
```

在 [ReActAgent 的 Builder](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L7491-L7494) 上调用 `.middleware(new DeliveryDateGate())` 即可注册。示例沿用默认 `activePoints()`，让框架根据方法实现识别切点。若用于结构化输出，替换消息必须满足当前 Schema。

**前端会收到什么？** 启用审核后，[发布逻辑](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/FinalAnswerGateEngine.java#L162-L188) 丢弃每一轮实时的 `TextBlock*` 和 `ThinkingBlock*`，包括中间轮次。合成结构化工具的生命周期事件也会被隐藏。通过后，[按思考块、文本块的顺序重新发布](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/FinalAnswerGateEngine.java#L688-L715)，每块各发一次 start、完整 delta 和 end，其他内容从 `AgentResultEvent` 读取。不要把首个文本 delta 的延迟当作模型的首 token 耗时。

| 消息 | 公开流 | 日志与接入边界 |
|---|---|---|
| `final_answer.reviewing`、`final_answer.retry` | 属于 `CUSTOM`，可用于显示进度 | [重试事件](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/FinalAnswerGateEngine.java#L535-L547) 带重试次数和候选来源 |
| `final_answer.rejected` | 审核引擎直接调用 `recorder.observe`，不发到公开流 | [审计逻辑](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/FinalAnswerGateEngine.java#L663-L673) 会带上原稿文本，有 recorder 时按 [extension/ 名称规则](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/journal/InvocationRecorder.java#L1177-L1187) 记录。日志也需要权限与保留策略，见 [被拒稿件可见性测试](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/test/java/io/agentscope/core/agent/ReActAgentFinalAnswerGateTest.java#L3195-L3226) |
| 业务自定义事件 | 可以通过 | 自定义进度事件不要夹带草稿内容。即使启用审核，也不能代替业务脱敏 |

只想隐藏工具中间轮次的文字时，[FinalAnswerFilterMiddleware](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/middleware/FinalAnswerFilterMiddleware.java#L35-L61) 在 `ON_REASONING` 按模型轮次缓冲文本，遇到工具调用就过滤该轮。它没有接受、替换、退回的决策能力。已经启用终答审核的 Agent 不需要再靠这个过滤器隐藏候选文本。

## 6.2 遗留 Hook 与 Tracer：兼容运行但新代码勿用

- **`Hook`（`hook/Hook.java`）**：`@Deprecated(forRemoval = true, since = "2.0.0")`，通过 `onEvent` 处理 [12 种 Hook 事件](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/hook/HookEventType.java#L29-L64)，优先级按 `priority()` 升序（越小越先），位置在 `MiddlewareChain` **内侧**。新功能一律写 `MiddlewareBase`。
- **`Tracer`（`tracing/Tracer.java`）**：同样已废弃，推荐切换为 `OtelTracingMiddleware`（支持传入应用自管 `OpenTelemetry` 实例，产出符合 GenAI 语义约定的 `invoke_agent` / `chat` / `execute_tool` 嵌套 Span 及缓存/推理 Token 属性）。注意旧版 `TelemetryTracer` 位于独立扩展包 `agentscope-extensions-studio` 中。

## 6.3 AgentEvent 的 32 种事件与父子转发链路

[AgentEventType](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/event/AgentEventType.java#L42-L91) 仍有 **32 种事件类型**。终答审核复用 `CUSTOM`，没有新增枚举项。[AgentEvent](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/event/AgentEvent.java#L126-L193) 的 `withExecution`、`withSource`、`withMetadata` 都返回当前实例，观察者应按只读方式处理。

- **生命周期（3）**：`AGENT_START`、`AGENT_RESULT`（携带终态 `Msg`）、`AGENT_END`；
- **模型调用（2）**：`MODEL_CALL_START`（可带 `contextManifest`）、`MODEL_CALL_END`（带归一化 `ChatUsage`）；
- **内容块（9）**：`TEXT_BLOCK_{START,DELTA,END}`、`THINKING_BLOCK_{START,DELTA,END}`、`DATA_BLOCK_{START,DELTA,END}`；
- **工具生命周期与进度（8）**：`TOOL_CALL_{START,DELTA,END}`、`TOOL_PROGRESS`（`ToolEmitter` 实时进度）、`TOOL_RESULT_{START,TEXT_DELTA,DATA_DELTA,END}`（`end` 与 `delta` 携带完整 `ToolResultBlock.metadata` 含 `ToolErrorMetadata`）；
- **控制与扩展（10）**：`EXCEED_MAX_ITERS`、`REQUIRE_USER_CONFIRM`、`USER_CONFIRM_RESULT`、`REQUIRE_EXTERNAL_EXECUTION`、`EXTERNAL_EXECUTION_RESULT`、`REQUEST_STOP`、`ALL_TOOLS_DENIED`、`SUBAGENT_EXPOSED`、`HINT_BLOCK`、`CUSTOM`。

```mermaid
flowchart TB
    SE["ReActAgent#streamEvents（支持普通对话与结构化输出 #2919）"] --> BAS["buildAgentStream：绑定四级 ExecutionIdentity<br/>→ buildIdentifiedAgentStream（Flux.create BUFFER）"]
    BAS --> CW["注入 EVENT_SINK_KEY 与 AgentEventEmitter.CONTEXT_KEY"]
    CW --> PUB["CallExecution#publishEvent<br/>1. recordEvent：补 ExecutionIdentity → recorder.observe → ON_AGENT_EVENT 观察者<br/>2. emitEvent：顶层写 eventSink，子 Agent 走 externalEventEmitter"]
    SPAWN["子 Agent 执行（AgentSpawnTool）"] --> TAG["event.withSource(sourcePath) 保留子 ExecutionIdentity<br/>经 FORWARDING_CONTEXT_KEY 直接推入父级 sink"]
    PUB --> SINK["父级 Flux sink"]
    TAG --> SINK
    SINK --> OAMW["父级 ON_AGENT 洋葱链"] --> SUB["下游订阅者（SSE / AG-UI / Durable 投影）"]
```

区分三个观察位置，能解释为什么订阅者、日志和中间件看到的事件数量不同。

- [recordEvent](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L3312-L3339) 为本地事件补充执行身份，调用 recorder，再同步通知 `ON_AGENT_EVENT`。日志会跳过转发来的子事件，并将本地思考和文本增量分别映射到 [presentation/thinking 与 presentation/text](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/journal/InvocationRecorder.java#L1060-L1084)。
- [AgentStartEvent、AgentResultEvent 与 AgentEndEvent](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L1668-L1724) 直接进入外层 sink。`ON_AGENT_EVENT` 看不到这条路径的所有事件。发生错误或订阅取消时，消费者也不能依赖收到 `AgentEndEvent` 才释放资源。
- [AgentSpawnTool](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/tool/AgentSpawnTool.java#L1396-L1425) 为转发的子事件写入 `sourcePath`，通过 Reactor Context 传递父级 emitter。自行另开阻塞订阅可能丢失上下文。需要在断连后读取 Durable 已提交事件时，可用 [DurableSession](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableSession.java#L118-L164) 的 `listEvents` 按游标取页，或 `streamEvents`、`subscribeEvents` 持续消费。

## 6.4 customer_work 实战

> 本节保留 customer_work `17007e4a`（依赖框架 `2.0.3`）的历史应用快照。

- **排序与装配分开核对**。[`MiddlewareOrders`](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/middleware/MiddlewareOrders.java#L20-L168) 的注释列出七层职责，文件中有 27 个整型优先级常量，从 `AGENT_LIFECYCLE = 200` 到 `CONTEXT_BUDGET = 50`。常量数量无法说明一次请求实际启用了多少个中间件。升级时要对照装配条件、各切点的参与者和 `onFinalAnswer` 对首段正文交付时间的影响。
- **同一事件在两个前端的用途不同**。[客服端](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-work-starter/src/main/java/com/richard/fyoung/customerwork/core/service/CustomerServiceService.java#L578-L606)先过滤带 `source` 的子 Agent 事件，按 `TextBlockDeltaEvent` 追加正文。`AgentResultEvent` 用来记录收尾原因，只有从未收到正文增量时才补一次全文。管理台分别处理[主 Agent](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-admin-server/src/main/java/com/richard/fyoung/customeradmin/workspace/chat/service/ChatService.java#L543-L622)和[子 Agent](https://github.com/liulangjietou/customer_work/blob/17007e4a315b47c319d8eefac2f72704bb02aa14/customer-admin-server/src/main/java/com/richard/fyoung/customeradmin/workspace/chat/service/ChatService.java#L650-L684)的思考、正文和工具片段，不会为每种事件都生成展示块。
