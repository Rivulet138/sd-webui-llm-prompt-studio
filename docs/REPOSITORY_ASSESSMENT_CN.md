# 仓库取证、评估与改进方案


## 状态更新（2026-12-20）

下方 F01–F04、风险表及分阶段方案记录的是 2026-12-19 所审源码快照中的历史发现。按当前工作树重新核对后，F01–F04 均已修复并有针对性回归覆盖。请以本节和本轮测试结果判断当前状态，不要把历史问题列表视为仍未修复的清单。

- 固定 Prompt 的权重分组解析、Python/浏览器去重、Native Cache 追加/标记插入及多标记替换行为已覆盖。Native Cache 的 Loader 拒绝测试覆盖 txt2img 与 img2img、不同 LoRA、缺省 Loader、LyCORIS 和 Hypernetwork，并验证失败时不推进游标。
- 凭据文件损坏、非对象 JSON 和读取失败不再作为空配置静默处理，避免保存时覆盖原文件。
- 服务端队列在退出检查与并发入队之间增加了确定性事件屏障回归，验证待处理项会启动新的 worker。
- 当前 Python 全量测试为 554 项通过。Node 自动循环测试为 79 项通过。Ruff 正确性检查、JavaScript 语法检查和 `git diff --check` 通过。
- UI 面板使用统一卡片边框、圆角、间距与标题交互；删除了重复 hover 声明和没有挂载控件的危险面板样式。按钮主次仍由现有类控制。本轮未执行 Forge 真实页面的最终截图验收。
- 剩余边界主要是宿主集成证据。尤其 img2img 多输入图与缓存 Prompt 的逐图映射尚无 Forge 实测或自动化覆盖。现有代码/模拟测试不能证明该组合在宿主中正确或错误，需按当前安装的 Forge 版本做低风险手工烟测后再扩大支持声明。


## 结论摘要

当前插件已经具备较完整的生成、缓存、服务端队列、本地反推与取消恢复能力，也有较多针对历史问题的回归测试。当前最重要的质量缺口集中在 Prompt 语法保护、不同执行路径的组合契约，以及真实 Forge 集成验证。

本轮确认 4 项可复现问题，其中权重分组损坏和原生缓存重复应优先修复。现有自动化测试全部通过，但不能据此认定这 4 项缺陷已解决。建议先修复行为边界，再补集成验证，最后逐步拆分大型模块。当前建议为 REQUEST CHANGES，未给出可合并或生产发布批准。

## 1. 证据范围及限制

- 基准提交为 `e83b35c1ed986223f10cd9a36be82ea16d8f59cb`，审查对象是该提交加当前未提交工作树。
- 初始有 13 个已跟踪文件发生变化，另有上一轮的审查文档和共享测试样例未跟踪。当前差异不能全部归属于某一轮改动。
- 对 137 个已跟踪文件记录完整 SHA-256。另记录两个未跟踪输入的摘要。清单包含静态资源，不代表逐行审查每条词库内容。
- 可执行文件清单为 scripts 下 11 个 Python 文件共 12604 行、javascript 下 3 个文件共 1960 行、tools 下 1 个文件共 57 行。tests 下 39 个代码或数据文件共 10336 行。
- 内容核对重点覆盖入口注册、核心存储与凭据、HTTP请求、生成重试、双端组合、原生缓存、服务端队列、图片反推、补丁工具、主要测试夹具、README、开发文档及当前差异。该范围不构成所有分支的形式化验证。
- 未读取 `user` 内的数据库或真实凭据，未加载模型权重、未调用付费模型、未启动生图、未修改宿主安装和业务代码。
- 新增取证文档、源码指纹和合成数据复现脚本。它们是本轮唯一持久化写入。
- 两位独立代理成功返回交叉审查结果，但无法直接使用主机文件工具。代理结论仅基于主代理提供的源码片段和复现结果，不能视作完整的独立全仓复核。代理曾将权重拆分位置误写成 UI，主代理已核对并在下文更正为 core。
- 本轮审查解释器为 Python 3.13.2，Node 为 v22.14.0。审查解释器未检出 Gradio 分发元数据，它不等同于 Forge 的实际运行环境。依赖版本详情记录在源码快照中。
- 未进行真实 Forge 页面、GPU推理、反向代理部署、实网供应商兼容性、大库压测与故障断电验证。没有可报告的行覆盖率或性能基准。

## 2. 架构及数据流

