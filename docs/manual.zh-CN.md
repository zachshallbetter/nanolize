# nanolize

[English](manual.md) | [简体中文](manual.zh-CN.md)

nanolize 帮助 coding agent 编写更小、理解、诊断、修改和运行成本更低的实现。统一流程是：**选择功能范围，再根据功能契约独立重写**。保留全部功能和删减部分功能使用同一执行流程；代码量软目标使用同一固定分词器统计源码与配置的总 token 数；物理行数仅供参考。agent 在新代码上完成任务要消耗多少，作业不测量：这由一个可选的独立工具来测，它可以用在任意两份代码上（见[衡量 agent 在两份代码上完成任务的消耗](#衡量-agent-在两份代码上完成任务的消耗)）。

| 用户控制项 | 含义 |
| --- | --- |
| **功能选择** | 默认选中基础核心及必要依赖。“核心功能 / 全部功能”是快捷选择，用户仍可逐项增选或取消非基础功能。 |

代码量由系统自动优化。初始软目标为原版源码与配置总 tokens 的 50%，功能修复可超过目标。网页不提供代码量输入框或滑块；高级 CLI/API 仍可用 `--retain` / `retain_percent` 覆盖初始比例。

实现 agent 从新的上下文与空实现工作区开始，接收所选功能契约及其私有知识包，不接收原版的测试或 Git 历史。从第一次调用起它就可以查阅原版源码：每次调用以只读方式借到它负责的功能、这些功能依赖的功能以及它们的上级功能的生产源码（连同源码旁边的资源文件），从不包含测试。它据此写出自己的代码，不照抄；修复时还会得知失败用例的断言比较了哪两个值。因此检查通过说明的是行为保住了，而不是“没看过原版也做对了”：交付结果和报告会写明每次调用借了多少文件、打开了多少，报告还会写明交付的代码与原版逐行重合多少。公开功能图帮助用户选择范围；私有知识包向 agent 提供接口、行为约束、依赖与明确的未知项。独立验证方保留原始测试和行为基线。提交后，所有选定功能都是必须满足的要求；不能因为代码量未达标就继续删功能。

`required` 只表示始终不可取消的基础功能，不表示本次选中了什么。点击“全部功能”不会改变这个标记。必要依赖随所选功能联动保护；取消使用它的功能后，可以取消该依赖。保护的是功能和行为，原始文件和架构仍可重写或合并。Agent 应按实际用途拆开过粗的入口，例如推理 CLI 与训练、语音子命令；共享文件或 import 不自动等于功能依赖，不需要用户逐项审核或主观重要性评分。

默认流程选择核心；明确要求全保留时可用 `plan --scope all`、`review --scope all`，Python/MCP 使用 `scope_preset="all"`。显式 `excluded=[]` 保持全部选中的自定义/已保存范围；默认核心模式可用 `locked=["功能ID"]` 增加功能及依赖。已有 schema-3 导出选择会原样重算，不能被新的默认值覆盖。CLI 的 `--selection` 与 `--scope` 不能同时使用。

Submit 后只验收、修复最终保留功能及必要依赖。未选功能不运行验收、不计入通过率；混合测试应在冻结原版基线前拆出保留范围的断言。

最终报告同时展示完整原版、所选范围的原版估算量、重构后实测量，统一按源码＋配置 tokens 统计。删减范围与重构精简分开报告。共享文件只计一次，原版配置全部计入所选范围估算；无法精确归属的部分明确标注为估算。整体缩减和范围内重构缩减使用不同分母，百分比不能相加。

```mermaid
flowchart LR
  A[接入仓库与静态盘点] --> B[Agent 建立功能树和验证映射]
  B --> C[选择功能]
  C --> S[在已配置的实时审阅中点击 Submit & start]
  S --> D[审查测试范围并冻结原版基线]
  D --> E[新 Agent 根据所选功能契约重写]
  E --> G[运行已配置的候选与安装检查]
  G --> F[原版对照与来源检查]
  F -->|确认回归| R[局部修复允许增码，定向重测]
  R --> F
  F -->|修复停滞或用尽调用次数、时间| W[恢复失败最少的候选并完整重验]
  W -->|delivered_with_failures，列出未通过的测试| H
  F -->|完整行为验收通过| K[保存已通过检查的生成版本]
  K --> H[生成绑定版本的功能报告]
  H --> I[发布到配置的报告仓库]
```

CLI、MCP 和 [simplify-code Skill](../skills/simplify-code/SKILL.md) 使用同一套 Python 核心。插件的组织形式参考 [REA](https://github.com/morluto/rea)。静态盘点和规划不调用模型。经过授权的实时审阅服务会在网页提交后启动配置好的 coding agent；源码分支只有显式设置发布 remote 才会 push，nanolize 不会合并结果分支。验证结束后还会生成功能图报告网站；配置报告仓库后会自动发布。

## 版本绑定的工作流程

<!-- NANOLIZE_WORKFLOW:start -->
| 阶段 | 工具 | 完成条件 |
| --- | --- | --- |
| 发现与诊断 | `discover_evidence`, `inspect_evidence`, `build_code_index`, `plan_capabilities`, `build_agent_knowledge`, `open_input_branch`, `propose_contract`, `bind_understanding`, `task_doctor`, `try_runners`, `design_leaf_tests` | 静态证据具有可追溯身份。能建结构索引时，由 nanolize 在该提交的副本上构建。第一版清单先按草稿规划一次，改掉范围核对指出的问题。把 Python 项目的清单转换成只固定对外约定的格式；要保留原版结构时，改为构建绑定源码与功能语义的私有行为知识；然后把审查过的清单绑定到索引。未明确的行为保留为未知；没有索引的运行会明确说明。 |
| 选择功能范围 | `plan_capabilities`, `discover_performance_claims`, `start_execution_review`, `submit_execution_review` | 展示完整功能图，默认选中核心及必要依赖；快捷按钮和逐项选择决定范围；网页不要求输入代码量目标。内部默认以源码与配置总 tokens 的 50% 为初始软目标，CLI/API 可以覆盖。实时审阅默认只在本机提供，带可执行的 Submit；加上 `public=True` 才公开，访问者无需 ChatGPT 登录。要求性能验收时，先找出项目自己对性能的说明和自带的基准，写成带出处的性能声明列表，随该选项交给审阅服务；提交之前页面会列出这份列表。明确选择的静态导出与报告快照保持只读。 |
| 冻结所选原版契约 | `audit_check_scope`, `capture_capability_baseline`, `export_verification_bundle`, `export_agent_knowledge` | 审计所选覆盖及混合检查、跨范围知识契约的适配。冻结原版行为与所选知识包（只含功能图陈述的内容，不含代码），要求可用输出契约及保留检查在原版通过。默认同时检查叶子节点测试有效性（用例报告、重复运行、叶节点敲除），为没有有效测试的选中叶节点（以及有构建外壳的 C/C++、Rust、Go 叶节点中测试有效但没有敲除证据的那些）设计测试，并带着这些测试重新采集基线；缺口只给出警告；严格模式下每个选中的叶节点都必须有有效测试。 |
| 重写所选功能图 | `query_agent_knowledge`, `execution_job_status`, `cancel_execution_job` | 新的已授权 runner 在空的实现工作区按需查询所选行为知识，并可阅读它负责的功能的原版源码（每次调用只读借阅，从不包含测试），但不得照抄代码。全局约束始终适用，未知项明确保留，原结构关系不约束新架构；所有修复期间保持范围固定。 每轮修复保留类型、输入检查、诊断提示、自动行为和旧格式契约，避免明显变慢及自创配置语言；功能优先于代码量：修复时允许局部增码，行为验收前推迟无关精简。 |
| 验证与修复 | `verify_capability_scope`, `verify_verification_bundle`, `check_installation` | 实时任务与独立验证、报告入口默认修复已完成比较发现的行为失败，除非明确禁用。使用独立候选分支、冻结的原版契约和从不接触测试的实现方；每次作者调用（包括修复）都可以阅读它负责的功能的原版源码，交付结果会写明借阅了什么，报告会写明交付的代码与原版重合多少；先定向重测失败及依赖相关检查，再执行全部保留检查完成验收；未重测项目记为未运行，不能沿用旧版通过结果。缺少修复上下文时明确阻止修复；未运行的检查以及不稳定或失败的原版检查保留为缺口；原版通过而候选超时、或超出原版未超出的输出上限的检查，按原版在该检查中通过的全部测试计为失败。连续 3 轮失败测试数未减少、达到显式调用次数上限、达到实时任务的行为修复次数上限（默认 6 次）、剩余时间不足以再调用实现方或只剩无结论的检查时停止修复；不再调用实现方，恢复已保存的验收通过候选，否则恢复失败最少的候选，只恢复一次并重新完整验证。owner 打开性能验收时（默认关闭），行为验收通过的候选还要在冻结阶段为项目自己声明的性能（设置里的性能声明列表和清单里的命令声明；两者都没有时不做性能验收）设计并验证过的基准上、以及清单里声明的项目自有基准命令上与原版对比：两者在同一台机器的同一批次里交替运行；慢于容差的候选进入性能修复（默认最多 2 次，与行为修复、优化分开计数），仍不达标则带缺口 performance_not_preserved 交付，不算失败。 |
| 保留通过验收的版本 | `execution_job_status`, `cancel_execution_job`, `resume_execution_job` | 完整行为验收通过后保留生成版本，停止仅为压缩比例追加的优化。功能修复可超过软目标；如实报告实际代码量，未达比例不阻止交付。沿用功能修复、优化及资源限制。 |
| 交付或恢复 | `create_run_report`, `publish_report_site`, `report_publication_status`, `resume_execution_job`, `cleanup_execution_job`, `close_input_branch` | 生成报告前完成符合条件的默认修复，或记录禁用、阻塞、停止原因。报告绑定实际候选及其证据，保留此前失败与缺口。修复在全部检查通过前停止时（停滞、达到调用次数上限或行为修复次数上限、时间不足或留下结果不确定的检查），以 `delivered_with_failures` 交付失败最少的候选，并仅向 owner 列出其未通过的测试；该状态为最终状态，源码分支发布被阻止。仅发布安全的只读站点，经匿名访问核实才返回公开链接，并保留本地恢复材料。 用源码与配置 tokens 分开展示整体缩减和所选范围内的重构缩减；共享文件与配置的归属明确标为估算。 报告先给出独立的功能与代码量摘要，紧接原生交互图；详细测量和修复历史置于图后并折叠，不把整份报告嵌入固定高度 iframe。 |
<!-- NANOLIZE_WORKFLOW:end -->

**功能优先于代码量。** 首次重写以内部软目标指导精简；修复已确认的回归时允许相关模块及必要依赖局部增码。完整行为验收通过后，不再仅为重新压到 50% 而追加优化。例如首次保留 45%、修复后保留 58%，在功能和安装验收通过后可以交付，如实报告实际减少 42% 和软目标未达。沿用配置的修复次数和资源限制，失败与未验证项目不能算通过。最终报告直接展示交互功能图，详细测量和修复历史在图下方折叠；功能验收和代码精简分别展示。

## 每轮重写和修复的要求

首次重写和后续修复使用同一份冻结指引：

- 用更少的源码与配置 tokens 实现全部已选功能。复用重复步骤，适合时批量处理同类运算。
- 删除不必要的文档和注释。先把代码写清楚，仅在没有说明会产生误解时保留最短解释；必须保留的许可和署名信息继续保留。原版有两类文字属于行为，要原样照抄：保留的检查当作 doctest 运行的文档字符串示例；程序运行时自己读取的文档字符串（用来打印帮助或从中解析选项），以及与它拼接在一起的字符串常量。
- 保持原有调用方式、支持的输入、承诺的结果和自动行为。保留输入检查、准确错误提示，以及使用、发现失败和追查原因所需的输出、警告和日志；保留已有参数与返回值类型注解。
- 由独立验证方在新实现上测试旧文件和旧调用方式。兼容契约满足时可以省去旧实现的专用兼容代码；原实现和测试资源仍归验证方所有：重写 agent 每次调用只以只读方式借到它负责的功能的原版源码，测试资源从不给它。
- 按实际数据规模验证性能，不能为缩短代码而明显变慢；缺少性能或兼容验证证据时明确记录缺口。实时任务只有在 owner 打开性能验收时才测量性能（`--performance on`，默认关闭，见[从网页提交并启动实时任务](#从网页提交并启动实时任务)）。
- 不得自创配置规则、操作符表或专用解释器，把实现藏进数据。原有面向用户的格式仍须兼容，其源码和配置也须计入预算。

这里的代码 tokens 是仓库静态内容大小，不是模型调用消耗的输入输出 tokens。有限测试通过不代表已证明全部功能等价。

固定分词器的词表随 nanolize 一起分发（[`src/nanolize/tokenizer/`](../src/nanolize/tokenizer/README.md)），使用前按 SHA-256 校验，统计体积时不下载任何内容，也不需要缓存；词表缺失或被改动时明确报错，不切换计数规则。

## 1. 安装与快速体验

需要 Python 3.11+ 和 Git。从 clone 安装 main（评审尚未合并的修改时，先 checkout 对应分支再安装）：

```bash
git clone --branch main https://github.com/NVlabs/nanolize.git nanolize
cd nanolize
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
nanolize --help
```

安装包和 CLI 命令均为 `nanolize`，Python 包名为 `nanolize`；
`python -m nanolize` 可运行同一 CLI。环境变量使用 `NANOLIZE_`
前缀，生成的本地状态保存在 `.nanolize/`。

更新已有安装时，请重新安装本 checkout，并同步修改命令路径、Python 导入、MCP 配置
和环境变量。使用新的状态目录重新生成审阅页面。已有页面、任务检查点和验证记录不会
自动迁移或改写名称；应保留历史证据，并使用与记录匹配的运行版本完成已有任务。

先运行无需模型、GPU、训练数据或外部服务的完整演示：

```bash
python examples/run_capability_demo.py
python examples/run_demo.py
python examples/run_understanding_demo.py
python examples/run_understanding_delivery_demo.py
python examples/run_graph_rewrite_demo.py
```

第一个演示在新临时目录建立词频项目，保留计数与共享归一化、删除可选报告功能，再故意引入边界错误以确认工具能发现回归。原始测试保持不变，终端会输出功能树和结果文件地址。第二个演示验证保持全部行为的简化。第三个演示把一个小样例项目的已审功能清单绑定到这个项目的结构索引记录上，保留被去掉的功能和保留的功能共用的代码，导出并重新计算同一范围，再对照原版检查验证 nano 版本；它读取的是记录，不启动建索引的工具，也不调用模型。

前四个示例使用合成候选验证分析和检查流程，graph rewrite 示例实际运行实时实现流水线。它们不是 Detectron2、accelerate 或 ComfyUI 的精度 benchmark。

这份记录是固定版本的工具为样例项目（`examples/structure_index/`）写出的索引。`scripts/verify_codegraph_integration.py` 用真实的工具把这个索引重建一遍并和记录比较；它在[换钉住的版本之前](structure-index.md#how-the-pin-is-moved)和某个平台第一次使用之前手工运行，演示和测试都不需要这个工具。钉住的这个版本在 Linux arm64 上实际运行过（安装，以及在真实项目上建索引）；在 Linux x86-64 和 macOS（arm64 和 x86-64）上由“手动启动的固定工具核对”（一个要人手动启动的 CI 作业）各运行过一次，没有在真实项目上运行过（见[准备固定版本的工具](structure-index.md#prepare-the-pinned-tool)）。

graph rewrite 演示使用固定的离线 writer，实际运行完整执行流程：保留两项文本功能，确认实现工作区起始时只有契约和知识包（没有原测试和 Git 历史，原版源码也只有每次调用以只读方式借到的文件），冻结输出比较，并在全新环境构建、安装真实 wheel。这个合成例子在保留全部已声明功能的前提下达到 50% 源码目标。它验证 harness 的流程连接，不代表 LLM 能重写任意仓库的质量。

## 2. 在 coding agent 中使用

安装 Python 包后，按 [Codex 插件配置](../.codex-plugin/mcp.json)、[Claude 插件配置](../.claude-plugin/plugin.json) 或 [Antigravity 插件配置](../.antigravity-plugin/plugin.json)（[mcp_config.json](../mcp_config.json)）接入。通用 MCP 启动命令为：

```bash
nanolize serve
```

配置文件的 `command` 可以指向安装 nanolize 的环境，例如 `/absolute/path/to/nanolize/.venv/bin/nanolize`，参数为 `["serve"]`。目标仓库的运行环境可以与 nanolize 自身环境不同。

给 Agent 的任务可以这样写：

> 使用 nanolize 根据这个仓库的功能 graph 编写更小的实现。展示完整功能图，默认选中核心及必要依赖，让我增选或快捷全选；目标为原版源码与配置总 tokens 的 50%。冻结所选功能的原版行为，再让新的实现 agent 只根据功能契约重写。验证方保留原始测试，对照行为并验证全新安装，最后报告实际代码量、验证缺口和结果分支。nanolize 后，将展示代码量变化和验证证据的功能图发布到我配置的报告仓库。

不熟悉项目时，可以只给比例，此时默认选中可用核心及必要依赖。理解 agent 应依据项目承诺、示例、实现和调用者解释功能与依赖；用户可以增选可选模块、点击“全部功能”或自定义范围。不要把目录名当成功能，也不要编造主观重要性分数。调整比例不会改变已经选择的功能范围。

### 作为 Codex 插件安装，并实时查看进度

本仓库同时是一个 Codex 插件 marketplace（[.agents/plugins/marketplace.json](../.agents/plugins/marketplace.json)）。先安装匹配版本的 Python 运行时，确保 Codex 使用的 `PATH` 中有 `nanolize`，再添加 marketplace 和插件：

```bash
python -m pip install /path/to/nanolize          # 插件 MCP server 所需的运行时
codex plugin marketplace add https://github.com/NVlabs/nanolize.git
codex plugin add nanolize@nanolize
```

本地 marketplace 会被整个目录复制，请从干净的 clone 添加，不要直接用存放环境或实验数据的工作目录。

Codex 对插件的工具和对其他 MCP 工具一样套用自己的审批策略，被它拒绝的调用到不了 nanolize。加了 `unattended=on` 的运行没有人回答询问，所以开始之前先在 Codex 里放行 `nanolize` 这个 server 的工具（Codex 自己关于 MCP 工具调用审批的设置）。一次运行会调用、并且 nanolize 自己标注为“会执行”或“会访问本机之外”的工具（工具注解里的 `destructiveHint` 或 `openWorldHint`）有：`prepare_test_environment`（安装依赖包）、`build_code_index`（第一次会下载固定版本的工具）、`task_doctor`（向调度器询问有哪些分区，不改动任何东西）、`try_runners` 和 `start_execution_review`（启动进程、调用 runner）、`capture_capability_baseline`（提交评审前对检查的试跑）、`submit_execution_review`（只在无人值守时用）、`resume_execution_job`、`cancel_execution_job` 和 `cleanup_execution_job`（job 暂停或放弃时用）、两个查状态的工具 `run_dashboard_status` 和 `execution_job_status`（会查看 job 的工作进程，工作进程交给调度器运行时会询问调度器），`close_input_branch`（交付之后按你的要求移除这次运行的输入工作树，分支保留），以及 `stop_nanolize_processes`（`$nanolize stop`）。另有两个工具没有这样的标注，但会往仓库里写：`open_input_branch` 建立这次运行的输入分支和它的工作树，并在上面提交；`propose_contract` 把恢复出来的测试文件写进这个工作树。一次运行用到的其他工具只读仓库、写这次运行自己的状态和工作文件，或提供运行页面。

在仓库所在目录启动 Codex 后输入 `$nanolize tqdm`（相对当前目录的文件夹，可在后面加 `model=NAME`、`agent=claude`、`unattended=on`、`performance=on`、`parallel=on`、`pair=on`、`account=NAME`、`partition=NAME`、`qos=NAME`、`gpu_partition=NAME`、`gpu_qos=NAME`、`public=on`、`scope=all`、`index=off`、`carry=auto`、`untested=keep`，或加 `--cn` 使用中文进度页面；在 Claude Code 里输入 `/nanolize:nanolize tqdm` 并加同样的选项，见[作为 Claude Code 插件安装](#作为-claude-code-插件安装)）。作业里的 runner 默认和启动它的 agent 是同一种：Codex 的内置命令，或者通过 `nanolize.runners` 里的适配器使用 Claude Code；`agent=` 可以另行指定。在有调度器的机器上，agent 会自己找出提交检查时用的账户、分区和 QOS，也可以用 `account=`、`partition=`、`qos=` 指定（需要 GPU 的批次用 `gpu_partition=`、`gpu_qos=` 指定）；`pair=on|off` 决定这次运行是不是两个 job（主 job 和草稿 job）：不写就是一个，写 `pair=on` 才是两个；这个选项和 `carry=`、`untested=` 见下面的表。这一调用即授权本次运行安装该文件夹的运行依赖和测试依赖、把固定版本的 codegraph 下载并解压到 nanolize 自己的工具目录并在仓库的一份副本上运行它、执行声明的检查并启动 runner，以及在仓库里开一个 nanolize 自己的分支（`nanolize/input-<id>`，检出在运行状态目录下的第二个工作树里），把转换步骤恢复出来的测试文件提交到这个分支上（会说明是哪些文件、哪个提交，不会停下来询问）。你自己的分支不会多出提交，你的工作目录也不会多出文件：运行结束后，这些测试在这个分支和结果分支上（`git log nanolize/input-<id>`、`git checkout nanolize/input-<id> -- tests`）。agent 自己要补测试文件前仍会询问，补的文件也放到这个分支上（没有测试的文件夹不需要补：测试由 job 自己设计），Submit 仍由你点击。加上 `unattended=on` 时由 agent 按你给定的范围自己提交，遇到错误自己绕过并逐条记在 `issues.md` 里。需要完全控制时，输入 `Use $nanolize-run to simplify /path/to/repo`。[nanolize-run skill](../skills/nanolize-run/SKILL.md) 会先调用 `start_run_dashboard`，启动一个本地页面，显示运行的流程：现在在做什么、由谁在做（等待时写明它需要 owner 做什么，交付后写明交付了什么），运行在六个阶段（Discover、Select scope、Freeze contract、Rewrite、Verify & repair、Deliver）之间实际走过的路径（每回到更早的阶段就另起一行），此刻谁把工作交给谁（点一下可按层级查看全部 agent）、已用的预算，以及按先后排列的每一步（见 [run 页面](run-page.md)；[docs/run-page-demo.html](run-page-demo.html) 可离线回放两次真实运行，页面数据由它们的轨迹文档重建）。页面只绑定 `127.0.0.1`，在其他机器上查看时请转发端口。

其中三个选项决定一次运行是一个 job 还是两个，以及怎么处理要原样保留的代码和本机没法验证的代码：

| 选项 | 取值 | 不写时 | 含义 |
| --- | --- | --- | --- |
| `pair=` | `on` / `off` | `off`：一个 job | `on`：两个 job，主 job 冻结约定并做验证，草稿 job 同时写出第一版实现。有可用的调度器：主 job 的检查在计算节点上跑。没有装调度器：两个 job 一定都在本机跑 |
| `carry=` | `auto` / 路径（文件或文件夹，逗号分隔；可以和 `auto` 写在一起） | 这个选项什么都不保留 | 原样保留、不算进比例的文件。`auto` 是一条规则，只保留设备内核代码；路径是你点名的，例如 `carry=awq/kernels/csrc` 或 `carry=pkg/fast_path.py` |
| `untested=` | `keep` / `rewrite` / `drop` | `keep` | 本机没法验证的功能：`keep` 按原样保留（不算进比例）；`rewrite` 让作者在没有测试的情况下重写；`drop` 这一版不包含 |

**不写就是一个 job。** 一次运行默认是一个 job，在集群上也是，不管选的范围多大（以前的版本在范围较大、检查又能上计算节点时会自己拆成两个）。要两个就写 `pair=on`。有可用的调度器时和原来一样：主 job 的检查在计算节点上跑，草稿 job 的作者在本机写。没有装调度器（nanolize 服务进程的 `PATH` 上找不到 `sbatch`、`squeue`、`scancel`、`sinfo` 中的任何一个）时，两个 job 照样都在本机跑，不会因为两边的会话互相看得见、或者机器太小而拒绝。只有确认这个 job 的每一种 runner 都能放进单独的进程空间时，job 才这样做；否则（很多容器都做不到），两个 job 的每个会话都会在提示词里被告知：不要查看、也不要用信号去动不是自己启动的进程。每个 job 的第一条事件会写明是哪一种，结果里的 `pair` 写明两个 job 在哪里跑、会话之间怎么隔开、读完各会话执行过的命令后发现了什么、哪些运行因为被信号打断而重新启动过一次，以及草稿 job 在旁边工作期间主 job 有哪些关口的判定是因为超时或不稳定丢掉的。仍然会拒绝的情况和以前一样：装了调度器却用不了、Windows、选中的功能的检查声明了 GPU 而本机没有（先按 `untested=` 处理这些功能，再重新提交）。runner 是 Codex 时，没有办法对 job 的会话隐藏指定路径：机器上这个项目的其他副本它们读得到，agent 会在运行前说明这一点。

**原样保留代码。** 不写就不会按清单或规则保留任何代码（纯数据表文件和以前一样照原样带过去）。`carry=auto` 保留设备内核代码：设备源码（`.cu`、`.cuh`、`.metal`、`.cl`、`.ocl`）占到四分之一以上的编译扩展整个保留；不到四分之一的扩展只保留设备源码文件本身；一半以上是设备内核代码的 Python 文件；测试文件从不保留。`carry=<路径>` 保留你点名的文件和文件夹，两种可以写在一起（`carry=auto,pkg/tables`）。也可以不在启动时写，而是在选择范围的页面上勾选：功能树每一行末尾有一个“原样保留”标记，勾上的功能（连同它下面的功能）整份代码保持原样、不会被重写，效果和把这些路径写进 `carry=` 一样；启动时已经保留的部分在页面上显示为已保留，不能在页面上取消。拿不准怎么选时，两个页面上都可以找 review 的 agent：打开“推荐选法”，它会阅读仓库，按不同用途给出几套完整的选法（哪些重写、哪些不保留、哪些原样保留，例如设备内核），点一下就填到功能树上，提交前还可以再调整；也可以直接用一句话告诉它你想要什么。路径一个文件都没匹配上会被拒绝，所以写错路径不会悄悄变成什么都没保留。保留的文件原封不动地放进每个候选版本，没有作者去写它，job 的体积比例两边都不算它；结果里同时给出 job 自己的比例和整个仓库的比例，并写明差出来的部分各有多少是重写变小的、这一版不包含的、原样保留的。保留的文件跟着它的功能走：选择范围里没有这个功能，它的保留文件也不在这一版里。不管写没写这个选项，还可以保留什么（`carry=auto` 会保留的，以及其他编译代码）都会连同要输入的原文一起列出来：转换步骤的报告里、审阅的回执里、提交前的审阅页面上各列一次，结果里再列一次。原样保留的代码不算交付的缺口。对它不运行就能核对的一件事是：保留文件从重写代码里导入的每个名字在那边都还在；到最后仍然缺的名字算缺口，交付以 `completed_with_gaps` 结束。某个构建在让作者修过一次之后仍然失败，或者某条性能标准在修复次数用完后仍不达标，job 就不再修它，并给出下次要写进 `carry=` 的原版路径（`carry_suggestions`）。

**本机没法验证的代码。** 原因分成三类，处处分开列。测试环境的原因（模块导入不了、用例因为某个包装不上而被跳过、检查在原版上失败或者一个用例都没跑、GPU 批次只是没能及时排上）：这样的功能一律按原样保留，并提示“修好测试环境再跑一次”，除非你写了 `untested=rewrite`。本机没有这种硬件（没有任何节点或本机能给出 GPU、所有用例都因为没有设备而被跳过、要的 GPU 比一个节点有的还多）和没有有效测试（敲除够不到的编译代码、测试发现不了功能被改坏、设计不出测试）：这两类按 `untested=` 处理，不写就是按原样保留：这样的功能按原版代码留在这一版里，没有作者去写它，不算进 job 的任何体积数字，结果里会列出它，也不算缺口；这里没有任何东西验证它，它用到重写后的代码时，只核对它在模块顶部导入的名字（`untested=rewrite` 让作者在没有测试的情况下重写，`untested=drop` 这一版不包含，例外见本段）。agent 在试跑之后能看出来的，在提交前就处理掉（审阅页面打开时，被去掉的功能是未勾选的，标着“这一版不包含”）；试跑看不出来的，不会只凭试跑就去掉；只有 job 冻结阶段才能发现的，由 job 在封存前自己处理（重新规划、再采集一次基线；并行模式的 job 如果这次处理没有去掉任何功能，而且重新采集读到的内容会和已有的基线一样，就直接沿用已有的基线，不再为此运行检查），不需要谁为此取消或重新提交。`drop` 不会去掉必选功能、`carry=` 下的路径，也不会去掉留下来的东西需要的功能（声明的依赖、导入、留下来的功能的检查）：后者按原版文件留下。`drop` 有一个后果要知道：需不需要是从声明的依赖、规划里的导入表和留下来的功能的检查读出来的，所以只通过运行时拼出来的名字才到达的功能（比如按字符串挑后端的分发器）不会被当成“被需要”，在本机又验证不了、而你写了 `untested=drop` 的时候会被去掉，哪怕它正是你手上这种硬件的后端。写 `carry=<路径>`、`carry=auto` 或 `untested=keep` 可以把它留下。总结和页面最先写明这一版不包含什么、原样保留了什么，按类分开；这两样都不算缺口，被去掉的代码也不会被算成压缩。每次交付还会列出它相对原版少了什么（`lacks`：没有了的文件、模块路径和公开名字，在硬件判断上变了的函数，以及 `other_files_gone` 里那些既不是源码也不是测试、交付分支里没有的文件，比如 README、许可证、示例和数据：候选版本是从空目录写起的，需要的话从原分支带过来；原版带 Git 子模块时，`submodules` 一项写明交付带了几个子模块条目（提交号和原版一致，`.gitmodules` 也是原版的）：作业里从不拉取子模块，所以子模块里的内容没有被读、被改写或被验证）。

- 阶段 01 默认建立结构索引：一次工具调用 `build_code_index`，由 nanolize 把当前提交的 checkout 复制到本地盘，用固定版本的 codegraph（`1.6.4`）给这份副本建索引（不调用模型，只解析不运行仓库代码）。这个工具只下载一次，放在 nanolize 自己的缓存 `~/.cache/nanolize/tools/` 里（一个约 66 MB 的压缩包，先核对写在 nanolize 代码里的校验值，对上了才解压，解开约 310 MB），之后的运行直接复用。不运行任何安装程序，不往你的 `PATH`、仓库或 agent 的配置里放任何东西，不使用你自己装的 `codegraph`，也没有人需要敲这个工具的命令。之后 agent 写功能清单，`bind_understanding` 把索引里各功能的文件之间的关系附到清单上，选择页面把这些关系画出来。建不了索引（没有网络、没有本地盘、工具没有这台机器的包）或清单绑定不上（例如文件夹里有已检出的子模块）时，跳过这一步并说明原因，运行照常继续、不带索引，并且会写明：agent 在阶段 01 的总结和最后的总结里说明，每份计划的范围核对（`index`、`without_index`）和选择页面上也有；作业自己在交付里也会写明：交付结果里的 `structure_index`（`bound`、`unbound` 或 `none`，取自作业自己的记录），以及报告网站上的一句话。`index=require` 则让阶段 01 就此停下，`index=off` 时两步都不做。只有一种情况不能这样继续：文件夹里有既不是测试、也没有提交、又没有被忽略规则排除的文件时，要先把它处理掉（提交、删除或让 Git 忽略），因为有这样的文件在，任何作业都启动不了。详见[结构索引](structure-index.md)。
- 阶段 01 在转换清单之前先核对范围。agent 写出第一版清单后，马上用这份草稿规划一次（`plan_capabilities`，带上 `state_root`），读回答里的 `scope_check`：保留的文件用到了只属于被去掉功能的文件；保留的包整体导入了一个被去掉的模块；被去掉的模块被保留的代码导入时注册了什么，不论导入写成哪种形式（整体导入、星号导入，还是按名字导入）；保留的功能之间有引用却没有声明依赖；保留的代码或测试按名字提到、却没有任何途径进入候选的配置文件。agent 当场改清单，然后转换、绑定、再规划一次，并在总结里写明第二次核对的各类和处数。核对用的是 nanolize 自己的导入表，有结构索引时再加上索引；索引只是猜出来的引用（提示）只列出来，不决定任何事。启动审阅时再核对一次，回执里写明 `mode`：`report` 时不因为核对拒绝任何提交；`block` 时，保留的文件用到了被去掉功能的文件（写成“没有它也能运行”的导入除外，核对把它们标为 `guarded`）、或者清单本来能绑定却没有绑定，提交会被拒绝，除非附上一段书面理由。各类的含义和它写出的文件见[范围核对](structure-index.md#the-scope-check)。
- **Discover** 和 **Select scope** 由对话中的 agent 和用户完成：agent 用 `record_run_progress` 在每个发现步骤开始和结束时各上报一次（带步骤 id 的行只更新该步骤），并用 `review_id` 关联已启动的审阅；用户在同一个运行页面的 02 阶段确定范围并点击 **Submit & start**：选择页面嵌入其中，提交经本机转给审阅服务，只需转发一个端口。
- **Freeze contract** 到 **Deliver** 在后台 job 中运行。页面通过与 `execution_job_status` 相同的操作读取 job 的公开状态，只显示 job 实际记录的内容。重写仍由新的 runner 完成：对话中的 agent 读过原代码，不会成为实现者。
- **功能图**展示能力树及每个功能点。阶段 02 在提交选择之后可以随时切换两种视图：筛选后（只有选中的能力和它们的检查）和筛选前（梳理出的全部内容，被筛掉的会标出来）；从阶段 03 起只显示选中的能力。阶段 03 按直接分配给每个能力的检查及其冻结的原版基线标记（通过；未通过，包括原版出错或超时的检查；部分可用；没有可用测试，包括原版两次输出不一致、或从未在原版上运行的检查；不在范围内）。需要改写的原始检查通过替代它的改写检查计入；阶段 04–05 按所选轮次的结果标记（通过、未通过、部分测试、未测试），每个能力和检查都带有逐轮历史。只要有一项检查未验证，能力就不会显示为通过；只运行了定向筛查的轮次标为“仅筛查”。每个能力下面列出它的测试，每个测试都有自己的结果（阶段 02–03 是在原版上的结果，阶段 04–05 是所选轮次的结果）和读成词的名字：测试函数的名字，场景文件则是用例的名字（设计出的测试文件的名字取自设计记录）。测试的结果由所属检查的结果推出：检查未通过时，它点名的测试算未通过，其余算通过；没有点名时会如实说明。点击能力可以看到分配给它的检查、检查类型和每一个测试，循环中还带有每个测试在各轮的结果。面板只读取冻结的规划（job 还没生成规划时，读它提交时的选择）、设计记录和验证记录中的标签、仓库内相对路径和用例 ID，从不显示命令或输出。这些名字只给 owner 的页面看：作者的工作区和反馈里都没有。
- job 为基线之后仍没有有效测试的叶节点设计测试时，阶段 03 会显示这次设计留下了什么：接受了多少个测试、属于多少个叶节点，拒绝了多少个提案，多少个作为 pinned 检查保留，多少个被拒绝的文件没有交回 designer 修改（以及其中包含的测试和场景函数数量：这些文件原本检查的行为没有任何检查覆盖），以及按结束方式统计的、没有产出可审查内容的 designer 尝试次数。这样，designer 会话全部失败的设计会显示为缺口，而不会看起来像没有测试需要设计。数字来自 job 的 `designed-tests.json`；designer 运行期间这一行显示**运行中**。
- 修复在全部检查通过前停止、job 以 `delivered_with_failures` 结束时，阶段 06 会根据私有的 `unresolved-failures.json` 列出每个未通过的测试及其一行原因，`run_dashboard_status` 也返回同样的清单，方便 agent 告诉用户还剩哪些问题。只有这个本机页面显示这些内容；分享出去的审阅链接只能看到数量。
- 交付后，阶段 06 显示**本地副本**：交付的代码作为独立仓库保存一份，位于目标仓库旁边，命名为 `<仓库名>-nanolized-<YYYYmmdd-HHMMSS>`（例如 `/data/workspace/nanolize-tqdm/tqdm-nanolized-20261109-031500`）。只有在页面上点击 **上传到 GitHub** 才会上传：用 GitHub CLI 已有的登录创建同名私有仓库并推送这份副本；再次点击返回同一个仓库。
- 阶段 02 会列出超出默认核心预设、在浏览器中加选的能力，提交后也能看清楚。
- 每个插件会话都从自己的一份 nanolize 包副本运行（位于 `~/.cache/nanolize/runtime/<版本>-<摘要>`），它启动的运行页、审阅服务和 job 进程都使用这份副本。因此修改或升级 nanolize 不会改变正在进行的运行；job 只能在创建它的版本下恢复。job 结束且一小时无人查看后，运行页会自动停止（可用 `nanolize run-dashboard-restart` 重新打开）；审阅服务在 job 不再需要它时自动停止。运行页的控制请求用该运行的私有令牌签名，令牌本身不会在网络上传输。
- 运行页要用回执里给出的链接（`url`）打开，链接里带着页面的密钥。页面只在请求带有这条链接换来的 cookie 时才给出数据、接受请求（范围选择页的 Submit 和对话、job 的取消与恢复、上传）：本机任何进程都能连到回环端口，也都能写出浏览器的 `Host` 和 `Origin` 头，所以单凭这两个头不构成授权。密钥和控制 token 保存在这次运行的私有状态目录里；凡是能以所有者身份读到该目录的，都能打开页面，拿到链接的也一样：替主人转交链接的 agent 手里有主人有的东西，它自己打开这条链接就是在以主人的身份操作（作业的会话和检查读不到这个目录；驱动整次运行的 agent 是被信任的）。页面的 worker 每次启动都换一个新的 cookie，所以 worker 不在时浏览器交给占用该端口的其他进程的 cookie，之后不再有效；已经打开的页面会提示重新打开链接（页面不会自己把密钥再发出去）。
- `nanolize run-watch --state-root /path/to/private-state` 是终端视图：彩色阶段条，以及按 agent 标注、带时间的输出——对话主 agent 不着色，它的每个子 agent 各用一种颜色，job 的重写 runner 为绿色，job 阶段事件按角色着色。它只读取已保存的状态和 Codex 会话文件。
- 页面、`run_dashboard_status` 和 `run-watch` 共用运行页服务端算出的同一个阶段模型，三者总是一致（例如发现完成后当前阶段就是 02）。`run_dashboard_status` 返回这个当前阶段、各阶段状态和 job ID；`stop_run_dashboard` 只停止页面，不影响审阅及其 job。

用户只需指定仓库。若无其他指定，agent 在 `<仓库所在目录>/nanolize-runs/<仓库名>/` 下工作（`state/`、`notes/`、`test-env/`）。它先建立这次运行的输入分支（`open_input_branch`：`nanolize/input-<id>`，检出在 `state/` 下的第二个工作树里），之后都在这个工作树里工作，你的工作目录和分支不会被改动。然后准备测试环境：`propose_test_environment` 以静态方式读取 `pyproject.toml`（依赖、测试 extras、依赖组、内嵌 tox 配置）、`tox.ini`、`setup.cfg` 和 requirements 文件，不运行 `setup.py` 或 tox；经审查并获得授权后，`prepare_test_environment` 在仓库外新建 venv，只安装具名或远程依赖，不安装目标项目本身，确保检查导入的是待测 checkout，并记录 `requirements.lock.txt` 与 `nanolize-environment.json`。安装在后台进行（返回 `running` 时用 `mode="status"` 再问），总共最多 60 分钟；试跑检查后发现缺什么，用 `mode="add"` 补装，最多三次；`index_url` / `extra_index_urls` 可以指定 `https` 的包索引（比如 CUDA 版本所在的索引），回执里会记下用过的索引。安装会以你的权限运行第三方安装程序并可能联网；它通过 MCP server 执行，不受对话沙箱限制。

Node 或 TypeScript 项目的提案里多一项 `node`，`prepare_test_environment(..., ecosystem="node")` 建的是 Node 环境而不是 venv：先找一个满足项目 `engines` 的 Node（`PATH` 上的；没有合适的就下载官方构建，并按发布页给出的摘要校验），再把清单文件复制到仓库之外，按锁文件安装一次依赖，不运行任何生命周期脚本。回执里有由项目测试脚本得到的检查（vitest 和 Node 自带的测试运行器按用例比较）和依赖目录；规划时这些目录会自动借给每个跑检查的目录树。项目有从 Git 安装的依赖时默认拒绝，需要你明确允许（`git_dependencies`）。各步骤见 [Node and TypeScript projects](node-projects.md)；Go 等其他语言的项目能得到什么，见 [projects in other languages](other-languages.md)（Go 项目的 `go test -json` 输出会被读成用例报告）。

CLI 提供相同操作：

```bash
nanolize env-propose /path/to/repo --json
nanolize input-branch /path/to/repo --state-root /path/to/private-state --json     # 这次运行的输入分支和它的工作树；加 --commit FILE ... 可在上面提交文件；加 --close 移除工作树、保留分支（已放弃的运行再加 --give-up）
nanolize env-prepare /path/to/repo --output /path/to/nanolize-runs/repo/test-env --requirement pytest --allow-execution --json   # 另有 --mode add|status、--index-url、--extra-index-url、--wait
nanolize env-prepare /path/to/repo --output /path/to/nanolize-runs/repo/test-env --ecosystem node --allow-execution --json      # 给 Node 或 TypeScript 项目建 Node 环境；另有 --node PATH、--git-dependencies
nanolize codegraph-prepare --allow-execution --json                                  # 可选：建结构索引用的固定版本工具，只下载一次，放在 ~/.cache/nanolize/tools/ 下
nanolize code-index /path/to/repo --state-root /path/to/private-state --allow-execution --json   # 建结构索引（工具还没有时先取来）
nanolize run-dashboard /path/to/repo --state-root /path/to/private-state --json      # 加 --cn 启动中文页面
nanolize run-progress RUN_ID --state-root /path/to/private-state --stage discover --status active --summary "Mapping capabilities" --json
nanolize run-dashboard-status RUN_ID --state-root /path/to/private-state --json
nanolize run-dashboard-stop RUN_ID --state-root /path/to/private-state --json
```

交付之后，可以停掉 nanolize 留在后台的进程。先用 `nanolize stop --dry-run` 预览；在 Codex 对话中输入 `$nanolize stop`（Claude Code 里是 `/nanolize:nanolize stop`；MCP 工具 `stop_nanolize_processes`）：

```bash
nanolize stop --dry-run    # 列出运行页面、审阅服务、运行中的 job 和旧版本的 MCP 服务
nanolize stop              # 取消运行中的 job，停止运行页面、审阅服务和旧版本代码的 MCP 服务
nanolize stop --all        # 连其他对话中运行当前版本的 MCP 服务也一并停止
```

它在 Linux 上查找当前用户的 nanolize 进程，不会动发起命令的进程及其上级进程，发信号前会再次核对进程的启动时间。运行中的 job 以"已取消"结束，它的 runner 进程随之停止：已有检查点的 job 可以用 `nanolize job-resume` 恢复，在第一个检查点之前就停下的 job 不能恢复。MCP 服务只要不是运行发起者当前固定的代码副本，就算旧版本；下次调用工具时 Codex 会启动新的。`codex exec` 会把每个 job 文件夹记为 `~/.codex/config.toml` 中的受信任项目；nanolize 在每次 codex runner 调用后删除这条记录，`stop` 和 `reset` 会清理遗留的记录。

需要从零重新开始实验时，对仓库执行 reset。它先打印计划，只有加 `--yes` 才会执行：

```bash
nanolize reset /path/to/repo           # 预览：列出将删除的内容
nanolize reset /path/to/repo --yes     # 停止、取消、移除并删除
```

reset 只删除 nanolize 为该仓库产生的内容：仓库旁的工作目录（`nanolize-runs/<仓库名>[-N]`，或旧布局 `<仓库名>-nanolize[-N]`）及其中的运行状态、笔记和测试环境、其中记录的运行页面、审阅服务与 job，以及这些 job 的 worktree 和结果分支（`codex/nanolize-<job id>`；结果由 Claude Code 写出时是 `claude/nanolize-<job id>`，由 Antigravity CLI 写出时是 `agy/nanolize-<job id>`，由 Pi 写出时是 `pi/nanolize-<job id>`），还有这些工作目录里记录的输入工作树和输入分支（`nanolize/input-<id>`），连同 job 开始前提交在上面的测试文件。归属由工作目录中的记录判断（job 配置、运行页面和测试环境都会记下所属仓库）：记录指向别的仓库的目录一律不动；带编号的 `nanolize-runs/<仓库名>-N` 目录如果没有这类记录、而旁边有同名的文件夹，就跳过，因为 `nanolize-runs/demo-2` 同时也是名为 `demo-2` 的仓库的默认工作目录；旧布局的 `<仓库名>-nanolize-N` 不会是别的仓库的工作目录。含有 `.git` 的文件夹是仓库而不是工作目录，一律跳过。工作目录中不认识的文件（包括以 `.` 开头的文件）、仓库自身的文件、其他分支和未提交改动都会保留。reset 让 Git 按路径逐个移除这些 job 的 worktree，不管它的文件夹还在不在，从不执行 `git worktree prune`：你自己的 worktree 即使文件夹此刻不在（比如所在的磁盘没有挂载），登记也会保留；你自己放在工作目录里、与 `state`、`notes`、`test-env` 并列的 worktree 同样保留。如果 job 的文件夹已被手工删除，或者工作目录被挪到了别处，Git 里还留着的该 job 的 worktree 登记也会一并移除（被锁定的除外）：候选代码的 worktree 靠两个名字识别（文件夹是 `<job id>/worktree`，其中检出的是该 job 的分支），该 job 的其他 worktree 靠与它并列来识别。已经没有任何工作目录记录的 job，其分支会保留，此后 Git 允许你自己删除。如果你自己的某个 worktree 检出了 job 的分支，这个分支不会被删除，即使那个 worktree 的文件夹已经不在：reset 会报错并写出那个 worktree 的路径，等你按路径只移除那一个 worktree 之后（`git worktree remove <路径>`，文件夹已经不在时 Git 也照样移除登记；不要用 `git worktree prune`，它会把你其他文件夹暂时不在的 worktree 一起清掉）再次 reset 即可完成。job 的 worktree 如果被在其中运行的代码拿掉或换掉了 `.git`，Git 会拒绝移除它；这时 reset 自己删掉 job 的文件夹（文件夹的位置上如果换成了一个文件或链接，只删它本身，不动链接指向的东西）再让 Git 移除登记。但 worktree 被锁定时、本机 Git 早于 2.31 时（它的列表不标出哪些 worktree 被锁定）、路径在 worktree 自己的文件夹之上经过符号链接时不这样做：报错里会写明该怎么办，光是再次 reset 不会有进展。如果该仓库另一个工作目录所在的磁盘此刻没有挂载，reset 也会移除 Git 里那个目录下各 job 的 worktree 登记（它们的文件夹看起来和被删除了一样），而那块磁盘上的 job 状态仍然留着：dry run 会列出它们，并标明是文件夹已不在的。如果删除 job 的 worktree 或分支失败，或者 job 无法取消且可能仍在运行（本机 worker 仍存活，或是调度器上的 job），对应工作目录的状态会被保留，之后再次 reset 仍能找到剩余内容。保存的状态无法加载、且并未运行的 job 不会阻止 reset。已删除 job 文件夹在 Codex 配置里的受信任项目记录会一并清理；Codex 对话不受影响。

`nanolize review` 请使用同一个私有 `--state-root`，并放在目标仓库之外；审阅启动后，给 `run-progress` 传一次 `--review-id`。状态目录所在的文件系统必须支持文件锁（`flock`），例如本地磁盘；仓库的 Git 目录也一样（同一仓库的任务靠那里的一把锁轮流执行）。在不支持文件锁的文件系统上（部分网络盘和容器挂载），`nanolize review` 会直接拒绝启动并指出该目录，而不是让每个提交的任务失败。

### 作为 Claude Code 插件安装

本仓库同时是一个 Claude Code 插件 marketplace（[.claude-plugin/marketplace.json](../.claude-plugin/marketplace.json)）。插件带来同样的三个 skill 和 nanolize 的 MCP server。下面的命令在 Claude Code 2.1.325 上验证过。

1. 从干净的 clone 把匹配版本的 Python 运行时装进一个独立环境，并把它的 `nanolize` 命令放到 Claude Code 启动时使用的 `PATH` 上：

   ```bash
   python3 -m venv ~/.local/share/nanolize/venv                 # Python 3.11 或更新
   ~/.local/share/nanolize/venv/bin/pip install /path/to/nanolize
   mkdir -p ~/.local/bin && ln -sf ~/.local/share/nanolize/venv/bin/nanolize ~/.local/bin/nanolize
   ```

   插件用 `python3` 启动它的 MCP server。这个解释器通常不是安装 nanolize 的那个环境，这时启动脚本会改用 `PATH` 上找到的 `nanolize` 命令；把 nanolize 直接装进这个 `python3` 也可以。两种情况下，版本和插件不一致的运行时都会被拒绝。

   这个环境要放在作业的会话读得到的地方：不要放在 `/tmp` 下，也不要放在一次运行对会话隐藏的目录里（目标仓库、它的工作目录）。作业的作者用这个解释器数自己的 token（`.../venv/bin/python -P -m nanolize count-tokens .`，写在它的提示词里）；会话找不到它时，作者适配器不会启动会话，并说明要把哪个目录加进 `expose`。会话能读这个环境，但不能写：适配器的沙箱把家目录只读挂载，会话自己的家目录是一个随会话消失的空目录。

2. 添加 marketplace 并安装插件（默认装在用户级）：

   ```bash
   claude plugin marketplace add https://github.com/NVlabs/nanolize.git   # 其他分支在末尾加 #分支名；也可以给一个干净 clone 的路径
   claude plugin install nanolize@nanolize
   ```

   从 Git 地址添加时不会出现交互提示，所以使用 SSH 地址时主机要已在 `known_hosts` 里、密钥不能带口令。插件随后是 `~/.claude/plugins/cache/` 下的一份副本；从本地路径添加的 marketplace 则直接读取那个目录。

3. 不用开对话就能检查：

   ```bash
   claude plugin list        # nanolize@nanolize ... Status: enabled
   claude mcp list           # plugin:nanolize:nanolize ... ✔ Connected
   ```

   显示 `✘ Failed to connect` 通常说明没有找到运行时：手工运行 `python3 ~/.claude/plugins/cache/nanolize/nanolize/*/scripts/plugin_mcp_launcher.py < /dev/null` 会打印缺什么。已经打开的对话用 `/reload-plugins` 加载插件。

在仓库所在目录启动 Claude Code 后输入 `/nanolize:nanolize tqdm`，后面可以加和上文相同的选项（`model=NAME`、`unattended=on`、`performance=on`、`parallel=on`、`pair=on`、`account=NAME`、`partition=NAME`、`qos=NAME`、`gpu_partition=NAME`、`gpu_qos=NAME`、`public=on`、`scope=all`、`index=off`、`carry=auto`、`untested=keep`、`--cn`），runner 是 Claude Code 时还可以加 `effort=LEVEL`；`/nanolize:nanolize stop` 停止之前的运行留下的进程（是这台机器上的全部：别的运行还在跑的 job 会被取消，只有已经到达第一个检查点的才能用 `nanolize job-resume` 恢复，所以先用 `nanolize stop --dry-run` 看一遍），另外两个 skill 是 `/nanolize:nanolize-run` 和 `/nanolize:simplify-code`。从 Claude Code 启动时，作业里的 runner 是由 `nanolize.runners` 里的适配器启动的 Claude Code 会话（见 [Claude Code adapters](graph-rewrite.md#claude-code-adapters-claude-code-only)）：对话中的 agent 会写好它们的设置文件，并在启动审阅前对每个 runner 做一次很小的真实调用。作业里的每个角色（作者、controller、测试设计及其审阅）默认都用 `claude-fable-5-2`、effort 为 `high`，可以用 `model=NAME` 和 `effort=low|medium|high|xhigh|max` 改；设置文件里还可以给作者、controller 和其余角色各设一个 effort。它们在 Linux 上需要 `bwrap`（bubblewrap）。

agent 调用插件工具时用的名字是 `mcp__plugin_nanolize_nanolize__<工具名>`。除非对话的权限设置允许，Claude Code 会在每一类调用前询问；想让运行不被打断，就允许这个 server 的工具（在 `.claude/settings.json` 里写 `"permissions": {"allow": ["mcp__plugin_nanolize_nanolize__*"]}`，或用 `--allowedTools`），以及发现阶段用到的 shell 和文件工具。加了 `unattended=on` 时没有人回答询问，所以要用不询问的权限模式启动那个对话。

nanolize 有更新之后，重新安装运行时并刷新插件：先 `claude plugin marketplace update nanolize`，再 `claude plugin uninstall nanolize@nanolize` 和 `claude plugin install nanolize@nanolize`。插件版本号没变时只用 `claude plugin update` 不够：Claude Code 会继续用它为这个版本缓存的那份副本。卸载用 `claude plugin uninstall nanolize@nanolize` 和 `claude plugin marketplace remove nanolize`。

### 作为 Antigravity CLI 插件安装

本仓库同时提供 Antigravity 原生插件清单（[.antigravity-plugin/plugin.json](../.antigravity-plugin/plugin.json)）与 MCP 配置（[mcp_config.json](../mcp_config.json)），共享同样的三个 skill（`nanolize`、`nanolize-run`、`simplify-code`）和 `nanolize` MCP server。以下命令在 Antigravity CLI (`agy`) 1.5.17 上验证通过。

1. 在独立 Python 环境中安装匹配版本的运行时，并把 `nanolize` 命令放到 `agy` 启动时的 `PATH` 上（与 Claude Code 第 1 步相同）：

   ```bash
   python3 -m venv ~/.local/share/nanolize/venv                 # Python 3.11 或更新
   ~/.local/share/nanolize/venv/bin/pip install /path/to/nanolize
   mkdir -p ~/.local/bin && ln -sf ~/.local/share/nanolize/venv/bin/nanolize ~/.local/bin/nanolize
   ```

2. 从干净的 clone（或解压后的 `nanolize-plugin-<版本>.zip`）校验并安装插件（`agy plugin install` 会完整复制目录，并拒绝指向目录外的符号链接，因此不要把 `.venv` 放在插件源目录里）：

   ```bash
   agy plugin validate /path/to/nanolize
   agy plugin install /path/to/nanolize
   agy plugin list        # nanolize (enabled, 1.0) ... 3 skills, 1 MCP server
   ```

在目标仓库所在目录启动 `agy` 后输入 `/nanolize tqdm`，支持与上文相同的选项（`model=NAME`、`effort=LEVEL`、`agent=agy|codex|claude`、`unattended=on`、`performance=on`、`parallel=on`、`pair=on`、`account=NAME`、`partition=NAME`、`qos=NAME`、`gpu_partition=NAME`、`gpu_qos=NAME`、`public=on`、`scope=all`、`index=off`、`carry=auto`、`untested=keep`、`--cn`）；`/nanolize stop` 停止遗留进程，另外两个 skill 是 `/nanolize-run` 和 `/simplify-code`。从 Antigravity CLI 启动时，作业 runner 默认使用 `agent=agy`，通过 `nanolize.runners.agy_author`、`agy_controller`、`agy_role` 启动隔离的无头 `agy` 会话（默认模型 `gemini-4-neon`、effort `xhigh`），每次调用使用独立临时 `HOME`、剥离了 `refresh_token` 的登录副本以及禁用插件/MCP/子 agent 委派的受限 agent 配置。Linux 上支持 `bwrap` 沙箱，也支持在无 `bwrap` 环境显式配置 `"sandbox": "none"`。全局卸载运行 `agy plugin uninstall nanolize`。

## 给用户看功能图，给 agent 提供私有知识包

默认流程不附详细的知识库：先用 `nanolize contract-propose` 把清单转成只固定对外约定的格式，每个功能要么列出用户依赖的名字、设置和格式，要么只描述行为。作者可以改变原版的结构，检查是通过对外约定写的行为测试，纯数据文件在转换时原样带过去。测试了内部名字的检查会按测试函数拆开：只用对外约定的测试写进原测试文件旁边的新文件（`test_nanolize_recovered_*.py`），继续参与验收；这些文件要在提交作业之前先提交到仓库，转换报告的 `recovered_files` 列出路径和那一条 git 命令。只有要保留原版结构（每个文件、类、函数）时，才按本节的做法建知识库。详见 [graph-contract 清单](graph-rewrite.md#give-the-author-the-graph-and-an-external-contract)。转换时没有按原样留在验收里的原版检查会记进清单，连同其中每个测试的去向：选择页面在提交前写明有多少个测试重新成为验收标准、多少个交给测试设计改写、多少个被搁置、多少个随检查整体离开了验收。只要其中还有测试没被验证，检查全部通过的作业就以 `completed_with_gaps` 结束并写明有多少个测试函数没有被验证；一个都不剩时，转换不带来缺口。交付之后再把离开验收的测试在交付的代码上回放一遍，只作为度量、不改变状态（`--original-replay`）。

一份审过的 manifest 带着两类关联资料。网页仍以功能模块为单位，方便选择范围；manifest 的私有 `knowledge` 字段保存语义契约和证据，不需要把每个细节都画成图节点。结构事实与未知行为分别记录；把 manifest 绑定到结构索引只是加上功能之间的关系，不会还原接口约定，也不等于完成行为验证。

理解 agent 审查功能 manifest，补充项目特有的语义知识，然后使用丰富后的 manifest 生成计划：

```bash
nanolize knowledge-build /path/to/original \
  --capabilities /path/to/run/reviewed-capabilities.json \
  --enrichment /path/to/run/enrichment.json \
  --output /path/to/run/enriched-capabilities.json --json
nanolize plan /path/to/original \
  --capabilities /path/to/run/enriched-capabilities.json --retain 50 \
  --output /path/to/run/knowledge-plan.json --html /path/to/run/knowledge-graph.html --json
nanolize knowledge-export --plan /path/to/run/knowledge-plan.json \
  --output /path/to/run/private-agent-package --json
nanolize knowledge-query /path/to/run/private-agent-package \
  --query "input shape" --limit 10 --json
```

每次导出使用新的目录。查询会同时返回全局契约和所需条目，结果数量限制不会隐藏全局义务。知识包保持私有，只交给没有读过原实现的新 agent。公开 HTML 完全省略知识内容，但保留绑定该知识版本的 manifest 哈希。启动 `review` 时也使用丰富后的 manifest，原有范围选择、行为验证和安装流程继续使用。跨越保留与删除模块的混合契约需要明确审查范围，不能因为筛选功能而静默丢失。

知识还通过 `capabilities_sha256` 绑定功能定义的语义内容。修改功能描述、具体功能或依赖后，需要重建并审查知识；不能只因功能 ID 和源码文件没有变化，就静默沿用旧的手工契约。

完整格式见[知识包使用流程](agent-knowledge.md)，可运行[小型离线 enrichment 示例](../examples/knowledge-demo/README.md)。

## 选择功能，再根据 graph 重写

先准备经过审查的功能 manifest 和原始检查。理解角色可以阅读原仓库建立 graph；实现角色从新的上下文和空实现工作区开始，接收契约和知识包，不接收原测试或 Git 历史；原版源码只读到每次调用借给它的部分：这次调用所负责功能的文件，只读，仅限这次调用。如果继续使用已经阅读过原仓库或其测试的对话，仅换一个空目录并不满足这个流程。

```bash
# 默认选择核心及必要依赖；50 只表示软性代码量目标。
nanolize plan /path/to/original --capabilities /path/to/reviewed-capabilities.json \
  --retain 50 --output /path/to/run/plan.json --html /path/to/run/graph.html --json

# 自定义：从全部功能开始，排除一个可选功能。
nanolize plan /path/to/original --capabilities /path/to/reviewed-capabilities.json \
  --scope all --exclude optional-reporting --retain 30 \
  --output /path/to/run/selected-plan.json --html /path/to/run/selected-graph.html --json

nanolize review /path/to/original --capabilities /path/to/reviewed-capabilities.json \
  --retain 50 --base-ref HEAD \
  --state-root /path/to/private-state \
  --installation-checks /path/to/install-checks.json \
  --installation-python /path/to/python --allow-execution --json
```

将 `optional-reporting` 换成真实的可选功能 ID。`--lock` 固定保留功能；排除操作会考虑子功能和依赖它的模块。网页不再提供模式切换，只需要选择功能，再点击 Submit；软性代码量目标由所有者的 `--retain` 设定。静态页面导出 schema 3 的选择，可交给 `nanolize plan --selection`。即使删减了功能，代码量比例的分母仍是整个原仓库源码；所选节点关联的原文件只是分析依据，不是重写后的代码量预测。

启动前会自动要求完整的所选叶功能检查覆盖、至少一项冻结输出比较、混合检查的有效适配，以及可用原始检查全部通过。实现方接收所选功能契约、私有语义知识包和受限修复反馈，每次调用还以只读方式借到它负责的功能的原版源码，从不接收测试。退出范围的测试保持原样，标记为范围外，不能算通过。候选文件可以重新组织，但所选公开行为、接口和冻结输入仍需保留。

Python 包应按第 8 节提供明确的安装检查配方；缺失时交付保持 `completed_with_gaps`，不会自动推送。安装通过不能证明依赖变化在所有环境中等价。代码量在实现后测量，未达目标不能自动缩小功能范围。

这里实现的是**工作流程输入分离，不是操作系统强制读取隔离**：会话读不到借给它的文件之外的原版内容，靠的是它的 runner。nanolize 以沙箱模式启动的 Codex 会话读不到作业状态、原版仓库、各 agent 保存的会话和账户的登录凭据，作业在准备任何东西之前先验证这一点；自定义 runner 必须自己遵守边界。通过测试只说明实际执行的比较通过，缺失覆盖和跳过项仍会展示。完整边界见 [graph rewrite 说明](graph-rewrite.md)。

## 从网页提交并启动实时任务

先按第 4、6 节准备功能 manifest 和原始检查。目标仓库应保持干净，源码已提交（有测试的话测试也已提交），并 checkout 到指定的 `--base-ref`。私有执行状态目录必须位于目标仓库之外。

返回公开链接前，服务会用与 Submit 相同的就绪条件审计默认核心选择范围：每个拥有源码的所选叶功能必须直接关联可用检查，并具备有效行为契约，包括保留范围的输出比较。缺少覆盖时，启动会明确报告需要补充的内容，不会先返回一个默认提交必定失败的链接。这是静态就绪审计；原版检查在提交后执行。controller 作业把覆盖不全作为交付缺口报告，所以它的 Submit 不因此被拒。有两类问题无论策略都会拒绝 Submit，因为作业必然失败：`check_inputs_unavailable_in_commit`（提交本身包含一个链接，使清单里某个检查的输入无法计算指纹，被淘汰的检查也算：链接位于通往输入的路径上，或位于输入目录内并指向目录之外，因此基线录不下来）和 `check_freezes_production_source`（封存契约时会拒绝把生产源码冻结成输入的检查）。保留检查的输入如果只是在所有者的工作区里缺失，或因为一个被 Git 忽略的本地链接而读不了，则是 `check_inputs_unavailable`：它和覆盖不全一样只是缺口，因为作业是在提交的工作树里、在所有者的准备步骤运行之后才录基线的，届时很可能读得到。页面只给出问题代码；所有者自己的提交（`submit_execution_review`）还会得到检查名和路径。保留的检查如果在命令里点名了其他工具会执行或遵从的文件（CI 工作流、`.devcontainer` 下的脚本），不会被拒绝：除非某个检查把它冻结为输入，或清单用 carry 携带它，否则任何候选都不含这种文件，真正读取它的检查在每个候选上都会失败；但审计只看得到名字，而命令也可能只是把名字当参数传下去（`--ignore=.github`）。审计把它记为提示（`notes` 里的 `check_names_tool_file`），评审的回执向所有者列出检查名和文件（`check_notes`），页面只说明默认选择里有几个这样的检查。

仓库所有者只需启动一次审阅服务：

```bash
nanolize review /path/to/target-repo \
  --capabilities /path/to/capabilities.json \
  --state-root /path/to/nanolize-review-state \
  --base-ref HEAD --allow-execution --json
```

审阅页面默认只在本机（`127.0.0.1`）提供。返回的 `url` 就是要打开的链接：它带着页面的密钥，服务只对打开过这条链接的人给出页面、接受 **Submit & start**，而不是对任何连得上端口的进程。加上 `--public`（MCP `public=True`）则改为返回公开 HTTPS `url`，带可执行的 **Submit & start** 按钮，访客无需登录 ChatGPT。所有者预先配置仓库、冻结契约、runner 和检查；访客可在该契约内选择功能，代码量软目标由所有者的 `--retain` 设定，访客不能提交任意命令或路径。打开返回的 `url`，按需排除功能，点击 **Submit & start** 即可，不需要二次确认或回聊天。服务重新计算选择，创建独立 worktree 与结果分支，冻结原版所选范围的基线，运行已配置的 coding agent 和候选检查，再对照原版证据验证并提交结果。它不会合并分支；仅启动服务也不会启动模型任务。

默认使用已安装的 `codex exec`，沿用所有者现有 Codex 登录，以 `workspace-write` 沙箱、`never` 审批策略和 JSON 输出运行。它带 `--disable plugins --disable apps` 运行，实现方不会加载所有者的插件和连接器，包括能读取整个原版及其测试的 nanolize 自身 MCP 工具。这个沙箱模式只限制会话往哪里写，不限制它读什么，所以凡是以 `workspace-write` 或 `read-only` 模式启动的 `codex exec`，nanolize 都让它在一份 Codex 权限配置（permission profile）下运行：作业状态、原版仓库和各 agent 保存的会话不可读，可写的会话有自己的 `TMPDIR`，工作区里的 `AGENTS.md`、skills 和 `.codex` 配置不加载。作业的第一步在这个沙箱里跑一条命令（不调用模型）；本机的 Codex 挡不住对作业目录的读写时，作业暂停等所有者处理（见 [Codex 会话能读什么](graph-rewrite.md#what-a-codex-session-may-read)）。此默认登录方式不要求另填 API key。传入 `--allow-execution` 前，应已获得执行 runner 和检查的任务授权；这个标志不会让目标代码变安全，也不会给其他检查命令自动增加沙箱。

**向 agent 提问。** 在所有者本机打开的页面上（经回环地址访问：审阅服务自己的 URL，或运行面板里的范围选择一步），功能树旁边有一个对话栏。可以问某个组件是做什么的、哪些功能最大，也可以直接说要保留什么。agent 依据功能图（含每项功能的体积）、你在图上正查看的功能（所以“这个”指的就是它）、本次审阅的规划备注，并以只读方式查看原仓库来回答；它可以给出一份新的选择，页面按自己的依赖和基础功能规则应用，并以页面自己的计数显示“Selection updated”。在点击 **Submit & start** 之前不会运行任何东西。它还可以在图上指出自己说的是哪里：页面展开那项功能所在的分支、把它居中并显示详情，或者回到全图。定位不改变选择；你自己正在拖动、滚动或缩放图时，页面不会移动视角。每条消息是一次全新的只读 agent 运行：使用审阅的 codex 可执行文件和模型；审阅的 runner 不是 codex 时，使用所有者配置的 controller agent（`--controller-policy` 里的 `runner_argv`），否则用默认的 `codex exec`。codex 运行在只读沙箱里；所有者自己的 adapter 不由 nanolize 加沙箱，需要它自身是只读的。一个审阅同时回答两条消息，第三条会被要求稍后再发；审阅停止时，正在进行的运行随之结束。最近二十次已完成运行的记录（提示词、回答、runner 输出）保留在审阅状态目录的 `jobs/chat/` 下。

发消息需要和提交相同的授权，公开的审阅页面没有对话栏。这个授权就是本机页面，而页面只凭审阅链接（或运行面板链接）里的密钥提供：打开过这条链接的人能提交、能提问，仅仅连得上回环端口的进程两样都做不了。在多人共用的机器上，请把对话栏和本机审阅的其余部分同等看待：agent 以所有者的身份运行，提示词要求它只读仓库、不透露任何凭据，但只读沙箱并不阻止它读取所有者能读的其他文件。

项目准备使用 `--prepare-checks prepare.json`，源码环境中的业务 smoke 等候选检查使用 `--candidate-checks candidate.json`；文件采用与 `baseline` 相同的明确检查列表格式。准备步骤不能修改原始源码或被冻结的输入。准备步骤先在原版的目录里运行，之后在每个候选的目录里再运行，而候选的作者可以给文件改名：让它对准项目顶层的构建入口（`setup.py`、构建后端），不要写死某个内部文件名，否则它在候选上什么都不编译也会通过。可通过 `--runner runner.json` 指定其他固定 runner，JSON 顶层必须是一个 argv 数组。任务从 stdin 传给 runner，支持 `{worktree}`、`{job_dir}`、`{plan_path}`、`{baseline_path}` 路径占位符。所有新任务都将 runner 的路径别名限制到实现工作区和经过整理的功能契约/反馈，不暴露私有原始基线或验证 worktree。命令、私有路径和凭据保留在服务端。

Python 项目推荐把基于结构索引的规划与冻结行为、全新安装验证组合使用。Agent 审查 manifest（建了结构索引时用绑定后的那一份），并按第 8 节准备明确的安装命令后，用它启动：

```bash
nanolize review /path/to/target-repo \
  --capabilities /path/to/reviewed-capabilities.json \
  --state-root /path/to/private-state --base-ref HEAD \
  --installation-checks /path/to/install-checks.json \
  --installation-python /path/to/python \
  --allow-execution --json
```

所有新重写任务在接受所选范围和冻结基线前自动进行只读审计：每个保留的、拥有源码的叶功能必须直接关联可用检查；混合范围检查需要针对保留范围的适配；至少存在一个保留范围的输出比较契约。父节点关联检查不能代替所有子功能的覆盖。缺失的测试依赖映射、行为刻画测试应在修改代码前准备好；审计不会运行测试或编造预期结果。

所有可用的保留检查还必须在原版上通过，才启动实现 runner；失败的基线会保留，不会为了通过而重录。

在已授权的实时审阅任务中，最终对照发现**已经实际执行但未通过的行为检查**时，nanolize 默认把相关功能和检查 ID 交给实现 agent 修改代码，先定向重测失败检查、依赖相关检查和全局检查；未重测项明确记为未运行，不沿用旧版通过结果。定向检查清除失败后，再使用同一原版基线重新执行**全部保留检查**，包括上一轮已经通过的检查。只要仍有这类失败，且任务的行为修复次数未达上限（默认 6 次），就继续修复和验证；不得修改测试、预期结果、原始基线或功能范围来获得通过。独立的 CLI/MCP 验证和报告入口也默认执行这一修复流程（没有这一上限）；明确提供 `--no-repair`（MCP `auto_repair=False`）才仅记录证据或渲染历史报告。验证命令仍需 `--allow-execution`；`report` 不要求额外执行开关。可用 `--repair-runner runner.json` 指定固定修复 argv，用 `--repair-state-root` 指定候选仓库之外的私有状态目录。baseline 捕获仍只冻结原始证据。所需语义契约和独立结果分支见 [独立验证与报告修复](reliable-workflows.md#standalone-verification-and-report-repair)。

因为资源或配置不足而未执行的检查，以及超时等没有可靠结论的检查，在**修复决策中归为 unverified**，不触发代码修复，也不计为通过。原版用时不到一半就完成却被候选跑满时限，或原版未超出的输出上限被候选超出，算作需要修复的失败。失败和缺口同时存在时，修复失败项并保留缺口；只剩缺口时停止循环，保留部分验证证据。原版稳定通过、候选却超出该输出上限被截断或超时而无结论的检查，仍按其原本通过的全部测试计为失败。只剩这类无结论的检查时，修复以原因 `inconclusive_checks` 停止，这些检查会列入交付候选的未通过清单。通过这些检查不能证明全部功能等价。

不设置 `--max-attempts` 时，使用上述失败驱动策略，不固定 author 调用的总次数（Python/MCP 为 `max_attempts=None`），但任务总时限（只计实际运行时间，取消、崩溃或等待恢复期间不计）、每次 runner 调用的时限和取消操作仍有效。实时任务的这两个时限默认按原版源码和配置的 token 数分档：低于 50,000 时为 4 小时和 1 小时，低于 200,000 时为 12 小时和 2 小时，低于 500,000 时为 24 小时和 3 小时，更大时为 48 小时和 4 小时（审阅页面写明任务得到的时限）；可用 `--job-timeout` 和 `--runner-timeout` 另行设置。独立验证和报告修复的默认值仍是 7,200 秒和 3,600 秒。`--max-behavior-repairs N` 限制实时任务的行为修复次数（0–20，默认 6；`off` 表示不设上限，MCP 中为 `max_behavior_repairs="off"`，Python 中为 `None`）：计入的是针对未通过的行为检查和 owner 交付检查的修复调用，一组并行的 author 算一次。达到上限后，这类调用会被拒绝，修复按下文停止（`repair_limit_reached`）。功能验收通过后，`--max-optimization-attempts N` 独立限制精简及优化次数（默认 2，范围 0–20；0 禁用优化）。功能修复不消耗该额度。可以设置 `--max-attempts N`（1–20，包含首次实现）对所有 author 调用施加总上限，修复和优化均计入此显式限制；这也允许对 runner、安装失败进行有限重试。恢复已保存代码不调用 author，但重新验收仍消耗总时间。author 在任务截止前提前停止，为验证和交付最终候选预留时间：300 秒，加上任务自己最近一次完整比较、owner 检查、安装检查和性能测量用时的一倍半；还没有做过完整比较时，是 300 秒加保留检查原版运行时间的三倍。预留时间没有上限（总时限不足二十分钟的任务最多预留四分之一）。runner 调用在该时刻被停止；距该时刻的时间不够任务的一次 author 调用通常所需的时间时不再开始新的调用（取任务里自行结束的调用用时的中位数，至少 600 秒，不超过 runner 时限；还没有调用结束时，取 runner 时限，最多 600 秒），修复以原因 `time_exhausted` 停止。独立验证和报告入口只修复行为，不额外启动精简阶段。达到限制时保留候选代码和诊断，不会自动延长执行或报告成功。

只想限制精简工作量时，应使用独立的优化次数上限，不要因此设置一个很小的 `max_attempts`，否则也会截断功能修复。除非 owner 要求总调用硬上限，否则保持总次数不设限。

验证方拒绝集成的 author 输出算作一次被拒绝的尝试，而不是任务崩溃：没有生成文件、生成了不被接受的文件，或在 authoring 仓库中提交、创建引用或添加远程（nanolize 会丢弃这些 Git 元数据，并自行提交通过验证的输出）。author 会收到说明问题的反馈，任务时间线记录 `output_rejected` 事件及拒绝代码，不含文件路径。runner 以非零状态退出且没有改动任何生成文件，同样算被拒绝的尝试；以非零状态退出但写了文件时照常集成和验证，是否验收只由检查决定。退出状态保存在私有的 `runner.json` 中，非零时会出现在结果的 `warnings` 里。被拒绝的尝试计入 `--max-attempts`；达到上限时按下文停止修复并交付通过验证的最佳候选，没有候选则停止。未设总次数上限的任务在**连续 3 次**尝试被拒绝后暂停：修复 runner 后再恢复。该计数随任务保存，因此除非有尝试被接受，每次恢复只再允许一次尝试，之后再次暂停。作业自己的同一份草稿在没有作业的 author 调用运行过的情况下被同一原因再次拒绝保存，第一次重复不计入连续次数，之后的重复照常计入；被拒绝的 restore 和 merge 每次都计入。模型服务拒绝或中断会话（认证失败，API 错误 401、403、429 或 5xx）不算被拒绝的输出：任务立即暂停并给出 runner 的原话，和账户额度用尽时一样，恢复后继续。

行为修复停滞时也会停止。每轮修复后，验证方统计保留检查中仍失败的条目：检查所声明测试文件内的每个 pytest `FAILED`/`ERROR` 节点各算一项，没有这类条目的失败检查本身算一项。**连续 3 轮**失败数没有减少时停止修复（原因 `repair_stalled`）。达到调用次数上限（`attempt_limit_reached`）、达到行为修复次数上限（`repair_limit_reached`）、剩余时间不足以再调用 author（`time_exhausted`）或只剩结果不确定的检查（`inconclusive_checks`）时也同样停止；已经保存了行为验收通过的候选、而某个候选的检查改动了被冻结的输入时也一样（`frozen_inputs_changed`：这些检查观察到的东西都不算证据，所以恢复那个已保存的候选）。停止后不再调用 author：未通过验收的候选让位于已保存的验收通过候选，否则让位于失败最少的候选，恢复后重新完整验证；每次停止最多恢复一次。优化已通过行为验收的候选时达到限制，不算修复停止。交付的候选仍有失败时，任务以 `delivered_with_failures` 结束：结果为最终状态、不可恢复，源码分支发布被阻止（`blocked_unresolved_failures`）。公开结果只含计数（`stop_reason`、`stalled_rounds`、`best_attempt`、`unresolved_total`、`unresolved_checks`），公开报告会说明修复停止的原因；失败的检查、测试 ID 和单行问题描述写入任务目录中仅 owner 可见的 `unresolved-failures.json`，不会发给 author。没有任何失败、但带有性能缺口（`performance_not_preserved` 或 `performance_not_measured`，见下文的性能验收）的交付，源码分支发布以 `blocked_performance` 被阻止。取消会停止任务。

任务会记录创建它的 nanolize 代码版本：只有同一版本的会话才会提供并执行恢复，其他版本会说明原因并给出两个摘要。恢复后只会重复出现的失败（例如候选检查改动了已提交文件）会让任务以不可恢复结束；候选检查留下的未跟踪文件会被删除并私下记录。审阅服务在其任务不再需要它时自动停止。任务以 `succeeded`、`completed_with_gaps` 或 `delivered_with_failures` 结束时，还会把交付的代码树保存为原仓库旁的单提交仓库 `<repo>-nanolized-<YYYYmmdd-HHMMSS>`，记录在私有的 `export.json` 中，不会推送。

`--installation-checks` 是独立的交付门槛：每轮候选都在新的 venv 中、源码目录之外执行明确的构建、安装和业务 smoke，证据绑定该候选的 commit 和源码。安装失败会阻止源码分支发布，显式设置的次数预算允许时可以触发修复；下一轮仍复用原始行为基线，但重新创建安装环境。网页单独显示安装结果。未配置时明确显示 `not_configured`，不会算作安装通过。该适配器面向 Python 包，不会根据结构索引或图里的文字自动猜测安装命令，也不会把图完整等同于行为已验证。

`--performance on`（MCP `performance=True`；默认关闭）开启性能验收：任务除行为外，还要求重写后的项目保持原版的性能，优先级依次为行为、性能、代码量。它只要求保持项目自己声明过的性能，别的不测。设置里带一份**性能声明**列表：每一条要么是 README 或文档里对性能的一句主张，要么是项目自带基准代码测的一项任务，并写明出处（文件、行号、原句）、一句话说明测的是什么、项目自己怎么运行、它属于哪个叶节点（被计时的那项操作的代码所在的叶节点；声明要么由它指向的命令声明来测量，要么在这个叶节点被选中、并且自己的源码属于任务能编写基准文件的语言时由设计出来的基准测量：Python，任务有构建外壳时的 C/C++、Rust 和 Go，以及该叶节点设计出来的测试在 vitest 或 Jest 下运行时的 JavaScript/TypeScript；写在只起分组作用的上层节点、范围之外的叶节点或没有这类源码的叶节点上的声明，会记为“未测量”并写明原因）、用 `cpu` 还是 `gpu`、项目的说法里用了几块 GPU，以及在项目自己有测这项工作的基准命令时，清单里测量它的那条命令声明（`command`）。这份列表由主持会话根据 `nanolize discover-performance-claims`（MCP `discover_performance_claims`）找到的候选写成：这个工具只读 Git 跟踪的文件，找谈性能的句子、基准代码（文件和目录的名字、asv、pytest-benchmark、timeit、`benchmark_*` 函数；其他语言按一张“基准写法”表逐行匹配常见写法：Google Benchmark、Catch2、criterion、Go 的基准函数、JMH、BenchmarkDotNet、vitest 等，能取到任务名时一并给出）以及运行它们的地方（CI 步骤、CMake 的目标和测试、`package.json` 的 scripts、Cargo 的基准目标、shell 脚本里启动基准的那一行），不导入也不执行任何代码。审阅启动时，文件里在所写行号附近找不到原句、所属功能不在计划里、或者 `command` 指向的不是清单里的命令声明的声明会被拒绝，一次拒绝里逐条指出每一条有问题的声明及其原因；选择页在提交之前列出这份列表和一行估计（在运行页面里，它们收在 Show details 按钮后面，按钮上写着有几条在等着看）。冻结契约时，测试 designer 只为这些声明编写基准文件，测的是项目自己在测的工作；一个任务最多接受 `max_benchmarks` 个计时基准（默认 20）；一条声明对应项目的一项工作负载，而不是每个计时的地方各算一条（项目自带的基准代码超过五项任务时，按它所测的每个功能各写一条，而不是每项任务一条），声明条数超过 `max_claims`（默认 10，不能超过 `max_benchmarks`）时审阅会被拒绝。项目没有任何性能声明（列表为空，清单里也没有命令声明）时，不写基准、不做测量，结果写明“项目没有声明性能”：既不算通过，也不算缺口。设置里写 `"scope": "leaves"` 时改用早先版本的做法：为每个可以设计基准的选中叶节点编写基准，包括计时的工作负载，以及（Python 叶节点）统计叶节点做了多少工作的计数测试。C、C++、Rust、Go 叶节点的基准文件用该语言编写，由项目的构建外壳分别针对原版和每个候选构建，判定方式与 Python 的相同；它的叶节点在不改动源码树的前提下被放慢：C/C++ 是不带优化地编译叶节点自己的文件，Go 和 Rust 是让叶节点自己文件里的每个函数耗时变为两倍。计时基准只有在测出了对它所属功能人为注入的变慢（该功能的每个函数耗时变为两倍）之后，才算验收标准；其余的照常测量和报告，但不参与判定。计数测试（只在 `leaves` 范围下有）不需要计时：它的文件是冻结契约里的一项检查，标记为计数检查，和行为检查一起运行，采集基线时在原版上运行，每次全量行为比较时在候选上运行（定向比较只运行它点名或筛出的那些）。它不是行为检查：比较结果把它单独列出（`count_checks`），它在那里没通过不会让比较失败，它的结果只算性能验收标准。它的运行是那次比较的一部分，所以它留下的文件或改动的输入会像任何检查的一样被发现（只有一个检查 worker 时如此；多于一个时见 [Submit and run](graph-rewrite.md#submit-and-run) 中 `workers` 的已知局限）。每个候选在安装检查之后，只要行为验收已通过，就在同一台机器的同一批次里与原版对比：原版、再跑一次的原版和候选轮流运行，原版与自身的差异就是这次测量的噪声。这次测量只给工作负载计时，不运行计数检查：计数检查的结果取自同一份代码的全量行为比较（更早版本冻结的契约里，计数文件不在清单中，测量仍会自己运行它们）。候选最多可以比原版慢 `tolerance_percent`（默认 20%）；噪声更大时，允许的差异放宽到噪声之上，报告会写明。一次测量有 `repetitions` 轮（默认 5）；慢于允许差异的基准要在同一批次里再测一次才确认。代码有变化的候选都要重新测量，优化产生的候选也一样；在 controller 作业里，文件相同、重新保存的候选沿用它的测量结果，和沿用其他证据一样（固定流程的作业仍会重新测量恢复出来的候选）。行为验收通过但慢于允许差异的候选，先做性能修复，之后才考虑优化：author 会得知每个不达标基准的编号、一句话说明它测的是什么、自己的代码慢了多少，不会得到文件、输入或原版的用时；借给它的原版文件里，这些基准所属功能的文件排在最前面；它写出的代码和其他调用一样要与原版比对。性能修复最多 `max_repairs` 次（默认 2）。行为修复所依据的比较里如果还有计数测试不达标，这次调用会一并得知（每条测的是什么、怎样不达标，不会得到它断言的数值），不必等到测量之后；它仍然算行为修复。行为修复（最多 `--max-behavior-repairs` 次，默认 6）、性能修复和 `--max-optimization-attempts` 限制的优化是三个分开的计数器，各有自己的上限；`--max-attempts` 仍然统计所有 author 调用。性能修复把行为弄坏时会被回退，这次修复仍然计数；优化之后某个基准比优化前的候选更差（原本达标的不达标了，或者本来就不达标的又慢了超过允许的差距），这次优化也会被回退。修复次数用完仍有基准不达标时，任务不算失败：controller 仍可以调用用户允许的优化；交付时带缺口 `performance_not_preserved`（没有其他失败时以 `completed_with_gaps` 结束），源码分支发布被阻止（`blocked_performance`），结果的 `performance` 给出各项计数。测量没能判定任何东西（没有结论、设计没有产出任何验收标准，或者什么都没测到），而又有本该测量的东西时（某条声明该测却没测，或者测了但没有结论），交付带的是另一个性能缺口 `performance_not_measured`；任务怎样结束、发布怎样被阻止，都和前一个缺口一样。一次交付最多带这两个缺口中的一个，测量通过的交付两个都不带。没有任何东西本该测量时，交付也两个都不带：每条声明在这次任务里要么不适用（它的叶节点在范围之外，或者代码原样保留为原版的），要么任务没有办法测量、而且提交之前计划就已经表明了这一点，同时清单里也没有不被任何声明指向的命令声明。无法测量的基准（任务时间用完、代码树无法导出、噪声过大）记为无结论，不会记为变慢。把 `on` 换成一个 JSON 文件，可以只写与默认值不同的项，例如 `{"tolerance_percent": 30, "max_repairs": 1}`（容差 1–500，轮数 3–15，修复次数 0–10）；性能声明列表 `claims`、`max_benchmarks`（1–200）、`max_claims`（1 到 `max_benchmarks`）和 `scope` 也写在这个文件里，单写 `on` 就是默认值加一份空列表。这个选项要求叶节点测试设计处于开启状态（`--check-validation` 的 `design`，默认开启），否则审阅会被拒绝。声明需要设计基准时，提交还要求：测试 designer 有可用的 runner、清单带有知识库；要为 Python 叶节点写基准时，运行单个设计出的测试文件的命令还必须以 Python 解释器启动（C、C++、Rust、Go 叶节点的基准文件由该语言的工具链构建和运行，不需要这条命令；JavaScript 或 TypeScript 叶节点的基准文件在运行它设计出的测试的 vitest 或 Jest 命令之下运行）。不满足时提交会被拒绝，审阅启动时回执的 `submit_refusals` 会先写明。这些要求只在要写基准时才有：项目没有任何性能声明时，审阅在不加这个选项也能启动的地方照样启动；所选范围里没有哪条声明所属的功能能承载基准时，任务照样可以提交。不加这个选项时，任务不做也不报告任何与性能有关的内容。在 GPU 上运行的声明，只要任务的检查能拿到 GPU，就用 1 块 GPU 测量，不管项目的说法里用了几块；测不了时记为“未测量”并写明原因。其余基准测的是检查所在机器上的处理器工作。计数测试的上界由 designer 写在测试里（容差对它不适用）；这些测量不进入可移植的验证包（验证包的清单里带有计数检查，校验验证包时会运行它们并单独列出，但不据此判定性能）。文件形式、测量方法和局限见 [Performance benchmarks](graph-rewrite.md#where-a-check-runs-and-when-its-report-is-not-taken)。

**给其他语言的项目开启性能验收之前。** 构建外壳说明怎样把一个设计出来的文件对着一棵源码树构建出来：C 和 C++ 必须在清单里写明（`build_shells.cpp`）；Rust 和 Go 从项目顶层的 `Cargo.toml` 或 `go.mod` 读出，只有 crate 或模块不在顶层时才需要在清单里写。没有构建外壳时，这类叶节点上的声明记为“未测量”（`no_build_shell`），也不会为它设计本语言的测试。nanolize 不安装任何工具链：相应的程序必须装在任务的检查运行的那台机器上，并且在该语言的项目自有检查的 `env` 所写的 `PATH` 里：C 和 C++ 编译器和 `nm`（CMake 外壳还要 `cmake`，以及 `ninja` 或 `make`），`cargo`、`rustc` 和用来链接的 `cc`，或者 `go`。JavaScript 或 TypeScript 的叶节点，在它设计出来的测试由 vitest 或 Jest 运行时有设计出来的基准：用任务的那一条命令，或者在同时含有 Python 源码的项目里用某个保留检查所启动的 vitest 或 Jest（两者都没有时记为 `no_node_test_runner`）；其他语言的叶节点没有可设计的基准：这样的声明记为“未测量”，除非它指向一条命令声明。命令声明就是项目自己的基准命令，写在清单的 `performance_commands` 里（命令、从输出里读哪些数字；要先构建的程序还要写构建步骤）；它可以测量任何语言的声明，在原版和每个被测量的候选上各运行一遍，声明列表为空时也会测量。提交之前，审阅页面和回执会逐条写明每条声明将怎样测量、或者为什么不测；没有测量的声明会不会带来缺口，就看那里是怎么说的。C、C++、Rust 或 Go 叶节点的设计基准，允许的差距不会低于 20%，不论 `tolerance_percent` 写的是多少：同一份源码的两次构建跑起来并不一样快。详见 [projects in other languages](other-languages.md)、[build shells](../skills/nanolize-run/references/build-shells.md) 和 [what a host writes](../skills/nanolize-run/references/owner-checks.md)。

`python examples/run_understanding_delivery_demo.py` 提供离线完整示例：绑定了结构索引记录的清单、冻结输出对照、真实最小 wheel 的全新安装，以及“退出码为零但行为改变”和安装失败两个负例。不需要模型、GPU 或训练。

提交携带幂等标识，双击不会生成第二次网页提交；刷新页面只恢复已知任务的状态查询。运行中调整功能树不会修改或重启正在执行的任务。进度区显示阶段、事件、结果分支及验证摘要；`completed_with_gaps` 表示任务结束但存在明确验证缺口，不能当作完整兼容。HTTP 错误或后端离线不会被显示为成功启动。

默认只生成本地新分支，不 push。只有已经授权服务发布到现有 remote 时，才增加 `--publish-remote origin`。创建 PR 是另一步操作。可检查或停止后台服务：

```bash
nanolize review-status REVIEW_ID --state-root /path/to/nanolize-review-state --json
nanolize review-stop REVIEW_ID --state-root /path/to/nanolize-review-state --json
```

接收新提交和展示进度时，服务与运行它的机器需要保持在线。停止审阅服务会阻止新提交，已独立运行的任务仍继续执行。任务不再需要服务后，服务会自行结束；对已经停止的服务执行 `review-stop` 会返回 `"status": "stopped"` 和 `"already_stopped": true`，退出码为 0；记录显示仍在运行却无法连接的服务返回 `unavailable`（退出码 1）。不要把私有状态目录和原始日志提交到 Git。

无人值守的运行可以不经网页提交已经准备好的审阅：`nanolize review-submit REVIEW_ID --state-root /path/to/nanolize-review-state --submit-code CODE --allow-execution --json`（MCP 工具 `submit_execution_review`，参数 `submit_code`）。CODE 是这次审阅的提交码：每次审阅启动时生成一个，状态目录里只保存它加盐后的摘要。`nanolize review` 只在 stderr 是终端时把它打印给启动审阅的人，别处不出现；用 `--unattended`（MCP `unattended=True`）启动的审阅会把它放进回执的 `submit_code`，并在记录里写明 `unattended`，所有者就是这样允许一次运行在没有人看页面的情况下提交。提交码不对就什么都不启动，错满五次后这次审阅不再接受不经网页的提交。提交码挡住的是没有拿到它的工具调用、本机进程和沙箱里的会话；以所有者身份执行命令的 agent 能做所有者能做的事，它挡不住。提交由正在运行的审阅服务接收，和网页上的 Submit 走同一条路：同样的检查、同样的任务数量上限；审阅已经为某个选择启动过任务时，再次提交同一选择会返回那个任务，不会再启动一个，不论它最初是网页上的 Submit 还是这条命令启动的（网页上的 Submit 同样会返回这条命令启动的任务）。不带其他选项时提交审阅自身的选择，即网页打开时显示的范围。`--scope core|all` 改为从该预设出发；`--lock` 和 `--exclude` 在出发的选择之上逐项保留或去掉功能，不会替换它；`--retain` 设定体积目标。只在所有者要求无人值守时使用：提交即启动任务并开始花费。

agent 用工具 `start_execution_review` 启动的审阅，会对它打开时的选择做一次[范围核对](structure-index.md#the-scope-check)。回执里带着 `scope_check`：这个版本的 `mode`，以及主 job 和（拆成两个 job 时的）草稿 job 的就绪审计结果；审阅把完整的报告存在自己目录里的 `scope-check.json` 中（在 `report` 下面，旁边是 `mode`），一次提交启动的任务也把针对自己那个选择的核对用同样的文件名存在任务目录里（拆成两个 job 时存在主 job 的目录里）。`mode` 是 `report` 时不拒绝任何提交。`mode` 是 `block` 时，保留的文件用到了被去掉功能的文件（写成“没有它也能运行”的导入除外，核对把它们标为 `guarded`）、或者清单本来能绑定到结构索引却没有绑定，提交会被拒绝：网页上只写各类和处数，并要求填写一段书面理由；工具或命令返回的错误里还会列出具体文件；不经网页时用 `nanolize review-submit REVIEW_ID --state-root DIR --submit-code CODE --scope-reason TEXT --allow-execution`（MCP 参数 `scope_reason`）带上理由提交，理由随任务保存。只有所有者的要求允许按这个选择启动时才给理由；正确的做法是改选择、把核对指出的功能保留下来，或者改清单、重新开审阅。命令行上用 `nanolize review` 启动的审阅不做范围核对，也不会因为它拒绝提交。交付出来的代码里如果又出现了只属于被去掉功能的文件，交付结果里会写明（`scope_drift`：几个文件、属于哪些功能），具体路径存在任务目录的 `scope-drift.json` 里。

审阅只在明确要求时才公开：`--public`（MCP `public=True`）。这时使用已安装的 `cloudflared` tunnel，没有固定到期时间，但依赖审阅服务、tunnel 和主机持续在线，不能承诺永久链接。可通过 `--public-origin https://review.example.org --public-port PORT` 配合所有者管理的反向代理使用稳定地址。必要时用 `--cloudflared /path/to/cloudflared` 指定已安装的 tunnel 程序。这三个选项不带 `--public` 会被拒绝，免得按“默认公开”写的旧命令悄悄得到一个本地页面；`--local-only` 仍然接受，它说的就是默认行为。公开传输不可用时启动会给出明确错误，不会悄悄降级成静态导出页。每个公开审阅默认只接受一次新执行；相同选择重复提交会返回原任务。需要更多执行时，应新建审阅或明确设置 `--public-max-jobs N`。

公开页面只传递 schema 3 的选择（`schema_version`、`manifest_sha256`、`retain_percent`、`locked`、`excluded`）、页面接口契约摘要与幂等标识。命令、私有路径和认证 token 保留在服务端。过期页面或旧 schema 1/2 选择必须重新审阅；后端离线会显示错误，不能显示为已启动。提交 job 的浏览器可以在页面上取消和恢复它，但以所有者的停止为准：所有者暂停或取消的 job（`job-hold`、`job-cancel`、对应的 MCP 工具、所有者自己的页面）只能由所有者恢复。

明确使用静态 `plan`/`share-preview` 仍提供 **Export selection**；报告网站保持只读快照，不放置无法执行的 Submit。[执行 portal 示例](../examples/execution_portal/README.md) 仍可作为可选部署集成，公开审阅不依赖它。

私有 portal 的服务端代理可使用 CLI 的 `--api-only --auth-token-stdin`。将至少 32 字符的私有 bearer token 通过 stdin 输入，例如重定向受保护的 token 文件；不要写入 argv、HTML、公开 URL 或 MCP 参数。代理把 token 保存为服务端 secret。API-only 模式保持私有，不会建立公开 tunnel。MCP 的 `start_execution_review` 默认只在本机提供浏览器审阅，加上 `public=True` 才公开；它不接受 bearer token 或 API-only 配置。

nanolize 的 MCP 工具覆盖图谱导入、知识准备与查询、实时审阅、验证和任务恢复。下方原有静态分析和手动验证流程仍可使用。

## 3. 为一个新仓库准备工作区

先在目标仓库建立独立分支或 worktree，并把原有未提交工作留在原处。例如：

```bash
git -C /path/to/original-repo worktree add -b nano/core-50 /path/to/nano-worktree main
```

这个独立 worktree 用于验证方准备、基线捕获和候选整合。实现 agent 仍需要另一个空实现工作区；实时审阅会自动编排两个角色：

```bash
TARGET_REPO=/path/to/nano-worktree
```

Agent 根据目标项目准备依赖与数据。nanolize 不会根据仓库 README 中的文字擅自执行安装命令。目标检查使用的解释器应明确，例如 `/path/to/target-env/bin/python`。

## 4. 静态盘点与功能树

### 建立结构索引并绑定功能清单

nanolize 用固定版本的 [codegraph](https://github.com/colbymchenry/codegraph) 给一个没有源码改动、已提交的原版 revision 建结构索引。这个工具由 nanolize 自己下载、自己在 checkout 的一份副本上运行；只解析源码，不运行它，不需要模型或 API key。你不用敲这个工具的任何命令，整步就是：

```bash
nanolize code-index "$TARGET_REPO" --state-root /path/to/private-state --allow-execution --json
```

索引建好（或已经在那里）时，这条命令的退出码是 0；建不出来时是 1，输出里写着 `"status": "unavailable"` 和原因，运行不带索引继续（遇到失败命令就停的脚本要允许这个退出码）。这时下面的规划只用 nanolize 自己的导入表，清单不做绑定、按原样规划。

索引是结构证据，不是草稿：它不提出任何功能划分。agent 检查原实现，定义用户能理解的功能模块，写出功能清单，并明确给出源码归属、核心、依赖和检查；源码文件和符号保留为证据，不变成逐文件删除开关。建索引的回执列出哪些模块在被导入时做注册（把这样的模块划成可选之前先看这份名单），以及索引没有覆盖的文件。这是 agent 的审查工作，不增加用户确认步骤；没有检查的清单不能进入 baseline 或网页 Submit 执行流程。

转换清单之前，先用这份草稿规划一次，读回答里的范围核对：

```bash
nanolize plan "$TARGET_REPO" --capabilities /path/to/run/capabilities.json \
  --state-root /path/to/private-state --output /path/to/run/plan-draft.json --json
```

`--state-root` 指向状态目录，核对会读那里的结构索引；不带这个选项，或者那里没有索引，核对只用 nanolize 自己的导入表，并且会写明（`"index": "none"`，`without_index` 列出缺了哪几类、哪几类变少了）。回答里的 `scope_check` 说的是：按这个选择，保留下来的部分还需要被去掉的部分里的什么。`kept_uses_removed`：保留的文件用到了只属于被去掉功能的文件；`init_imports_removed_module`：保留的包整体导入了一个被去掉的模块；`runs_at_import`：被去掉的模块被保留的代码导入时执行了什么，不论导入写成哪种形式（整体导入、星号导入，还是按名字导入）；`undeclared_dependencies`：保留的功能之间有引用却没有 `depends_on`；`closing`：保留的文件用到被去掉的文件时，一次列出要保留哪些功能才不再有这类发现，可以直接交给计划（命令行逐个 `--lock`，工具里是 `locked`）；`unreachable_resources`：没有任何途径进入候选的配置文件，以及其中被保留的代码或测试按名字提到的那些（这些要加进清单的 `carry`）。完整的报告写进状态目录（`scope_check` 里的 `path` 给出文件位置，在 `scope-checks/` 下），job 的会话读不到那里；不带 `--state-root` 就不写文件，`scope_check` 会用 `not_written` 说明。这时就改清单：还没有转换、没有绑定、没有开审阅。每一类的含义见[范围核对](structure-index.md#the-scope-check)。

先用 `nanolize contract-propose` 把清单转成对外约定的格式（见[给用户看功能图，给 agent 提供私有知识包](#给用户看功能图给-agent-提供私有知识包)），并提交转换时恢复出来的测试文件。然后把转换后的清单绑定到索引上，用绑定后的清单生成计划：

```bash
nanolize bind-understanding "$TARGET_REPO" \
  --manifest /path/to/run/graph-capabilities.json \
  --output /path/to/run/bound-capabilities.json \
  --state-root /path/to/private-state --json
nanolize plan "$TARGET_REPO" --capabilities /path/to/run/bound-capabilities.json \
  --state-root /path/to/private-state \
  --retain 50 --output /path/to/run/plan.json \
  --html /path/to/run/tree.html --json
```

绑定不改动清单里的功能、检查和其他内容，只是为每一对功能加上：索引在它们的文件之间记了多少处导入、调用、实例化、引用、继承和装饰器。只有工具顺着导入语句或文件路径解析出来的边才进清单；它按名字匹配推断出来的留在一份只给 agent 看的私有报告里。只要源码文件的内容和建索引时一样，索引就算是当前的，和提交号无关，所以提交恢复出来的测试不会让它过期。绑定不上的仓库（有已检出的子模块、有被过滤器改写的文件、有未跟踪的文件）照旧不带绑定去规划，页面上会写明。第二次规划带着将要审阅的那个选择的范围核对（完整报告是状态目录 `scope-checks/` 下的另一个文件）；清单本来能绑定却没有绑定时，核对里的 `bind_missing` 会指出来。

网页默认展示较粗粒度、从左向右的功能 **Tree**。把指针移到功能组上，通过滚轮或触摸板捏合放大，逐步进入下一层；缩小则返回更广的概览。也可以切换到功能关系 **Graph**，两种视图保持同一选择；清单已经绑定时，它画出功能之间的关系，带着类型和处数。

绑定不带来任何行为知识。要保留原版结构时，用 `knowledge-build` 建立私有知识并明确记录行为未知项，交付给实现方之前补充这些约定。源码映射已经审查，不代表未知行为也已经得到审查或验证。

共享文件只计一次，未映射代码保持受保护状态。绑定后的清单里的关系只是源码里观察到的引用；图完整不代表依赖或测试覆盖完整，也不决定应删除哪些功能。索引里有什么、看不到什么，详见[结构索引](structure-index.md)。仍可使用下面的常规静态盘点：

```bash
nanolize discover "$TARGET_REPO" --entrypoint tools/train.py --json
nanolize inspect "$TARGET_REPO" --json
```

`discover` 不导入或执行目标项目。它提供源码与测试库存、项目说明、Python 符号和导入证据、注册线索、入口候选、静态导入风险及尚未执行的 smoke 检查建议。`--entrypoint` 可以重复使用，填写仓库相对路径。

Agent 据此编写 `capabilities.json`。下面是需要按目标项目调整的结构示例；文件选择器和测试名必须替换成真实路径：

```json
{
  "schema_version": 1,
  "name": "Project core edition",
  "goal": "Preserve the main prediction workflow and data protocols",
  "capabilities": [
    {
      "id": "app",
      "label": "Main workflow",
      "required": true,
      "paths": []
    },
    {
      "id": "core",
      "label": "Core prediction",
      "parent": "app",
      "required": true,
      "paths": ["src/acme/__init__.py", "src/acme/core.py"],
      "features": [
        {"id": "batch", "label": "Batch prediction", "description": "Predict for a batch of inputs while preserving their order."},
        {"id": "resize", "label": "Restore output dimensions", "description": "Map outputs back to the original input coordinates."}
      ]
    },
    {
      "id": "report",
      "label": "Optional reporting",
      "parent": "app",
      "paths": ["src/acme/report.py"],
      "depends_on": ["core"]
    }
  ],
  "checks": [
    {
      "name": "core-prediction",
      "argv": ["/path/to/target-env/bin/python", "-B", "-m", "pytest", "-q", "tests/test_core.py::test_predict"],
      "capabilities": ["core"],
      "test_nodes": ["tests/test_core.py::test_predict"],
      "role": "original",
      "compare": "exit",
      "inputs": ["tests/test_core.py"],
      "timeout": 120,
      "runtime": {
        "python": true,
        "modules": ["acme"],
        "allowed_roots": ["src"]
      }
    }
  ]
}
```

该 manifest 展示的是格式，并非完整执行覆盖。捕获基线或 Submit 前，需要为每个选中的有源码叶功能提供可用检查，并至少有一项保留范围的输出比较；报告功能如果保持选中，也需要对应检查映射。

`features` 只描述具体功能，不添加独立的文件所有权、预算或选择开关。图中展示“功能模块 → 具体功能”，不会把文件、类和函数自动变成树节点。源码符号用于后台分析。

共享文件可以被多个功能引用，但原始源码量只计一次。执行前必须完成全部生产源码的功能映射；未映射源码是覆盖缺口，不能当作删减授权。核心节点、必要祖先和依赖不能为凑比例而删除。

界面默认使用英文。除非用户明确要求其他语言，功能标签、描述、目标和功能细分也应使用英文。已有 manifest 和冻结的验证记录保持原样；历史审阅内容的翻译只改变展示文案。

## 5. 选择预算并展示树状图

```bash
nanolize plan "$TARGET_REPO" --capabilities capabilities.json --retain 50 \
  --output "$TARGET_REPO/.nanolize/plan.json" \
  --html "$TARGET_REPO/.nanolize/plan.html" --json
```

打开 `plan.html`。页面是独立 HTML，初始只展示功能分组概览，隐藏更深的模块和功能细节。**把指针移到功能组上，向上滚动滚轮或向外捏合即可放大**；接近功能组后会进入下一层，缩小则返回父级。平滑过渡会尽量保持指向的功能组位置稳定，高亮卡片提示当前准备进入的分组。拖动画布即可平移，也可以按住 **Alt / Shift** 再滚动。触屏支持单指拖动、双指捏合。手势只作用于图内，网页其他区域仍正常滚动。

层级指示和面包屑帮助定位当前位置。**+ / −**、**Back**、**Overview** 和卡片上的打开按钮仍作为可通过键盘操作的辅助入口；画布获得焦点后按 **0** 可适配当前视图。总览太宽、整体适配后文字无法辨认时，页面改为以可读的大小从项目根节点打开；**Fit** 和 **0** 仍然显示全部。点击 **Fit** 旁的 **Expand graph** 可展开工作区，按 **Escape** 回到页面；系统的减少动态效果偏好也会得到尊重。较宽的层级按真实模块分页，避免一开始就铺开几百个小节点。功能树继续**从左向右**排列，同层分支纵向展开。

分组复选框作用于整个功能子树，包括其他分页上的模块；只保留了部分功能时显示半选状态。核心功能、固定保留项及其依赖继续受到保护。卡片汇总已选模块数与去重后的映射代码量，搜索可以找到隐藏的深层模块或功能细节。浏览、翻页和切换 Tree/Graph 不会改变功能选择或代码量目标，Export 和 Submit 始终使用完整选择。需要查看全貌时，可使用 **Advanced display → Expand all**。计划页、公开预览、实时选择页和只读报告共享这套导航；直接测试结果仍归属于受测模块，不把通过或失败状态扩散到所属分组。

这只是面向人的展示层。Agent 仍会收到所有已选功能的完整知识库和冻结契约，包括当前视图中隐藏的功能。

50 表示初始软目标为保留原版源码与配置总 tokens 的 50%，必要的功能修复允许超过这个比例。两版统一使用固定的 `tiktoken==0.12.0` 和 `cl100k_base`，逐文件对解码后的文本分词后求和，文件只计一次。计入源码中的注释和文档字符串，以及 JSON、YAML、构建输入和其他运行所需文本资源；排除原版测试和识别出的独立说明文档；候选版本中仅内容未变的冻结文件继续免计数。新增或修改的文本保守计入预算，因为扩展名不能证明它不被程序使用。把实现或配置改名为测试、README 或资源文件不能逃避计数。行数只供参考，不用于达标判断；清单不完整或分词规则改变时不能报告预算达标。默认核心及必要依赖保持选中，其他功能显示为未保留；用户可快捷全选或逐项调整，内部代码量目标不改变范围。理解角色审查共享实现，实现角色只接收功能契约，实际代码量在重写后测量。`nanolize count-tokens PATH` 仅凭文件按同一规则统计一个目录或单个文件（每个文件都按候选版本新增的文本计入）：只读、不执行任何内容，不需要任务状态，也不需要网络。实现角色的提示词里写明了这条命令（用任务所在解释器的 `python -P -m nanolize count-tokens .`），交付前即可得知自己的代码量。

如果调整了固定保留或排除项，导出网页中的选择 JSON，再由后端重新计算：

```bash
nanolize plan "$TARGET_REPO" --capabilities capabilities.json \
  --selection /path/to/nanolize-selection.json \
  --output "$TARGET_REPO/.nanolize/reviewed-plan.json" \
  --html "$TARGET_REPO/.nanolize/reviewed-plan.html" --json
```

没有调整时，继续使用 `plan.json`。后续命令示例也使用它；如果调整并重算过选择，后续的 `scope-audit` 和 `scope-baseline` 应把 `plan.json` 换成 `reviewed-plan.json`。规划阶段不能判断重写是否必然达到目标；候选测量后会明确报告未达标，修改功能范围需要新的明确选择。

## 6. 先审查验证范围，再冻结基线

```bash
nanolize scope-audit "$TARGET_REPO" --plan "$TARGET_REPO/.nanolize/plan.json" --json
```

静态审查使用明确的测试 node ID 和源码导入证据，提示测试映射是否漏掉了退出范围的模块。它不是完整动态依赖分析，不能替代 Agent 审阅或真实运行。

检查应覆盖保留工作流：公开入口、配置加载、实际前向或业务处理、必要的训练步骤、checkpoint、数据与评估协议。仅仅 import 成功或 `--help` 成功不能证明业务行为保持不变。

三类测试范围必须分清：

| 范围 | 含义 |
| --- | --- |
| `retained` | 完全属于保留功能，可以与原版比较 |
| `retired` | 属于退出范围的功能，不运行也不能计作通过 |
| `needs_adaptation` | 同一个检查覆盖了保留与退出功能，需拆清验证范围 |

开启性能验收的任务，计划里还可能有第四类范围 `count`：测试 designer 为选中叶节点编写的计数检查。它们和保留的检查在同样的地方运行，结果单独列出，只作为性能验收标准，不算行为检查。

如果一个原测试方法同时导入核心模块与已移除模块，应保留原测试，并在修改实现之前增加独立的保留功能契约。适配检查使用 `role: "adapted"`、`adapts: "原检查名"`，并必须提供 `test_nodes` 列出适配测试的方法，关联原检查；原检查应完整标注所有相关功能。不得在失败后改写原始预期或重新生成原始基线来获取通过。

确认检查命令已经获得任务授权后，捕获原版证据：

```bash
nanolize scope-baseline "$TARGET_REPO" --plan "$TARGET_REPO/.nanolize/plan.json" \
  --output "$TARGET_REPO/.nanolize/scoped-baseline.json" \
  --allow-execution --json
```

原始测试、适配测试、输入数据和检查定义必须在此之前准备好。捕获后，完整测试库存被冻结，后加测试也会作为变更报告。原版本身失败的检查应保留失败记录。

`--allow-execution` 表示这些明确 argv 已获得任务授权；静态发现不需要这个开关。

机器上有可用的 bubblewrap（`bwrap`）时，每条检查都在它里面运行：整机只读，没有网络（只有自己的回环接口），临时目录和家目录都是检查自己的；作业的状态目录、原版仓库、账户的登录凭据和密钥、各 agent 保存的会话、账户和机器上的服务 socket（包括调度器的）都看不到；检查所在的代码树仍可写。worktree 和构建副本需要原版的 Git 仓库，检查能从中读到的只有各提交的名字，以及自己这棵树所在的提交里、树上本来就有的那些文件，读不到原版的其他任何文件。需要网络的检查写 `"network": true`（这时它用的是整机的网络，包括回环地址）；不能在沙箱里运行的检查写 `"sandbox": "none"`，以调用者的权限运行，没有可用 bubblewrap 的机器上所有检查都是这样。原版基线按同样的方式采集，所以依赖沙箱所不给的东西的检查在原版上也会失败，在主人另行声明之前不作为判据。凡是 nanolize 逐条读取用例的 pytest 运行，还会带上校验方自己的两个用例，一个通过、一个失败：报告里那个失败用例显示为通过，这次检查就算失败；原版的报告里有这两个用例而候选的报告里没有，候选的结果不算证据。候选的产品代码如果导入、查找或点名了测试运行器及其报告，而原版的产品代码没有这样做，作者会被要求删掉（`test_machinery_referenced`），在删掉之前只能以“带失败项”交付。这些做法限制了被测代码能碰到的范围，也让改写结果的简单办法显形；它们不能证明被测试运行器导入的代码没有动过运行器的报告。细节见 [docs/graph-rewrite.md](graph-rewrite.md) 的 “Where a check runs, and when its report is not taken” 一节。

`scope-baseline` 和 `review` 默认检查叶子节点测试有效性（`--check-validation policy.json` 修改策略，`--check-validation off` 关闭）：pytest 检查在运行时自动输出用例报告（其他命令可在 argv 中使用 `{junit_path}` 占位符），轻量检查会重复运行，每个叶节点独占的 Python 函数会在私有导出中被敲除（导出本身是一个独立的 Git 仓库，并带上检出目录里构建留下的原生二进制文件，所以要向 Git 查询文件列表或当前提交的检查、要导入已编译扩展的检查也能在里面运行；仍然只能在原检出目录里通过的检查会报告为 `check_not_reproduced_in_export`；单独录基线时每个检查对每个叶节点都试，先跑所有声明的组合；作业里只敲除检查声明的那几对，策略里写 `"knockout_scope": "all"` 时作业也全部都试；每次失败都复跑一次确认：单独复跑；作业同时运行多个检查时（例如并行模式），如果该检查和其他检查同时运行时观察到的结果与单独运行时相同，就和其他叶节点的失败一起复跑，只有这次复跑没有出现同样的失败用例时才再单独复跑；预算内没跑到的组合只报告、不计入）。`validity.assignment` 显示每个测试实际依赖哪些叶节点，`leaf_coverage` 列出没有有效测试的叶节点；默认只给出警告；`"strict": true` 时，作业会在冻结阶段停下，直到每个选中的叶节点都有有效测试或所有者豁免。每个作业在冻结阶段为仍没有有效测试的选中叶节点设计结构化测试，提交到作业自己的分支，然后作为单独的一步，带着这些测试再录一次原版基线（设计阶段的时限按作业自身的时间算，不受 `budget_seconds` 限制：新的一轮只在剩余时间的前三分之一内开始，整个设计在剩余时间的一半内结束；每个叶节点同时开一个会话，最多 32 个，策略里的 `runner_workers` 可以另行指定）。叶节点的源码是 C/C++、Rust 或 Go 时，只要任务有该语言的构建外壳，就用这门语言为它设计测试文件和场景文件，并在这些文件之下敲除叶节点自己文件里的函数；这时，自有检查通过、但没有任何敲除能作用于其上的这类叶节点也会各得到一个 designer，所以 Go 或 Rust 项目会比以前多出 designer 会话（见 [designed tests for C/C++, Rust and Go](other-languages.md#designed-tests-for-cc-rust-and-go)）。不再有写事实这一步：作者可以读原版源码。设计者还可以写场景文件：函数只给输入，不写断言；它们在原版上的输出在冻结时录下来，之后在每个候选上逐项比较，所以期望值不由模型来写；策略里 `"scenarios": "all"` 会给已经有有效测试的叶节点也各设计一批场景，`false` 关闭（[详情](graph-rewrite.md)）。`nanolize design-tests` 可手动完成同样的事，并把测试放在新的 `nanolize/contracts-<id>` 分支上（`review` 作用于当前检出的提交，需先切换到该分支）。

## 7. 根据所选契约重写，再运行原版对照

前文的实时审阅会编排独立的实现和验证工作区。新的实现 agent 根据所选功能契约，并查阅每次调用以只读方式借到的原版源码（从不包括测试），处理共享行为、注册、配置、资源加载和打包；验证方将新文件整合到候选中，同时保留全部原始测试与冻结输入，包括退出范围的测试。手动编排时也必须保持相同输入边界，并在整合后使用以下命令对照冻结的原版基线。

```bash
nanolize scope-verify "$TARGET_REPO" \
  --baseline "$TARGET_REPO/.nanolize/scoped-baseline.json" \
  --output "$TARGET_REPO/.nanolize/verified.json" \
  --html "$TARGET_REPO/.nanolize/verified.html" \
  --allow-execution --json
```

`runtime` 检查会审计声明的目标命名空间及子模块来源，包括二进制扩展。源码检查优先把 `allowed_roots` 指向明确的源码目录，避免把同仓库内的旧虚拟环境也放入允许范围。只有目标模块受此约束，外部依赖仍按项目需求安装。检查可以把自己的导入钩子放在审计之前（例如会包装被导入模块的覆盖率或模糊测试工具）：这类钩子通过排在它后面的查找器找到的每个目标模块，审计仍然会检查；检查结束时还会再检查一遍所有已加载的目标模块。

可选 `forbid_native_modules: ["acme._C"]` 用于明确退出范围的目标扩展，不应把这个示例机械套到所有项目。运行环境会记录实际检查解释器、安装包及 editable 线索；默认兼容继承环境，显式 `env_allowlist` 和 `env` 可以限制继承或设置必要变量。基线除了用来比较检查环境的那一个指纹之外，还为每个检查都要对比的十个变量（`PATH`、`PYTHONPATH`、`PYTHONHOME`、`PYTHONNOUSERSITE`、`PYTHONSAFEPATH`、`VIRTUAL_ENV`、`OMP_NUM_THREADS`、`MKL_NUM_THREADS`、`OPENBLAS_NUM_THREADS`、`CUDA_VISIBLE_DEVICES`）中有值的每一个各记一个摘要；验证包带着这份记录。比较时的环境与基线不同时，`environment_changed` 会写出环境不同的检查名，从不写值。基线里有这些检查的记录时，还会写出摘要不同的变量名；这十个都没有不同时，写出检查通过自己的 `env_allowlist` 继承的名字作为候选（验证验证包时还包括检查 `env` 里的名字，因为这些值是验证时给出的）；只出现在一侧的检查，或者没有这类名字的检查，只写检查名。没有这份记录的基线（由不留记录的版本采集，或它的验证包由那样的版本导出）和以前一样比较，不写任何变量名：问题会提示重新采集基线，才能写出变量名。任务的 worker 并不在 shell 的环境里运行，所以任务冻结的基线和它的验证包在 shell 里验证时会是 `environment_changed`，直到 shell 给这十个变量的值和 worker 的一样；问题会写出其中哪些不同。这是对整体继承环境的检查说的。带 `env_allowlist` 的检查只拿到它列出的名字：没有列出任何不同的变量时，它本来就没有差别；列出了 worker 不会从启动任务的进程保留的名字（你自己的变量）时，只要 shell 设了这个名字它就一直有差别（十个变量都相同时，问题会把这类名字列为候选）。worker 带 `PYTHONNOUSERSITE=1`，没有 `VIRTUAL_ENV`、`PYTHONHOME`、`PYTHONSAFEPATH`，不给检查任何 `PYTHONPATH`，`PATH`、`CUDA_VISIBLE_DEVICES` 和三个线程数变量则来自启动任务的那个进程。在启动任务的那个 shell 里，一行命令就能让验证的环境一样：`env -u VIRTUAL_ENV -u PYTHONPATH -u PYTHONHOME -u PYTHONSAFEPATH PYTHONNOUSERSITE=1 nanolize verify-bundle ...`；如果之后激活了虚拟环境，它的 `bin` 会排在 `PATH` 最前面，这时还要给出激活之前的 `PATH`（`nanolize` 装在那个虚拟环境里时用完整路径调用）。公开的验证包会带出这十个变量中每个有值的变量各一个摘要，其中的短值（user-site 开关、线程数、GPU 编号）可以靠尝试从摘要还原出来。不要在配置或报告中填写凭据。

审计覆盖声明的检查 Python 进程，不会自动传播到它启动的 worker 或其他子进程。Python 启动 hook、子进程内部实现和外部服务仍有观测限制。运行来源审计用于发现回归，不提供恶意代码隔离保证。

## 8. 验证全新安装

源码目录里测试通过，还应验证安装后的包。`install-check` 为 Python 项目创建不共享系统包的临时 venv，在源码目录外运行明确的 build/install/smoke 命令，完成后删除环境。

安装步骤也可以以 `{node}` 或 `{npm}` 开头（该步骤 `PATH` 上的第一个 Node 和它的 npm）；没有 `{python}` 步骤的清单不建 venv，这时 `{environment}` 是一个空目录。对 Node 包，`propose_test_environment` 在 `node.installation` 下给出建议步骤：打包、把归档安装到空目录、加载入口（见 [Node and TypeScript projects](node-projects.md#installation-checks)）。

例如创建 `install-checks.json`，将 `acme` 替换为目标包名：

```json
[
  {
    "name": "install-package",
    "argv": ["{python}", "-m", "pip", "install", "{repo}"],
    "timeout": 300
  },
  {
    "name": "installed-smoke",
    "argv": ["{python}", "-I", "-c", "import acme; print(acme.__file__)"],
    "runtime": {
      "python": true,
      "modules": ["acme"],
      "allowed_roots": ["{environment}"]
    },
    "timeout": 30
  }
]
```

```bash
nanolize install-check "$TARGET_REPO" --checks install-checks.json \
  --output "$TARGET_REPO/.nanolize/installation.json" \
  --allow-execution --json
```

每条命令必须以 `{python}` 开头（即新环境的解释器），或者像上面说的以 `{node}`、`{npm}` 开头；以其他程序开头的步骤会被拒绝。另有 `{repo}` 和 `{environment}` 两个占位符。`{repo}` 是 checkout 中已跟踪和未被忽略文件的私有副本，Git 版本与原 checkout 相同，因此 `build/`、`*.egg-info` 等构建产物不会写进 checkout；改动副本中复制来的文件或副本的 HEAD 会使检查失败。工具不猜测安装命令，也不自动安装某种深度学习框架；CPU/GPU 依赖、构建工具、wheel 位置、真实业务 smoke 应在明确的命令中提供。安装命令可以联网，行为取决于调用者提供的 argv。

默认不继承 `PYTHONPATH`、`PYTHONHOME` 等 Python 搜索路径。若显式覆盖环境，可扩大导入范围，应配合 `runtime` 检查。首次失败后，剩余安装步骤记为未运行，不能计作通过。

即使每个步骤都通过，checkout 的文件清单不完整时安装检查仍算失败；记录里的 `inventory_incomplete` 会说明是哪些文件、为什么。如果原始仓库在本次选择不使用的文件里有可能是生产源码却无法解析的 Python 文件，或者有指向不存在目标的符号链接，请同时传入原始仓库的方案（`--plan plan.json`；MCP 工具接受 `plan` 或 `plan_path`）：只要候选版本保持方案记录时的原样，这类文件就被放过。不会被放过的有：候选版本改动或新增的文件；链接文本是绝对路径、指向仓库之外或经过另一个链接的符号链接（这种链接不取指纹，所以仍然带着它的候选版本不会被放过：在候选版本的提交里删掉这个链接即可；任务生成的候选版本不包含本次选择不使用的链接，只有位于验证方在每个候选版本里都保留的文件名上的链接例外，这种情况下 `task_doctor` 会把清单标为 blocked；清单为 ready 时 `task_doctor` 会点出这样的链接）；以及用记录指纹之前生成的旧方案时的所有这类文件（请重新生成方案）。不传方案时，这类文件一律算数。

此阶段是独立安装证据，不替代修改前的原始行为基线。其他工具链的项目没有自己的占位符：Go 模块或 Rust crate 的安装步骤以 `{python}` 开头，用一小段脚本去运行工具链（见 [installation steps](other-languages.md#installation-steps)）。

## 9. 生成与当前代码绑定的交付报告

独立运行 `report` 时，默认先修复符合条件的已执行行为失败，再生成报告。原始记录保持不变，新报告绑定修复后的候选及重新验证的证据；缺少修复上下文时会明确说明。使用 `--no-repair` 才仅渲染已有证据、不调用 agent。代码改变后不能沿用旧候选的安装通过记录。

nanolize 验证结束后，实时任务会沿用原功能图生成静态报告网站。节点展示重构前后代码量、压缩比例和验证状态，详情保留失败记录、未覆盖范围及证据。部分通过或失败的结果也会生成报告。

报告徽标分别展示**直接检查通过**、**部分直接检查通过**、**有关联检查通过**、仅有关联证据但没有确定通过结果，以及缺少验证证据。直接检查与关联检查分开计数；关联检查通过不代表当前模块通过，也不代表功能已被完整覆盖。**Failed** 只标记直接失败的模块，不传播给父模块、依赖模块、导入相关模块或功能步骤。即使无法确定失败归属，整体失败与原始记录也仍然保留。

功能步骤在所属模块有证据时显示 **Module evidence available（可查看模块证据）**，提供查看入口，不继承通过、失败或已执行的结论；没有证据时显示 **No step checks（无步骤级检查）**，已排除的步骤保持 **Out of scope（范围外）**。共享或未指定范围的检查可通过报告映射中的 `"check_targets": {"检查名": ["能力 ID"]}` 指定经过审阅的目标。报告与下载结果分别保留底层验证状态和证据分类；检查记录数量不是全部功能的验证覆盖率。

在 `nanolize review` 中加上 `--report-repository OWNER/REPORTS`，即可使用已登录的 `gh` 账号自动发布每次报告。默认发布分支为 `gh-pages`，可用 `--report-branch` 指定；没有配置托管时只生成本地网站。这不改变候选源码分支原有的验证发布门槛。

```bash
nanolize report "$TARGET_REPO" \
  --verification "$TARGET_REPO/.nanolize/verified.json" \
  --installation "$TARGET_REPO/.nanolize/installation.json" \
  --output "$TARGET_REPO/.nanolize/run-report.json" \
  --html "$TARGET_REPO/.nanolize/final-review.html" --json
```

如果没有运行全新安装，省略 `--installation`，报告会明确记录 `not_run`。结果页使用同一功能树，并展示原始源码量、目标与实际候选代码量、原版和候选检查结果、退出功能和未覆盖项。

手动生成网站时，在报告命令中增加 `--site /path/to/new-report-site` 和 `--mapping /path/to/candidate-mapping.json`，然后发布或查询部署结果：

```bash
nanolize report-publish /path/to/new-report-site --repository OWNER/REPORTS \
  --allow-publication --output /path/to/publish.json --json
nanolize report-status /path/to/publish.json \
  --output /path/to/publish-checked.json --json
```

只有经过匿名访问核实的部署才返回 `url`；`pending` 可以携带尚未确认可用的 `expected_url`。托管失败时本地报告仍保留。源码映射与发布方式见 [报告网站说明](post-nanolize-reports.md)。

报告绑定仓库、非测试源码、测试、依赖及已记录验证输入。验证后又修改了代码或输入，应重跑验证，不能把旧的通过结果挂到新代码上。旧记录缺少绑定信息时，不会被静默当作当前结果。记录是本地证据，不是数字签名或第三方证明。

结果状态需要结合原因阅读：

| 状态或证据 | 如何理解 |
| --- | --- |
| `checks_passed` | 当前保留范围的检查满足所声明的比较条件，不代表完整等价 |
| `regressed` | 相对原版出现明确失败或所声明的输出差异 |
| `fixed_baseline_failure` | 原版失败、候选通过；修复单独展示，不计作等价通过 |
| `preexisting_failure` | 原版本身失败，保留原始问题记录 |
| `unverified` | 存在环境、接口、输入、混合范围或覆盖缺口等不确定性 |
| `budget_status: met` | 实际源码满足预算，与行为检查是否通过分别判断 |
| 安装 `passed` | 明确提供的全新安装和 smoke 步骤成功 |

依赖变更会区分已退出整组件的安装文件删除、保留依赖变化和构建方式变化。未知变化仍需处理；明确回归和每项检查结果不会被一个整体状态掩盖。检查组数不是 unit test 数量。

输出文件采用不覆盖方式保存。重跑时使用新的文件名，保留原版基线和历史报告。

## 10. 分享与提交结果分支

正常功能选择流程使用前面的实时审阅。需要临时分享只读报告快照或静态导出页面时：

```bash
nanolize share-preview "$TARGET_REPO/.nanolize/final-review.html" --ttl 3600 --json
nanolize preview-status RETURNED_PREVIEW_ID --json
nanolize preview-stop RETURNED_PREVIEW_ID --json
```

临时链接默认 1 小时，最大 24 小时，依赖本地进程及 tunnel。公开预览会脱敏命令、日志和本地绝对路径。长期公开页面应把静态 HTML 部署到明确选择的持久托管服务；本工具不会把临时 tunnel 描述成永久链接。

确认用户已授权远程写入后，Agent 可提交目标分支：

```bash
git -C "$TARGET_REPO" add <explicitly-reviewed-files>
git -C "$TARGET_REPO" commit -m "Create selected core edition"
git -C "$TARGET_REPO" push origin HEAD
```

不要提交 `.nanolize/`、环境、权重、原始私有日志或凭据。PR 和 merge 按另行获得的用户授权执行；源码分支只有显式配置 `--publish-remote` 才会推送；公开报告使用独立的 `--report-repository` 配置，手动发布报告需提供 `--allow-publication`。

## 换到其他 repo 时需要改变什么

| harness 可复用部分 | Agent 为每个项目准备的部分 |
| --- | --- |
| 静态盘点、预算和依赖闭包 | 核心工作流、功能树及真实文件映射 |
| 测试库存和原版基线保护 | 测试 node ID、混合范围与适配契约 |
| 实际解释器和模块来源审计 | 目标命名空间、源码根目录和退出的扩展 |
| 全新安装执行器 | CPU/GPU 依赖、构建和真实安装 smoke 命令 |
| 版本绑定报告和功能树页面 | 数据准备、资源路径、未覆盖行为及交付说明 |

Detectron2、accelerate、ComfyUI 无需各写一套 harness。它们的功能含义、依赖和验证命令不同，由 Agent 提供仓库适配配置。工具不内置 Detectron2 模块名或训练配方。

## 衡量 agent 在两份代码上完成任务的消耗

nanolize 的作业保证保留的行为不变，并报告代码体积。agent 在压缩后的代码上干活是不是真的更省，作业不回答；想知道的话，用 task-effort 工具自己测。它不属于任何作业，也可以用来比较任意两份代码。

```bash
nanolize task-effort-measure ./repo --study ./study --label original \
    --runs 10 --model MODEL --allow-execution
nanolize task-effort-measure ./repo-nanolized --study ./study --label nanolized \
    --runs 10 --allow-execution
nanolize task-effort-report --study ./study
```

- **它做什么。** 先冻结一组任务：可以让 agent 针对这个仓库出题（不另外指定时出一个 `modify` 任务），也可以用 `--tasks` 给自己的任务。然后在每份代码上让全新的 agent 会话把每个任务各做若干次，每次都在各自独立的隔离副本里进行；做完由隐藏的验收检查判定是否完成，并记录消耗的 tokens。
- **结果怎么读。** 报告给出第二份代码相对第一份的消耗比值和 95% 区间，例如“0.90，区间 0.74 – 1.10”。区间跨过 1 表示看不出差别。tokens 按未缓存输入、缓存输入、写入缓存、输出分项列出，另有一个按计费比例折算的数；用 `--weights` 可以换成自己模型的比例，不需要重跑。
- **要跑多少次。** 同一任务在同一份代码上，两次解题的消耗可以相差一倍。每边 3 次只能看出成倍的差别；要看出 20% 的差别，通常每边需要十几到几十次。报告会按已测到的波动给出需要的次数。次数可以事后追加，已有的不重跑。
- **要花多少。** 它很贵：每次解题通常是十几万到几十万 tokens，一个任务两边各 10 次就是几百万 tokens。`--max-total-tokens`（默认 6,000,000）是整个工作目录的总预算。每个任务先各做一次，工具据此估出其余次数的花费，预算不够就不开始。
- **局限。** 结论只对这几个任务、这个模型和这个版本的 agent 命令行成立。两边最好在同一时段测量。只保留核心功能的压缩版，要让任务落在两边都有的功能上：先测压缩版，或者用 `--scope-note` 说明范围。

完整说明见 [docs/task-effort.md](task-effort.md)。

## 记录一次运行做了什么，并把它做成网页

一次运行的记录散落在状态目录里，是许多形状各异的文件；作业的公开记录只保留最近 100 条事件，`nanolize reset` 会把它们全部删掉。trajectory 工具把这些记录读成一份带版本号的 JSON 文件，并由它生成一个 HTML 页面。它不属于任何作业：只读已保存的记录，不启动 agent，不运行检查，也不改动状态目录里的任何文件。

```bash
nanolize trajectory record --state-root STATE --output run.json --site run.html --follow   # 作业运行期间持续记录
nanolize trajectory record --job-dir STATE/jobs/jobs/JOB_ID --output run.json               # 或者事后任意时刻记录
nanolize trajectory site main.json parallel.json --output compare.html                      # 多次运行放在一个页面里
```

- **一份 trajectory 记了什么。** 按顺序的每一步：controller 的每一轮（它的理由、它得到的建议、它选的调用）；每一次工具调用（谁选的、日志里保存的参数和结果、它运行在哪个候选版本上、它保存的记录用几个字段概括的内容）。每个模型会话的角色、用时、token 和（runner 报告了的话）花费，以及它属于哪一步。每个候选版本、每一次与原版的比较、owner 的回答、提交之前 host agent 报告的内容、作业的事件，以及各项合计。还有功能图：每个能力、它的检查和测试、原版的结果和每一轮的结果，以及把它们放到时间上的时刻；作业对它冻结的契约所做的记录；每个会话在处理哪些能力。
- **页面展示什么。** 顶部的数字；一条时间线，画出什么时候跑了什么（同时运行的会话各占一行，空闲的几个小时会折叠）；每一轮和每一次调用，可搜索；每次比较通过的检查数和体积；按角色汇总的会话。页面里有多份 trajectory 时，开头是一张并排对比的表。页面是单个文件，不从网络加载任何东西，可在中英文之间切换。
- **某一时刻的运行。** 时间线上的竖线是页面当前显示的那一刻：可以移动它、逐步前进，或让它自己播放。它下面是作业当时的状态、正在运行的调用和正在工作的会话；功能图显示仓库的各个能力以及到那一刻已经通过的测试，并标出当时有会话在处理的能力。`nanolize trajectory site --output viewer.html` 生成一个不含任何运行的页面，在浏览器里打开你选择的 trajectory 文件。
- **持续记录才不丢事件。** 加上 `--follow`，文件每隔几秒重新记录一次，直到作业结束，所以它也保存了作业自己的记录里已经没有的事件，以及每个耗时较长的步骤在运行期间进行到了哪里。
- **局限。** trajectory 保留 agent 写下的文字以及文件和检查的名字；作业按项目自己声明的性能做验收时，还保留每条性能声明引用的项目原句和项目自己的运行命令。`--detail public` 对这些记录保留 id、计数和时间（每条声明留它的 id 和结果），另外原样保留这次运行的公开记录里的文字，其中有作业的事件、它的错误、宿主 agent 报告的内容，以及 controller 提问的开头部分。这些文字本来就显示在运行页上，谁打开运行页都能看到，其中可能出现项目的文件名或调度器的分区名，所以公开级别的 trajectory 在分享之前也要先读一遍。除了声明引用的原句，trajectory 从不包含文件内容，也从不包含检查的命令或输出，状态目录、仓库和 home 目录下的路径一律写成占位符。它记录的是一次运行做了什么；除了其中各次比较实际观察到的内容之外，它不是行为得以保留的证据。

完整说明见 [docs/trajectory.md](trajectory.md)。

## 底层验证与历史证据

底层基线与比较 API 保留用于历史证据，不启动实现 agent，也不保证其输入隔离。CLI 的 `verify` 命令默认启用修复，因此下面的手动比较显式使用 `--no-repair`。新的 graph 任务统一使用前文流程；需要完整范围时保持所有功能选中：

```bash
nanolize inspect "$TARGET_REPO" --json
nanolize baseline "$TARGET_REPO" --checks checks.json \
  --output "$TARGET_REPO/.nanolize/strict-baseline.json" --allow-execution --json
# 独立准备候选，保留原始检查和契约。
nanolize verify "$TARGET_REPO" --baseline "$TARGET_REPO/.nanolize/strict-baseline.json" \
  --allow-execution --no-repair --json
```

检查的 `compare` 支持 `exit` 与完整 stdout/stderr 的 `output`。位级输出比较要求输入与输出稳定、可复现，并应在兼容运行环境下使用；测试成功不证明所有输入、GPU 行为、模型精度或训练收敛都保持不变。

每个检查在独立的进程组中运行，检查结束时整个进程组会被终止：某个检查启动的后台服务在下一个检查开始前就已不存在。后续检查需要的服务请在检查之外启动，作为拥有独立会话的守护进程运行。通过的 output 检查在捕获基线时会运行两次，副作用也会发生两次；两次输出不同记为 `unstable_baseline_output`。当候选会运行在与原版不同的代码树中时（除 `fixed` 之外的任务在冻结阶段），每个通过的、不是场景检查的 output 检查还会在另一路径下的代码树私有副本中再运行一次（只有一个检查 worker 时也一样）。在那里输出不同的检查会被再问一次：单独在副本中再运行一次，并在原代码树中再运行一次。原代码树这次的输出与第一次不同，记为 `unstable_baseline_output`；单独运行时输出与原代码树相同，则不作记录；否则记为 `tree_dependent_output`：它的输出里有所在代码树的路径，或随所在位置而变。比较时，只要输出仅在副本中有差异的那些流（stdout、stderr）上与原版不同，并且差别只来自代码树本身，结果就是 unverified（`tree_dependent_output`），不会是 regressed：比较时把候选输出里它自己那棵代码树的路径换成原版代码树的路径，所以路径旁边的值照常比较；如果原版自己的两次输出（一次在原代码树，一次在路径与候选工作树等长的副本中）相差的不止是这条路径（代码树的目录名、按路径长度排版的行），这些流上的内容就不算候选的问题。退出码、用例，以及在两棵代码树中输出相同的流，照常比较。不做任何归一化：摘要仍是检查实际输出的摘要，输出与原版逐字节相同时照常通过。`fixed` 任务不做这次运行（它只有一棵工作树，先放原版、后放候选），手工捕获（`nanolize baseline`、`scope-baseline`）也不做：它的检出是原地修改、原地验证的；在捕获基线的那棵代码树里做比较时，也不读这个标记。基线记录会按顺序保留被重复检查的每一次重复运行（`stability.repeats`）：运行如何结束、输出的摘要，以及与第一次运行不同时差在哪里（`differs`：`status`、`exit_code`、`cases`，output 检查还包括 `stdout` 和 `stderr`）和最多 20 个状态发生变化的用例（`changed_cases`，其余计入 `omitted_changed_cases`）；`stability.repeat` 是最后一次运行。因此被报告为 flaky 或不稳定的检查能看出是哪一次运行不同、差在哪里。主进程退出后由子进程继续写出的输出不完整（`verification_output_incomplete`），不参与比较。Python 检查若没有自行设置或继承 `PYTHONHASHSEED`，会使用 `PYTHONHASHSEED=0`。每条结果都会记录实际使用的种子及其来源；基线和候选都记录了种子且两者不同时，比较结果为 unverified（`hash_seed_changed`）。种子不计入环境指纹，旧基线仍可比较。

测试运行器设置（pytest 配置文件，以及 `pyproject.toml`、`setup.cfg`、`tox.ini` 中的 pytest 段，包括被忽略的文件）和启动检查的工具（make、tox、nox、npm、yarn、pnpm）的配置随基线冻结。共享文件中只冻结归验证方所有的段落——`pyproject.toml` 的 `[tool.pytest*]` 和 `[tool.tox]`，`setup.cfg` 的 `[tool:pytest]`、`[tox:tox]` 和 `[testenv*]`，`tox.ini` 的 pytest 段，`package.json` 的 `"scripts"`——其余部分候选可以修改。启动配置（例如 `noxfile.py` 或 `Makefile`）属于检查编排而非生产代码，不计入 token 统计；修改、新增或删除它们会使结果变为 unverified（`test_runner_config_changed`、`launcher_config_changed`）。在检查的导入路径上新增与标准库、测试工具、`-m` 启动模块或已安装模块同名的模块记为 `import_shadowing`，属于候选代码缺陷，修复时会收到对应路径。

## 开发验证

各角色的 prompt 都是同一个目录文件
[`src/nanolize/prompts/prompts.json`](../src/nanolize/prompts/README.md) 里的条目，按读它的角色命名；
Python 负责流程控制和动态数据。`nanolize prompts list` 列出条目，`nanolize prompts show 角色`
打印这个角色最终收到的全文，以及代码自己给它的文字（[`docs/prompts.md`](prompts.md) 是同一份内容）。修改后运行
`python scripts/sync_prompt_docs.py` 重新生成这一页，按 agent 实际读到的样子评审改动。
目录说明列出了文件格式、槽位规则、其他命令（`prompts find`、`prompts check`、`prompt_catalog.py format`）、
拒收代码表（设计的测试或作者的产出被拒时用的代码）和安装包验证方式。
`python scripts/measure_designs.py 作业目录` 不调用模型，只读作业目录，统计测试设计阶段拒收了什么、
花了多少：各步骤各代码的拒收文件数、各阶段和否决后那一轮的分钟数与美元数、按评审者写的理由统计的否决、
没有派设计者的叶子，以及设计步骤一个设计者都没有派的作业，按原因分（设计出的测试文件要用的测试运行器没有安装，或者这种运行器的测试文件还不会设计）。

```bash
python -m unittest discover -s tests -v
python examples/run_demo.py
python examples/run_capability_demo.py
node --test tests/*.test.cjs tests/*.test.mjs
python -m compileall -q src tests examples
python scripts/sync_workflow_docs.py --check
python scripts/prompt_catalog.py format --check
python scripts/sync_prompt_docs.py --check
```

`python scripts/run_tests.py` 并行运行同一批单元测试，每个测试类一个进程（32 核机器上约 1.5 分钟，
串行约 25 分钟）；可以像 `python -m unittest` 一样指定模块、类或测试名。上面的串行命令仍是基准，
main 上的 CI 运行的就是它。pull request 把同一批测试分成 6 个分片，每个分片一个作业、一个进程：
`python scripts/ci_tests.py --shard K/6` 按这条命令的方式加载全部测试，再运行分给它的测试类；
失败的测试不超过 5 个时会单独再跑一次，再跑通过则分片通过，并在作业摘要里把它们列为不稳定的测试。
`tests/durations.json` 只用于调度并行运行和分片，用 `--record` 刷新。

机器上有可用的 bubblewrap（`bwrap`）时，测试里的检查和作业里一样在沙箱中运行，两个沙箱自身的测试也会运行
（`test_check_integrity`，以及 `test_claude_runners` 里使用真实程序的那几个类）；没有时这些测试被跳过，检查以账户身份运行。
检查要用到工作树旁边临时目录里的东西（计数文件、主人 `PYTHONPATH` 上的模块）的测试，让这些检查以账户身份运行（`tests/check_scenes.py`）。
直接运行 pytest 的测试（`test_check_integrity.RealPytestTests`）需要运行测试的解释器里装有 pytest。

许可见 [LICENSE](../LICENSE)。

## 证据与执行控制（0.5.0）

[完整命令与工作流程](reliable-workflows.md) 说明本次改进的使用方法与边界：

- `discover-evidence` 返回摘要和稳定证据 ID，`evidence` 按功能、入口或检查查询分页；静态复用仍核对文件内容及当前接口契约，不复用动态验证结果。
- `export-bundle` / `verify-bundle` 将原版比较带入 CI，预期摘要在验证包之外独立固定。验证包只保存原版输出的摘要，不保存输出本身：输出里带有所在代码树路径的检查（`tree_dependent_output`），在带路径的那个流上无论差别是什么都只记为未验证，路径旁边的值变了也一样；任务自己的比较仍能分辨。验证包还带着基线的按变量记录：每个不同的检查环境里，十个固定变量（`PATH`、`PYTHONPATH`、`PYTHONHOME`、`PYTHONNOUSERSITE`、`PYTHONSAFEPATH`、`VIRTUAL_ENV`、`OMP_NUM_THREADS`、`MKL_NUM_THREADS`、`OPENBLAS_NUM_THREADS`、`CUDA_VISIBLE_DEVICES`）中有值的每一个各有一个摘要，验证时靠它写出哪个变量不同。这些摘要没有任何东西去校验，所以读到公开验证包的人可以靠尝试还原其中的短值（user-site 开关、线程数、GPU 编号），确认猜到的 `PATH` 等目录列表，并看出十个变量里哪些设置了值。报告按能力展示已验证、失败、部分、未知及范围外状态。
- `doctor` 检查显式任务条件；实时审阅及独立验证、报告入口默认在同一冻结基线上自动修复已完成比较所发现的行为回归，独立入口可用 `--no-repair` 明确禁用。可用 `--max-attempts` 限制总轮数，`--runner-timeout` 和 `--job-timeout` 继续限制运行时间。
- `job-cancel`、`job-resume`、`job-cleanup` 控制原有任务及其检查点；网页提供对应按钮。`review-stop` 只停止接收新提交，不等于取消已有计算。
- 每个任务由按策略选择的阶段工具组成（见 [job tools](job-tools.md)）。默认由一个只读、看不到原始源码的 controller agent 全程驱动：每一轮它选一批工具调用（阶段工具的行为和前提条件不变，被阻塞的调用会退回给它），可以让多个作者在并行的实现工作区里工作，也可以向 owner 提问（用 `job-answer` 答复，或在 run 页面上问题下方的输入框里答复）；owner 还可以用 `job-diagnose` 给某个失败的问题附上诊断说明。每一步（包括交付）都由它决定；plugin 的修复策略作为建议（advice）放在它的上下文里，它无法回答时，任务按建议走这一步。`review --strategy fixed` 用同一套工具按 plugin 的固定流程执行；作者 runner 不是 codex 时，需要用 `--controller-policy` 给出 controller 的 `runner_argv`，或者改用 `--strategy fixed`。`review --parallel`（skill 的 `parallel=on`）打开任务的并行模式（默认关闭）：controller 可以让一组作者在各自的并行工作区里写，整组算一次作者调用（`run_parallel_agents`），建议的步骤把首次实现的各个 scope 放在一组里同时写（分成两组只多花一点时间时分两组；不开并行模式的 controller 任务按 scope 的依赖层逐层写）、把分属几个 scope 的失败一起修，owner 没有设置的并发数也会调高：同时检查的敲除数和同时运行的检查数（测试设计的会话数不受影响，开不开并行模式都是每个目标一个会话）。`job-hold` 让任务在当前步骤结束后暂停（可续跑；controller 任务此时的状态是 `paused`，controller 等待回答时也是，没有待处理的事项后即可续跑；它在冻结阶段的两个步骤之间也能暂停，续跑时从已完成的步骤之后继续；仍在冻结阶段的 fixed 任务要到契约封存后才暂停，回执的 `hold.takes_effect` 会写明，在那之前要停下只能用 `job-cancel`）；`job-state`、`job-fork`、`job-call`、`job-step` 用来查看任务，并在暂停的任务或私有 fork 上以前台方式单独运行某个阶段工具，调试一个阶段不必重跑整条流水线。同一仓库同一时间只运行一个任务或一次手动调用：等待仓库执行锁的任务会注明持有者，等待时间不计入它的时间预算。`job-call --request-id` 给一次调用命名：重复同一调用会返回已记录的结果，不会再次执行。对正在运行的 controller 任务，`job-call` 交给该任务的 worker，在两个步骤之间执行（worker 60 秒内没有接走的调用会被撤回并拒绝，什么都不执行）；加 `--background` 时操作一开始就返回，`cancel_operation`（controller 任务）只终止这个操作自己的进程。
- controller 任务有一份运行账本：每次观测都存为不可修改的工件，并绑定它所基于的候选版本、契约、owner 版本和环境；每个候选版本都连同其产生方式一起归档。运行页会列出 controller 任务的候选版本（当前的、选定的、各自观测到的证据）、controller 每一轮的全部调用、契约与各版本号、尚未结束的操作，以及等待 owner 处理的问题和修订请求。controller 可以保存、恢复、合并和选定候选版本，按任意顺序观测证据并交付。它把原始代码放在单独的 worktree 中：`prepare_environment` 可准备任一 worktree，`capture_baseline` 在其观测的内容都未变化时复用已保存的、属于任务当前计划的原始基线（`force` 则重新采集；为处理之前的计划保存的基线会重新采集，并行模式下如果重新采集读到的内容会一样，则直接沿用）。它还可以用 `request_revision` 提议追加检查或替换知识库，但只有 owner 能授权：`job-authorize JOB --revision revision.json --allow-execution` 只保存授权、不执行任何东西，已交付的任务会被重新打开为 `paused`。
- `review --performance on` 为这次审阅的任务开启性能验收；默认关闭，没有开启的任务不做也不报告任何与性能有关的内容。任务测的是项目自己声明的性能：`discover-performance-claims` 列出仓库里谈性能和测性能的地方（只读 Git 跟踪的文件，不执行任何代码），据此写成的声明列表放进该选项的 JSON 文件（`claims`）。项目自己的基准命令写在清单的 `performance_commands` 里，不论列表里有什么（空列表也一样）都会测量；既没有声明、清单里也没有这样的命令时，什么都不测，结果会写明。任务工具 `compare_performance` 在随契约冻结的基准上，把行为验收已通过的候选与原版对比，记录作为该候选代码的 `performance` 类证据保存（文件相同、重新保存的候选沿用这份记录）。它只给工作负载计时；计数测试是契约里的计数检查，每次全量行为比较都会运行它们（定向比较只运行它点名或筛出的那些），并与行为检查分开列出（`count_checks`），这个工具从同一份代码的完整比较里读取它们的结果。记录不达标的候选上的 repair 调用就是性能修复，与行为修复、优化分开计数。记录不达标的交付带缺口 `performance_not_preserved`；记录什么都没有判定、或者根本没有记录的交付，有本该测量的东西时带缺口 `performance_not_measured`，没有时不带性能缺口（每条声明在这次任务里要么不适用，要么任务没有办法测量、而且提交之前计划就已经表明了这一点，同时也没有不被任何声明指向的命令声明）。这两个缺口都从不算失败。只有开启了该选项的任务才有这个工具：其他任务的 controller 看不到也不能调用它。测量在任务的检查所在的地方运行（`--check-executor`；默认只要机器上有可用的调度器，就在 Slurm 计算节点上），记录会写明在哪里测的。
- `--backend` 选择本地或单节点 Slurm 执行器。持久本地进程身份依赖 Linux `/proc`；Slurm 已用模拟调度器做回归，尚不能据此声称真实集群或 GPU 验证通过。
- `identity` 检查旧页面与服务端的 schema、行为标注和版本身份。缺失身份保持未知；新任务要求 schema 3 的明确范围选择；历史冻结计划和证据保持原含义，旧选择页面应重新打开审阅后再提交。
- `scripts/build_distribution.py` 在全新环境验收一次构建的 wheel 与独立插件 ZIP，记录哈希；CI 上传同一批已验收制品，不重新构建或自动发布包。

快速使用示例：

```bash
nanolize discover-evidence /path/to/repo --store-dir /path/to/evidence --json
nanolize evidence /path/to/repo --id EVIDENCE_ID --store-dir /path/to/evidence --limit 25 --json
nanolize export-bundle /path/to/original --baseline baseline.json --output bundle.json --json
nanolize verify-bundle /path/to/candidate --bundle bundle.json --expected-sha256 PINNED_DIGEST --allow-execution --json
nanolize review /path/to/repo --capabilities capabilities.json --state-root /path/to/state --allow-execution --json
nanolize job-status REVIEW_ID JOB_ID --state-root /path/to/state --json
nanolize job-cancel REVIEW_ID JOB_ID --state-root /path/to/state --allow-execution --json
nanolize job-resume REVIEW_ID JOB_ID --state-root /path/to/state --allow-execution --json
```

验证包 v1 要求可移植的相对输入路径和运行来源，支持一个显式 Python 解释器；它不会打包整个仓库或安装目标环境。运行来源目录可以在仓库内，也可以在检查所用解释器的环境内（导出为 `{prefix}`／`{base_prefix}`，验证时向解释器重新询问）；叶测试有效性策略中只属于本机的内容不导出：测试模板的环境变量值、含路径的命令参数（包括旗标后的路径、`../x`、`~user/x`）、含路径的豁免理由，在包里一律写成 `withheld` 这个词，不写摘要；回执的 `withheld` 列出这些字段。运行来源目录不能以 `{` 开头（会被当作占位符）。命令里出现的其他绝对路径仍然拒绝导出，报错会指出是哪个字段。验证包要离开本机，所以其中的描述性文字（goal、label、description、interface 条目）比给作者看的文字管得更严：只允许单段路径（`'/app'`）、HTTP 请求行里的路由（`GET /redirect/1`）和 URL，其他路径（`/project/alice/notes`、`/tmp/out`、`D:\work`）一律拒绝导出。不满足条件时明确报告不能导出，保留原本的本地验证。取消后的清理释放计算资源，但保留 worktree、分支、基线和日志；恢复使用原任务的次数及时间预算，不会重采基线或默默延长预算。未提供 token 或费用测量时记为 unavailable，不编造 0。

这份手册的中英文两版与 Skill 的流程表来自 `src/nanolize/assets/workflow.json`。修改后运行 `python scripts/sync_workflow_docs.py`；`--check` 检测说明是否过期。已完成任务、可用执行器和代码量达标都不代表完整功能等价。
