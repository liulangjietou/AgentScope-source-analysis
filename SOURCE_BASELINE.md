# 源码基线与核对记录

<!-- upstream-sha: bd308edb170cf7c99637ed2597e25a31b4166c48 -->
<!-- upstream-version: 2.1.0-SNAPSHOT -->
<!-- customer-sha: 17007e4a315b47c319d8eefac2f72704bb02aa14 -->

2026-12-23（Asia/Shanghai）核对官方 main，指向 [`bd308edb170cf7c99637ed2597e25a31b4166c48`](https://github.com/agentscope-ai/agentscope-java/commit/bd308edb170cf7c99637ed2597e25a31b4166c48)。该提交于 2026-12-22 合入，主题为 `fix(harness): bound hybrid workspace lookups and reject cross-route moves (#5105)`。[根 POM](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/pom.xml#L29-L35) 指定 `2.1.0-SNAPSHOT` 和 Java 17。

与[上一版分析快照的差异](https://github.com/agentscope-ai/agentscope-java/compare/80926f92df182d258118456ae458043af0d7e807...bd308edb170cf7c99637ed2597e25a31b4166c48)涵盖 125 个提交，按 `git rev-list --count 80926f92..bd308edb` 计算。两个快照的 POM 版本串相同，不能靠版本串判断方法、模块或行号是否一致。历史标签另见[版本对照](10-避坑清单.md)。

## 可复算的结构事实

| 指标 | 数量 | 口径 |
|---|---:|---|
| 根聚合模块 | 7 | 根 POM 的直接 `<modules>`，不展开 profile |
| core 直接子包 | 23 | `io/agentscope/core/` 直接子目录，含 `internal` 与 `workspace` |
| ContentBlock 直接子类 | 10 | 密封类 [ContentBlock](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/message/ContentBlock.java#L60-L70) 的 permits 列表 |
| GenerateReason 枚举值 | 13 | [GenerateReason](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/message/GenerateReason.java#L36-L92)，与运行结果分类分开计数 |
| MiddlewareBase 扩展点 | 9 | [ExtensionPoint](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/middleware/MiddlewareBase.java#L114-L123)，含终答审核 |
| AgentEventType 枚举值 | 32 | 枚举常量，不重复计算兼容别名 |
| ModelProvider SPI 实现 | 10 | 模型扩展下 `META-INF/services` 注册的不同实现类 |
| extensions 一级模块 | 26 | 包含 starters 聚合和 5 个 Durable 基础设施模块 |
| extensions 聚合 POM | 13 | 从 extensions 根递归，含根本身 |
| extensions jar 模块 | 75 | 默认打包为 jar，含模型端到端测试模块 |
| extensions 可发布 jar | 74 | 按 POM 排除 `maven.deploy.skip=true`，未核对中央仓库发布状态 |
| starters jar | 16 | 含 Durable WebMVC 和 WebFlux 两个 starter |
| durable 默认 jar | 6 | runtime、worker 和 [4 个默认适配器](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-adapters/pom.xml#L32-L46)，不含 `durable-saa` |
| examples 一级模块 | 9 | [示例 POM](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-examples/pom.xml#L34-L61)，`managed-agents` 单列在 profile |
| documentation2 子包 | 17 | 示例源码目录的直接子目录 |

[Durable 父 POM](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/pom.xml#L33-L44)默认跳过部署。它的 6 个 jar 位于 extensions 统计范围之外。[5 个 Durable 基础设施扩展](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-extensions/pom.xml#L44-L48)则位于 extensions 下。依赖方向与可选配置见[第 1 章](01-模块全景与依赖拓扑.md)，扩展清单见[第 8 章](08-扩展生态.md)。

## 主链源码索引

方法链接指向声明行；阅读时沿方法体追下游调用，不把类之间的概念关联当作直接调用边。

| 源码入口 | 核对内容 |
|---|---|
| [pom.xml](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/pom.xml#L29-L69) | 项目版本与 7 个顶层聚合模块 |
| [AgentBase#call](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/agent/AgentBase.java#L244) | 公共调用入口 |
| [AgentBase#runLifecycle](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/agent/AgentBase.java#L317) | 生命周期资源边界 |
| [AgentBase#runInContext](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/agent/AgentBase.java#L325) | 运行控制与按 Thread 串行准入 |
| [AgentBase#runLifecycleBody](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/agent/AgentBase.java#L397) | `usingWhen` 异步获取、执行与取消门闩清理 |
| [AgentBase#executeCallBody](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/agent/AgentBase.java#L450) | 普通路径 preCall → doCall → postCall，再进入宿主收尾。已有收尾结果时跳过前三步 |
| [ReActAgent#buildAgentStream](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L1592) | 四级运行身份、入口模型解析与事件流 |
| [ReActAgent#buildIdentifiedAgentStream](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L1663) | onAgent 链与最终事件 |
| [ReActAgent#acquireCallExecution](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L969) | ThreadJournal writer 租约获取与启动取消保护 |
| [ReActAgent#releaseCallExecution](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L1098) | 完成 / 失败 / 取消释放与 `closeStateWrites` 门闩 |
| [ReActAgent#beforeAgentExecution](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L1114) | 槽位激活、`onAgentStateReady` 与 `CapabilitySurface` 解析 |
| [ReActAgent#beforeCallComplete](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L1278) | `finalizationStep` 与 `onAgentFinish` 扩展点 |
| [ReActAgent#doCallInner](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L2831) | 延迟模型答案续跑与 pending 工具入口分流 |
| [ReActAgent#reasoning](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L3612) | `REASONING` 宿主边界、推理与请求准备 |
| [ReActAgent#acting](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L4388) | `ACTING` 宿主边界、授权裁剪与权限分流 |
| [ReActAgent#isFinished](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L6141) | 普通回复与服务端工具结束条件 |
| [ReActAgent#saveStateToSession](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L625) | journal checkpoint + main 线程镜像与 standalone 保存选择 |
| [ReActAgent#saveStateAfterCallFailure](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L722) | 失败保存与原异常保留 |
| [InvocationRecorder#checkpoint](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/journal/InvocationRecorder.java#L828) | 原生 ThreadJournal 状态 checkpoint |
| [InvocationRecorder#finish](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/journal/InvocationRecorder.java#L989) | Run 终态写入与 writer 释放 |
| [AtomicJournalStorage](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/journal/AtomicJournalStorage.java#L27) | 具备 CAS 原子提交与批量读取能力的日志存储契约 |
| [ThreadRecovery#reconcile](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/journal/ThreadRecovery.java#L37) | 未决工具副作用的显式人工对账恢复 |
| [AgentExecutionHost](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/agent/AgentExecutionHost.java#L36) | 执行宿主协作边界（`REASONING / MODEL / ACTING / FINALIZATION`） |
| [CapabilitySurface](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/agent/CapabilitySurface.java#L50) | 请求级技能、工具组与工具授权面 |
| [Toolkit#callTool](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/tool/Toolkit.java#L840) | 单工具复用执行设施 |
| [Toolkit#callTools](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/tool/Toolkit.java#L886) | 批量工具执行 |
| [ToolSearchMiddleware](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/tool/search/ToolSearchMiddleware.java#L42) | 按需工具检索与延迟加载中间件 |
| [ToolExecutor](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/tool/ToolExecutor.java#L70) | 参数、授权、拦截器、超时与执行回调 |
| [ToolCallsAccumulator](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/agent/accumulator/ToolCallsAccumulator.java#L44) | 流式工具参数完整性检查 |
| [MiddlewareBase](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/middleware/MiddlewareBase.java#L90) | 9 个扩展点与 `activePoints()` 契约 |
| [ModelRequestPreparer](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/middleware/ModelRequestPreparer.java#L28) | 模型请求准备扩展 |
| [AgentEventType](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/event/AgentEventType.java#L40) | 32 种流式事件 |
| [ToolResultState](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/message/ToolResultState.java#L20) | 包含 SUSPENDED 的工具结果状态 |
| [HarnessAgent.Builder#build](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/HarnessAgent.java#L2862) | Harness Builder 装配入口 |
| [WorkspaceThreadJournalStore](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/journal/WorkspaceThreadJournalStore.java#L33) | 工作区与分布式命名空间下的默认 ThreadJournalStore |
| [HarnessContextBuilder](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/context/HarnessContextBuilder.java#L58) | 上下文选择、渲染与预算 |
| [CompactionMiddleware](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/middleware/CompactionMiddleware.java#L79) | 压缩与 overflow recovery |
| [VerificationService](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/verification/VerificationService.java#L42) | 确定性验证服务 |
| [DurableRuntime](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableRuntime.java#L87) | 持久执行运行时组装、租约调度与恢复入口 |
| [AgentScopeAdapter#forHarness](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-adapters/durable-adapter-harness-agentscope/src/main/java/io/agentscope/durable/agentscope/AgentScopeAdapter.java#L408) | 从 HarnessAgent 工厂创建适配器，另有 forReAct 入口 |
| [agentscope-extensions/pom.xml](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-extensions/pom.xml#L33-L60) | 扩展一级聚合 |
| [agentscope-durable/README.md](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/README.md#L1) | Durable 架构边界、Brain-Hands 模型与使用说明 |
| [ReActAgent#runLoop](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L3576) | 非递归步骤循环与退出 |
| [ReActAgent#getModel](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/ReActAgent.java#L6605) | 请求绑定的 Model、注册表身份与默认实例 |
| [FinalAnswerGateEngine#gate](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/FinalAnswerGateEngine.java#L354) | 审核候选终答，控制交付或重答 |
| [InMemoryAgentStateStore#saveIfVersion](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/state/InMemoryAgentStateStore.java#L90) | 会话删除后旧版本写入不会重建空会话 |
| [Toolkit#routeExternally](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-core/src/main/java/io/agentscope/core/tool/Toolkit.java#L389) | 保留工具定义并交由外部运行 |
| [ContextImageOffloader](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/middleware/ContextImageOffloader.java#L55) | 限制内联图片时如何处理超出部分 |
| [CompositeFilesystem#move](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-harness/src/main/java/io/agentscope/harness/agent/filesystem/CompositeFilesystem.java#L955) | 同路由移动与旧操作重放的边界 |
| [DurableRuntime#process](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableRuntime.java#L1040) | 取租约、恢复帧、对账与执行 |
| [ExecutionRecovery#resolve](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/ExecutionRecovery.java#L41) | 按已保存状态和执行器能力决定是否启动、查询或取消 |
| [DurableThread#checkpointHistory](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableThread.java#L207) | 查询可恢复候选及限制 |
| [DurableSession#streamEvents](https://github.com/agentscope-ai/agentscope-java/blob/bd308edb170cf7c99637ed2597e25a31b4166c48/agentscope-durable/durable-runtime/src/main/java/io/agentscope/durable/DurableSession.java#L141) | 提交事件与实时预览订阅入口 |

## 应用示例边界

第 9 章与各章的 `customer_work` 示例保留[历史快照 `17007e4a`](https://github.com/liulangjietou/customer_work/tree/17007e4a315b47c319d8eefac2f72704bb02aa14)，依赖 `2.0.3`。这些链接用于比对旧调用方。本次未迁移或部署该应用。上游自带的三个应用示例另见[第 12 章](12-应用装配实战.md)。

## 复验方法

在指南根目录执行，`SOURCE` 指向新的上游副本。已有干净副本时可直接传入相同提交的路径。

```bash
SOURCE=../agentscope-java-bd308edb
git clone --no-checkout https://github.com/agentscope-ai/agentscope-java.git "$SOURCE"
git -C "$SOURCE" checkout --detach bd308edb170cf7c99637ed2597e25a31b4166c48
python3 -B -m unittest discover -s scripts
python3 scripts/verify_docs.py --source-root "$SOURCE"
```

脚本核对上游 HEAD、受跟踪文件、版本、结构计数、章节导航、固定提交链接与行号范围、索引和 SVG 声明、Markdown 本地链接与围栏。索引和图片中的 Java 名称只匹配声明首行，不区分同名重载。正文行号在范围内只能说明定位存在，正文语义还要回到调用方、实现和测试。Mermaid 另做渲染检查。

可选参数 `--customer-root /path/to/customer_work` 会用 `git show` 读取历史快照，核对应用源码文件和行号，不会切换应用分支。缺少历史仓库时默认只检查应用链接的版本。

### 本次运行记录

用 JDK 17 和 Maven 离线运行下面两组定向测试。第一组 1,045 个用例，第二组 2 个，均无失败、错误或跳过。`-am` 引入依赖模块，`failIfNoSpecifiedTests=false` 允许无匹配测试的依赖模块通过，因此还核对了 Surefire 输出中的测试类及数量。

```bash
cd "$SOURCE"
TESTS='InMemoryAgentStateStoreTest,JournalMirrorCrossInstanceCasTest,ReActAgentFinalAnswerGateTest,ReActAgentFinalAnswerGateHandoffTest,ReActAgentNewLoopE2ETest,ReActAgentStructuredOutputExternalToolTest,ActivePointsResolverTest,InvocationRecorderAtomicFactTest'
TESTS="$TESTS,DurableRuntimeTest,ExecutionRecoveryTest,SessionStreamEventTest,WorkerRuntimeTest,QueuedExecutorTest,ToolkitTest,ToolExecutorTest,ProgressiveToolResultTest"
TESTS="$TESTS,ReActAgentModelSelectionTest,RecordedModelRequestsTest,ReActAgentFailoverBoundaryTest,GenerateOptionsTest,OpenAIChatModelStreamingRetryTest,HarnessAgentOverflowRecoveryTest,AgentScopeAdapterTest,HarnessExternalToolProcessRecoveryTest"
TESTS="$TESTS,DurableWorkspaceStoreTest,HarnessAgentTest,HarnessContextBudgetTest,CompositeFilesystemRoutingTest,CompositeFilesystemTest,FilesystemDeleteMoveExistsTest,LocalFilesystemTest,ProjectAwareOverlayTest"
TESTS="$TESTS,RemoteFilesystemBoundaryTest,RemoteFilesystemCASTest,RemoteFilesystemGrepTest,RemoteFilesystemKeyShapeTest,RemoteFilesystemSpecTest,RemoteFilesystemTransferBoundaryTest,StoreJournalStorageTest"
mvn -pl agentscope-extensions/agentscope-extensions-model/agentscope-extensions-model-openai,agentscope-durable/durable-adapters/durable-adapter-harness-agentscope -am \
  -Dtest="$TESTS" -Dsurefire.failIfNoSpecifiedTests=false test
mvn -pl :agentscope-durable-example-super-agent -am package \
  -Dtest=SuperAgentExampleTest -Dsurefire.failIfNoSpecifiedTests=false
```

上面省略本机离线缓存的路径与参数。另用同一目录依次运行 `dispatch → resume → resume`，结果见[第 12 章](12-应用装配实战.md)。未执行上游全仓 `clean verify`、在线模型调用或多节点部署验收。
