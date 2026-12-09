# nanolize

[English](manual.md) | [Simplified Chinese](manual.zh-CN.md)

nanolize helps coding agents build smaller implementations that take less effort to understand, diagnose, modify and run. One workflow covers both keeping every capability and selecting a smaller feature edition: **choose the scope, then independently rewrite its functional contract**. The advisory size target counts source and configuration tokens with the same pinned tokenizer for both versions. Physical lines are informational only. A job does not measure what working on the result costs an agent: an optional standalone tool does that, on any two copies of the code ([Measure what an agent spends on two copies of a code base](#measure-what-an-agent-spends-on-two-copies-of-a-code-base)).

| User control | Meaning |
| --- | --- |
| **Capabilities** | The usable core and its necessary dependencies are selected by default. **Core features / All features** are editable presets; individually add or remove optional modules. Foundations remain protected. |

Code sizing is automatic. The initial target is 50% of original source + configuration tokens; functional repairs may exceed it. CLI/API users can override the advisory percentage with `--retain` / `retain_percent`. The browser has no code-size input or slider.

The implementing agent starts with a new context, a new authoring workspace, and a private knowledge package for the selected functional contract, without the original's tests or Git history. From its first call it may consult the original's source: each call is lent, read-only, the production files (with the resource files beside them) of the capabilities it works on, of those they depend on and of the ones above them, and never a test. It writes its own code from them, copies none, and a repair is also told what the failed assertions of its failing cases compared. So a passing check shows that behavior was kept, not that it was written without sight of the original: the result and the report say what each call was lent and opened, and the report how much of the delivered code repeats the original line for line. The public graph helps people choose scope; the private package gives the agent interfaces, behavior constraints, dependencies and explicit unknowns. A separate verifier retains the original tests and behavior baseline. Every selected capability remains an obligation; an unmet size target cannot authorize further feature removal.

The `required` flag identifies permanent foundations, not this run's selection. Selecting **All features** never changes it. Dependencies remain protected while selected consumers need them; removing those consumers allows deselecting their optional dependencies. Foundations protect behavior, not original files or architecture. Split composite entrypoints into functional workflows: selecting inference CLI must not pull in unrelated training or speech commands merely because they share a file. The host agent reviews these boundaries; no importance score or per-feature human approval is needed.

Use `plan --scope all` or `review --scope all` for full scope; Python/MCP planning and live review accept `scope_preset="all"`. With no scope choices, planning defaults to core. An explicit `excluded=[]` preserves an all-selected saved/custom plan; use `locked=["feature-id"]` with the default core preset to add features and their dependencies. Exported schema-3 selections remain exact and are never replaced by the new default. `--selection` and `--scope` cannot be combined.

After Submit, only retained functionality and necessary dependencies require acceptance and repair. Retired checks are neither run nor counted as passes. Mixed checks need retained-scope adaptations before baseline capture.

Final reports show the interactive graph immediately after a compact behavior/code summary, with detailed measurements and repair history collapsed below. No nested scrolling report iframe is needed. They show the full original token count, the estimated original footprint of selected features, and the rewritten token count. They distinguish scope reduction from rewrite reduction. Shared source counts once, and all original configuration remains in the selected estimate. These are mapped-file attribution estimates, not exact semantic savings; overall and rewrite percentages have different denominators and must not be added.

```mermaid
flowchart LR
  A["Connect a repository and collect static evidence"] --> B["Agent maps capabilities and checks"]
  B --> C["Choose capabilities"]
  C --> S["Submit & start in an owner-configured live review"]
  S --> D["Review test scope and freeze the original baseline"]
  D --> E["Fresh agent rewrites the selected functional contract"]
  E --> G["Run configured candidate and installation checks"]
  G --> F["Compare with the original and check runtime provenance"]
  F -->|Confirmed regression| R["Local repair, allowing code growth; targeted checks"]
  R --> F
  F -->|Repair stalls or runs out of attempts or time| W["Restore the candidate with the fewest failures and verify it fully"]
  W -->|delivered_with_failures, failing tests listed| H
  F -->|Full behavior acceptance| K["Save checked generated candidate"]
  K --> H["Generate the version-bound functional report"]
  H --> I["Publish to the configured report repository"]
```

The CLI, MCP server, and [simplify-code skill](../skills/simplify-code/SKILL.md) share the same Python core. The plugin structure takes inspiration from [REA](https://github.com/morluto/rea). Static inspection and planning do not call a model. An owner-authorized live review can launch the configured coding agent after the browser submission; source-branch publication requires an explicit remote setting, and nanolize never merges result branches. Completed verification also produces a functional report site; configure a report repository to publish it automatically.

## Versioned workflow

<!-- NANOLIZE_WORKFLOW:start -->
| Stage | Tools | Completion condition |
| --- | --- | --- |
| Discover and diagnose | `discover_evidence`, `inspect_evidence`, `build_code_index`, `plan_capabilities`, `build_agent_knowledge`, `open_input_branch`, `propose_contract`, `bind_understanding`, `task_doctor`, `try_runners`, `design_leaf_tests` | Static evidence has an identity. Where a structure index can be built, nanolize builds it on a copy of the commit. Plan the first manifest once as a draft and correct what its scope check names. Convert the manifest of a Python project to an external contract, or build private behavioral knowledge with source and capability-semantic bindings when the original's structure is kept; then bind the reviewed manifest to the index. Unresolved behavior stays unknown, and a run without an index says so. |
| Select capabilities | `plan_capabilities`, `discover_performance_claims`, `start_execution_review`, `submit_execution_review` | Default to core plus dependencies; Core features / All features are editable presets, and individual choices determine scope. No size target input is required: rewriting uses an internal advisory 50% source/configuration token target, overridable through CLI/API. The live review is served on this machine alone by default, with a working Submit; with `public=True` it is public and needs no ChatGPT sign-in. When performance acceptance is asked for, list where the project itself speaks of its performance and where it measures it, write its claims with their sources and pass them with the option; the page lists them before Submit. Explicit static exports and report snapshots remain read-only. |
| Freeze the selected original contract | `audit_check_scope`, `capture_capability_baseline`, `export_verification_bundle`, `export_agent_knowledge` | Audit selected coverage and mixed-check or mixed-knowledge adaptations. Freeze original behavior and the selected knowledge package (what the capability graph states, never code); require a usable output contract and passing retained original checks. Leaf tests are also validated by default (case reports, repeated runs, leaf knockouts); the job designs tests for selected leaves without a valid one (and, for leaves of C/C++, Rust and Go source it has a build shell for, for those whose tests are valid only without knockout evidence) and captures the baseline again with them; gaps are warnings unless a strict policy requires a valid test for every selected leaf. |
| Rewrite the selected graph | `query_agent_knowledge`, `execution_job_status`, `cancel_execution_job` | A fresh authorized runner retrieves the selected behavior knowledge in an empty authoring workspace and may read the original's source of the capabilities it works on, lent read-only for each call (never a test); it copies no code from it. Global constraints always apply; unknowns remain explicit, and original structural relationships do not prescribe the new architecture. Scope stays fixed throughout repairs. Every repair preserves types, validation, diagnostics, automatic behavior and legacy contracts; avoid material slowdowns and new configuration languages. Functionality takes priority over size: allow local code growth during repair and defer unrelated simplification until behavior acceptance. |
| Verify and repair | `verify_capability_scope`, `verify_verification_bundle`, `check_installation` | Live jobs and standalone verification/report entrypoints repair completed behavior failures by default, unless repair is explicitly disabled. Use an isolated candidate branch, a frozen original contract and an author that never sees a test; every author call, a repair included, may read the original's source of the capabilities it works on, the result says what was lent, and the report how much of the delivered code repeats the original; screen failed and dependency-related checks, then run all retained checks before acceptance. Deferred checks are unrun, never inherited passes. Missing repair context blocks repair explicitly. Unrun checks and flaky or failing originals stay gaps; a check the candidate times out, or cuts off at an output limit the original stayed within, counts every test the original passed there as failing. Repair stops after 3 rounds in a row without fewer failing tests, at the explicit attempt limit, at a live job's limit on behavior repairs (6 by default), when too little time remains for another author call, or with only inconclusive checks left; without another author call, the saved accepted candidate, else the one with the fewest failures, is restored once and fully verified again. With performance acceptance on (an owner's switch, off by default), a behavior-accepted candidate is also measured against the original, in one batch on one machine, on benchmarks designed and validated at freeze, and on the project's own benchmark commands that the manifest declares, for what the project itself declares about its performance (the claims of the setting and the command claims of the manifest; a project that declares neither is held to none); a slower one gets performance repairs (2 by default, counted apart from behavior repairs and optimizations), and what stays slower is delivered with the gap performance_not_preserved, never as a failure. |
| Preserve the accepted candidate | `execution_job_status`, `cancel_execution_job`, `resume_execution_job` | After full behavior acceptance, preserve the generated candidate and stop size-only optimization. Functional repairs may exceed the advisory target; measured misses remain visible but do not block delivery. Existing repair, optimization and resource limits still apply. |
| Deliver or recover | `create_run_report`, `publish_report_site`, `report_publication_status`, `resume_execution_job`, `cleanup_execution_job`, `close_input_branch` | Before reporting, finish eligible default repairs or record why repair was disabled, blocked or stopped. Bind the functional report to the resulting candidate and evidence, preserving earlier failures and gaps. When repair stops before every check passes (stalled, at the attempt limit or the limit on behavior repairs, out of time, or with checks left inconclusive), the best candidate is delivered as `delivered_with_failures` with its failing tests listed for the owner only; the status is final and source-branch publication is blocked. Publish only the safe read-only site; report a public URL after anonymous verification and preserve local recovery artifacts. Separate full-original reduction from selected-footprint rewrite reduction using source/configuration tokens; shared-file and configuration attribution stays an explicit estimate. Present the native graph directly after concise independent behavior and code-size outcomes; collapse detailed measurements and repair history below it, without embedding the full report in a fixed-height iframe. |
<!-- NANOLIZE_WORKFLOW:end -->

## Requirements for every rewrite and repair

The frozen authoring contract applies the same rules on the first attempt and every repair:

**Functionality comes before compression.** Aim for the internal size target during the initial rewrite. Repair confirmed regressions in related capabilities and necessary dependencies, allowing local code growth. After full behavior acceptance, stop size-only optimization and preserve the checked candidate. For example, a 45% first attempt repaired to 58% can be delivered when behavior and installation pass; report the actual 42% reduction and the missed advisory target separately. Existing repair limits and resource limits still apply. A failed behavior check or unavailable measurement is never relabeled a pass.

- Implement every selected capability with fewer combined source and configuration tokens. Share repeated steps and batch equivalent operations when appropriate.
- Remove unnecessary documentation and comments. Keep only the shortest explanation needed to prevent a likely misunderstanding after making the code clear; retain required license and attribution notices. Two texts of the original are behavior and are copied unchanged: the examples of a docstring that a retained check runs as a doctest, and a docstring that the program itself reads when it runs (to print it as help or to parse its options out of it), with the string constants it joins to one.
- Preserve established calls, supported inputs, promised results, automatic behavior, input validation, actionable errors, and output, warnings and logs needed to use or diagnose the project. Keep existing parameter and return type annotations.
- Validate legacy files and calling conventions against the rewrite. Old compatibility machinery need not survive when the new implementation already satisfies those contracts. Original implementations and test fixtures stay verifier-owned.
- Avoid substantial slowdowns at representative project workloads. Missing performance or compatibility evidence stays an explicit gap. A live job measures performance only when its owner turns performance acceptance on (`--performance on`, off by default; see [Start a live browser review](#start-a-live-browser-review)).
- Do not introduce a configuration language, operation table or custom interpreter to disguise implementation as data. Existing user-facing formats remain compatibility obligations; their representation must still count toward the budget.

Size tokens are static repository content, not the input/output tokens consumed by model calls. These instructions do not turn passing a finite test suite into proof of complete equivalence.

## 1. Install and try the demos

Requires Python 3.11+ and Git. Install main from a clone (check out the branch first when reviewing an unmerged change):

```bash
git clone --branch main https://github.com/NVlabs/nanolize.git nanolize
cd nanolize
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
nanolize --help
```

The distribution and CLI are named `nanolize`. The Python package is
`nanolize`; `python -m nanolize` runs the same CLI. Environment
variables use the `NANOLIZE_` prefix, and generated local state uses
`.nanolize/`.

When updating an existing installation, reinstall this checkout and update your
command paths, Python imports, MCP configuration and environment variables. Start
a fresh review with a new state directory. Existing review pages, job checkpoints
and verification artifacts are not automatically migrated or relabeled; preserve
historical evidence and use its matching runtime to finish an existing job.

The pinned tokenizer's vocabulary ships with nanolize ([`src/nanolize/tokenizer/`](../src/nanolize/tokenizer/README.md)) and is checked by its SHA-256 before it is used, so measuring a size downloads nothing and needs no cache. If the vocabulary is missing or altered, measurement fails instead of switching to a different counting rule. The following demos need no model, GPU, training data, or external service:

```bash
python examples/run_capability_demo.py
python examples/run_demo.py
python examples/run_understanding_demo.py
python examples/run_understanding_delivery_demo.py
python examples/run_graph_rewrite_demo.py
```

The first demo creates a word-count project in a new temporary directory. It keeps counting and shared normalization, removes optional reporting, and then deliberately introduces a boundary error to confirm that the verifier detects a regression. The original tests remain unchanged, and the terminal prints the capability tree and artifact paths. The second demo checks a simplification that preserves all existing behavior. The third binds a reviewed manifest of a small sample project to the recorded structure index of that project, keeps code that a retired capability shares with a kept one, round-trips a scope selection, and verifies the resulting nano edition against original checks. It loads the recording: it starts neither the indexing tool nor a model.

The first four examples exercise analysis and verification with synthetic candidate fixtures. The graph rewrite demo exercises the live authoring pipeline. These are not accuracy benchmarks for Detectron2, accelerate, or ComfyUI.

The recording is what the pinned tool wrote for the sample project (`examples/structure_index/`). `scripts/verify_codegraph_integration.py` builds that index again with the real tool and compares the two; it is run by hand [before the pin moves](structure-index.md#how-the-pin-is-moved) and before a platform's first use, and no demo or test needs the tool. The pinned bundle was run on Linux arm64 (the installation, and builds on real projects); on Linux x86-64 and on macOS (arm64 and x86-64) it was run by the manually started check of the pinned tool (a CI job that is started by hand), once on each for this pin, and on no real project ([Prepare the pinned tool](structure-index.md#prepare-the-pinned-tool)).

The delivery demo combines a bound manifest, frozen output comparisons and a
real wheel installed in a fresh environment. It runs offline without a model or
training. Its negative cases demonstrate that changed output with exit code zero
and a failed installation cannot become successful delivery evidence.

The graph rewrite demo uses a fixed offline writer to exercise the actual live
execution pipeline. It keeps both text capabilities, verifies that the authoring
workspace starts with the contract and the knowledge only (no original test, no
Git history, and no original source but the read-only files a call is lent),
freezes output comparisons, and
builds and installs a real wheel in a fresh environment. Its synthetic example
meets a 50% source target while retaining all declared capabilities. It tests the
harness plumbing, not an LLM's ability to rewrite arbitrary repositories.

## 2. Use nanolize with a coding agent

After installing the Python package, connect it using the [Codex plugin configuration](../.codex-plugin/mcp.json), [Claude plugin configuration](../.claude-plugin/plugin.json), or [Antigravity plugin configuration](../.antigravity-plugin/plugin.json) ([mcp_config.json](../mcp_config.json)). The general MCP startup command is:

```bash
nanolize serve
```

The configuration's `command` can point to the environment where nanolize is installed, such as `/absolute/path/to/nanolize/.venv/bin/nanolize`, with arguments `["serve"]`. The target repository can use a different runtime environment from nanolize itself.

For example, give the agent this task:

> Use nanolize to build a smaller implementation from this repository's functional graph. Show the full capability map with the usable core and its dependencies selected by default; let me add optional features or choose All features. Target 50% of the original combined source and configuration tokens. Freeze the selected original behavior, then let a fresh implementing agent work only from the selected functional contract. Preserve original tests in the verifier workspace, check behavior and a fresh installation, and report actual source size, coverage gaps and the result branch. After nanolize, publish the functional graph with code-size comparisons and validation evidence to my configured report repository.

You can start with just a target percentage: the usable core and its necessary dependencies are selected by default. The understanding agent uses project promises, examples, implementation and callers to explain the graph and dependencies. You may add optional modules, switch to All features, or customize the selection. Directory names are not capabilities, and modules should not receive invented importance scores. Changing the percentage never changes the chosen functional scope.

### Install as a Codex plugin and watch a run live

This repository is also a Codex plugin marketplace ([.agents/plugins/marketplace.json](../.agents/plugins/marketplace.json)). Install the matching Python runtime first, so that `nanolize` is on the `PATH` Codex uses, then add the marketplace and the plugin:

```bash
python -m pip install /path/to/nanolize          # runtime for the plugin's MCP server
codex plugin marketplace add https://github.com/NVlabs/nanolize.git
codex plugin add nanolize@nanolize
```

A local marketplace is copied as a whole directory, so add it from a clean clone rather than a working checkout that holds environments or experiment data.

Codex applies its approval policy to the plugin's tools as to any MCP tool, and a call it refuses never reaches nanolize. Nobody answers a prompt in a run with `unattended=on`, so before such a run allow the tools of the `nanolize` server in Codex (its settings for the approval of MCP tool calls). The tools a run calls that nanolize itself marks as executing or as reaching beyond this machine (`destructiveHint` or `openWorldHint` in their annotations) are `prepare_test_environment` (installs packages), `build_code_index` (gets the pinned tool once), `task_doctor` (asks the scheduler which partitions it has, and changes nothing), `try_runners` and `start_execution_review` (start processes and call the runner), `capture_capability_baseline` (the trial of the checks before the review), `submit_execution_review` (unattended runs only), `resume_execution_job`, `cancel_execution_job` and `cleanup_execution_job` (a job that paused or is given up), the two status tools `run_dashboard_status` and `execution_job_status` (they look at the job's worker process, and ask the scheduler where it runs there), `close_input_branch` (removes the run's input worktree when you ask for it after the delivery; the branch stays), and `stop_nanolize_processes` (`$nanolize stop`). Two more write into the repository without being marked so: `open_input_branch` makes the run's input branch with its worktree and commits on it, and `propose_contract` writes the recovered test files into that worktree. The other tools of a run read the repository, write the run's own state and working files or serve its page.

In a Codex conversation started next to the repository, type `$nanolize tqdm` (a folder relative to the working directory, optionally followed by `model=NAME`, `agent=claude`, `unattended=on`, `performance=on`, `parallel=on`, `pair=on`, `account=NAME`, `partition=NAME`, `qos=NAME`, `gpu_partition=NAME`, `gpu_qos=NAME`, `public=on`, `scope=all`, `index=off`, `carry=auto`, `untested=keep` or `--cn` for a Chinese progress page; in Claude Code, type `/nanolize:nanolize tqdm` with the same options, see [Install as a Claude Code plugin](#install-as-a-claude-code-plugin)). The job's runners are of the kind of agent that started it unless `agent=` says otherwise: Codex's built-in commands, or Claude Code through the adapters in `nanolize.runners`. On a machine with a scheduler the agent finds the account, the partition and the QOS the job's checks are submitted with, unless `account=`, `partition=` or `qos=` name them (`gpu_partition=` and `gpu_qos=` name those of the batches that need GPUs); `pair=on|off` says whether the run is two jobs (a main job and a draft job): it is one unless `pair=on` asks for two, and the table below has that option with `carry=` and `untested=`. Invoking it authorizes this run to install the folder's runtime and test dependencies, to download and unpack the pinned codegraph into nanolize's own tools directory and run it on a copy of the repository, to execute the declared checks and to launch the runner, and to make a branch of its own in the repository (`nanolize/input-<id>`, in a second worktree under the run's state directory) on which it commits the test files its conversion recovers (it says which files and which commit, and does not stop to ask). Your own branch gets no commit and your checkout no file: after the run the tests are on that branch and on the result branch (`git log nanolize/input-<id>`, `git checkout nanolize/input-<id> -- tests`). It still asks before adding test files of its own, which go to that branch as well (a folder without tests needs none: the job designs its tests), and you still press Submit — unless you add `unattended=on`, which has the agent submit the selection you named and work around errors by itself, recording each in `issues.md`. For full control, ask `Use $nanolize-run to simplify /path/to/repo`. The [nanolize-run skill](../skills/nanolize-run/SKILL.md) first calls `start_run_dashboard`, which serves a local page showing the run's flow: what it is doing now and who is doing it (or what it needs from its owner while it waits, and what it delivered once it has), the path it took through the six stages — Discover, Select scope, Freeze contract, Rewrite, Verify & repair and Deliver — with a new row each time it goes back to an earlier one, who hands work to whom right now (every agent in its layer at a click), the budgets used and every step in order ([the run page](run-page.md); [docs/run-page-demo.html](run-page-demo.html) replays two real runs without a server, rebuilt from their trajectories). The page binds to `127.0.0.1`; forward its port to view it from another machine.

Three of the options say whether a run is one job or two, and what it makes of code that should stay as it is or that cannot be verified on this machine:

| Option | Values | Not written | Meaning |
| --- | --- | --- | --- |
| `pair=` | `on`, `off` | `off`: one job | `on`: two jobs, a main job that freezes the contract and verifies, and a draft job that writes the first implementation meanwhile. With a scheduler that can be used, the main job's checks run on a compute node. With no scheduler installed, both jobs run on this machine, always |
| `carry=` | `auto`, and/or paths (files or folders, separated by commas) | nothing is kept by this option | Files that stay as the original's, byte for byte, outside the job's size ratio. `auto` is a rule that keeps device kernel code and nothing else; a path keeps what you name, such as `carry=awq/kernels/csrc` or `carry=pkg/fast_path.py` |
| `untested=` | `keep`, `rewrite`, `drop` | `keep` | A capability that cannot be verified on this machine: `keep` leaves it as the original's code (outside the ratio), `rewrite` has an author rewrite it with no test behind it, `drop` leaves it out of this edition |

**One job unless you ask for two.** A run is one job, on a cluster too and whatever the size of the selection (earlier versions made two jobs by themselves for a large selection where a compute node could be used). `pair=on` asks for two. With a usable scheduler that is the pair it always was: the main job checks on a compute node while the draft job's authors write on this machine. With no scheduler installed (none of `sbatch`, `squeue`, `scancel`, `sinfo` on the `PATH` of the nanolize server) the two jobs run on this machine all the same, and nothing is refused for what their sessions could see of each other or for the size of the machine. The job gives every session a process space of its own where that is known to work for every runner of the job; where it is not (many containers), every session of both jobs is told in its prompt not to look at or signal processes it did not start. The first event of each job says which of the two it is, and the result (`pair`) says where the jobs ran, how their sessions were kept apart, what a reading of the sessions' commands found, which runs were started a second time because a signal had stopped the first, and which decisions of the main job's gates were lost to time or instability while the draft job worked beside it. Still refused, as before: a scheduler that is installed and cannot be used, Windows, and checks of selected capabilities that declare GPUs on a machine without one (settle those capabilities with `untested=` and submit again). With Codex runners there is no list of paths to hide from the job's sessions: other copies of the project on the machine are readable to them, and the agent says so before the run.

**Keeping code as the original's.** No code is kept by a list or a rule unless you say so (files that are pure data tables are carried as before). `carry=auto` keeps device kernel code: a compiled extension whose device source (`.cu`, `.cuh`, `.metal`, `.cl`, `.ocl`) is at least a quarter of it, as a whole; the device files alone of an extension below that; Python files that are half or more kernel code for a device; never a test file. `carry=<paths>` keeps the files and folders you name, and both can be written together (`carry=auto,pkg/tables`). Code can also be kept on the page where the scope is chosen, without typing anything when the run starts: every row of the capability tree has a mark at its end ("Keep as the original's"), and a capability that is marked, with what stands under it, stays as it is, exactly as if its paths had been named after `carry=`; what the run was started with is shown as kept there and is not changed on the page. Not sure what to choose? Both pages have the review's agent: switch on "Suggest ways to choose" and it reads the repository and proposes a few whole selections, each for a use it names (what to rewrite, what to leave out, what to keep as the original's, such as device kernels); a click fills the tree with one, and you adjust it before Submit. You can also tell it in a sentence what you want. A path that matches nothing is refused, so a typing error never keeps nothing without a word. Kept files are in every candidate unchanged, no author writes them, and they count on neither side of the job's size ratio; the result gives the job's figure and the whole repository's, and says what part of the difference was rewritten smaller, dropped, or kept. A kept file goes with its capability: where the selection leaves the capability out, its kept files are not in the edition. With the option or without it, what could be kept (what `carry=auto` would keep, and the other compiled code) is listed with the exact text to type: in the conversion's report, in the review's receipt and on the review page before Submit, and again in the result. Kept code is no gap of a delivery. What is checked of it without running it: every name a kept file imports from rewritten code exists there, and a name that stays missing is a gap, with which the delivery ends `completed_with_gaps`. A job that cannot get a build right after one author call for it, or a performance criterion when its repairs are spent, stops repairing it and names the original paths to put under `carry=` next time (`carry_suggestions`).

**Code that cannot be verified on this machine.** The causes are kept apart in three groups. The test environment (a module that does not import, cases skipped for a package that could not be installed, a check that fails or runs no case on the original, a GPU batch that only did not start in time): such a capability is always kept as the original's, with the advice to repair the environment and run again, unless you typed `untested=rewrite`. The hardware (a GPU that no node or this machine gives, every case skipped for want of a device, more GPUs asked for than a node has) and no valid test (compiled code no knockout reaches, tests that do not notice a broken capability, none that could be designed): these follow `untested=`, and with nothing typed they are kept: such a capability stays as the original's code, no author writes it, it is in no size figure of the job, the result names it, and that is no gap; it is verified by nothing here, and of what it uses of the rewritten code only the names it imports at the top of a module are looked for (`untested=rewrite` has it rewritten with no test, `untested=drop` leaves it out, with the exceptions this paragraph names). What the agent can see after its trial it settles before Submit (the review then opens with what is left out unticked, marked "Not in this edition"), and what the trial does not know is not dropped on its word; what only the job's freeze finds, the job settles by itself before it seals (it plans again and captures its baseline once more; a job in parallel mode whose settle left no capability out takes the baseline it has for the new plan where a capture would read the same of it, and runs no check for it), and nobody cancels or submits again for it. `drop` never removes a required capability, a path under `carry=`, or a capability that something which stays needs (a declared dependency, an import, a check of a capability that stays): that one stays as the original's files. One consequence of `drop` to know: what is needed is read from the declared dependencies, the plan's table of imports and the checks of what stays, so a capability that is reached only by a name built at run time (a dispatcher that picks a backend by a string) is not seen as needed and, when nothing here can verify it, is left out under `untested=drop`, also when it is the backend for the hardware you have. `carry=<path>`, `carry=auto` or `untested=keep` keep it. The summary and the page name first what is not in this edition and what was kept, by group; neither is a gap, and dropped code is never counted as compression. Every delivery also lists what it lacks against the original (`lacks`: files, module paths and public names that are gone, functions whose decisions on hardware changed, and under `other_files_gone` the files that are neither source nor tests and that the delivered branch has none of, such as its README, its licence, examples and data: a candidate starts empty, so take over from the original branch what you need; and for an original with Git submodules, under `submodules`, how many of their entries the delivery carries at the original's commits, with its `.gitmodules`: a submodule is never fetched in a job, so nothing of one is read, rewritten or verified).

- Stage 01 builds a structure index by default: with one tool call, `build_code_index`, nanolize copies the checkout at its commit to a local disk and indexes the copy with the pinned codegraph (`1.6.4`; no model, the source is parsed, not run). The tool is downloaded once into nanolize's own cache, `~/.cache/nanolize/tools/` (one archive of about 66 MB, checked against a hash fixed in nanolize's code before it is unpacked to about 310 MB), which later runs reuse. No installer runs, nothing is added to your `PATH`, to the repository or to an agent's configuration, a `codegraph` of your own is never used, and nobody types a command of the tool. The agent then writes the capability manifest, and `bind_understanding` attaches to it the relations the index holds between the capabilities' files, which the selection page draws. When no index can be built (no network, no local disk, a machine the tool has no package for) or the manifest cannot be bound (a folder in which a submodule is checked out, for example), the step is skipped with the reason and the run goes on without the index, and says so: the agent in its summary of stage 01 and in its final summary, the scope check of each plan (`index`, `without_index`), the selection page, and the job itself in what it delivers: `structure_index` in the result of its delivery (`bound`, `unbound` or `none`, read from the job's own records) and one sentence of its report site. `index=require` stops stage 01 instead, and with `index=off` neither is attempted. One cause is cleared first instead of being gone on from: a file in the folder that is no test, is in no commit and that no rule ignores, because no job starts beside it. [The structure index](structure-index.md) has the details.
- Stage 01 checks the scope before anything is converted. As soon as the agent has written its first manifest it plans it once as a draft (`plan_capabilities` with `state_root`) and reads `scope_check` in the answer: a kept file that uses a file of a removed capability, a kept package that imports a removed module whole, what a removed module registers when kept code imports it in any form (whole, by a star, or by names), kept capabilities that reference each other without a declared dependency, and configuration files that kept code or kept tests name and nothing brings into a candidate. It corrects the manifest there, converts and binds it, plans again and says the classes and counts of that second check in its summary. The check reads nanolize's own import table and, where there is one, the structure index; references the index only guessed (hints) are listed and decide nothing. The review makes the check again and names its `mode` in the receipt: under `report` nothing is refused for it, under `block` a Submit whose kept files use files of removed capabilities (other than through an import the kept code is written to do without, which the check marks `guarded`), or whose manifest could be bound and is not, is refused unless it carries a written reason. [The scope check](structure-index.md#the-scope-check) has the classes and the files it writes.
- **Discover** and **Select scope** are done by the conversation's agent and the user. The agent reports each discovery step with `record_run_progress` as it starts and as it finishes (a row with a step id updates only that step), and links the started review with `review_id`; the user chooses the scope in stage 02 of the same run page, which embeds the selection page and relays **Submit & start** to the review over loopback, so only one port needs forwarding.
- **Freeze contract** through **Deliver** run in the background job. The page reads that job's public status through the same operation as `execution_job_status`, so it shows only what the job has recorded. A fresh runner still performs the rewrite: the conversation's agent has read the original source and never becomes the implementer.
- A **function graph** shows the capability tree with every function-level behavior. In stage 02, once the selection is submitted, it shows the scope either way at a click: after the selection (only what was kept, with its checks) or before it (everything that was mapped, what the selection removed marked); from stage 03 on only the selected capabilities are drawn. In stage 03 each capability is marked by its directly assigned checks and their frozen original baseline (passed; failed, which includes checks that errored or timed out on the original; partial; no usable test, which includes output the original did not reproduce and checks never run on it; out of scope). An original check that needs adaptation counts through the retained check adapting it; in stages 04–05 by the selected round's results (passed, failed, partly tested, not tested), with a per-round history on each capability and check. A capability is never shown as passed while one of its checks is unverified, and a round that ran only the targeted screen is labelled "screen only". Under each capability stand its tests, each with its own result (on the original in stages 02–03, in the selected round in stages 04–05) and its name read as words: the test function's, or for a scenario file the case's (a designed test file's names come from the design's record). A test's result is read from its check's: of a check that failed, the tests it named failed and the others passed; a check that named none says so. Clicking a capability lists its checks with their role and every test, in the loop with each test's result in every finished round. The panel reads the frozen plan (before the job has planned, the selection it was submitted with), the design's record and the verification records: labels, repository-relative files and test ids only, never commands or output. These names are for the owner's page: no author's workspace or feedback holds them.
- When a job designs tests for the leaves its baseline left without a valid one, stage 03 says what the design left: the tests it accepted and for how many leaves, the proposals it rejected, the tests it kept as pinned checks, the refused files that no designer was asked to correct (with the tests and scenario functions they held: what they checked is checked by nothing) and, by how each ended, the designer attempts that gave nothing to review. A design in which every designer session failed therefore shows as a gap, not as one that had nothing to do. The numbers come from the job's `designed-tests.json`; the row reads **Running** while the designers run.
- When repair stops before every check passes and the job ends `delivered_with_failures`, stage 06 lists every failing test with its one-line problem from the private `unresolved-failures.json`, and `run_dashboard_status` returns the same list so the agent can tell the user what is left to fix. This loopback page is the only page that shows them; a shared review link sees counts only.
- After delivery, stage 06 shows the **local copy**: the delivered code saved once as a standalone repository next to the target, `<repo>-nanolized-<YYYYmmdd-HHMMSS>` (for example `/data/workspace/nanolize-tqdm/tqdm-nanolized-20261109-031500`). Nothing is uploaded until you press **Upload to GitHub** on the page, which creates a private repository of that name with the GitHub CLI's existing login and pushes the copy; later clicks return the same repository.
- Stage 02 lists capabilities kept beyond the default core preset, so a choice made in the browser before Submit is visible afterwards.
- Each plugin session runs from its own copy of the nanolize package (under `~/.cache/nanolize/runtime/<version>-<digest>`), and its run pages, review services and job workers use that copy. Editing or upgrading nanolize therefore never changes a run already in progress; a job resumes only under the version that created it. A run page stops by itself once its job has finished and nobody has viewed it for an hour (`nanolize run-dashboard-restart` serves it again), and a review service stops once its job needs nothing more. Run page control requests are signed with the run's private token rather than carrying it.
- The run page is opened by the link its receipt gives (`url`), which carries the page's key. The page serves its data and takes its requests (the selection page's Submit and chat, a job's cancel and resume, the upload) only with the cookie that link brings: every process on a machine reaches a loopback port and can write the `Host` and `Origin` headers of a browser, so those alone authorize nothing. The key and the control tokens are kept in the run's private state; whatever reads that state as the owner can open the page, and so can whoever is given the link: an agent that is handed the link to pass on to its owner holds what the owner holds, and one that opens it itself acts as the owner (a job's sessions and checks are kept from that state; the agent that drives a run is trusted with it). The cookie is new with every start of the page's worker, so one that a browser handed to another process on that port while no worker ran is refused afterwards; a page that was open then says that its link has to be opened again (it does not send its key by itself).
- `nanolize run-watch --state-root /path/to/private-state` is the terminal view: a colored stage bar, then timestamped output labelled by agent — the conversation's main agent uncolored, each of its subagents in its own color, the job's rewrite runner in green and job stage events in their role color. It only reads saved state and Codex session files.
- The page, `run_dashboard_status` and `run-watch` share one stage model computed by the run page server, so they always agree (for example, stage 02 is current once discovery is done). `run_dashboard_status` returns that current stage, each stage's state and the job ID; `stop_run_dashboard` stops the page without affecting the review or its jobs.

You only need to name the repository. Unless you choose other paths, the agent works in `<repository parent>/nanolize-runs/<repository name>/` (`state/`, `notes/`, `test-env/`). It first makes the run's input branch (`open_input_branch`: `nanolize/input-<id>`, in a second worktree under `state/`) and works from that worktree from then on, so that your checkout and your branch are not touched. Then it prepares the test environment: `propose_test_environment` statically reads `pyproject.toml` (dependencies, test extras, dependency groups, embedded tox configuration), `tox.ini`, `setup.cfg` and requirement files without running `setup.py` or tox; after review and your authorization, `prepare_test_environment` creates a new venv outside the repository, installs only named or remote requirements, keeps the target project itself out so checks import the checkout, and records `requirements.lock.txt` and `nanolize-environment.json`. The installation runs in the background (a call that answers `running` is asked again with `mode="status"`) and may take 60 minutes in all; `mode="add"` adds what a trial of the checks shows to be missing, three times at most, and `index_url` / `extra_index_urls` name `https` package indexes (the index of a CUDA build), which the receipt records. Installation runs third-party installers with your permissions and may use the network; it runs through the MCP server, outside the conversation's sandbox.

For a Node or TypeScript project the proposal has a `node` block, and `prepare_test_environment(..., ecosystem="node")` makes a Node environment instead of a venv: a Node that satisfies the project's `engines` (the one on `PATH`, else the official build, fetched and held to its release's digest), and what the lock file names installed once from a copy of the manifests, outside the repository and without lifecycle scripts. Its receipt holds the checks that run the project's test scripts (vitest and the Node test runner case by case) and the dependency directories, which planning lends to every tree a check runs in. A project that installs a dependency from Git is refused unless you allow it (`git_dependencies`). [Node and TypeScript projects](node-projects.md) has every step, and [projects in other languages](other-languages.md) says what a Go module or another project gets (for Go, `go test -json` is read as a case report).

The same operations are available from the CLI:

```bash
nanolize env-propose /path/to/repo --json
nanolize input-branch /path/to/repo --state-root /path/to/private-state --json     # the run's input branch and its worktree; --commit FILE ... commits files there; --close removes the worktree and keeps the branch (--give-up for a run that was given up)
nanolize env-prepare /path/to/repo --output /path/to/nanolize-runs/repo/test-env --requirement pytest --allow-execution --json   # also --mode add|status, --index-url, --extra-index-url, --wait
nanolize env-prepare /path/to/repo --output /path/to/nanolize-runs/repo/test-env --ecosystem node --allow-execution --json      # a Node environment for a Node or TypeScript project; also --node PATH, --git-dependencies
nanolize codegraph-prepare --allow-execution --json                                  # optional: the pinned structure-index tool, downloaded once under ~/.cache/nanolize/tools/
nanolize code-index /path/to/repo --state-root /path/to/private-state --allow-execution --json   # build the structure index (gets the tool when it is missing)
nanolize run-dashboard /path/to/repo --state-root /path/to/private-state --json      # add --cn for a Chinese page
nanolize run-progress RUN_ID --state-root /path/to/private-state --stage discover --status active --summary "Mapping capabilities" --json
nanolize run-dashboard-status RUN_ID --state-root /path/to/private-state --json
nanolize run-dashboard-stop RUN_ID --state-root /path/to/private-state --json
```

After delivery, stop what nanolize left running. `nanolize stop --dry-run` lists it first; in a Codex conversation, type `$nanolize stop` (in Claude Code `/nanolize:nanolize stop`; MCP tool `stop_nanolize_processes`):

```bash
nanolize stop --dry-run    # list run pages, review services, running jobs and old MCP servers
nanolize stop              # cancel running jobs, stop pages, reviews and MCP servers of older code
nanolize stop --all        # also stop other conversations' MCP servers running the current code
```

It finds this user's nanolize processes on Linux, never the calling process or its parents, and re-checks each process's start time before signalling it. Running jobs end cancelled, and their runner processes stop with them: a job with a checkpoint can be resumed with `nanolize job-resume`, one stopped before its first checkpoint cannot. MCP servers count as older code unless they run the caller's pinned runtime copy; Codex starts a fresh one for the next tool call. `codex exec` records each job folder as a trusted project in `~/.codex/config.toml`; nanolize removes that entry after every codex runner call, and `stop` and `reset` remove any left behind.

To start a nanolize experiment again from zero, reset the repository. It prints a plan first and acts only with `--yes`:

```bash
nanolize reset /path/to/repo           # dry run: lists what would be removed
nanolize reset /path/to/repo --yes     # stop, cancel, remove and delete
```

The reset removes only nanolize's own artifacts for that repository: the working roots beside it (`nanolize-runs/<repo>[-N]`, or the older `<repo>-nanolize[-N]`) with their run state, notes and test environment, the run pages, reviews and jobs recorded there, and those jobs' worktrees and result branches (`codex/nanolize-<job id>`, `claude/nanolize-<job id>` where Claude Code wrote the result, `agy/nanolize-<job id>` where Antigravity CLI wrote it, or `pi/nanolize-<job id>` where Pi wrote it), and the input worktrees and input branches (`nanolize/input-<id>`) that those roots record, with the test files that were committed on them before a job. Ownership comes from the records in a root (job configurations, run pages and the test environment name their repository; a run whose repository was an input worktree of that root is a run of the repository the worktree belongs to). A root whose records name another repository is never touched. A numbered `nanolize-runs/<repo>-N` root without such records is skipped when a sibling folder has the same name, because `nanolize-runs/demo-2` is also the default root of a repository called `demo-2`; the older `<repo>-nanolize-N` names cannot be another repository's root. A folder containing `.git` is a repository, never a working root, and is skipped. Unrecognized files in a working root, dotfiles included, the repository's own files, other branches and uncommitted changes are kept. The reset has Git remove each of the jobs' worktrees by its path, whether or not its folder is still there, and never runs `git worktree prune`: a worktree of your own whose folder is not there at the moment (a disk that is not mounted) stays registered, and so does one of your own in a working root beside `state`, `notes` and `test-env`. Where a job's folders were deleted by hand or its working root was moved, what Git still keeps of the job's worktrees is removed as well, unless it is locked: the candidate's worktree is known by its two names (the folder `<job id>/worktree` and the job's branch checked out in it), the job's other worktrees by lying beside it. The branch of a job that no working root records any more stays, and Git lets you delete it then. A job's branch that a worktree of your own has checked out is not deleted, also where that worktree's folder is gone: the reset stops with an error that names the worktree, and goes through once you removed that one worktree by its path (`git worktree remove <path>`, which Git also does where the folder is gone; not `git worktree prune`, which would drop your other worktrees whose folders are away as well). Git refuses to remove a job's worktree whose `.git` entry was taken away or replaced by code that ran in it; the reset then deletes the job's folder itself (a file or a link put in the folder's place by itself, never what a link leads to) and asks Git again. It does not where the worktree is locked, where the installed Git is older than 2.31 (its list does not say which worktrees are locked) or where the path leads through a symbolic link above the worktree's own folder: there the error says what to do, and a later reset gets no further by itself. A reset run while the disk of another working root of this repository is not mounted removes what Git keeps of that root's job worktrees too (their folders look deleted), although the jobs' state on that disk stays: the dry run lists them, marked as folders that are gone. If deleting a job's worktree or branch fails, or a job cannot be cancelled and may still be running (a live local worker or a scheduler job), that root's state is kept, so a later reset can still find what remains. A job whose saved state cannot be loaded and that is not running does not block the reset. The Codex trusted-project entries of deleted job folders are removed; Codex conversations are not touched.

Use the same private `--state-root` for `nanolize review`, keep it outside the target repository, and pass `--review-id` to `run-progress` once the review has started. The state root needs a filesystem with file locks (`flock`), such as a local disk, and so does the repository's Git directory, where the jobs of one repository take turns on a lock: on one without them (some network and container mounts) `nanolize review` refuses to start and names the directory, instead of failing each submitted job.

### Install as a Claude Code plugin

This repository is also a Claude Code plugin marketplace ([.claude-plugin/marketplace.json](../.claude-plugin/marketplace.json)). The plugin brings the same three skills and the nanolize MCP server. The commands below were checked with Claude Code 2.1.325.

1. Install the matching Python runtime in an environment of its own, from a clean clone, and put its `nanolize` command on the `PATH` Claude Code starts with:

   ```bash
   python3 -m venv ~/.local/share/nanolize/venv                 # Python 3.11 or later
   ~/.local/share/nanolize/venv/bin/pip install /path/to/nanolize
   mkdir -p ~/.local/bin && ln -sf ~/.local/share/nanolize/venv/bin/nanolize ~/.local/bin/nanolize
   ```

   The plugin starts its MCP server with `python3`. That interpreter is seldom the environment nanolize was installed in, so the launcher then starts the `nanolize` command it finds on `PATH`; installing nanolize into that `python3` works as well. Either way the command refuses a runtime whose version is not the plugin's.

   Keep that environment where a job's sessions can read it: not under `/tmp`, and not inside a directory a run hides from them (the target, its working root). A job's author counts its tokens with this interpreter (`.../venv/bin/python -P -m nanolize count-tokens .`, which its prompt names), and the author adapter refuses to start a session that would not find it, naming the directory to add to `expose`. A session reads the environment and cannot write it: the adapters' sandbox mounts the home directory read-only, and a session's own home directory is an empty one that goes with it.

2. Add the marketplace and install the plugin (for the user, which is the default scope):

   ```bash
   claude plugin marketplace add https://github.com/NVlabs/nanolize.git   # append #BRANCH for another branch; a path to a clean clone also works
   claude plugin install nanolize@nanolize
   ```

   A marketplace added from a Git address is cloned without a prompt, so with an SSH address the host must be in `known_hosts` and the key must need no passphrase. The plugin is then a copy under `~/.claude/plugins/cache/`; a marketplace added from a local path is read in place.

3. Check it, without starting a conversation:

   ```bash
   claude plugin list        # nanolize@nanolize ... Status: enabled
   claude mcp list           # plugin:nanolize:nanolize ... ✔ Connected
   ```

   `✘ Failed to connect` usually means the runtime was not found: `python3 ~/.claude/plugins/cache/nanolize/nanolize/*/scripts/plugin_mcp_launcher.py < /dev/null` prints what is missing. A conversation that was already open loads the plugin with `/reload-plugins`.

In a Claude Code conversation started next to the repository, type `/nanolize:nanolize tqdm`, followed by the same options as above (`model=NAME`, `unattended=on`, `performance=on`, `parallel=on`, `pair=on`, `account=NAME`, `partition=NAME`, `qos=NAME`, `gpu_partition=NAME`, `gpu_qos=NAME`, `public=on`, `scope=all`, `index=off`, `carry=auto`, `untested=keep`, `--cn`) and, for Claude Code runners, `effort=LEVEL`; `/nanolize:nanolize stop` stops what earlier runs left running (all of it on the machine: a job another run still has going is cancelled, and only one that reached its first checkpoint can be resumed with `nanolize job-resume`, so list it first with `nanolize stop --dry-run`), and `/nanolize:nanolize-run` and `/nanolize:simplify-code` are the other two skills. Started from Claude Code, the job's runners are Claude Code sessions run by the adapters in `nanolize.runners` ([Claude Code adapters](graph-rewrite.md#claude-code-adapters-claude-code-only)): the conversation's agent writes their settings file and tries each runner with one small real call before it starts the review. Every role of the job (the author, the controller, the test designers and their reviewers) runs `claude-fable-5-2` at effort `high` unless `model=NAME` or `effort=low|medium|high|xhigh|max` says otherwise; the settings file can also give the author, the controller and the other roles an effort each. They need `bwrap` (bubblewrap) on Linux.

The agent calls the plugin's tools as `mcp__plugin_nanolize_nanolize__<tool>`. Claude Code asks before each kind of call unless the conversation's permissions allow it; to let a run go on without prompts, allow that server's tools (`"permissions": {"allow": ["mcp__plugin_nanolize_nanolize__*"]}` in `.claude/settings.json`, or `--allowedTools`) and the shell and file tools the discovery stage uses. With `unattended=on` nobody answers a prompt, so start that conversation in a permission mode that does not ask.

After a newer nanolize is published, install the runtime again and refresh the plugin: `claude plugin marketplace update nanolize`, then `claude plugin uninstall nanolize@nanolize` and `claude plugin install nanolize@nanolize`. `claude plugin update` is not enough while the plugin's version is the same: Claude Code keeps the copy it cached for that version. `claude plugin uninstall nanolize@nanolize` and `claude plugin marketplace remove nanolize` remove the plugin.

### Install as an Antigravity CLI plugin

This repository ships a native Antigravity plugin manifest ([.antigravity-plugin/plugin.json](../.antigravity-plugin/plugin.json)) and MCP configuration ([mcp_config.json](../mcp_config.json)) sharing the same three skills (`nanolize`, `nanolize-run`, `simplify-code`) and the `nanolize` MCP server. Checked with Antigravity CLI (`agy`) 1.5.17.

1. Install the matching Python runtime in an environment of its own and put its `nanolize` command on the `PATH` that `agy` starts with (same as step 1 for Claude Code above):

   ```bash
   python3 -m venv ~/.local/share/nanolize/venv                 # Python 3.11 or later
   ~/.local/share/nanolize/venv/bin/pip install /path/to/nanolize
   mkdir -p ~/.local/bin && ln -sf ~/.local/share/nanolize/venv/bin/nanolize ~/.local/bin/nanolize
   ```

2. Validate and install the plugin from a clean clone (or unpacked `nanolize-plugin-<version>.zip`; `agy plugin install` copies the whole directory and refuses external symlinks such as an in-tree `.venv`):

   ```bash
   agy plugin validate /path/to/nanolize
   agy plugin install /path/to/nanolize
   agy plugin list        # nanolize (enabled, 1.0) ... 3 skills, 1 MCP server
   ```

In an Antigravity CLI conversation started next to the target repository, type `/nanolize tqdm`, followed by the same options (`model=NAME`, `effort=LEVEL`, `agent=agy|codex|claude`, `unattended=on`, `performance=on`, `parallel=on`, `pair=on`, `account=NAME`, `partition=NAME`, `qos=NAME`, `gpu_partition=NAME`, `gpu_qos=NAME`, `public=on`, `scope=all`, `index=off`, `carry=auto`, `untested=keep`, `--cn`); `/nanolize stop` stops leftover runs, and `/nanolize-run` and `/simplify-code` are the other two skills. Started from Antigravity CLI, the job's runners default to `agent=agy`, which launches fresh isolated headless `agy` sessions through `nanolize.runners.agy_author`, `agy_controller`, and `agy_role` (default model `gemini-4-neon`, effort `xhigh`), each with an isolated temporary `HOME`, an access-token-only login copy, and a locked-down non-delegating agent profile (`inheritMcp: false`, `inheritCustomizations: false`). They use `bwrap` when available (or `"sandbox": "none"` when explicitly configured). To remove the global plugin, run `agy plugin uninstall nanolize`.

## A public graph for people, a private knowledge package for agents

A reviewed manifest carries two connected artifacts. The visible graph stays at
the capability level. The private `knowledge` library in the manifest keeps
semantic contracts and their evidence, without requiring every detail to become
a graph node. Structural facts and missing behavior are recorded separately;
binding a manifest to the structure index adds relations between capabilities;
it recovers no API contract and validates no behavior.

After reviewing the capability manifest, the understanding agent adds
repository-specific semantic enrichment, then plans with that enriched manifest:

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

Use a new output directory for each export. Queries return global contracts as
well as the requested results; a result limit must not hide project-wide
obligations. Keep the package private and pass it only to a fresh implementing
agent. Public HTML omits the entire knowledge library while retaining the
manifest hash that binds the selection to it. Use the enriched manifest for
`review` too; existing selection, verification and installation steps remain.
Contracts spanning retained and removed modules need explicit scope review,
rather than disappearing from the implementation requirements.

Knowledge also carries a `capabilities_sha256` binding to the semantic capability
definitions. Changing descriptions, feature details or dependencies requires
rebuilding and reviewing the knowledge; the tool must not silently reuse old
manual contracts merely because capability IDs and source files still match.

See [the knowledge format and workflow](agent-knowledge.md) and the
[small offline enrichment example](../examples/knowledge-demo/README.md).

## Select capabilities, then rewrite from the graph

Prepare a reviewed capability manifest and original checks first. The understanding
role may inspect the original repository to build the graph; the implementing
role starts in a fresh context and an empty workspace, with the contract and the
knowledge package and without the original's tests or Git history. Of the
original's source it reads what each call is lent: the files of the capabilities
that call works on, read-only and for that call. Reusing a conversation that
already read the original repository or its tests would violate that workflow
even if the directory is empty.

```bash
# Core plus dependencies selected; 50 is only the advisory source target.
nanolize plan /path/to/original --capabilities /path/to/reviewed-capabilities.json \
  --retain 50 --output /path/to/run/plan.json --html /path/to/run/graph.html --json

# Custom full scope minus one optional capability.
nanolize plan /path/to/original --capabilities /path/to/reviewed-capabilities.json \
  --scope all --exclude optional-reporting --retain 30 \
  --output /path/to/run/selected-plan.json --html /path/to/run/selected-graph.html --json

nanolize review /path/to/original --capabilities /path/to/reviewed-capabilities.json \
  --retain 50 --base-ref HEAD \
  --state-root /path/to/private-state \
  --installation-checks /path/to/install-checks.json \
  --installation-python /path/to/python --allow-execution --json
```

Replace `optional-reporting` with a real optional capability ID. `--lock` pins a
capability; exclusions also account for descendants and dependent modules. The
review page provides these choices without a mode switch. Choose the desired
scope, then Submit (the owner's `--retain` sets the advisory size target); a static page exports schema-3 selection JSON for
`nanolize plan --selection`. The denominator stays the entire original source and configuration token inventory,
including when features are excluded. Original files attached to selected nodes
are analysis evidence, not a prediction of the rewritten code size.

Before authoring, the service requires usable selected-leaf check coverage, at
least one frozen output comparison, valid adaptations for mixed original checks,
and passing usable original checks. The author receives the selected
functional contract, its private semantic knowledge package, bounded repair
feedback and, for each call, the original's source of the capabilities that call
works on, lent read-only; never a test. Retired tests remain preserved
and are reported as out of scope, never passed. The selected public behavior and
interfaces remain obligations even when implementation files are reorganized.

For Python packages, supply the explicit installation recipe from section 8.
Without it, delivery remains `completed_with_gaps` and is not automatically pushed.
Installation success does not prove that dependency changes preserve behavior in
every environment. A size target is measured after implementation; missing it
never silently reduces scope.

This is separation of workflow inputs, **not an OS-enforced read sandbox**: what
keeps a session from reading more of the original than the files a call is lent
is its runner. A Codex session that
nanolize starts in a sandbox mode cannot read the job state, the original
repository, the agents' saved sessions or the account's logins, and a job proves
the first of these before it prepares anything; a custom runner must respect the
boundary itself. Tests establish only the comparisons
actually run; gaps and skipped paths stay visible. See
[the complete rewrite workflow and limits](graph-rewrite.md).

In the default flow a manifest of a Python project is first converted with
`nanolize contract-propose` and then states less than a detailed knowledge library: each
capability an external contract (the names, settings and formats users rely
on) or behavior only. Its author is then free to change the original's
structure, its checks are behavior tests written through that contract, and
files that are pure data are carried unchanged. A check that tests internal
names is taken apart by test function: its tests that use the contract alone
are written into a new test file beside the original one, to be committed
before a job is submitted (the conversion's report names the files and the
command), and stay in the acceptance (the detailed library is for
keeping the original's structure; see
[graph-contract manifests](graph-rewrite.md#give-the-author-the-graph-and-an-external-contract)).
What authors write is also compared with the original function by function:
every author is told so from its first call, every call and save is measured and the
delivery says how much repeats the original; an owner may have drafts over the limits
sent back (`--original-overlap`).
A conversion records in the manifest the original checks that did not stay in
acceptance as written, with what became of each of their tests: the selection
page says how many are criteria again, how many the test design is asked to
rewrite, how many were set aside and how many left with their check. While
some of them stay unverified, a job whose checks all pass ends
`completed_with_gaps` with the number of test functions nothing verified; when
none does, the conversion adds no gap. After delivery the tests that left are
replayed on the delivered code as a measure that changes no status
(`--original-replay`).

## Start a live browser review

Prepare the capability manifest and its original checks first, as described in sections 4 and 6. The source checkout must be clean, its source committed and its tests where it has any, and checked out at the selected `--base-ref`. Keep the private execution state outside the target repository.

Before publishing a public URL, the service audits the default core-selected scope with the same readiness gate used by Submit: every selected source-bearing leaf needs direct check mappings and a usable behavior contract, including a retained output comparison. Missing coverage produces an actionable startup error instead of a link whose default Submit would fail. This is a static readiness audit; original checks execute after submission. A controller job reports incomplete coverage as a gap of what it delivers, so its Submit is not refused for it. Two issues refuse every Submit, whatever the strategy, because the job would fail on them for certain: `check_inputs_unavailable_in_commit` (the commit itself holds a link that makes an input of some check of the manifest, retired ones included, impossible to fingerprint: a link on the way to the input, or one in an input directory that leads out of it, so no baseline can be captured) and `check_freezes_production_source` (the seal of the contract refuses a check that freezes production source). An input of a retained check that is merely missing from the owner's checkout, or unreadable there for a local link that Git ignores, is `check_inputs_unavailable`: a gap like missing coverage, since the job captures in a worktree of the commit after the owner's preparation has run and may well find it. The page names the code; the owner's own submission (`submit_execution_review`) is also told the check and the paths. A retained check whose command names a file that other tools run or obey (a CI workflow, a script under `.devcontainer`) refuses nothing: no candidate holds such a file unless a check freezes it or the manifest carries it, so a check that reads it fails on every candidate, but the audit sees only the name, which a command may also just pass on (`--ignore=.github`). The audit notes it (`check_names_tool_file` under `notes`), the receipt of the review names the check and the files to its owner (`check_notes`), and the page says how many such checks the default selection has.

The owner starts the review service once:

```bash
nanolize review /path/to/target-repo \
  --capabilities /path/to/capabilities.json \
  --state-root /path/to/nanolize-review-state \
  --base-ref HEAD --allow-execution --json
```

The review's page is served on this machine only (`127.0.0.1`). The returned `url` is the link to open: it carries the page's key, and the service serves the page, and takes its **Submit & start**, only for who opened that link, not for any process that reaches the port. With `--public` (MCP `public=True`) the review returns a public HTTPS `url` with a working **Submit & start** button instead; visitors do not need a ChatGPT account. The owner configures the repository, frozen contract, runner and checks before sharing. Visitors can choose scope within that contract; the size target is the owner's advisory `--retain`, and they cannot submit arbitrary commands or paths. Open the returned `url`, optionally exclude capabilities, then click **Submit & start**. There is no second confirmation or return to the chat. The service recomputes the selection, creates the verification worktree and result branch, freezes the original selected baseline, runs the configured coding agent, executes candidate checks, commits the candidate, and independently compares it with the frozen baseline. Every new job uses a separate authoring workspace for the coding runner, whether all or only selected capabilities are retained: it starts empty but for the contract and the knowledge package, and each author call is lent, read-only and for that call, the original's source of the capabilities it works on (never a test, never Git history). It never merges branches. Starting the service alone does not launch a model job.

The default runner is the installed `codex exec`, using the owner's existing Codex login, `workspace-write` sandbox mode, approval policy `never`, and JSON output. It runs with `--disable plugins --disable apps`, so the author never loads the owner's plugins and connectors, including nanolize's own MCP tools, which can read the whole original and its tests. That sandbox mode limits where a session writes and nothing it reads, so nanolize starts every `codex exec` in the `workspace-write` or `read-only` mode under a Codex permission profile that also denies the job state, the original repository and the agents' saved sessions, gives a session that may write a `TMPDIR` of its own, and takes no `AGENTS.md`, skills or `.codex` configuration from the workspace. A job's first step runs one command in that sandbox, without a model, and the job waits for its owner when the Codex on the machine does not keep it out of the job's directory ([what a Codex session may read](graph-rewrite.md#what-a-codex-session-may-read)). No API key is needed for this default login flow. The owner must have authorized the runner and checks before passing `--allow-execution`; this flag does not make target code safe or sandbox the other check commands.

**Ask the agent.** On the owner's local page (opened over loopback: the review's own URL, or the selection step of the run dashboard) the capability tree has a chat beside it. Ask what a component does or which capabilities are the largest, or say what to keep. The agent answers from the capability map with each capability's size, the capability you are inspecting on the graph (so "this" means it), the review's planning notes and, read-only, the original repository. It may return a new selection, which the page applies under its own dependency and foundation rules and confirms as "Selection updated" with the page's own count; nothing runs until **Submit & start**. It may also point the graph at what it is talking about: the page opens that capability's branch, centres it and shows its details, or goes back to the overview. Pointing changes no selection, and a graph you are moving yourself (dragging, scrolling or zooming) stays where you have it. Each message is one fresh read-only agent run: the review's codex executable and model, or, for a review whose runner is not codex, the controller agent its owner configured (`runner_argv` in `--controller-policy`), else the default `codex exec`. The codex run is sandboxed read-only; an owner's adapter gets no sandbox from nanolize and is trusted to be read-only itself. A review answers two messages at once and asks a third to wait; a run under way ends when the review stops. The records of the newest twenty finished runs (prompt, answer, runner output) stay under the review's state in `jobs/chat/`.

A message needs the same authorization as a submit, and the public review page has no chat. That authorization is the local page, which is served only for the key in the review's link (or in the run dashboard's): who has opened that link can submit and can ask, and a process that merely reaches the loopback port can do neither. On a machine shared with other users, treat the chat like the rest of the local review: the agent runs as the owner, is told to read only the repository and to reveal no credentials, and a read-only sandbox does not stop it from reading other files the owner can read.

Configure project preparation and source-environment smoke checks with `--prepare-checks prepare.json` and `--candidate-checks candidate.json`, each containing the same explicit check-list format used by `baseline`. Preparation cannot change original source or frozen inputs. A preparation step runs in the original's tree and again in every candidate's, whose author may rename files: aim it at the project's top-level build entry (`setup.py`, the build backend), never at an internal file name, or it passes on a candidate without building anything. Supply a different fixed runner through `--runner runner.json`, whose entire JSON value is one argv list. The runner receives its task through stdin; supported path placeholders include `{worktree}`, `{job_dir}`, `{plan_path}`, and `{baseline_path}`. Runner aliases resolve only to the authoring workspace and its sanitized contract/feedback, not the private original baseline or verifier worktree. Runner argv, check commands, private paths, and credentials remain server-side.

For a Python nano edition, combine planning on the structure index with frozen behavior and
installation gates. After reviewing the manifest (the bound one, where a structure
index was built) and preparing the explicit installation recipe from section 8, start
the review with it:

```bash
nanolize review /path/to/target-repo \
  --capabilities /path/to/reviewed-capabilities.json \
  --state-root /path/to/private-state --base-ref HEAD \
  --installation-checks /path/to/install-checks.json \
  --installation-python /path/to/python \
  --allow-execution --json
```

Every new submitted rewrite audits the selected scope before creating a job
and again before freezing its baseline. It requires usable check mappings for
selected source-bearing leaf capabilities, retained-scope adaptations for mixed
checks, and a retained output-comparison contract. A parent check does not imply
coverage of every child. Fix missing test dependencies and prepare characterization
checks in the original checkout before starting; the audit never executes tests
or invents expected results.
Every usable retained check must also pass on the original before
the implementing runner starts; a failed baseline is preserved, not recaptured.

In an owner-authorized live review job, an actually executed behavior failure sends
the corresponding capability/check IDs back to the implementing agent for code
repair. First screen failed checks, their declared dependency neighbours and
always-on checks. Deferred checks remain explicitly unrun; older passes are never
reused as evidence for changed code. Once the screen clears, repeat **all retained
comparisons**, including previously passing ones, against the unchanged original baseline. This continues until no completed
comparison is failing or the job's limit on behavior repairs (6 by default) is reached,
subject to the job's time budget and cancellation. Original
tests, expected results and selected functionality cannot be changed to obtain a pass.
Standalone CLI/MCP verification and report generation use the same failure-driven
repair default, without that limit. Use `--no-repair` (MCP `auto_repair=False`) to explicitly request
evidence-only verification or historical report rendering. Verification commands
still require `--allow-execution`; `report` needs no additional execution flag.
Use `--repair-runner runner.json` for a fixed custom repair argv list and
`--repair-state-root` for private state outside the candidate. Baseline capture still
only freezes original evidence. See [standalone repair](reliable-workflows.md#standalone-verification-and-report-repair)
for the required semantic contract and isolated result branch.

Checks that were not run because resources or configuration were unavailable,
and inconclusive results such as timeouts, are **unverified for repair decisions**. They do not trigger
code repair and are never counted as passes. Running out a time limit the original met
in under half of it, or the output limit the original stayed within, is a failure to
repair. A mixture of failures and gaps repairs the failures while keeping the gaps
visible; a run with only gaps stops with its partial evidence. A check whose output the
candidate cut off at that output limit, or left inconclusive by timing out, where the
original passed and was stable, still counts as failing all of its originally passing
tests. When only such inconclusive checks are left, repair stops with reason
`inconclusive_checks` and they are listed with the delivered candidate's failures. Full
functional equivalence is not inferred from the checks.

Omitting `--max-attempts` uses this failure-driven policy without a fixed attempt
count (`max_attempts=None` in Python/MCP). The job's overall budget of active run
time (time spent cancelled, crashed or waiting for a resume is not charged) and its
limit per runner invocation still apply. A live review's two limits default by the
original's source and configuration tokens: 4 h and 1 h below 50,000 tokens, 12 h and
2 h below 200,000, 24 h and 3 h below 500,000, 48 h and 4 h above (the review page
names the ones a job gets); `--job-timeout` and `--runner-timeout` set others.
Standalone verification and report repair default to 7,200 and 3,600 seconds.
`--max-behavior-repairs N` caps a live job's behavior repairs (0–20, default **6**; `off`,
`max_behavior_repairs="off"` in MCP and `None` in Python, sets no limit): the repair calls for failed
behavior checks and for the owner's delivery checks, a parallel group of authors counting
as one. At the limit a further such call is refused and repair stops as below
(`repair_limit_reached`). After
full behavior acceptance,
`--max-optimization-attempts N` separately caps simplification and optimization
(default **2**, range 0–20; 0 disables optimization).
Functional repair does not consume this allowance. Set `--max-attempts N` (1–20, counting the initial implementation)
to explicitly cap **all author invocations**, including repairs and optimization;
this hard owner limit still applies. Restoring a saved candidate invokes no author,
but its fresh verification consumes the same time budget. Authoring stops before the
job deadline to keep time to verify and deliver the final candidate: 300 seconds plus
one and a half times what the job's own latest full comparison, owner checks, installation
check and performance measurement took (before a full comparison: 300 seconds plus three
times the retained
checks' original run time), with no upper limit (a budget under twenty minutes keeps at most a
quarter). A runner
call is stopped at that point, and a new one starts only while the time one of the job's
author calls typically takes remains before it (the median of its calls that ended by
themselves, at least 600 seconds and never more than the runner timeout; before any call
has ended, the runner timeout, at most 600 seconds); otherwise repair stops with reason
`time_exhausted`. The explicit total cap also permits bounded retries for runner or
installation failures. Standalone
verification/report repair does not launch a separate compression phase. Limits preserve the candidate and diagnostics rather than
silently extending execution or claiming success.

Use the optimization cap to bound compression work. Do not set a small total
`max_attempts` merely to limit simplification: that would also stop functional
repair. Leave the total cap unset unless the owner wants that hard stop.

Author output the verifier refuses to integrate is a rejected attempt, not a crash:
no generated files, generated files it does not accept, or commits, references or
remotes in the authoring repository (nanolize discards that Git metadata; it commits
verified output itself). The author receives feedback naming the problem, and the job
timeline records an `output_rejected` event with the rejection codes, never file paths.
A runner that exits non-zero without changing any generated file is rejected the same
way; one that exits non-zero after writing files is integrated and verified like any
other, because only the checks decide acceptance. Its status stays in the private
`runner.json` and a non-zero one appears in the result's `warnings`.
Rejected attempts count toward `--max-attempts`; at that limit repair stops as below
and the best verified candidate is delivered, or the job stops when none was verified.
A job without a total cap pauses after **3 rejected attempts in a row**: fix the
runner, then resume. The count is kept with the
job, so each resume allows one more attempt before pausing again unless an attempt is accepted.
The first save refused again on drafts no author call of the job has touched since is not counted; a further one is, and so is every refused restore or merge. A runner the model
service refused or failed (an authentication error, an API error 401, 403, 429 or 5xx) is no
rejected output: the job pauses at once with what the runner said, as for an account limit.

Behavior repair also stops when it stalls. After each repair round the verifier counts what
still fails in the retained checks: each pytest `FAILED`/`ERROR` node inside a check's declared
test files, or the check itself when it reports none. After **3 rounds in a row without fewer
failures**, repair stops (reason `repair_stalled`). It stops the same way at the attempt
limit (`attempt_limit_reached`), at the limit on behavior repairs (`repair_limit_reached`),
without time for another author call (`time_exhausted`),
with only inconclusive checks left (`inconclusive_checks`), or when a candidate's checks
changed frozen inputs while a behavior-accepted candidate is saved (`frozen_inputs_changed`:
nothing those checks observed is evidence, so that candidate is restored). On any stop no author is
called again: an unaccepted candidate gives way to the saved behavior-accepted candidate,
else to the candidate with the fewest failures, which is restored and fully verified again;
a stop restores at most once. A limit met while optimizing a behavior-accepted candidate is
not a repair stop.
When the delivered candidate still fails, the job ends `delivered_with_failures`: final,
not resumable, with source-branch publication blocked (`blocked_unresolved_failures`). Its
public result carries counts only (`stop_reason`, `stalled_rounds`, `best_attempt`,
`unresolved_total`, `unresolved_checks`), and the public report says why repair stopped;
the failing checks, test ids and one-line problems go to the owner's private
`unresolved-failures.json` in the job directory and never reach the author. A delivery in
which nothing failed and that has a gap of performance (`performance_not_preserved` or
`performance_not_measured`; performance acceptance, below) blocks source-branch publication
as `blocked_performance`. Cancellation stops the job.

A job records the nanolize code it was created with: only a session on that version
offers or performs its resume (another version says so and names both digests). Failures a
resume would only repeat, such as a candidate check that changed
committed files, end the job without a resume offer; untracked files a candidate check leaves
are removed and noted privately. Once its jobs need nothing more, the review service stops
itself. A job that ends `succeeded`, `completed_with_gaps` or `delivered_with_failures` also
saves the delivered tree as a one-commit repository beside the original,
`<repo>-nanolized-<YYYYmmdd-HHMMSS>`, recorded in the private `export.json`; nothing is pushed.

`--installation-checks` is a separate delivery gate: each candidate gets a new
venv, explicit build/install/business smoke commands run outside its checkout,
and the report binds to that candidate's commit and source. Installation failure
blocks source-branch publication and can trigger a repair when an explicit attempt budget permits it;
the next attempt keeps the original behavior baseline and gets a fresh environment.
The result page reports installation separately from source-check results.
Without this option it says `not_configured`, never a synthetic install pass.
This adapter is for Python packages; nanolize does not infer package managers, install
dependencies named in the structure index or in graph text, or treat graph completeness as behavior coverage.

`--performance on` (MCP `performance=True`; off by default) adds performance acceptance.
The job then holds the rewritten project to the original's performance as well, with the
priority behavior, then performance, then size. What it holds is what the project itself
declares about its performance, and nothing else. The setting carries a list of **claims**:
each is a statement of the README or of the documentation about performance, or a task
the project's own benchmark code measures, with its source (file, line, the quoted
words), one sentence on what is measured, how the project runs it, the leaf it belongs to
(the one that owns the code of the operation that is timed; a claim is measured by the
command claim it names, or by a designed benchmark where that leaf is selected and has
source of its own in a language the job writes benchmark files for: Python, C or C++,
Rust and Go where the job has a build shell for the language, and JavaScript or TypeScript
where the leaf's designed tests run under vitest or Jest; one on a branch, on a leaf the
scope leaves out or on a leaf without such source is listed as not measured, with the reason), the device
(`cpu` or `gpu`), the number of GPUs the project's statement names and, where the project has
a benchmark command of its own for that work, the command claim of the manifest that measures
it (`command`). The host agent writes the list from what `nanolize discover-performance-claims`
(MCP `discover_performance_claims`) finds: a search of the tracked files for lines that
speak of performance, for benchmark code (names, asv, pytest-benchmark, timeit,
`benchmark_*` functions; in other languages the usual ways of writing a benchmark, read
line by line from a table of idioms: Google Benchmark, Catch2, criterion, Go's benchmark
functions, JMH, BenchmarkDotNet, vitest and others, each with the task's name where the
line gives it) and for what runs it (the CI steps, the targets and tests of CMake, the
scripts of `package.json`, the benchmark targets of Cargo, the lines of shell scripts that
start a benchmark), which imports and executes nothing. When the review starts, a claim
whose file does not hold its quoted words near its line, whose capability the plan has not,
or whose `command` is no command claim of the manifest, is refused with its id, every such
claim in one refusal; the selection
page lists the claims, with an estimate, before Submit (inside the run page they are
behind its Show details button, which says how many wait there). While the contract is frozen the
test designers write benchmark files for the claims alone, workloads that do what the
project itself measures, and a job accepts at most `max_benchmarks` timed benchmarks (20).
A claim is one workload, not one place that times it: where the project's benchmark code
has more than five tasks, one claim for each capability it measures. A list with more
claims than `max_claims` (10, and never more than `max_benchmarks`) is refused.
A project that declares nothing (no claim, and no command claim in its manifest) gets no
benchmark and no measurement, and the result says that the project declares no
performance: neither a pass nor a gap. With
`"scope": "leaves"` in the setting the job does what earlier versions did instead:
benchmarks for every selected leaf a benchmark can be designed for, workloads that are
timed and, for a Python leaf, tests that count how much work a leaf does. A benchmark file
of a C, C++, Rust or Go leaf is written in that language, built against the original and
against each candidate with the project's build shell, and judged like a Python one; its
leaf is slowed without a change to the tree (C and C++: the leaf's own files are compiled
without optimisation; Go and Rust: every function of the leaf's own files takes its time
twice). A benchmark file of a
JavaScript or TypeScript leaf exports its workloads as functions and runs inside the test
runner of its leaf's designed tests (vitest or Jest), also where the selection holds Python
source beside it; its leaf is slowed as a Python leaf is, function by function. A timed benchmark becomes a
criterion only after it noticed an artificial slowdown of its capability (every function
of it made to take twice as long); the others are measured and reported and never decide.
A count test (scope `leaves` only) needs no timing: its file is a check of the frozen contract, marked as a
count check, and runs with the behavior checks, on the original when the baseline is
captured and on every candidate in each full behavior comparison (a targeted one runs those it
names or screens). It is no behavior check: the
comparison reports it apart (`count_checks`), and one that fails there fails no comparison.
What it shows is a performance criterion. Its run is part of the comparison's run, so a file
it leaves behind or an input it changes is found as any check's is (with one check worker; with
more, see the known limit of `workers` under [Submit and run](graph-rewrite.md#submit-and-run)).
After a candidate's installation check, a candidate whose
behavior is accepted is measured against the original in one batch on one machine: the
original, the original again and the candidate run in turns, and what the original
differs by against itself is the noise of that measurement. The measurement times the
workloads and runs no count check: what those showed is read from the full behavior comparison
of the same code (a contract that an earlier version froze has its count files in no
manifest, and the measurement still runs those itself). A candidate may be
`tolerance_percent` slower (20); where the noise is larger the allowed difference is
widened above it, and the report says so. One measurement has `repetitions` rounds (5),
and a benchmark that is slower than allowed is confirmed by a second measurement in the
same batch. Every candidate with new code is measured again, also one an optimization
made; a candidate saved again with the same files keeps its measurement, as it keeps its
other evidence, in a controller job (a fixed job measures a restored candidate again; with
preparation recipes, a controller job keeps them where the preparation it makes after the save
left what the one before it had left, and measures and compares again where it did not). A behavior-accepted candidate that is slower than allowed gets a
performance repair before any optimization: its author is told each failed benchmark's
id, what it measures in one sentence and how much slower its code ran, never a file, an
input or a time of the original, and of the original files it is lent those of the failing
benchmarks' capabilities come first; what it writes is compared with the
original like any other call's. At most `max_repairs` (2) performance repairs are made.
A behavior repair whose comparison also showed count tests failing is told those in the
same call (what each measures and how it failed, never the number it asserts), so that
nothing waits for a measurement; it stays a behavior repair.
Behavior repairs (at most `--max-behavior-repairs`, 6 by default), performance repairs
and the optimizations of `--max-optimization-attempts` are three counters, each with its
own limit; `--max-attempts` still counts every
author call. A performance repair that breaks behavior is undone and stays counted, and
an optimization on which a benchmark does worse than on the candidate before it is undone
(it fails where that one did not, or a failing one is slower still by more than its allowed
difference). When the repairs are spent and benchmarks still fail, the job is not failed:
its controller may still call for the optimizations the owner allowed, and its delivery has the gap
`performance_not_preserved` (`completed_with_gaps` where nothing else fails), source-branch publication
is blocked (`blocked_performance`), and the result's `performance` holds the counts. A
measurement that decided nothing (it was inconclusive, the design produced no criterion, or
nothing was measured) leaves the other gap of performance, `performance_not_measured`, where
something was owed a measurement: a claim that should have been measured and was not, or was
and decided nothing. A delivery with it ends, and is kept from publication, as one with the
first gap. A delivery has at most one of the two, and neither where its measurement passed. It has
neither where nothing was owed: every claim is not applicable in this job (its leaf is left
out of the scope, or is kept as the original's) or is one the job has no way to measure, as
the plan showed before the job was submitted, and no command claim of the manifest stands
without a claim that names it. A benchmark that could not be measured (the
job's time ran out, a tree could not be exported, the noise was too large) is
inconclusive, never slower. In place of `on`, a JSON file names what differs from the
defaults, such as `{"tolerance_percent": 30, "max_repairs": 1}` (1 to 500 percent, 3 to
15 rounds, 0 to 10 repairs), and carries the `claims`, `max_benchmarks` (1 to 200), `max_claims` (1 to
`max_benchmarks`) and `scope`; plain `on` is the defaults with no claim. The option needs
the leaf test design (`--check-validation` with `design` on, the default): without it the
review is refused. A submission whose claims call for a designed benchmark also needs a
runner for the test designers, a manifest with a knowledge library and, where a benchmark
is to be written for a Python leaf, a command that starts a Python interpreter for one
designed test file (a benchmark file of a C, C++, Rust or Go leaf is built and run by its
language's toolkit and needs no such command; one of a JavaScript or TypeScript leaf runs
under the vitest or Jest command of its designed tests); without them the submission is
refused, and
the review's receipt says so when it starts (`submit_refusals`). That is asked only where a
benchmark is to be written: a review
whose project declares no performance starts wherever one without the option does, and so
is a job submitted when none of its claims names a capability that can carry a benchmark
in the selection. Without the option a job does and reports nothing about
performance. A claim that runs on a GPU is measured with one GPU where the job's checks
can get one, whatever number of GPUs the project's own statement names, and is reported
as not measured, with the reason, where it cannot be; every other benchmark times
processor work on the machine the checks run on. The bound of a count test is the one its
designer wrote (the tolerance does not apply to it), and the measurements are not part of
the portable verification bundle (its manifest carries the count checks, which a verifier
of the bundle runs and reports apart; it judges no performance from them).
[Performance benchmarks](graph-rewrite.md#where-a-check-runs-and-when-its-report-is-not-taken)
describes the files, the measurement and its limits.

**Before the option is turned on for a project of another language.** A build shell says
how a designed file is built against a tree: for C and C++ the manifest has to name one
(`build_shells.cpp`); for Rust and Go it is read from the `Cargo.toml` or `go.mod` at the
project's top, and the manifest names one only where the crate or the module is elsewhere.
Without one, a claim on such a leaf is listed as not measured (`no_build_shell`) and no test
of the leaf's own language is designed. nanolize installs no toolchain: the programs have to
be on the machine where the job's checks run, on the `PATH` that the project's own checks of
that language name in their `env`: a C and a C++ compiler and `nm` (with `cmake` and
`ninja` or `make` for a CMake shell), `cargo`, `rustc` and a `cc` to link with, or `go`. A leaf of
JavaScript or TypeScript source gets a designed benchmark where its designed tests run under
vitest or Jest, by the job's one command or, in a project that also holds Python source, by
the runner a retained check starts (`no_node_test_runner` where the job has neither), and no
benchmark is designed for a leaf of any other language: such a
claim is listed as not measured unless it names a command claim. A command claim is the
project's own benchmark command, declared in the manifest (`performance_commands`: the
command, the numbers to read from its output and, for a program that is built, its build
steps); it measures a claim in any language, runs on the original and on every measured
candidate, and is measured also when the list of claims is empty. The review page and the
receipt say for each claim, before Submit, how it will be measured or why not, and what they
say there decides whether a claim that is not measured leaves a gap. A designed benchmark of
a C, C++, Rust or Go leaf is never held to less than 20 percent, whatever `tolerance_percent`
says: two builds of one source do not run alike.
[Projects in other languages](other-languages.md),
[build shells](../skills/nanolize-run/references/build-shells.md) and
[what a host writes](../skills/nanolize-run/references/owner-checks.md) have the details.

Submission uses an idempotency key. Double clicks do not create another browser submission; refreshing resumes the known job through status requests. Changing the tree while a job runs does not modify or restart that job. Progress shows phases, events, the result branch, and verification summaries. `completed_with_gaps` is a terminal result with explicit verification gaps, not a claim of full compatibility; HTTP errors and an offline backend do not become successful starts.

The default is a new local result branch, with no push. Only add `--publish-remote origin` when publishing this service's result branches to that existing remote is authorized. PR creation remains separate. Inspect or stop the detached service with:

```bash
nanolize review-status REVIEW_ID --state-root /path/to/nanolize-review-state --json
nanolize review-stop REVIEW_ID --state-root /path/to/nanolize-review-state --json
```

The service and its host machine must stay online to accept submissions and report progress. Stopping the review service prevents new submissions; independently running jobs continue. A service ends by itself once its jobs need nothing more; `review-stop` on a service that already stopped reports `"status": "stopped"` with `"already_stopped": true` and exits 0, while a service that is recorded as running and cannot be reached is `unavailable` (exit 1). Keep its state directory and private logs out of Git.

A run that nobody attends submits the prepared review without the page: `nanolize review-submit REVIEW_ID --state-root /path/to/nanolize-review-state --submit-code CODE --allow-execution --json` (MCP `submit_execution_review` with `submit_code`). The code is the review's submit code, which every review makes when it starts and of which its state keeps only a salted digest. `nanolize review` prints it on stderr when that is a terminal, for the person who started it, and nowhere else; a review started with `--unattended` (MCP `unattended=True`) carries it in its receipt as `submit_code` and records `unattended`, which is how an owner lets a run submit without anybody at the page. A wrong code starts nothing, and after five wrong codes the review takes no submission without its page. The code keeps a tool call, a local process or a sandboxed session that was not given it from starting a job; it does not stop an agent that runs commands as the owner, which can do what the owner can. The running service takes the submission the way the page's Submit goes, with the same checks and the review's job quota, and a selection the review already has a job for returns that job instead of starting another, whether the page's Submit or this command started it (the page's Submit likewise returns a job this command started). Without further options the review's own selection is submitted, as its page shows it. `--scope core|all` starts from that preset instead; `--lock` and `--exclude` keep or remove single capabilities on top of the selection it starts from and never replace it; `--retain` sets the size target. Use it only when the owner asked for a run without a person: a submission starts the job and its spending.

A review that an agent starts with the tool `start_execution_review` makes [the scope check](structure-index.md#the-scope-check) of the selection it opens with. Its receipt carries `scope_check`, with the `mode` of this version and the job readiness audits of the main job and of the draft job of a pair; the review keeps the whole report in `scope-check.json` in its directory (under `report`, beside the `mode`), and the job that a submission starts keeps the check of its own selection under the same name in its directory (of two jobs, the main job). Under the mode `report` nothing is refused. Under `block` a submission whose kept files use files of removed capabilities (other than through an import the kept code is written to do without, which the check marks `guarded`), or whose manifest could be bound to the structure index and is not, is refused: the page says so in classes and counts and asks for a written reason, the error of the tool or the command also names the files, and `nanolize review-submit REVIEW_ID --state-root DIR --submit-code CODE --scope-reason TEXT --allow-execution` (MCP `scope_reason`) submits the selection with one, which is kept with the job. Give a reason only where the owner's instructions let the job start as selected; the remedy is a selection that keeps the capability a finding names, or a corrected manifest and a new review. A review started with `nanolize review` on the command line asks for no scope check, and nothing is refused for one. A delivery whose code holds files of removed capabilities again says so in its result (`scope_drift`: how many files, of which capabilities) and keeps the paths in the job's `scope-drift.json`.

A review is public only when asked: `--public` (MCP `public=True`). It then uses an installed `cloudflared` tunnel. That has no configured expiry, but the review service, tunnel and host must remain online; the URL is not permanent. Configure `--public-origin https://review.example.org --public-port PORT` with an owner-managed reverse proxy for a stable address. Supply an installed tunnel binary with `--cloudflared /path/to/cloudflared` if needed. These three options without `--public` are refused, so that a command written when a review was public by default does not get a local page in silence; `--local-only` is still accepted and names the default. Missing public transport fails startup with an actionable error instead of silently returning a static export page. Public reviews accept one new execution by default; exact repeated submissions reuse the existing job. Start another review or deliberately set `--public-max-jobs N` for additional runs.

The public page sends only a validated schema-3 selection (`schema_version`, `manifest_sha256`, `retain_percent`, `locked`, `excluded`), its operation-contract digest and an idempotency identifier. Runner commands, private paths and authentication tokens stay server-side. Stale pages and old schema-1/2 submissions require a fresh review. An unavailable backend reports an error instead of claiming the run started. The browser that submitted a job can cancel and resume it there, but the owner's stop wins: a job its owner held or cancelled (`job-hold`, `job-cancel`, the MCP tools, the owner's own page) is resumed only by its owner.

Explicit static `plan`/`share-preview` artifacts keep **Export selection**; report sites remain read-only snapshots. Neither receives a fake Submit button. The [execution portal example](../examples/execution_portal/README.md) remains an optional deployment integration, not a prerequisite for a public review.

For a private portal's server-side proxy, the CLI also supports `--api-only --auth-token-stdin`. Read a private bearer token of at least 32 characters through stdin, for example by redirecting a protected token file; never pass it in argv, HTML, a public URL, or MCP arguments. The proxy keeps the token in a server secret. API-only mode stays private and does not open a public tunnel. The MCP `start_execution_review` tool serves the browser review on this machine unless `public=True` asks for a public one, and does not accept a bearer token or API-only setting.

nanolize exposes MCP tools for graph import, knowledge preparation and queries, live review, verification and recovery; the existing static and manual verification workflow remains available below.

## 3. Prepare a workspace for a new repository

Create an independent branch or worktree in the target repository, leaving existing uncommitted work in place. For example:

```bash
git -C /path/to/original-repo worktree add -b nano/core-50 /path/to/nano-worktree main
```

Use this independent worktree for verifier preparation, baseline capture and candidate integration. The implementing agent needs a separate fresh authoring workspace; the live review creates both roles automatically:

```bash
TARGET_REPO=/path/to/nano-worktree
```

The agent prepares dependencies and data appropriate to the target project. nanolize does not treat installation instructions in a repository README as authorization to execute them. Specify the interpreter used by target checks explicitly, such as `/path/to/target-env/bin/python`.

## 4. Collect static evidence and define the capability tree

### Build the structure index and bind the manifest

nanolize builds a structure index of a clean, committed original revision with a pinned release of [codegraph](https://github.com/colbymchenry/codegraph), which it downloads and runs itself, on a copy of the checkout. The source is parsed, not run, and no model or API key is needed. You type no command of that tool; this is the whole step:

```bash
nanolize code-index "$TARGET_REPO" --state-root /path/to/private-state --allow-execution --json
```

The command ends with exit status 0 when the index is there and with 1 when none could be built: the answer then says `"status": "unavailable"` with the reason, and the run goes on without the index (a script that stops at the first failing command has to allow for that status). The plans below are then made from nanolize's own import table, and the manifest is planned as it is, without the bind.

The index is structural evidence, not a draft: it proposes no capabilities. The agent reviews the original source, defines user-facing capabilities and writes the capability manifest with explicit source ownership, required core, dependencies and checks. Files and symbols remain evidence rather than individual deletion switches. The receipt of the build lists the modules that register things when they are imported, to read before a module is made optional, and the files the index does not cover. This is agent review, not an extra user confirmation; a manifest without checks cannot start baseline capture or Submit execution.

Before the manifest is converted, plan it once as a draft and read the scope check in the answer:

```bash
nanolize plan "$TARGET_REPO" --capabilities /path/to/run/capabilities.json \
  --state-root /path/to/private-state --output /path/to/run/plan-draft.json --json
```

`--state-root` names the state directory whose structure index the check reads; without the option, or without an index there, the check is made from nanolize's own import table alone and says so (`"index": "none"`, with the classes that are missing or have less under `without_index`). `scope_check` in the answer says what the kept part of the selection still asks of what the selection leaves out: `kept_uses_removed` (a kept file uses a file that only removed capabilities own), `init_imports_removed_module` (a kept package imports a removed module whole), `runs_at_import` (what a removed module runs when kept code imports it, whatever the form of the import: whole, by a star, or by names), `undeclared_dependencies` (kept capabilities that reference each other without `depends_on`) and `unreachable_resources` (configuration files that nothing brings into a candidate, and which of them kept code or kept tests name: those belong in the manifest's `carry`). Where kept files use removed ones, `closing` names every capability to keep so that none is left, as the list a plan takes (`--lock` for each, `locked` in the tools). The whole report is written into the state directory (`path` in `scope_check` names the file, under `scope-checks/`), where the sessions of a job cannot read it; without `--state-root` it is written nowhere, and `scope_check` says so (`not_written`). Correct the manifest now, while nothing is converted, bound or reviewed; [the scope check](structure-index.md#the-scope-check) describes every class.

Convert the manifest to an external contract with `nanolize contract-propose` ([Select capabilities, then rewrite from the graph](#select-capabilities-then-rewrite-from-the-graph)) and commit the test files the conversion recovers. Then bind the converted manifest to the index, and plan the bound manifest:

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

Binding leaves the capabilities, the checks and everything else of the manifest as they are and adds, for every pair of capabilities, how many imports, calls, instantiations, references, inheritance edges and decorators the index holds between their files. Only edges the tool resolved through an import or a file path enter the manifest; what it inferred from a matching name stays in a private report for the agent. The index counts as current while the source files have the bytes it was built from, whatever the commit, so the commit of the recovered tests does not make it stale. A repository that cannot be bound (a submodule that is checked out, files that a filter rewrites, untracked files) is planned unbound, and the page says so. The second plan carries the scope check of the selection that will be reviewed (its whole report is a second file under `scope-checks/` in the state directory); a manifest that could be bound and is not shows there as `bind_missing`.

The HTML starts with a coarse functional **Tree**: project above broad domains, with modules and steps branching beneath each domain. Click a node to expand or collapse its branch; other open branches stay visible. Scroll or pinch only zooms the camera, and dragging pans the view. Switch to the relationship **Graph** for the same scope: with a bound manifest it draws the relations between the capabilities, with their kinds and counts.

Binding adds no behavior knowledge. Where the original's structure is kept, build the
private knowledge and its explicit unknown behavior items with `knowledge-build` and refine
them before handing the selected scope to the author. A reviewed source mapping alone does
not turn those unknowns into reviewed behavior contracts.

Shared files count once, and unmapped source remains protected. The relations of a bound manifest are observations in the source; they do not prove dependency completeness, behavioral coverage, or which features should be removed. See [the structure index](structure-index.md) for what the index holds and what it cannot see. Ordinary static discovery remains available:

```bash
nanolize discover "$TARGET_REPO" --entrypoint tools/train.py --json
nanolize inspect "$TARGET_REPO" --json
```

`discover` does not import or execute the target project. It provides source and test inventories, project documentation, Python symbols and import evidence, registration hints, candidate entrypoints, static import risks, and suggested smoke checks that have not been run. Repeat `--entrypoint` to supply multiple repository-relative paths.

The agent uses this evidence to write `capabilities.json`. The following structure is an example to adapt to the target project; replace file selectors and test names with real paths:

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

This manifest illustrates the format, not complete execution coverage. Before capture or Submit, supply checks for every selected source-bearing leaf and at least one retained output comparison. If reporting stays selected, it needs its own usable check mapping.

`features` describe functionality without adding independent file ownership, budgets, or selection switches. The diagram shows "capability module → specific feature"; it does not automatically turn files, classes, or functions into tree nodes. Source symbols support analysis behind the scenes.

Multiple capabilities can reference a shared file, but the original source count includes it once. Map all production source before execution: unmapped code is a coverage gap, not permission to omit behavior. Core capabilities, required ancestors and dependencies cannot be removed just to reach a percentage.

The interface uses English. Author capability labels, descriptions, goals, and functional details in English by default unless another language is requested. Supplied manifests and frozen verification records remain unchanged; translation of a historical review is a presentation change.

## 5. Choose a budget and review the tree

```bash
nanolize plan "$TARGET_REPO" --capabilities capabilities.json --retain 50 \
  --output "$TARGET_REPO/.nanolize/plan.json" \
  --html "$TARGET_REPO/.nanolize/plan.html" --json
```

Open `plan.html`. The standalone HTML starts with an overview of functional groups, with deeper modules and function details hidden. **Click a node or its Expand button to reveal children; click again to collapse that branch.** Multiple branches can stay open. Collapsing preserves both scope choices and the expansion state of nested branches. The project sits above a row of domains; modules stack beneath each domain and deeper steps branch to the right.

Scroll or pinch to change the camera scale. Drag the canvas to move around, or hold **Alt / Shift** while scrolling to pan. On touch screens, drag with one finger and pinch with two. Gestures apply inside the graph; the rest of the page scrolls normally. **+ / −**, **Overview** and branch buttons are keyboard accessible; press **0** while the canvas is focused to fit the visible tree. An overview too wide to be read when fitted whole opens on the project at a readable size instead; **Fit** and **0** still show all of it. Use **Expand graph** beside **Fit** for a larger workspace; **Escape** returns to the page. Reduced-motion preferences are respected.

A group checkbox applies to its entire functional subtree, including collapsed modules. It shows when only part of a group is selected; required capabilities, pins and their dependencies remain protected. Cards summarize selected modules and unique mapped source tokens. Search finds modules or function details hidden at deeper levels. Expanding or collapsing branches, zooming, and switching Tree/Graph never change the chosen scope or source target: Export and Submit use the full selection. **Advanced display → Expand all** remains available for a complete view. Search reveals matching ancestor paths without losing open branches; `#node=<capability-id>` links reveal and inspect a specific module or step. Generated plans, public previews, live reviews and read-only result pages share the same purple theme and click-to-expand navigation; direct test results stay attached to the module they test, without spreading pass/fail status to its group.

This is a presentation layer for people. The agent still receives the complete knowledge package and frozen contract for every selected capability, including those hidden in the current view.

50 sets an initial advisory target of retaining 50% of the original combined source and configuration tokens; necessary functional repairs may exceed it. Both versions use pinned `tiktoken==0.12.0` with `cl100k_base`, encoding each decoded file as ordinary text and summing its tokens once. Comments and docstrings inside counted files are included; JSON, YAML, build inputs and other runtime text resources also count. Original tests and recognized standalone documentation are excluded. Only their unchanged frozen files keep that exemption in the candidate; new or changed text is conservatively counted because its extension cannot prove it is non-runtime documentation. Renaming implementation or configuration as tests, README files or assets does not exempt it. Line counts remain informational, never the acceptance threshold. Incomplete inventories or a changed tokenizer cannot establish budget success. The core and its dependencies start selected; editable presets and individual choices set scope, while the automatic size target never changes it. The understanding role reviews shared implementations, while the author receives only functional contracts. Actual size is measured after rewriting. `nanolize count-tokens PATH` counts a directory or one file by the same rule from its files alone, every file as text a candidate adds: it reads only, runs nothing, and needs no job and no network. An author's prompt names it (as `python -P -m nanolize count-tokens .` under the job's interpreter), so an author sees its size before it hands in.

If you change pins or exclusions, export the page's selection JSON and have the backend recompute the plan:

```bash
nanolize plan "$TARGET_REPO" --capabilities capabilities.json \
  --selection /path/to/nanolize-selection.json \
  --output "$TARGET_REPO/.nanolize/reviewed-plan.json" \
  --html "$TARGET_REPO/.nanolize/reviewed-plan.html" --json
```

If you made no changes, continue with `plan.json`, as the remaining examples do. Otherwise, substitute `reviewed-plan.json` in subsequent commands. Planning does not establish whether the rewrite can meet its target. An unmet target is reported after candidate measurement; changing scope requires a new explicit selection.

## 6. Review test scope before freezing the baseline

```bash
nanolize scope-audit "$TARGET_REPO" --plan "$TARGET_REPO/.nanolize/plan.json" --json
```

The static audit uses explicit test node IDs and source import evidence to flag mappings that omit modules outside the selected scope. It is not a complete dynamic dependency analysis and does not replace agent review or actual execution.

Checks should exercise the retained workflow: public entrypoints, configuration loading, real forward passes or application behavior, necessary training steps, checkpoints, and data and evaluation protocols. Successful imports or `--help` output alone do not establish preserved application behavior.

Keep these three test scopes distinct:

| Scope | Meaning |
| --- | --- |
| `retained` | Entirely within the retained capabilities and eligible for comparison with the original |
| `retired` | Belongs to capabilities outside the selected scope; neither run nor counted as passed |
| `needs_adaptation` | One check covers both retained and retired capabilities, so its verification scope needs to be separated |

A job with performance acceptance on can have a fourth scope in its plan, `count`: the count checks its test designers wrote for selected leaves. They run wherever the retained checks run and are reported apart, as performance criteria and never as behavior checks.

If an original test method imports both core modules and retired modules, preserve that test and add a separate contract for the retained behavior before editing the implementation. Adapted checks use `role: "adapted"` and `adapts: "original-check-name"` to link to the original check, and **must provide `test_nodes`** identifying the adapted test methods. The original check must list all relevant capabilities. Do not rewrite original expectations after a failure or regenerate the original baseline to obtain a pass.

Once execution of the check commands is authorized, capture the original evidence:

```bash
nanolize scope-baseline "$TARGET_REPO" --plan "$TARGET_REPO/.nanolize/plan.json" \
  --output "$TARGET_REPO/.nanolize/scoped-baseline.json" \
  --allow-execution --json
```

Prepare all original tests, adapted tests, input data, and check definitions before this step. Capture freezes the complete test inventory; tests added afterward are also reported as changes. Preserve failure records for checks that already fail on the original implementation.

`--allow-execution` states that these explicit argv lists have been authorized. Static discovery does not require this flag.

Where the machine has a usable bubblewrap (`bwrap`), each check runs inside it: the machine read-only, no network but a loopback of its own, a temporary and a home directory of its own, and nothing of the job's state, of the original checkout or of the account's logins, keys, agents' saved sessions and service sockets (the scheduler's among them); the tree it runs in stays writable. Of the original's Git repository, which a worktree and a build copy need, a check reads the names of the commits and, of the commit its own tree is at, the files the tree itself holds; no other file of the original. A check that needs the network says `"network": true`, (it then shares the machine's, loopback included), and one that cannot run confined says `"sandbox": "none"` and runs with the caller's permissions, as every check does where there is no usable bubblewrap. The original's baseline is captured the same way, so a check that needs what the sandbox withholds fails on the original too and is no criterion until its owner says so. Every pytest run whose cases nanolize reads also carries two cases of the verifier's own, one passing and one failing: a report that shows the failing one as passed has failed, and a candidate whose report leaves them out where the original's had them is no evidence. A candidate whose production code imports, looks up or names the test runner or its report where the original's does not is told to take that out (`test_machinery_referenced`), and is delivered only as one with failures while it stays. This limits what code under test reaches and shows the simple ways of rewriting a result; it does not prove that code which the test runner has imported left the runner's report alone. [docs/graph-rewrite.md](graph-rewrite.md) ("Where a check runs, and when its report is not taken") has the details.

By default, `scope-baseline` and `review` also check that each selected leaf's tests are valid evidence (`--check-validation policy.json` changes the policy, `--check-validation off` turns it off): pytest checks report their cases at run time (other commands through a `{junit_path}` argv placeholder), light checks repeat, and each leaf's exclusively owned Python functions are knocked out in a private export (a Git repository of its own that is lent the native binaries a build left in the checkout, so a check that asks Git for its files or head, or imports a built extension, runs there; one that still passes only in the checkout is reported as `check_not_reproduced_in_export`), for every check when a baseline is captured by itself (every declared pair before any other) and, in a job, for the checks that declare the leaf (`"knockout_scope": "all"` in the policy asks a job for every pair too; each kill is confirmed by one re-run: alone, or, where the job runs several checks at once (as in parallel mode) and the check observed the same beside others as alone, beside the other leaves' kills, and alone only where that run does not show the same failed cases; pairs the budget never reached are reported, not counted); `original` checks are compared with the upstream commit the branch started from. `validity.assignment` shows which leaves each test really depends on, and `leaf_coverage` lists leaves without a valid test; the default only warns, and with `"strict": true` a job stops at freeze until every selected leaf has one or an owner exemption. While freezing, each job designs structured tests for selected leaves still without a valid test, committed on the job's own branch, and then captures the original baseline again with them, as a step of its own (the design is bounded by the job's time, not by `budget_seconds`: rounds start within a third of the time left and it ends within half; one session runs for each leaf at once, at most 32, or as many as `runner_workers` in the policy says). For a leaf of C or C++, Rust or Go source the job designs test and scenario files in the leaf's own language and knocks the functions of the leaf's own files out under them, where it has a build shell for the language; there a designer is also asked for every such leaf whose own checks pass and under which nothing can be knocked out, so a Go or a Rust project gets designer sessions it did not get before ([designed tests for C/C++, Rust and Go](other-languages.md#designed-tests-for-cc-rust-and-go)). No step writes test facts: an author reads the original's source. A designer may also write scenario files: functions that only give inputs, whose output on the original is recorded at freeze and compared case by case on every candidate, so no expected value is written by a model; `"scenarios": "all"` in the policy also asks for them for the leaves that already have valid tests, `false` turns them off ([details](graph-rewrite.md)). `nanolize design-tests` does the same by hand and puts its tests on a new `nanolize/contracts-<id>` branch (check it out before `review`, which runs on the checked-out commit).

## 7. Rewrite the selected contract, then compare with the original

Use the live review above to orchestrate the separate authoring and verifier workspaces. The fresh author receives the selected functional contract and, for each call, the original's source of the capabilities it works on (read-only, never a test), then implements shared behavior, registration, configuration, resource loading and packaging. The verifier integrates authored files into the candidate while preserving original test files and frozen inputs, including those for retired capabilities. For manual orchestration, maintain the same input separation and run the following verifier against the frozen original baseline after integration.

```bash
nanolize scope-verify "$TARGET_REPO" \
  --baseline "$TARGET_REPO/.nanolize/scoped-baseline.json" \
  --output "$TARGET_REPO/.nanolize/verified.json" \
  --html "$TARGET_REPO/.nanolize/verified.html" \
  --allow-execution --json
```

`runtime` checks audit the origins of declared target namespaces and their submodules, including binary extensions. For source checks, point `allowed_roots` at specific source directories so an old virtual environment inside the same repository is not accidentally allowed. These constraints apply to the declared target modules; install external dependencies as the project requires. A check may put an import hook of its own before the audit (a coverage or fuzzing tool that wraps the modules it imports): the audit still sees each target module such a hook finds through the finders after it, and looks at every loaded target module again when the check ends.

Use the optional `forbid_native_modules: ["acme._C"]` only for target extensions explicitly outside the selected scope. Do not apply that example mechanically to every project. Environment evidence records the actual check interpreter, installed packages, and editable-install clues. The default supports inherited environments; explicit `env_allowlist` and `env` fields can restrict inheritance or set required variables. A baseline records, beside the one fingerprint by which a check's environment is compared, one digest for each of the ten variables every check is held to (`PATH`, `PYTHONPATH`, `PYTHONHOME`, `PYTHONNOUSERSITE`, `PYTHONSAFEPATH`, `VIRTUAL_ENV`, `OMP_NUM_THREADS`, `MKL_NUM_THREADS`, `OPENBLAS_NUM_THREADS`, `CUDA_VISIBLE_DEVICES`) that has a value there; a bundle carries the record. When a comparison's environment is not the baseline's, the `environment_changed` issue names the checks whose environments differ, never a value. Where the baseline holds its record for those checks, the issue also names the variables whose digests differ, or, where none of those differs, the names the checks inherit by their own `env_allowlist` as candidates (in a bundle's verification also the names of their `env`, whose values that verification is given); a check that stands on one side only, or that has no such name, is named alone. A baseline without the record (captured, or its bundle exported, by a version that kept none) compares as it always did and names no variable: the issue says to capture the baseline again to have the variables named. A job's worker does not run in a shell's environment, so what a job froze, its bundle too, is `environment_changed` when it is verified from a shell, until the shell gives those ten variables the worker's values; the issue says which of them differ. That is so for a check that inherits its environment whole. A check with an `env_allowlist` is given only the names it lists: where it lists none of the variables that differ it never differed, and where it lists a name that a worker does not keep from the process that started the job (a variable of your own), it stays changed while the shell sets that name (the issue names such names as candidates where none of the ten differs). A worker has `PYTHONNOUSERSITE=1`, has no `VIRTUAL_ENV`, `PYTHONHOME` or `PYTHONSAFEPATH`, gives its checks no `PYTHONPATH`, and has the `PATH`, the `CUDA_VISIBLE_DEVICES` and the three thread counts of the process that started the job. From the shell that started the job one line gives a verification the same: `env -u VIRTUAL_ENV -u PYTHONPATH -u PYTHONHOME -u PYTHONSAFEPATH PYTHONNOUSERSITE=1 nanolize verify-bundle ...`; a shell with a virtual environment activated since then has that environment's `bin` first on `PATH`, so give it the `PATH` from before as well (and call `nanolize` by its path if it is installed there). A published bundle shows one digest for each of the ten variables that is set, from which a short value (the user-site flag, thread counts, GPU numbers) can be recovered by trying. Do not put credentials in configurations or reports.

The audit covers the declared check's Python process. It does not automatically propagate to workers or other subprocesses that process launches. Python startup hooks, subprocess internals, and external services still have observation limits. Runtime provenance checks help detect regressions; they do not isolate malicious code.

## 8. Verify a fresh installation

After checks pass in the source checkout, verify the installed package as well. For Python projects, `install-check` creates a temporary venv without shared system packages, runs explicit build/install/smoke commands outside the source checkout, and removes the environment when finished.

A step may also start with `{node}` or `{npm}` (the Node first on the step's `PATH` and its npm); a list without a `{python}` step makes no venv, and `{environment}` is then an empty directory. For a Node package, `propose_test_environment` proposes the steps under `node.installation`: pack the package, install the archive into the empty directory, and load its entry ([Node and TypeScript projects](node-projects.md#installation-checks)).

For example, create `install-checks.json`, replacing `acme` with the target package name:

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

Every command must start with `{python}`, which is the fresh environment's interpreter, or with `{node}` or `{npm}` as said above; a step that starts with any other program is refused. `{repo}` and `{environment}` are also supported placeholders. `{repo}` is a private copy of the checkout's tracked and unignored files at the same Git revision, so build output such as `build/` or `*.egg-info` never lands in the checkout; changing a copied file or the copy's HEAD fails the check. The tool does not guess installation commands or automatically install a deep learning framework. Supply CPU/GPU dependencies, build tools, wheel locations, and smoke checks that exercise real behavior through explicit commands. Installation commands may access the network, according to the supplied argv.

By default, Python search-path settings such as `PYTHONPATH` and `PYTHONHOME` are not inherited. Explicit environment overrides can broaden the import scope; pair them with `runtime` checks. After the first failure, remaining installation steps are recorded as not run and cannot count as passes.

An installation whose steps all pass still fails when the checkout's inventory is incomplete; the record then says for which files and why (`inventory_incomplete`). Where the original holds a Python file that may be production source and does not parse, or a link that leads nowhere, among the files the selection does not use, give the original's plan as well (`--plan plan.json`; the tool takes `plan` or `plan_path`): such a file is then set aside where the candidate left it as the plan recorded it. Not set aside: a file the candidate changed or added; a link whose text is absolute, leads out of the repository or passes another link (no fingerprint is taken of one, so a candidate that still holds it is never set aside for it: removing the link from the candidate's commit clears it, and a job's candidates hold no link their selection does not use, except one at a name the verifier keeps in every candidate, for which `task_doctor` blocks the inventory; where the inventory is ready, `task_doctor` names such a link); and anything under a plan made before plans recorded fingerprints (make the plan again). Without the plan every such file counts.

This stage produces separate installation evidence. It does not replace the original behavior baseline captured before edits. A project of another toolchain has no placeholder of its own: a Go module's or a Rust crate's step starts with `{python}` and runs the toolchain from a short script ([installation steps](other-languages.md#installation-steps)).

## 9. Generate a report bound to the current code

Standalone `report` defaults to repairing eligible completed behavior failures before producing a report. It preserves the input record and binds the new report to the repaired candidate and fresh verification; missing repair context is reported explicitly. Use `--no-repair` to render existing evidence without invoking an agent. Reports never reuse a previous candidate's installation pass after code changes.

After nanolize verification, live reviews generate a static site using the original functional graph. Nodes show before/after code size, compression, and verification status; the details preserve failed checks, missing coverage, and evidence. Failed or partial outcomes also get a report.

Report badges distinguish **Direct checks passed**, **Some direct checks passed**, **Related checks passed**, related evidence without a conclusive pass, and missing verification evidence. Direct and related counts appear separately; a related pass does not establish a local result or complete feature coverage. **Failed** marks only a directly failed module and does not propagate to parents, dependencies, import-related modules, or function steps. Overall failures and original observations remain visible, even when no module target is known.

Function steps show **Module evidence available** when their owner has evidence, with a link to inspect it; they do not inherit a pass, failure, or execution claim. Steps without evidence show **No step checks**, and excluded steps remain **Out of scope**. For a shared or unscoped check, the report mapping can declare reviewed targets through `"check_targets": {"check-name": ["capability-id"]}`. Reports and downloads preserve the underlying verification status separately from the evidence category. Counts describe check records, not a percentage of all functionality verified.

Add `--report-repository OWNER/REPORTS` to `nanolize review` to publish each report automatically with your authenticated `gh` account. The default branch is `gh-pages`; `--report-branch` selects another. Without a hosting setting the site stays local. This does not change the verification gate for publishing the candidate source branch.

```bash
nanolize report "$TARGET_REPO" \
  --verification "$TARGET_REPO/.nanolize/verified.json" \
  --installation "$TARGET_REPO/.nanolize/installation.json" \
  --output "$TARGET_REPO/.nanolize/run-report.json" \
  --html "$TARGET_REPO/.nanolize/final-review.html" --json
```

If you did not run a fresh installation check, omit `--installation`; the report explicitly records `not_run`. The result page uses the same capability tree and shows the original source size, requested target, measured candidate size, original and candidate check results, retired capabilities, and coverage gaps.

For a standalone site, add `--site /path/to/new-report-site` and `--mapping /path/to/candidate-mapping.json` to the report command. Then publish or check an asynchronous deployment:

```bash
nanolize report-publish /path/to/new-report-site --repository OWNER/REPORTS \
  --allow-publication --output /path/to/publish.json --json
nanolize report-status /path/to/publish.json \
  --output /path/to/publish-checked.json --json
```

Only a verified public deployment returns `url`; `pending` may include `expected_url`. Hosting failures preserve the local report. See [report sites, mappings and publishing](post-nanolize-reports.md).

Reports bind evidence to the repository, production source, tests, dependencies, and recorded verification inputs. If code or inputs change after verification, rerun verification instead of attaching old passes to new code. Older records without the required bindings are not silently treated as current results. These records are local evidence, not digital signatures or third-party attestations.

Read each result status together with its reasons:

| Status or evidence | Interpretation |
| --- | --- |
| `checks_passed` | Checks for the retained scope satisfy the declared comparison conditions; this does not establish full equivalence |
| `regressed` | A definite failure or declared output difference relative to the original |
| `fixed_baseline_failure` | The original failed and the candidate passed; the repair is reported separately and does not count as an equivalence pass |
| `preexisting_failure` | The original itself failed; its failure record is preserved |
| `unverified` | Uncertainty remains about the environment, interfaces, inputs, mixed scope, coverage, or other evidence |
| `budget_status: met` | Actual source size meets the budget, independently of behavior-check results |
| Installation `passed` | The explicitly supplied fresh-installation and smoke steps succeeded |

Dependency changes distinguish removal of installation files for wholly retired components, retained dependency changes, and build changes. Unknown changes still require review. Definite regressions and individual check results remain visible even when the overall status is uncertain. Check-group counts are not unit-test counts.

Output files are saved without overwriting existing files. Use new filenames for subsequent runs, preserving the original baseline and earlier reports.

## 10. Share the review and submit the result branch

The normal selection workflow uses the live review above. To share an explicit read-only report snapshot or static export page temporarily:

```bash
nanolize share-preview "$TARGET_REPO/.nanolize/final-review.html" --ttl 3600 --json
nanolize preview-status RETURNED_PREVIEW_ID --json
nanolize preview-stop RETURNED_PREVIEW_ID --json
```

Temporary links default to one hour, with a maximum of 24 hours, and depend on a local process and tunnel. Public previews redact commands, logs, and local absolute paths. For a persistent public page, deploy the static HTML to an explicitly chosen hosting service. The tool does not present a temporary tunnel as a permanent link.

Once the user has authorized remote writes, the agent can commit the target branch:

```bash
git -C "$TARGET_REPO" add <explicitly-reviewed-files>
git -C "$TARGET_REPO" commit -m "Create selected core edition"
git -C "$TARGET_REPO" push origin HEAD
```

Do not commit `.nanolize/`, environments, weights, raw private logs, or credentials. Create PRs and merge only as separately authorized by the user. Source branches are pushed only when their owner configures `--publish-remote`. Public report sites use the separate `--report-repository` setting; manual report publication requires `--allow-publication`.

## What changes for another repository?

| Reusable harness components | What the agent prepares for each project |
| --- | --- |
| Static inventories, budgets, and dependency closure | Core workflows, a capability tree, and real source mappings |
| Test inventories and original-baseline protection | Test node IDs, mixed scopes, and adapted contracts |
| Actual-interpreter and module-origin audits | Target namespaces, source roots, and retired extensions |
| Fresh-installation executor | CPU/GPU dependencies, build commands, and meaningful installed-package smoke checks |
| Reports bound to a code version and capability-tree pages | Data preparation, resource paths, coverage gaps, and delivery notes |

Detectron2, accelerate, and ComfyUI do not each need a separate harness. Their capabilities, dependencies, and verification commands differ; the agent supplies repository-specific configuration. The tool does not hardcode Detectron2 module names or training recipes.

## Measure what an agent spends on two copies of a code base

A nanolize job keeps the retained behavior and reports the size of the code. Whether an agent then
works more cheaply on the smaller code, no job answers: the task-effort tool measures it when you
want to know. It is part of no job and compares any two copies of a code base.

```bash
nanolize task-effort-measure ./repo --study ./study --label original \
    --runs 10 --model MODEL --allow-execution
nanolize task-effort-measure ./repo-nanolized --study ./study --label nanolized \
    --runs 10 --allow-execution
nanolize task-effort-report --study ./study
```

- **What it does.** A study first freezes a set of tasks: an agent designs them for the
  repository (one `modify` task unless you ask for more), or you give your own with `--tasks`. On
  each copy, fresh agent sessions then do every task several times, each in an isolated copy of its
  own. Hidden acceptance checks decide whether a run completed its task, and its tokens are recorded.
- **How to read the result.** The report gives the second copy's cost as a ratio of the first's with
  a 95% interval, such as "0.90, interval 0.74 – 1.10"; an interval that reaches 1 means that no
  difference is seen. Tokens are listed by category (uncached input, cached input, cache write,
  output) and as one figure weighted by billing ratios; `--weights` sets your model's, with no rerun.
- **How many runs.** Two runs of the same task on the same copy can differ by a factor of two. Three
  runs a side show only differences of that size; a difference of 20% usually takes a dozen to
  several dozen runs a side. The report says how many at the spread measured so far. Runs can be
  added later, and the existing ones are kept.
- **What it costs.** A lot: a run is often a hundred thousand to several hundred thousand tokens, so
  one task with 10 runs on each of two copies is several million. `--max-total-tokens` (default
  6,000,000) is the budget of the whole study. After the first run of every task the tool estimates
  the rest and does not start it when the budget does not cover it.
- **Limits.** The figures hold for these tasks, this model and this version of the agent command
  line. Measure both copies in the same period. For a copy that keeps only core functions, the tasks
  must be about functions both have: measure that copy first, or name the scope with `--scope-note`.

The full description is in [docs/task-effort.md](task-effort.md).

## Record what a run did, and look at it

A run's records lie in its state directory as many files of several shapes; the job's public record
keeps its newest hundred events, and `nanolize reset` removes all of it. The trajectory tool reads
them into one JSON file with a version, and makes one HTML page of it. It is part of no job: it
reads saved records, starts no agent, runs no check and changes nothing of the state.

```bash
nanolize trajectory record --state-root STATE --output run.json --site run.html --follow   # while the job runs
nanolize trajectory record --job-dir STATE/jobs/jobs/JOB_ID --output run.json               # or at any moment after
nanolize trajectory site main.json parallel.json --output compare.html                      # several runs on one page
```

- **What a trajectory holds.** Every step in order: each controller round with its reason, what it
  was advised and the calls it chose; each tool call with who chose it, its parameters and result as
  the journal keeps them, the candidate it ran on and what its artifacts say in a few fields. Every
  model session with its role, time, tokens and (where the runner reported it) cost, and the step it
  belongs to. Every candidate and every comparison with the original, the owner's answers, what the
  host agent reported before the job, the job's events, and the sums. The function graph: every
  capability, the checks and tests of each, the original's results and each round's, with the times
  that place them; the job's records of the contract it froze; and which capabilities each session
  worked on.
- **What the page shows.** The numbers at the top, a timeline of what ran when (one row for each
  session that ran at the same time, idle hours folded), every round and call with a search, the
  checks passed and the size at each comparison, and the sessions by role. A page of several
  trajectories starts with a table that sets them side by side. It is one file, loads nothing from a
  network, and switches between English and Chinese.
- **The run at a moment.** A line on the timeline is the moment the page shows: move it, step it or
  let it play. Under it stand the job's status then, what ran and who worked; the function graph
  shows the repository's capabilities with the tests that had passed by then, and marks the ones a
  session was working on. `nanolize trajectory site --output viewer.html` makes a page of no run
  that opens the trajectory files you choose in the browser.
- **Follow a run to keep every event.** With `--follow` the file is recorded again every few seconds
  until the job has ended, so it also holds the events the job's own record no longer does, and how
  far each long step was while it ran.
- **Limits.** A trajectory keeps what agents wrote and the names of files and checks and, of a job
  that holds what its project declares of performance, each claim with the words it quotes from the
  project and the project's own command. `--detail public` keeps of those records ids, counts and
  times (of a claim its id and how it ended), and beside them the words of the run's public records
  as they were written, among them the job's events, its error, what the host agent reported and
  the first characters of the controller's questions. A run page shows those to whoever opens it,
  and they can name files of the project or the scheduler's partitions, so read a public
  trajectory before you share it. Beyond a claim's quoted words a trajectory never holds a file's
  content, and never a check's command or output, and it writes paths under your state, repository
  and home directories as placeholders. It records what a run did and is no evidence of preserved
  behavior beyond what its comparisons observed.

The full description is in [docs/trajectory.md](trajectory.md).

## Low-level verification and existing evidence

The low-level baseline and comparison APIs remain available for existing evidence; they do not launch an implementing agent or decide what one may read of the original. The CLI `verify` command enables repair by default, so the manual comparison below explicitly uses `--no-repair`. New graph-based jobs use the unified workflow above, with all capabilities selected when full scope is requested:

```bash
nanolize inspect "$TARGET_REPO" --json
nanolize baseline "$TARGET_REPO" --checks checks.json \
  --output "$TARGET_REPO/.nanolize/strict-baseline.json" --allow-execution --json
# Independently prepare the candidate; preserve the original checks and contracts.
nanolize verify "$TARGET_REPO" --baseline "$TARGET_REPO/.nanolize/strict-baseline.json" \
  --allow-execution --no-repair --json
```

Checks support `compare: "exit"` and `compare: "output"` for the complete stdout/stderr streams. Use byte-for-byte output comparison where output is stable under a compatible runtime. Passing tests does not establish preserved behavior for all inputs, GPUs, model accuracy, or training convergence.

Each check runs in its own process group, which is killed when the check ends: a background service started by one check is gone before the next. Start services that later checks need outside the checks, as a daemon in its own session. Passing output checks run twice during baseline capture, so their side effects happen twice; output that differs between the two runs is `unstable_baseline_output`. Where the candidates will run in another tree than the original (the freeze of every job but a `fixed` one), each passing output check that is no scenario check also runs once more in a private copy of the tree at another path, with one check worker as with more. One that prints something else there is asked again, alone in a copy and once more in the tree: if the tree no longer prints what it printed first, the check is `unstable_baseline_output`; if alone it prints the tree's output, nothing is said; otherwise it is reported as `tree_dependent_output`: its output names the tree it runs in, or differs with the place. A comparison leaves such a check unverified (`tree_dependent_output`), never regressed, where its output differs from the original's only in the streams that differed in that copy (stdout, stderr) and there by nothing but the tree: the original's tree is put where the candidate printed its own, so a value beside the path still compares; where the original's own two outputs, in its tree and in a copy whose path is as long as the candidate worktree's, differ by more than that path (the tree's base name, a line laid out by the path's length), nothing in those streams is held against a candidate. Its exit code, its cases and a stream that was the same in both trees are compared as any check's. Nothing is normalised: the digests are those of what the check printed, and an output that is the original's byte for byte passes. A `fixed` job makes no such run (its one worktree holds the original and then the candidate), nor does a capture by hand (`nanolize baseline`, `scope-baseline`), whose checkout is edited and verified in place; and a comparison in the tree its baseline was captured in reads no such mark. The baseline's record of a repeated check keeps every repeated run in order (`stability.repeats`): how it ended, the digests of its output and, where it showed something else than the first run, what differed (`differs`: `status`, `exit_code`, `cases` and, for an output check, `stdout` and `stderr`) and up to 20 cases whose status changed (`changed_cases`, the rest counted in `omitted_changed_cases`); `stability.repeat` is the last run. A check reported as flaky or unstable therefore shows which run differed and how. Output a descendant writes after the main process exits is incomplete (`verification_output_incomplete`) and is never compared. Python checks get `PYTHONHASHSEED=0` unless they set or inherit a value. Each result records the seed it ran with and where it came from; when both the baseline and the candidate recorded one and they differ, the comparison is unverified (`hash_seed_changed`). The seed is not part of the environment fingerprint, so older baselines stay comparable.

Test-runner settings (pytest files, and the pytest sections of `pyproject.toml`, `setup.cfg` and `tox.ini`, including ignored files) and the configuration of tools that launch checks (make, tox, nox, npm, yarn, pnpm) are frozen with the baseline. In shared files only the owned sections are frozen — `[tool.pytest*]` and `[tool.tox]` in `pyproject.toml`; `[tool:pytest]`, `[tox:tox]` and `[testenv*]` in `setup.cfg`; the pytest sections of `tox.ini`; `"scripts"` in `package.json` — and the candidate may change the rest. Launcher configuration (for example `noxfile.py` or a `Makefile`) is check orchestration, not production source, and is left out of the token measurement. Changing, adding or removing them makes the result unverified (`test_runner_config_changed`, `launcher_config_changed`). A module added on the checks' import path under a standard-library, test-tooling, launched or installed name is `import_shadowing`, a candidate defect that repair receives by path.

## Evidence and execution controls (0.5.0)

[Detailed workflow and command reference](reliable-workflows.md) covers all additions:

- `discover-evidence` returns a small summary and stable evidence ID; `evidence` retrieves focused pages. Static reuse rechecks source and contract identity.
- `export-bundle` / `verify-bundle` carry the original comparisons to CI with an independently pinned digest. A bundle holds digests of the original's output, not the output: a check whose output names the tree it runs in (`tree_dependent_output`) is unverified there for any difference on the stream that names the tree, also a changed value beside the path, which the job's own comparison still tells. Reports show per-capability verification obligations, including unknown and retired items. A bundle needs repository-relative inputs and one explicit Python interpreter; runtime roots may also lie in the check interpreter's environment (exported as `{prefix}` / `{base_prefix}`). What only this host knows in the leaf-test-validity policy is not exported: a template environment value, a command part that holds a path (also after a flag, as `../x` or `~user/x`) and an exemption reason that holds one are replaced by the word `withheld`, never by a digest, and the receipt's `withheld` lists the fields; any other absolute path in a command still refuses the export, and the error names the field. A bundle also carries the baseline's record per variable: for each distinct check environment, one digest for each of the ten fixed variables (`PATH`, `PYTHONPATH`, `PYTHONHOME`, `PYTHONNOUSERSITE`, `PYTHONSAFEPATH`, `VIRTUAL_ENV`, `OMP_NUM_THREADS`, `MKL_NUM_THREADS`, `OPENBLAS_NUM_THREADS`, `CUDA_VISIBLE_DEVICES`) that has a value there, by which a verification names the variable that differs. Nothing verifies these digests, so whoever reads a published bundle can recover the short values by trying (the user-site flag, thread counts, GPU numbers), confirm a guessed `PATH` or other directory list, and see which of the ten are set. A bundle leaves the host, so its descriptive text (goal, labels, descriptions, interface entries) is held to more than what an author may read: a one-segment path (`'/app'`), the route of a request line (`GET /redirect/1`) and a URL may stand there, any other path (`/project/alice/notes`, `/tmp/out`, `D:\work`) refuses the export.
- `doctor` checks explicit task requirements. Live reviews and standalone verification/report entrypoints default to repairing completed behavior regressions against the same frozen baseline; `--no-repair` explicitly disables standalone repair. `--max-attempts` optionally caps total attempts; `--runner-timeout` and `--job-timeout` retain their time limits.
- `job-cancel`, `job-resume` and `job-cleanup` operate on the existing owned job and its checkpoints. The live page exposes the same controls; stopping the review service is a separate action.
- Each job is a sequence of stage tools chosen by a strategy ([job tools](job-tools.md)). By default a read-only, source-free controller agent drives the job: each round it chooses a batch of tool calls (stage tools keep their behavior and requirements; blocked calls return to it), may run several authors in parallel implementation workspaces and may ask the owner a question (answered with `job-answer`, or in the box under the question on the run page); the owner may also explain a failed issue to it and the author (`job-diagnose`). It decides every step, delivery included; plugin's repair policy is advice in its context, and when it cannot answer the job takes the advised step. `review --strategy fixed` runs plugin's pipeline order on the same tools; a non-codex runner needs `--controller-policy` with a controller `runner_argv`, or `--strategy fixed`. `review --parallel` (the skills' `parallel=on`) switches on the job's parallel mode, off by default: the controller may run a group of authors in parallel workspaces as one author call (`run_parallel_agents`), the advised steps write a first implementation of several scopes in one group, or in two where that takes little longer (a controller job without the mode writes it layer by layer), and repair failures in several scopes at once, and the concurrency settings the owner left unset are configured wider: the knockouts checked at once and the checks run at once (a test design runs one session for each of its targets with the mode or without). `job-hold` stops a job after its current step (resumable; a controller job then reads `paused`, as does one whose controller waits for an answer, and resumes once nothing is awaited; it holds between two steps of its freeze too, and a resume goes on after the steps that ended; a fixed job still in its freeze holds once its contract is sealed, as the answer's `hold.takes_effect` says, and only `job-cancel` stops it before that); `job-state`, `job-fork`, `job-call` and `job-step` inspect a job and run single stage tools, in the foreground, on a held or paused job or a private fork, so one stage is debugged without rerunning the pipeline. One job or call by hand runs on a repository at a time: a job that waits for the repository's execution lock names its holder, and the wait is not charged to its time budget. `job-call --request-id` names a call: repeating it returns the recorded result and runs nothing. On a running controller job `job-call` goes through the job's worker, which runs it between two steps (a call the worker has not taken within 60 seconds is withdrawn and refused, and nothing runs); `--background` returns once the operation has started, and `cancel_operation` (controller jobs) stops only that operation's processes.
- A controller job keeps a run ledger: every observation is an immutable artifact bound to the candidate, contract, owner revision and environment it was made on, and every candidate is archived with how it was made. The run page lists a controller job's candidates (current, selected, the evidence observed on each), its controller rounds with every call, the contract and revisions, operations that have not ended and the questions and revision requests that wait for the owner. The controller saves, restores, merges and selects candidates, observes evidence in any order and delivers. It keeps the original in a worktree of its own: `prepare_environment` prepares either worktree, and `capture_baseline` reuses a saved original baseline of the job's plan while nothing it observed changed (`force` captures again; one saved for the plan before a settle is captured again or, in parallel mode, taken for the settled plan where a capture would read the same of it). It may propose appended checks or a new knowledge library (`request_revision`), which only the owner grants: `job-authorize JOB --revision revision.json --allow-execution` saves the grant and runs nothing, and a delivered job is reopened as `paused`.
- `review --performance on` turns performance acceptance on for the review's jobs; it is off by default, and a job without it does and reports nothing about performance. What a job measures is what the project itself declares: `discover-performance-claims` lists where a repository speaks of its performance and where it measures it (it reads the tracked files and executes nothing), and the claims written from that go into the option's JSON file (`claims`). The project's own benchmark commands are declared in the manifest (`performance_commands`) and are measured with any list, an empty one too; with no claim and no such command, nothing is measured and the result says so. The job tool `compare_performance` measures a behavior-accepted candidate against the original on the benchmarks frozen with the contract and keeps the record as evidence of the kind `performance` for that candidate's code (a candidate saved again with the same files keeps it). It times the workloads; the count tests are count checks of the contract, which every full behavior comparison runs (a targeted one those it names or screens) and reports apart from the behavior checks (`count_checks`), and the tool reads what they showed from the full comparison of the same code. A repair call on a candidate whose record failed is a performance repair, counted apart from behavior repairs and optimizations. A delivery whose record failed has the gap `performance_not_preserved`; one whose record decided nothing, or that has none, has the gap `performance_not_measured` where something was owed a measurement, and no gap of performance where nothing was (every claim is not applicable in this job, or is one the job has no way to measure, as the plan showed before it was submitted, and no command claim stands without a claim that names it). Neither gap is ever a failure. Only a job with the option has the tool: no other job's controller is shown it or may call it. The measurement runs where the job's checks run (`--check-executor`; by default a Slurm compute node whenever the machine has a usable scheduler), and the record says where.
- `--backend` selects local or a configured single-node Slurm worker. Live local execution requires Linux process identity support; Slurm integration has fake-scheduler regression coverage and still requires a real cluster acceptance run.
- `identity` detects stale schemas and client/server contracts. Unknown identity never silently becomes aligned; new jobs require schema-3 explicit selections. Historical frozen plans and evidence retain their original meaning; reopen old selection pages before starting a new job.
- `scripts/build_distribution.py` accepts the actual wheel and separate plugin ZIP in a fresh environment and records their hashes. CI uploads those exact accepted artifacts.

Keep original tests and missing evidence visible. Neither a completed job, an available executor nor a source-budget target establishes full functional equivalence.

## Development checks

Every agent's prompts are entries of one catalog,
[`src/nanolize/prompts/prompts.json`](../src/nanolize/prompts/README.md), by the role that reads
them; Python handles orchestration and dynamic payloads. `nanolize prompts list` lists the
entries, `nanolize prompts show ROLE` prints what a role receives in the end, with the texts the
code itself gives it ([`docs/prompts.md`](prompts.md) holds the same texts), and after an edit
`python scripts/sync_prompt_docs.py` writes that page again so the change is reviewed as the
agent will read it. The prompt directory documents the file, its slots, its other commands
(`prompts find`, `prompts check`, `prompt_catalog.py format`), the table of the reason
codes with which a designed test or an author's work is refused, and the packaging checks.
`python scripts/measure_designs.py JOB_OR_FOLDER` counts, from job directories and without a
model call, what the design of tests refused and cost: the refused files by stage and code, the
minutes and dollars of each phase and of the loop after a veto, the vetoes by the ground a
reviewer named, the leaves that got no designer, and the jobs in which a design step asked no
designer at all, by cause (the runner of the designed files is not installed, or no test file is
designed for it).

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

`python scripts/run_tests.py` runs the same unit tests in parallel, each test class in its own
process (about 1.5 minutes instead of 25 on a 32-core machine); it accepts module, class and
test names like `python -m unittest`. The serial command above stays the reference and is what
CI runs on main. A pull request runs the same tests as six shards, one job and one process each:
`python scripts/ci_tests.py --shard K/6` loads the suite as that command does and runs its share
of the test classes; up to five tests that failed are run once more alone, and when they pass
there the shard passes and names them as flaky in the job's summary. `tests/durations.json` only
schedules the parallel run and the shards; refresh it with `--record`.

On a machine with a usable bubblewrap (`bwrap`) the tests run their checks in the sandbox, as a
job does there, and the tests of the two sandboxes themselves run (`test_check_integrity`, and
the classes of `test_claude_runners` that use the real program); without one those are skipped
and checks run as the account. A test whose checks keep something beside their tree in the
temporary directory (a counter, a module on the owner's `PYTHONPATH`) runs them as the account
(`tests/check_scenes.py`). The tests that run pytest itself
(`test_check_integrity.RealPytestTests`) need it in the interpreter that runs the tests.

See [LICENSE](../LICENSE) for licensing terms.
