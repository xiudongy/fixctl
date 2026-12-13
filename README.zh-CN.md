<div align="center">

# `fixctl`

**让 AI 放心地在生产系统上修 Bug——把推理交给 AI，把红线与审计交给确定性控制面。**

*面向 Coding Agents 的确定性、语言无关生产缺陷修复控制面 + 通用 Skill 套件。*

[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB.svg)](https://www.python.org/)
[![零第三方运行时依赖](https://img.shields.io/badge/%E8%BF%90%E8%A1%8C%E6%97%B6%E4%BE%9D%E8%B5%96-0%20%E7%BA%AF%E6%A0%87%E5%87%86%E5%BA%93-2ea44f.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![支持宿主](https://img.shields.io/badge/%E6%94%AF%E6%8C%81%E5%AE%BF%E4%B8%BB-Claude%20Code%20%7C%20Codex%20%7C%20Antigravity-7c3aed.svg)](#-2-%E5%88%86%E9%92%9F%E5%BF%AB%E9%80%9F%E4%B8%8A%E6%89%8B)

[**English**](README.md) · [**简体中文**](README.zh-CN.md) · [**实战场景指南 (中文)**](docs/USER-GUIDE.md) · [**Production Playbook (EN)**](docs/USER-GUIDE.en.md)

</div>

## 试用 Adaptive 交付流程

普通开发者继续使用原来的 Issue 入口。默认配置为 `standard`。维护者可以在现有 `.fixctl.toml` 的 `[governance]` 中设置 `profile = "adaptive"`，并在 `[verifier]` 中设置 `cost = "fast"` 或 `"expensive"`。

`fast` 先执行双侧验证，独立 Reviewer 可以一次审查代码和实际证据。`expensive` 先审代码，验证完成后再独立审查证据。风险等级决定审查深度。两条路径均保留原始 AC 要求。默认的 `auto` 沿用原有顺序。

用 `fixctl scorecard GH-42 --timeline` 查看时间线，用 `fixctl scorecard --all --last 20 --cohorts` 分组查看耗时和未完成数量。Token 数据需要宿主按工单导出，缺失时显示未知。仅在确认两侧环境隔离后开启并行或自动恢复。详见 [配置、统计口径与回退说明](docs/ADAPTIVE-DELIVERY.md)。



---

## 为什么生产系统不敢直接把修 Bug 交给裸跑的 AI？

今天的 Coding Agent 非常擅长读代码、查根因、写补丁——**但在生产系统的真实压力下，它们天生不适合“自己监督自己”**。

没有任何外部治理的 AI 在修生产 Bug 时，经常出现这些致命问题：
- **偷改验收标准**：测试不过时，悄悄放宽断言甚至删掉用例，然后高兴地宣布「已修复」。
- **口头宣称“已修好”**：没有在同一份复现脚本上跑通 `base（必现红）→ fix（必过绿）`，全靠“肉眼看代码觉得没问题”。
- **自己审自己、互相打掩护**：写代码和做 Review 在同一个上下文里，编一堆理由把高危漏洞合理化掉。
- **写出“假测试”**：测试在没修代码的 `base` 上也能过（永真测试）、异步死锁超时、或泄漏全局变量。
- **“顺手改一点”变成线上事故**：表面修一个小问题，暗中改了鉴权、计费、SQL 或跨包代码；PR Review 打回返工时夹带私货却跳过回归验证。
- **污染工作区与危险 Git 操作**：直接动你未提交的本地代码、执行 `git add .`、`--no-verify`、强推覆盖历史，甚至越权合入 PR。
- **权责不清、出了事没法审计**：PR 描述里混进 `.env` 密钥，出了问题完全说不清哪一步是 AI 决定的、哪一步是人类签字拍板的。

**`fixctl` 的核心使命只有一件事：让团队真正放心地把生产 Bug 交给 AI 去修。**
它把**判断与执行**（AI Agent + `/fixctl` Skill）与**治理与审计**（确定性 Python 控制面 CLI + 运行时 Hook）彻底分离：

| 六大核心价值 | `fixctl` 在生产系统中的硬保障 |
| --- | --- |
| **可控（Controllable）** | 严格 8 步确定性状态机、风险等级自动升档（`T0`–`T3`）、失败/返工硬预算与结构化 `STOP`、独立 `git worktree` 隔离、`revise` 四轨 Hard/Soft 地板，支持 `lean / standard / strict` 三档渐进治理。 |
| **可审计（Auditable）** | 每一步都落盘结构化、经 Git 核验的证据（`preflight.json`、`ac.json`、`diagnosis.json`、`risk.json`、`related.json`、`test-quality.json`、`review-*.json`、`verify.json`、`scorecard.json`），所有人类签字严格绑定 `head_sha`、发现项 ID、操作者与时间戳。 |
| **可信任（Trustworthy）** | 盲审 Reviewer（`attack` + `tests`）隔离运行且永不读 Fixer 的辩解；确定性 `verify-tests` 自动抓永真测试、死锁、全局泄漏与 Hunk 级变异逃逸；发布前 `STALE_BASE` 漂移拦截 + 零误报密钥脱敏扫描。 |
| **不造假（Tamper-Proof）** | 复现后 SHA-256 冻结 `ac.json` 与复现脚本；同脚本 `base (RED)` vs `fix (GREEN)` 对照证明；`SubagentStop` 密码学 **Agent Seals** 签封审查文件与 Fixer Commit；`PreToolUse` AST 级 Shell 护栏禁止篡改状态、禁用印章或跳过门禁；最终结论标签由代码纯确定性计算。 |
| **人机权责清晰（Clear Authority）** | AI 负责隔离区内的排查、编码、测试与举证；`fixctl` 负责确定性执法；**人类独占一切红线拍板权**（`waive`、`accept`、`decide`、`architecture_choice` 与最终合并 PR），Agent 从技术上无法越权代签。 |
| **极大提升效率（Delivery efficiency）** | 对话里一句 `/fixctl #418` 或自然语言即可跑完全流程；绝不打断你当前分支开发；`attack + tests` 并行盲审；确定性 2-Hop 上下文包与 Smart Delta Pack 大幅省 Token；`revise` 复用 `base` 证明；`harvest --promote-checklists` 让每次修 Bug 沉淀为领域 Checklist 自动反哺下一次修复。 |

---

## 裸跑 Coding Agent vs. `fixctl` 治理下的 Agent

| 生产痛点 | 裸跑 Coding Agent | 接入 `fixctl` 控制面之后 |
| --- | --- | --- |
| **移动球门（改验收标准）** | 测不过就偷偷改弱断言或删除用例 | `repro` 过门禁瞬间 **SHA-256 冻结 `ac.json` 和 `repro/`**，任何改动立即触发门禁红牌 |
| **口头宣称“已修复”** | 看一眼代码或只跑一遍单侧测试就报喜 | 强制用**同一份冻结脚本**在 detached `base`（**RED**）与 `fix`（**GREEN**）双侧实测对照 |
| **假测试 / 永真测试 / 死锁** | 写出在 `base` 上也能过的“水测试”或泄漏全局状态 | `fixctl verify-tests` 确定性审计：**base 快速失败校验 + 死锁超时 + JS 全局泄漏守卫 + Hunk 级变异测试** |
| **自写自审（确认偏误）** | 同一个上下文自己写补丁、自己夸自己没问题 | 独立派发**盲审 Subagent**（`attack` + `tests`），不看 Fixer 辩解；`SubagentStop` 落盘 SHA-256 印章 |
| **高危改动隐身** | “只改一行”悄悄碰了鉴权、计费、锁、SQL 或数据库迁移 | `fixctl risk` 客观扫描 Diff 内容与路径，自动升档 **`T1 → T2 → T3`** |
| **Review 返工夹带私货** | 同事提个小意见，返工时改坏别的模块还跳过验证 | `fixctl revise` 按客观 Diff 定轨（`lite / unit / proof / full`），**Hard/Soft 地板不可绕过**且自动复用 `base` 证据 |
| **弄脏工作区 / 危险 Git 操作** | 直接改你手头的未提交代码，`git add .`、`--no-verify`、强推 | 每单独立 `.fixctl/worktrees/<ID>`；`PreToolUse` Hook 拦截 `git add .`、`--force`、`--no-verify`、直推 `main`、`gh pr merge` |
| **编造根因行号** | 凭记忆瞎写文件名和行号 | `gate_diagnose` / `gate_scope` 调用 `git show` 在锁定 `base` 上实验每一条 `file:line@sha` 引用 |
| **PR 泄露 `.env` 密钥** | 把调试输出里的 Token / 数据库连接串贴进 PR 描述 | `fixctl render` 扫描本地 `.env` 真实密钥值与凭证正则，命中直接退出码 `3` 熔断发布 |
| **人机责任模糊** | 说不清哪些风险是 AI 擅自放行的、哪些是人确认的 | 只有验证过的人类账号可 `waive / accept / decide`（绑定 `head_sha` 与发现项 ID），PR 一律以 **Draft** 形式交由人类合并 |

---

## 核心工作流：8 步确定性生产修复闭环

```mermaid
flowchart LR
    U["人类：/fixctl #418"] --> S1["1. intake<br/>锁定 base SHA + 创建独立 worktree"]
    S1 --> S2["2. repro<br/>实测 Base RED + SHA-256 冻结 AC"]
    S2 --> S3["3. diagnose<br/>Git 核验 file:line@sha + L0 架构消除评估"]
    S3 -->|"发现可架构级消除？"| STOP_A["STOP: architecture_choice<br/>人类拍板 Option A 或 Option B"]
    STOP_A --> S4
    S3 --> S4["4. scope<br/>全仓同类缺陷扫描 + 盲审方案"]
    S4 --> S5["5. fix<br/>2-Hop 导航包 + 补丁 + risk + related + verify-tests"]
    S5 --> S6["6. review<br/>并行双盲审 attack & tests + 密码学印章"]
    S6 -->|"High/Critical 发现"| S5
    S6 --> S7["7. verify<br/>同脚本实测 Base RED -> Fix GREEN"]
    S7 --> S8["8. publish<br/>主干漂移守卫 + 脱敏扫描 + 诚实 Draft PR"]
    S8 -->|"PR Review / CI / QA 反馈"| REV["四轨增量返工 revise<br/>lite / unit / proof / full"]
    REV --> S5
    S8 --> H["harvest --promote-checklists<br/>复利沉淀 .fixctl/checklists/"]
```

> **`T0` 非代码结论快速通道**：如果排查证实并非代码缺陷（`by_design`、`config_or_data`、`fixed_on_main`、`duplicate`、`wontfix`），通过 `fixctl classify <TICKET> --t0 <verdict>` 自动切换至 `T0` 通道——**独立 Reviewer 依然会对“不改代码的证据”做盲审**（防止 AI 偷懒敷衍），通过后自动在 Issue 下留证回复，不发垃圾 PR。

---

## 反造假与可信防线：为什么 AI 无法“糊弄过关”？

`fixctl` 的设计哲学是**零信任提示词（Never rely on prompt politeness alone）**——所有关键不变量全部用确定性 Python 代码与运行时 Hook 硬拦截：

| 如果 AI 企图…… | `fixctl` 的确定性反制机制 |
| --- | --- |
| **直接修改 `state.json`** 伪造门禁通过 | `PreToolUse` Hook 同时拦截 Write/Edit 工具与 Shell/Python/sed 重定向；仅 `fixctl` 通过 `fcntl.flock` + `os.replace` 原子写状态。 |
| **复现后偷改 `ac.json` 或 `repro/run.sh`** | `gate_repro` 计算规范 SHA-256 摘要（`ac_digest`、`defect_digest`、`scripts_digest`），`scope / fix / verify` 门禁逐级复验，改一字节即失败。 |
| **篡改或伪造 `review-*.json`** 抹除高危发现 | `PreToolUse` 禁止非 Reviewer 写入审查文件；`SubagentStop` 在 Reviewer 结束瞬间对文件算 SHA-256 写入 `state.seals.files`，事后修改立即穿帮。 |
| **主控自己 `git commit`** 绕过 Fixer 隔离 | `SubagentStop` 自动记录 `fixctl-fixer` 落盘的 Commit SHA 到 `state.seals.heads`，无印章提交无法通过 `gate_fix`。 |
| **偷偷传入 `FIXCTL_AGENT_SEALS=0`** 关闭印章 | `PreToolUse` 拦截内联与 `export` 的环境变量覆盖；在 `profile = "strict"` 下，印章**在代码层完全不可通过环境变量关闭**。 |
| **写永真测试、死锁测试或掩盖未覆盖改动** | `fixctl verify-tests` 在临时 detached `base` 上跑新增测试（抓 `TAUTOLOGY_ON_BASE` / `DEADLOCK_ON_BASE`），注入 Node `globalThis`/Promise 泄漏守卫，并对生产 Diff 逐个 Hunk 反向打补丁做变异验证（抓 `SURVIVED_MUTANT`）。 |
| **用 `--no-verify` / 强推 / 自合并 PR 绕防线** | `PreToolUse` 递归拆解 Shell 管道、`sh -c`、`eval`、`uv run`、`xargs` 与 heredoc，拦截 `--no-verify`、`-c core.hooksPath`、`git add -A/.`、`git push --force`、直推 `main`/`master`、`gh pr merge` 与 `gh api .../pulls/*/merge`。 |
| **冒充人类执行 `waive / accept / decide`** | `PreToolUse` 禁止 Agent 调用 `fixctl waive|accept|decide|hook`（含 `python -m fixctl`）；GitHub 评论解析强校验 `user.type == "User"`、拒绝 Bot 与 `agent_accounts`、校验 `OWNER/MEMBER/COLLABORATOR` 权限，并自动忽略代码块与引用块防注入。 |
| **修到一半悄无声息弃单** | `Stop` Hook 拦截主控异常退出——只要工单处于活跃状态且未记录明确 `fixctl stop --reason ...`，禁止直接离场。 |
| **基于过期主干发出冲突 PR** | 首次改码前自动检测引用行 `±10` 行漂移并同步；`publish` 前自动执行 `drift` 守卫，主干修改了重叠文件即 `STOP: stale_base`。 |

---

## 人机权责矩阵：边界清晰，各司其职

| 环节 / 权力 | AI Agent（`/fixctl` Skill） | `fixctl` 确定性控制面 | 人类工程师 |
| --- | :---: | :---: | :---: |
| 复现问题、根因定位、同类扫描、编码与补单测 | **负责执行** *(隔离 worktree 内)* | 核验 Git 引用、冻结 AC、跑门禁 | — |
| 风险定级（`T0`–`T3`）、`base vs fix` 实测、测试质量变异审计 | 按指令触发 | **独占判定** *(确定性，不可讨价还价)* | 通过 `.fixctl.toml` 定义红线 |
| 独立盲审（`attack`、`tests`、`plan`、`conclusion`） | **隔离 Reviewer 子 Agent** | 强制盲审隔离 + SHA-256 印章校验 | — |
| 计算最终诚实结论标签（`Fixed` / `Partly fixed` / `Not proven`…） | 无权修改 | **独占计算** *(严格来自门禁记录)* | 在 PR 中一眼审阅 |
| 局部修补 vs 架构级消除方案选择（`ARCHITECTURE_CHOICE`） | 提供有仓库证据支撑的选项 | 编码前强制 `STOP` 等待确认 | **独占拍板权** |
| 豁免 High/Critical 发现（`waive`）、接受未验项（`accept`）、拍板不可达 AC（`decide`） | **Hook 物理拦截** | 校验人类身份 + 绑定 `head_sha` 审计留痕 | **独占拍板权** |
| 最终 Review 并合并 PR 到主干 | **Hook 物理拦截** | 仅发布 Draft PR | **独占合并权** |

---

## 最终交付物长什么样？一份可直接审计的确定性 Draft PR

PR 正文由 `fixctl render` 根据真实门禁 JSON **确定性渲染**（并强制通过脱敏扫描），拒绝大模型“报喜不报忧”的自由作文：

```markdown
## GH-418: Coupon exceeding subtotal produces negative checkout total

**Verdict:** `Fixed` · **Verification Tier:** `T2` · **Head:** `d4e89b1c2a`

### Root Cause
- **First wrong decision:** `src/billing/pricing.ts:42@a9f31c2e80` — `applyCoupon()` subtracted fixed discount without clamping floor at `0`.
- **Evidence:** `AC-1` reproduced `applyCoupon(1000, 1500) === -500` on locked base `a9f31c2e80`.

### Verification Evidence (`base` vs `fix`)

| AC | Kind | Level | Base | Fix | Result |
| --- | --- | --- | --- | --- | --- |
| `AC-1` | defect | unit | `fail` | `pass` | **PASS** |
| `AC-2` | guard | unit | `pass` | `pass` | **PASS** |

### Gate Criteria
- [x] `c1_same_repro_base_and_fix`
- [x] `c2_every_ac_expected`
- [x] `c3_related_tests_green`
- [x] `c4_ci_green`
- [x] `c5_review_settled`

### Diff & Regression Scope
- Production diff: **2** file(s), **+14 / -4** lines
- Affected packages: `services-billing`
- Risk triggers: `money_billing`
- Related regression check: `PASS`

---
*Generated deterministically by `fixctl` from verified gate records.*
```

---

## 2 分钟快速上手

### 第一步：仓库一次性装配（终端执行一次即可）

```bash
# 1. 安装 CLI 与内置 Skill 套件（Python 3.12+，零第三方运行时依赖）
uv tool install git+https://github.com/xiudongy/fixctl.git

# 2. 自动探测单仓 / Monorepo 技术栈，生成 .fixctl.toml 并把 .fixctl/ 加入 .gitignore
fixctl init

# 3. 安装 /fixctl Skill、斜杠命令、6 个隔离角色与安全护栏 Hook
fixctl setup claude        # 或：fixctl setup codex | fixctl setup antigravity
                           # 个人跨多仓试用可加 --scope user

# 4. 检查环境与护栏就绪状态
fixctl doctor
```

### 第二步：日常修 Bug（在对话里零负担触发）

日常使用**完全不需要手敲任何流程命令**——在 **Claude Code**、**Codex** 或 **Antigravity** 中输入 `/fixctl` 或直接说自然语言即可：

```text
# 端到端修一个生产 GitHub Issue：
/fixctl https://github.com/org/repo/issues/418

# 处理 PR Review / CI / QA 反馈（四轨增量返工，复用已验证的 base 证据）：
/fixctl revise GH-418 处理空购物车列表和负数税率边界

# 人类在 GitHub PR 评论回复 /fixctl accept|decide|revise 后恢复推进：
/fixctl resume GH-418 https://github.com/org/repo/pull/419#issuecomment-123456789

# 或者直接用自然语言说：
“帮我用 fixctl 修一下 GitHub issue #418，走完盲审和 base-vs-fix 实测后发 Draft PR”
```

| 宿主运行时 | 装配命令 | 安装的入口与护栏 | 对话唤起方式 |
| --- | --- | --- | --- |
| **Claude Code** | `fixctl setup claude` | `.claude/skills/fixctl/`、`.claude/commands/fixctl.md`、6 个 `.claude/agents/fixctl-*.md`、`.claude/settings.json` Hook | `/fixctl #418` |
| **OpenAI Codex** | `fixctl setup codex` | `.codex/skills/fixctl/`、`.codex/prompts/fixctl.md`、`.codex/hooks.json` | `/prompts:fixctl #418` / `$fixctl` |
| **Antigravity (AGY)** | `fixctl setup antigravity` | `.agents/skills/fixctl/`、`.agents/workflows/fixctl.md`、`.agents/hooks.json` | `/fixctl #418` |

---

## 如何减少等待和重复工作

以下能力可以减少等待和重复执行。用真实工单的 Scorecard 评估收益。

- **零工作区打断**：每单都在 `.fixctl/worktrees/<TICKET>` 独立运行（支持 `worktree_setup_cmd` 自动装依赖），你继续在主工作区写业务，AI 在后台并行修 Bug。
- **双盲审并行提速**：默认 `parallel_reviews = true`，同一轮并发拉起 `R1-attack` 与 `R1-tests`，实际节省时间取决于两项任务的耗时。
- **确定性 2-Hop 上下文导航包 & Smart Delta Pack（`fixctl pack`）**：自动提取修改函数与共享状态键、生成 2-Hop 调用者/状态读写地图；返工轮自动切换 `delta`（新增文件或状态键时自动扩为 `expanded_delta`），大幅降低 Reviewer Token 消耗且对盲审严格隐藏 Fixer 解释（`--blind`）。
- **四轨增量 `revise` + `base` 证据复用**：PR 打回时无需从头重跑，按改动风险自动路由至 `lite / unit / proof / full`，且复用 SHA-256 匹配的 `base` 侧证明。
- **按角色分层路由模型与推理力度（`[models]`）**：`diagnoser`、`fixer`、全量 `reviewer` 用高推理档位，`delta_reviewer` 用中档，`harvester` 用低档，质量与成本兼得。
- **工程记忆自动复利（`harvest --promote-checklists`）**：每单高价值盲审发现自动提炼为 `<= 15` 行的领域 Checklist 写入 `.fixctl/checklists/*.md`（按文件 glob 精准匹配），后续修同类代码自动注入 Fixer 上下文，**帮助发现同类问题**。
- **纯标准库极速启动**：Python 3.12+ 零外部依赖（`dependencies = []`），CLI 启动 `< 40ms`。

---

## 诚实结论标签 & 客观风险升档

### 5 种代码修复结论标签（严格由代码根据门禁计算）

| 结论标签 | 客观含义 |
| --- | --- |
| **`Fixed`** | 全部有效 defect AC 实测 `base=fail → fix=pass`，全部 guard AC `pass → pass`，关联回归通过，盲审结案，CI 通过。 |
| **`Fixed under injected condition`** | 同 `Fixed`，但复现依赖显式声明的故障注入条件（需人类 `accept` 确认）。 |
| **`Unit verified (UI/API not exercised)`** | AC 声明为 `ui`/`api` 级别，但实际仅在 `unit` 级别完成实测。 |
| **`Partly fixed`** | 核心证明已跑，但存在人类豁免（`waive`）、`unproven` AC、Guard 未全绿或 CI 仍处于 `pending`。 |
| **`Not proven`** | 未完成同脚本 `base vs fix` 实测或未满足 defect AC。**严禁直接合并。** |

*（`T0` 非代码结论共 5 种：`Not a defect: works as designed` · `Not a code defect: configuration or data` · `Already fixed on main` · `Duplicate of an existing issue` · `Won't fix`。）*

### 风险等级自动升档规则（`T0`–`T3`）

| 等级 | 自动触发条件 |
| --- | --- |
| **`T0`** | 经盲审确认的非代码结论（`by_design`、`config_or_data`、`fixed_on_main`、`duplicate`、`wontfix`）。 |
| **`T1`** | 局部低风险补丁（`<= 2` 个生产文件、`<= 50` 行生产改动、0 风险命中、单包内）。 |
| **`T2`** | 超过体量阈值；或命中内置/自定义高危模式（`auth_permission`、`money_billing`、`destructive_delete`、`concurrency_lock`、`sql_query_mutation`、`external_network`、`time_timezone`、`state_transition`）；或修改契约文件（`openapi*`、`*.proto`、`*.graphql`、`schema/`）；或同时修复多个同类缺陷点。 |
| **`T3`** | 修改数据库 Migration（`migrations/`、`alembic/`、`flyway/`、`liquibase/`、`prisma/migrations/`、`*.sql`）；或跨 `>= 2` 个 Monorepo 子包协同改动；或 defect AC 依赖故障注入（`injected`）。 |

---

## 多语言、Monorepo 与双层验证支持

- **开箱即用技术栈（`fixctl init` 自动探测）**：**TypeScript / JavaScript**（`vitest`、`jest`、`pnpm`/`yarn`/`npm`）、**Python**（`pytest`、`uv`）、**Go**（`go test -json`）、**Java**（Maven / Gradle Surefire JUnit XML）、**Monorepo**（`pnpm-workspace.yaml`、`package.json workspaces`、`go.work`、`apps/*`、`packages/*`、`services/*`），亦支持通过自定义命令接入 Rust、Ruby、C#、PHP 等任意语言。
- **双层本地验证（`[verifier]`）**：
  - `mode = "worktree"` *（默认零配置）*：临时 detached `base` worktree 与 `fix` worktree 同脚本对照，并自动将新增测试文件覆盖到 `base` 侧验证。
  - `mode = "ephemeral"`：容器 / Docker Compose 生命周期（`up` → `health` 探活 → 冻结检查 → **`try/finally` 100% 保证 `down -v` 清理**），自动注入隔离 `{run_id}` 与动态空闲 `{port}`。
- **协作平台与离线模式**：原生内置 **GitHub Issues / PR / Actions** 与 **纯离线本地模式**（`--offline` / `provider = "local"`），并预留六边形适配器协议（`TrackerAdapter`、`ForgeAdapter`、`ChannelAdapter`）对接 **Linear**、**Jira** 与 **GitLab**。

---

## 文档导航

| 文档 | 适合阅读对象与内容 |
| --- | --- |
| [**实战场景用户指南（中文完整版）**](docs/USER-GUIDE.md) | 团队落地指南、12 大真实生产场景实战、`.fixctl.toml` 配置大全、GitHub 评论指令速查与故障排错手册。 |
| [**Production Playbook & 12 Scenarios (English)**](docs/USER-GUIDE.en.md) | 英文版完整生产落地手册与 12 大场景实战。 |
| [**English README**](README.md) | 英文项目首页。 |
| [**技术设计文档（Tech Design）**](docs/TECH-DESIGN.md) | 六边形架构、JSON 数据契约、适配器协议与安全实现细节。 |
| [**MVP 规范（MVP Spec）**](docs/MVP-SPEC.md) | 六大核心不变量、风险等级与治理档位规范。 |
| [**内置通用 Skill**](fixctl/skill/SKILL.md) | Agent 实际执行的控制面编排循环与规则。 |

---

## 开发与自测

```bash
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run pyright
uv build --wheel
```