| 层次 | 当前入口与责任 | 评价 |
| --- | --- | --- |
| 宿主入口 | `llm_prompt_studio.py` 注册回调并调整模块路径和 NO_PROXY；`prompt_studio_native.py` 桥接 processing 钩子 | 入口很薄，但会改变进程级环境，应纳入宿主烟测 |
| 视图及业务 | `prompt_studio_ui.py` 同时负责视图绑定、生成、批处理、缓存、队列、HTTP注册 | 业务边界依赖大量模块级函数和状态，修改影响面较广 |
| 通用核心 | `prompt_studio_core.py` 包含数据库、凭据、模型规则、格式处理与供应商HTTP适配 | 有参数校验及资源上限，职责仍可继续拆分 |
| 生成循环 | `prompt_studio_generation.py` 注入请求、质量判定、取消及重试依赖 | 已有良好抽离基础，回调参数和结果契约尚较隐式 |
| 浏览器执行 | auto_loop.js 管理 Inline、原生提交桥、缓存游标及自动循环 | 生命周期较复杂，依赖宿主DOM及提交行为 |
| 图片反推 | wd14、tagger_models、image_batch | 本地模型发现、推理、下载和可恢复批次已有模块边界 |
| 验证 | Python单元/临时SQLite、AST抽取；Node VM/模拟DOM | 能捕捉许多回归，仍绕过部分真实导入、组件绑定与浏览器流程 |

主要生成链路有三条。

1. 工作室批量经 `_batch_generate`、`_generate`、共享生成循环、后处理，组合固定部分后写入缓存或队列。
2. Inline 经浏览器发起 API 请求，服务端返回文本，浏览器执行去重及组合后写回 Forge。
3. 原生缓存经 prepare 持久化上下文及 token，再由 Forge processing 钩子读取记录并组合。此处的组合 helper 与前两条不一致。

## 3. 已确认缺陷

优先级 P1 表示应优先修复的核心行为问题，P2 表示随后处理的一致性或恢复问题。下列结论均有合成数据复现，未推断为远程安全漏洞。

### F01 · P1 · 按逗号拆分会损坏合法权重分组

位置为 [scripts/prompt_studio_core.py 第 2417 行](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/scripts/prompt_studio_core.py#L2417) 和 [javascript/llm_prompt_studio_auto_loop.js 第 620 行](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/javascript/llm_prompt_studio_auto_loop.js#L620)，清理发生在 [scripts/prompt_studio_core.py 第 2385 行](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/scripts/prompt_studio_core.py#L2385) 与 [javascript/llm_prompt_studio_auto_loop.js 第 641 行](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/javascript/llm_prompt_studio_auto_loop.js#L641)。

```text
固定部分    (red hair, blue eyes:1.2)
模型生成    (red hair, smiling:1.2)
清理结果    smiling:1.2)
最终组合    (red hair, blue eyes:1.2), smiling:1.2)
```

两段原始文本的括号均配对。直接按逗号拆分后，共同前段 `(red hair` 被删掉，剩下孤立右括号。这会改变权重语义，也可能影响后续解析。Python与JavaScript均已复现。

改进方案为实现认识括号层级和转义字符的分隔规则，仅在顶层逗号或明确换行边界拆分。将权重分组作为整体保留，无法安全判断时保留原生成内容。无需引入新依赖。

验收须覆盖嵌套权重、方括号调度、转义逗号、LoRA、字面括号、自然语言逗号和不完整模型输出。所有合法输入经去重后仍保持结构完整，固定部分字节不变。

### F02 · P1 · 原生缓存追加仍可重复固定内容

位置为 [scripts/prompt_studio_native_cache.py 第 12 行](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/scripts/prompt_studio_native_cache.py#L12)，实际调用位于 [scripts/prompt_studio_ui.py 第 5106 行](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/scripts/prompt_studio_ui.py#L5106)，浏览器对应 [javascript/llm_prompt_studio_auto_loop.js 第 666 行](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/javascript/llm_prompt_studio_auto_loop.js#L666)。

```text
固定部分        masterpiece
缓存内容        masterpiece, cat
原生缓存结果    masterpiece, masterpiece, cat
Inline结果      masterpiece, cat
```

原始库和处理结果库记录均可进入原生注入路径，因此这项差异有实际调用链。上一轮修复覆盖了批量与 Inline，仍未覆盖全部组合入口。替换模式直接采用缓存内容符合现有契约，无需对它强行去重。

改进方案为在 F01 修复后，让三条路径复用同一组组合规则和共享样例。同步定义追加方向、固定内容、空补充、权重别名和换行的语义。Python可共享纯helper，JavaScript以相同fixture约束。

验收时同一输入在批量、Inline、原生缓存三条路径追加一次，标签不会因路径选择而重复，LoRA与固定权重保持不变。刻意保留的重复强调应明确排除在自动清理之外。

### F03 · P2 · 多个插入标记的替换次数不一致

位置为 [scripts/prompt_studio_native_cache.py 第 12 行](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/scripts/prompt_studio_native_cache.py#L12) 与 [javascript/llm_prompt_studio_auto_loop.js 第 666 行](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/javascript/llm_prompt_studio_auto_loop.js#L666)。

```text
基础内容        {{LLM}}, {{LLM}}
新增内容        cat
原生缓存结果    cat, cat
Inline结果      cat, {{LLM}}
```

Python替换所有标记，JavaScript仅替换首个。这里的确定问题是契约不一致，目前不能仅凭代码决定用户期待的替换次数。

建议明确采用单标记、首个或全部替换中的一种，并统一服务端和前端。推荐新增配置前先考虑限制为一个标记，遇到多个时给出可理解的错误。此建议属于待实施的产品选择，并非当前要求。

验收覆盖零个、一个、多个标记和空补充，前后端结果或错误一致。

### F04 · P2 · 损坏凭据文件被视为空配置，随后保存会覆盖原文件

位置为 [scripts/prompt_studio_core.py 第 1902 行](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/scripts/prompt_studio_core.py#L1902) 和 [scripts/prompt_studio_core.py 第 1926 行](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/scripts/prompt_studio_core.py#L1926)。

复现仅在临时目录创建 `{broken`，`load()` 返回空字典，随后保存一个合成服务配置，损坏原文被新文件替换。文件不存在、权限或磁盘读取失败、JSON损坏当前共用空配置分支。

影响为既有文件失去原始取证和人工恢复机会，其他服务条目可能丢失。未观察到真实凭据已经损坏，也未读取真实密钥。

建议只将文件不存在作为空配置。其他失败向UI返回脱敏错误并阻止覆盖，提供显式备份和恢复流程。保留当前原子替换机制，并验证临时文件与目标文件在本机的实际访问权限。

验收覆盖缺失文件、损坏JSON、读取失败、写入失败和正常多服务保存，失败时原文件保持不变。

## 4. 条件风险与待补证事项

| 编号 | 风险及证据 | 当前判定 | 所需验证与建议 |
| --- | --- | --- | --- |
| R01 | API未配置认证时接受回环客户端，见 [scripts/prompt_studio_ui.py 第 6957 行](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/scripts/prompt_studio_ui.py#L6957) | 本地反向代理可能改变应用看到的来源地址，未证实存在远程越权 | 验证直连、代理及转发头链路，远程部署显式使用宿主认证；不能仅靠回环判断替代部署边界 |
| R02 | 入队在 [scripts/prompt_studio_ui.py 第 1536 行](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/scripts/prompt_studio_ui.py#L1536) 每次生成新batch_id，未见请求级幂等键；DB内部支持job id去重 | 重复HTTP提交可能生成多个批次，前端防双击不足以定义服务端幂等 | 增加带设置摘要的请求标识和结果查询，测试超时重发、双客户端及不同请求复用同键 |
| R03 | worker在 [scripts/prompt_studio_ui.py 第 1416 行](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/scripts/prompt_studio_ui.py#L1416) 空闲后退出，启动检查在 [scripts/prompt_studio_ui.py 第 1483 行](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/scripts/prompt_studio_ui.py#L1483) | 入队与线程退出边界存在竞态候选，尚未用确定性调度复现 | 用屏障暂停线程于退出前，完成入队及alive检查后再退出，验证待处理任务不会滞留；必要时用同一生命周期锁串行化 |
| R04 | 原生prepare允许最多100000条，见 [scripts/prompt_studio_ui.py 第 4986 行](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/scripts/prompt_studio_ui.py#L4986)；列表、上下文JSON及Prompt展开会持有多份文本 | 有条数上限，但未见对应总字节预算，未做大规模内存测量 | 同时限制记录数与总字节，分页或分块准备，并在压力测试中记录峰值内存、准备耗时及取消延迟 |
| R05 | 参数白名单存在，但多个入口仍接收无结构dict、手工转换及不同错误分支 | 不能认定所有非法输入均会返回一致4xx | 对类型、长度、数值范围及非有限数执行契约测试，建立统一错误码和字段级错误 |
| R06 | 凭据JSON原子落盘并尝试chmod，见 [scripts/prompt_studio_core.py 第 1911 行](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/scripts/prompt_studio_core.py#L1911) | 这些措施不能证明当前Windows ACL满足预期，未检查真实凭据文件 | 使用临时文件测试实际权限、备份、同步目录及日志脱敏，按部署威胁模型决定是否接入系统凭据库 |
| R07 | 动态模板、模型规则、多样性重试和技术标记约束均影响输出 | 单元测试不能量化真实模型的遵循率或质量 | 固定脱敏样例集，分别统计固定内容保留率、语法完整率、额外请求数及人工画面一致性；由用户批准后再运行有费用评测 |

## 5. 已有保护与值得保留的实现

- HTTP路由共享授权依赖，现有片段没有显示遗漏挂载。生成API限制连接Provider和endpoint与已保存连接一致。
- HTTP响应读取有4 MiB限制，数据库导入有64 MiB和100000条限制，服务端未完成队列有5000条容量限制。
- `StudioDB._connection` 对事务失败回滚。队列认领与原生游标提交使用事务和状态检查，已有临时SQLite并发与终态幂等测试。
- 原始缓存和处理结果分库，备份有数量、年龄及总量限制。
- 图片目录扫描避免跟随子目录链接，图片批次有运行锁、取消和逐项状态记录。
- 模型下载目录有固定revision和下载锁。这里确认的是代码设计，尚未执行实网下载验收。
- Gradio补丁检查匹配次数，有备份和恢复时的内容校验。已有4个测试覆盖重复应用、恢复、错误目标和备份冲突。改进重点是实际宿主兼容验证，不应重复建设这些已存在的保护。
- 共享去重fixtures和生成循环抽离应继续使用，避免修复时取消已有测试或重新复制业务逻辑。

## 6. 架构与工程评估

| 维度 | 评价 | 主要依据与方向 |
| --- | --- | --- |
| 功能完整性 | 功能较完整，边界一致性不足 | 三条组合路径和多种处理模式的语义仍有分叉 |
| 数据可靠性 | 有事务与恢复基础，异常恢复仍需补齐 | 凭据错误分支、队列生命周期和故障测试 |
| 测试质量 | 局部回归较强，真实集成证据不足 | AST抽取与VM模拟绕过导入、Gradio绑定及实际浏览器提交 |
| 安全边界 | 有基础保护，部署条件仍未验证 | 认证、资源限制、密钥隔离存在，反代和ACL证据缺失 |
| 可维护性 | 主要职责集中，扩展成本偏高 | UI模块8192行，on_ui_tabs1115行，StudioDB1156行；问题在职责与共享状态，不只在行数 |
| 发布复现 | 缺少仓库内统一入口 | 未发现受跟踪的CI工作流、依赖/兼容矩阵、Ruff配置或类型检查配置；缺少LICENSE文件 |
| 性能 | 当前无法评级 | 没有真实大库、图片和模型负载测量，避免凭行数推断性能 |

建议保留现有文件入口作为兼容适配，逐步抽离生成服务、组合规则、队列调度、缓存应用及视图绑定。对 generation 的多回调接口补充类型约定，业务接口稳定后再考虑依赖容器。无需立即引入复杂框架。

缺少扩展自身requirements文件并不自动构成运行错误，因为插件复用宿主依赖。先说明宿主及可选依赖版本和支持范围，避免无差别固定依赖破坏Forge环境。开源分发前应明确许可，不应自行替仓库选择许可证。

## 7. 本轮验证记录

| 检查 | 本轮结果 |
| --- | --- |
| `python -m pytest -q` | 531 passed，779 subtests passed，256.15秒 |
| `node tests/test_auto_loop.cjs` | 78 passed |
| `node tests/test_gradio_inputs.cjs` | 5 passed |
| `python -m compileall -q scripts tests tools` | 通过 |
| 三个生产JavaScript文件的 `node --check` | 通过 |
| `git diff --check` | 通过，另有原有文件LF/CRLF提示 |
| `ruff check scripts tests tools --output-format json` | 非零退出，37项，36项I001导入排序，1项S102动态exec |
| `ruff check --isolated --select E9,F63,F7,F82 scripts tests tools` | 通过，结果为空数组 |
| 合成数据缺陷复现 | F01–F04均已记录 |
| 真实Forge导入、浏览器、GPU及反代 | 未执行 |

第一条Ruff使用当前环境的有效配置，仓库内未发现对应配置，结果不能直接当作仓库既定质量门禁。S102来自测试夹具的动态执行，单项告警不等同于可利用漏洞。建议明确项目规则后逐步收敛导入顺序，避免在本轮无行为审查中批量格式化。

本轮尝试查询Context7以核对Ruff命令文档，服务返回API key错误，因此没有取得外部官方文档。命令执行结果以本机实际输出为依据，没有据此作版本兼容性保证。

## 8. 分阶段改进方案与验收

### 第一阶段 · 修复已确认边界问题

建议次序为F01、F02、F03、F04。先把复现加入正式回归，再修改实现。权重分组修复完成后才扩展去重到原生缓存，避免把已有误删传播到更多入口。

交付应包含共享组合案例、三个调用路径集成测试、凭据恢复测试及更新后的规则说明。验收为合法语法保持完整、固定片段保持原文、不同路径结果一致、错误保存不覆盖原文件，并跑全量现有测试。

### 第二阶段 · 固化请求及任务契约

定义生成请求和返回字段、请求标识、游标、取消、超时、终态及请求级幂等。针对R02和R03写确定性并发测试，对R04和R05建立资源及字段边界。

验收包括重复提交只创建预期批次、取消后无额外写入、乱序响应不覆盖新状态、线程退出时入队任务可继续消费、刷新后可恢复或明确告知终态。

### 第三阶段 · 补齐宿主集成及发布门禁

记录实际支持的Forge提交、Python、Gradio及可选反推依赖，新增可在临时环境执行的模块导入与路由注册测试，并在真实Forge上跑少量端到端流程。配置仓库级CI，串联现有Python、Node、语法及静态检查。

验收矩阵包括首次安装、升级、模板关闭/开启、四种写入方式、缓存为空、取消重试、原生Generate、页面刷新、队列恢复、补丁应用与还原。支持版本以实际运行结果为准。

### 第四阶段 · 有回归保护地拆分大型模块

保持对外入口和协议不变，每次迁移一个职责。先组合规则与业务服务，再队列/缓存和HTTP适配，最后按页面拆视图。数据库按存储职责划分，保留现有事务边界。

验收为现有测试通过、新模块能直接导入测试、减少AST提取依赖、无新增循环导入、无宿主可见行为变化。不要同时重写UI、数据库模式和协议。

### 第五阶段 · 依据测量优化质量与性能

建立小库/大库、短文本/长文本、单张/批量的基准，记录延迟、峰值内存、数据库查询耗时、取消响应和重试放大。输出质量分别衡量文本重复、语法完整、固定条件保留和实际画面，而不是用单个相似度分数代替全部质量。

未取得性能数据前不建议引入缓存层或数据库连接池。涉及真实模型费用及生产迁移的操作应单独授权执行。

## 9. 可复核附件及审查状态

- [docs/audit-2026-12-19/source_snapshot.json](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/docs/audit-2026-12-19/source_snapshot.json) 提供基准提交、源码指纹、工作区状态、行数及审查解释器依赖元数据。
- [docs/audit-2026-12-19/reproduce_findings.py](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/docs/audit-2026-12-19/reproduce_findings.py) 为可直接运行的只读复现脚本，凭据测试仅使用临时目录和合成字符串。
- [docs/audit-2026-12-19/reproductions-python.json](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/docs/audit-2026-12-19/reproductions-python.json) 与 [docs/audit-2026-12-19/reproductions-javascript.json](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/docs/audit-2026-12-19/reproductions-javascript.json) 保存Python及浏览器helper的实际输出。
- [docs/audit-2026-12-19/pytest.txt](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/docs/audit-2026-12-19/pytest.txt)、[docs/audit-2026-12-19/node.txt](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/docs/audit-2026-12-19/node.txt)、[docs/audit-2026-12-19/gradio-inputs.txt](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/docs/audit-2026-12-19/gradio-inputs.txt) 保存本轮完整测试输出。
- [docs/audit-2026-12-19/ruff.json](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/docs/audit-2026-12-19/ruff.json) 与 [docs/audit-2026-12-19/ruff-correctness.json](E:/sd-webui-forge-neo/extensions/sd-webui-llm-prompt-studio/docs/audit-2026-12-19/ruff-correctness.json) 保存静态检查结果。

审查状态为已完成本轮取证与评估，确认问题未修复，真实宿主验证未完成。两位代理均已返回限定片段范围的评估，完整独立全仓审查仍不可用。当前结论绑定源码快照，后续业务代码变化后应重新验证相关项。本文没有修改或替用户决定标记替换语义、许可证、依赖版本及部署策略。
