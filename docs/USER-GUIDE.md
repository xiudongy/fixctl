# `fixctl` 生产实战用户指南（12 大核心场景手册）

> **让 AI 放心地在生产系统上修 Bug：可控、可审计、可信任、不造假、人机权责清晰、极大提升研发效率。**
>
> 本文是面向一线研发团队与技术负责人的完整落地手册。无论你是第一次在单仓试用，还是准备把 `fixctl` 推向多语言 Monorepo、金融/计费核心库或全栈容器验证环境，都能在这里找到可直接复制落地的标准动作。
>
> **语言导航**：[简体中文（当前）](USER-GUIDE.md) · [English Production Playbook](USER-GUIDE.en.md) · [中文 README](../README.zh-CN.md) · [English README](../README.md)



## 试用 Adaptive 交付流程

普通开发者继续使用原来的 Issue 入口。默认配置为 `standard`。维护者可以在现有 `.fixctl.toml` 的 `[governance]` 中设置 `profile = "adaptive"`，并在 `[verifier]` 中设置 `cost = "fast"` 或 `"expensive"`。

`fast` 先执行双侧验证，独立 Reviewer 可以一次审查代码和实际证据。`expensive` 先审代码，验证完成后再独立审查证据。风险等级决定审查深度。两条路径均保留原始 AC 要求。默认的 `auto` 沿用原有顺序。

用 `fixctl scorecard GH-42 --timeline` 查看时间线，用 `fixctl scorecard --all --last 20 --cohorts` 分组查看耗时和未完成数量。Token 数据需要宿主按工单导出，缺失时显示未知。仅在确认两侧环境隔离后开启并行或自动恢复。详见 [配置、统计口径与回退说明](ADAPTIVE-DELIVERY.md)。

---

## 目录

1. [先建立正确的心智模型：为什么你终于敢放手让 AI 修生产 Bug](#一先建立正确的心智模型为什么你终于敢放手让-ai-修生产-bug)
2. [Day-0 团队落地指南（5 分钟装配与渐进式上线路线）](#二day-0-团队落地指南5-分钟装配与渐进式上线路线)
3. [零记忆日常交互：自然语言 & `/` 斜杠指令速查](#三零记忆日常交互自然语言--斜杠指令速查)
4. [12 大真实生产场景实战](#四12-大真实生产场景实战)
   - [场景 1：标准 GitHub Issue 端到端修复（从接单到诚实 Draft PR）](#场景-1标准-github-issue-端到端修复从接单到诚实-draft-pr)
   - [场景 2：PR Review / CI / QA 打回 → 四轨增量返工（`revise`）](#场景-2pr-review--ci--qa-打回--四轨增量返工revise)
   - [场景 3：动手改代码前先审视根因——L0 架构级消除拍板（`ARCHITECTURE_CHOICE`）](#场景-3动手改代码前先审视根因l0-架构级消除拍板architecture_choice)
   - [场景 4：零 Token 自动抓“水测试”——确定性测试质量与 Hunk 变异审计（`verify-tests`）](#场景-4零-token-自动抓水测试确定性测试质量与-hunk-变异审计verify-tests)
   - [场景 5：多语言混合 Monorepo（TS + Go + Python + Java）与跨包升级](#场景-5多语言混合-monorepots--go--python--java与跨包升级)
   - [场景 6：依赖数据库 / Redis / 浏览器的全栈 E2E 验证（`ephemeral` 模式）](#场景-6依赖数据库--redis--浏览器的全栈-e2e-验证ephemeral-模式)
   - [场景 7：遇到 `STOP` 与人类红线拍板（`waive` / `accept` / `decide`）](#场景-7遇到-stop-与人类红线拍板waive--accept--decide)
   - [场景 8：高频主干协作——自动防过期主干漂移（`base_drift` & `STALE_BASE`）](#场景-8高频主干协作自动防过期主干漂移base_drift--stale_base)
   - [场景 9：调查后证实“不是 Bug / 主干已修 / 设计如此”（`T0` 通道）](#场景-9调查后证实不是-bug--主干已修--设计如此t0-通道)
   - [场景 10：纯离线 / 内网隔离 / 未建 Issue 的本地排查（`--offline`）](#场景-10纯离线--内网隔离--未建-issue-的本地排查--offline)
   - [场景 11：提速降本——2-Hop 上下文包、Smart Delta Pack 与角色模型路由（`pack` & `[models]`）](#场景-11提速降本2-hop-上下文包smart-delta-pack-与角色模型路由pack--models)
   - [场景 12：工程记忆复利与团队质量大盘（`harvest --promote-checklists` & `scorecard`）](#场景-12工程记忆复利与团队质量大盘harvest---promote-checklists--scorecard)
5. [看懂可审计交付物：诚实结论标签 & 工单目录解剖](#五看懂可审计交付物诚实结论标签--工单目录解剖)
6. [`.fixctl.toml` 配置宝典（三档治理 + 行业红线定制）](#六fixctltoml-配置宝典三档治理--行业红线定制)
7. [两张随手查速查卡（GitHub 评论指令 & CLI 命令全览）](#七两张随手查速查卡github-评论指令--cli-命令全览)
8. [生产排错与故障应对手册（FAQ Runbook）](#八生产排错与故障应对手册faq-runbook)

---

## 一、先建立正确的心智模型：为什么你终于敢放手让 AI 修生产 Bug

使用 `fixctl` 只需要记住 **3 条黄金原则**：

1. **一次装配，全仓复用**：在仓库里跑一次 `fixctl init` + `fixctl setup <runtime>` + `fixctl doctor`，把 `.fixctl.toml` 和宿主护栏配置提交进 Git。此后团队每个人都共享同一套防线，日常再也不用折腾配置。
2. **判断交给 AI，红线交给确定性代码**：你在对话里用 `/fixctl #418` 或自然语言下单，`/fixctl` Skill 会自动调度 **6 个隔离 Subagent 角色**并在后台组合执行 `fixctl` 控制面门禁。**AI 永远无法自己改 `state.json`、无法改冻结后的验收标准、无法篡改盲审报告、也无法自报“已修复”。**
3. **平时零打扰，遇到红线精准 `STOP` 交给人拍板**：整个修复在 `.fixctl/worktrees/<TICKET>` 隔离进行，完全不碰你正在开发的分支。只有涉及**业务/架构抉择、豁免 High/Critical 盲审发现、接受未验证项、主干重叠漂移、以及最终点击 Merge** 时，才由人类拍板——且每一步签字都会绑定 `head_sha`、操作人与理由写入审计链。

```text
┌────────────────────────────────────────────────────────────────────────────┐
│  你（人类工程师）：下达任务 / 架构与红线拍板 / 最终点击 Merge                │
└───────────────────────────────┬────────────────────────────────────────────┘
                                │ 对话输入 /fixctl #418（或自然语言）
                                ▼
┌────────────────────────────────────────────────────────────────────────────┐
│  /fixctl Skill 主控编排 + 6 个隔离角色                                      │
│  reproducer · diagnoser · scanner · fixer · blind reviewer · harvester     │
└───────────────────────────────┬────────────────────────────────────────────┘
                                │ 每步受确定性控制面 + 运行时 Hook 硬约束
                                ▼
┌────────────────────────────────────────────────────────────────────────────┐
│  fixctl 确定性控制面（纯 Python 标准库，<40ms 启动）                        │
│  • 原子状态机（state.json）        • SHA-256 冻结 AC & 复现脚本             │
│  • Git 行号核验 + L0 架构消除评估  • 密码学 Agent Seals（SubagentStop）     │
│  • Diff 风险升档（T0–T3）          • 确定性 verify-tests 变异与泄漏审计     │
│  • 同脚本 Base RED vs Fix GREEN    • 主干漂移守卫 + 零误报密钥脱敏扫描       │
└───────────────────────────────┬────────────────────────────────────────────┘
                                ▼
             Draft PR + 确定性诚实结论标签 + 全链路可审计证据表
```

---

## 二、Day-0 团队落地指南（5 分钟装配与渐进式上线路线）

### 2.1 一键装配（3 条命令）

```bash
# 1. 安装 CLI 与内置 Skill Pack（要求 Python 3.12+，零第三方运行时依赖）
uv tool install git+https://github.com/xiudongy/fixctl.git

# 2. 在目标仓库根目录自动探测单仓 / Monorepo 技术栈并生成 .fixctl.toml
#    同时自动把 `.fixctl/` 加入 `.gitignore`
fixctl init

# 3. 为你的 AI 编码宿主安装 Skill、斜杠命令、隔离角色与 PreToolUse/SubagentStop/Stop 护栏 Hook
fixctl setup claude        # Claude Code
# fixctl setup codex       # OpenAI Codex
# fixctl setup antigravity # Antigravity (AGY)

# 4. 体检仓库、工具链与安全护栏是否全部就绪
fixctl doctor
```

### 2.2 三大宿主安装产物 & `--scope` 选型

| 宿主 | 项目级安装（团队推荐，默认） | 全局级安装（个人多仓） | 安装产物 | 对话唤起 |
| --- | --- | --- | --- | --- |
| **Claude Code** | `fixctl setup claude` | `fixctl setup claude --scope user` | `.claude/skills/fixctl/`<br>`.claude/commands/fixctl.md`<br>6 个 `.claude/agents/fixctl-*.md`<br>`.claude/settings.json`（含 `FIXCTL_AGENT_SEALS=1` 与 3 类 Hook） | `/fixctl #418` |
| **OpenAI Codex** | `fixctl setup codex` | `fixctl setup codex --scope user` | `.codex/skills/fixctl/`<br>`.codex/prompts/fixctl.md`<br>`.codex/hooks.json` | `/prompts:fixctl #418`<br>或 `$fixctl` |
| **Antigravity (AGY)** | `fixctl setup antigravity` | `fixctl setup antigravity --scope user` | `.agents/skills/fixctl/`<br>`.agents/workflows/fixctl.md`（全局在 `~/.gemini/antigravity/global_workflows/`）<br>`.agents/hooks.json` | `/fixctl #418` |

> **团队协作最佳实践**：
> - 使用默认 `--scope project`，把 `.fixctl.toml`、宿主 Hook/Skill 配置文件和 `.fixctl/checklists/`（如果你们沉淀了领域 Checklist）提交进仓库；确保 `.fixctl/tickets/` 与 `.fixctl/worktrees/` 被 `.gitignore` 忽略（`fixctl init` 默认忽略整个 `.fixctl/`，如需提交 Checklist，可在 `.gitignore` 中加 `!.fixctl/checklists/`）。
> - 如果项目依赖 `node_modules` 或 `.venv`，强烈建议在 `.fixctl.toml` 的 `[project]` 下配置 `worktree_setup_cmd`，这样新建的隔离 worktree 与 `base` 对照 worktree 都会自动初始化依赖：
>   ```toml
>   [project]
>   # Node/pnpm 示例：
>   worktree_setup_cmd = "pnpm install --frozen-lockfile --prefer-offline"
>   # Python/uv 示例：
>   # worktree_setup_cmd = "uv sync --frozen --offline"
>   ```

### 2.3 推荐的渐进式上线路线（3 周平滑推广）

| 阶段 | 配置档位 | 团队动作 | 收益 |
| --- | --- | --- | --- |
| **第 1 周（个人/试点）** | `profile = "lean"` | 选 3–5 个低风险 Bug 试跑，熟悉 `/fixctl` 交互与 Draft PR 证据表 | 0 摩擦建立信心，体会“不碰主工作区 + 同脚本 RED→GREEN” |
| **第 2 周（团队标准）** | `profile = "standard"`（默认） | 提交 `.fixctl.toml` + 宿主 Hook；开启并行双盲审（`attack` + `tests`）与 `Agent Seals` | 消除自写自审和水测试，PR Review 耗时显著下降 |
| **第 3 周+（生产核心）** | `profile = "strict"` + `ephemeral` | 在计费/鉴权/核心交易仓锁定不可绕过印章，配置 `extra_risk_patterns` 与容器 E2E，每周跑 `harvest --promote-checklists` | 全链路可审计合规 + 缺陷模式自动复利防再犯 |

---

## 三、零记忆日常交互：自然语言 & `/` 斜杠指令速查

**你完全不需要背任何 `fixctl` 底层子命令。** 在 Claude Code / Codex / Antigravity 对话框里，直接像跟资深同事交代工作一样说，或输入 `/` 快捷指令：

| 你想做的事 | 直接用自然语言这样说 | 等价 `/` 快捷指令 | Skill 后台自动编排 |
| --- | --- | --- | --- |
| **修一个生产 Issue** | *“用 fixctl 修这个生产 bug：https://github.com/org/repo/issues/418，走完盲审和验证发 Draft PR”* | `/fixctl https://github.com/org/repo/issues/418` | `intake` → `repro` → `diagnose` → `scope` → `fix` → 并行盲审 → `verify` → `publish` |
| **处理 PR Review / QA 打回** | *“PR #419 同事 review 说要补空列表校验并处理负数税率，用 fixctl 增量修一下，复用之前的 base 证据”* | `/fixctl revise GH-418 Handle empty list and negative tax` | `revise --source review`（四轨客观定级 + 复用 `base` 证明）→ `next` → `publish` |
| **人类评论授权后继续** | *“我已经在 PR 评论里回复同意 NV-a1b2 了（贴链接），继续把 GH-418 跑完”* | `/fixctl resume GH-418 <comment-url>` | `resume --reply <url>`（强校验人类身份）→ `next` → `publish` |
| **查询当前进度与卡点** | *“GH-418 跑到哪一步了？盲审有没有 High 发现？有没有等我拍板的？”* | — | `status GH-418` + 汇总 `state.json` / `review-*.json` |
| **核查是不是真 Bug（T0）** | *“帮我用 fixctl 核查 #502 是不是主干已经修过或设计如此，别改代码，把证据整理好回复 issue”* | `/fixctl #502`（说明先排查是否 T0） | `intake` → `repro` → `classify --t0` → 盲审结论 → 回复 Issue |
| **纯离线本地修 Bug** | *“别连 GitHub，离线用 fixctl 帮我修个本地 bug：空数组求平均会除零崩溃”* | `/fixctl BUG-101 --offline 空数组求平均除零崩溃` | `intake --offline` → 完整隔离闭环 → 本地生成 `render/pr_body.md` |
| **质量大盘与复盘沉淀** | *“汇总最近所有 fixctl 工单的首次盲审通过率、变异测试拦截率和常见缺陷模式，并沉淀 checklist”* | — | `scorecard --all` + `harvest --all` + `harvest <T> --promote-checklists` |

---

## 四、12 大真实生产场景实战

### 场景 1：标准 GitHub Issue 端到端修复（从接单到诚实 Draft PR）

**真实背景**：线上告警显示优惠券金额大于小计时，结算页出现负数订单金额，研发提了 GitHub Issue `#418`。

**你只需在对话里输入**：
```text
/fixctl https://github.com/org/repo/issues/418
```

**后台自动执行的 8 步可审计闭环（你可继续做别的工作）**：
1. **`intake`（隔离接单）**：抓取 `#418` 原文写入 `preflight.json`，锁定 `origin/main` 为 `base_sha`，在 `.fixctl/worktrees/GH-418` 创建独立分支 `fix/gh-418`（若配置了 `worktree_setup_cmd` 会自动安装依赖）。**绝不触碰你当前的本地工作区。**
2. **`repro`（复现并 SHA-256 冻结验收标准）**：独立 `fixctl-reproducer` 编写 `ac.json`（`AC-1` 缺陷断言 + `AC-2` 正常下单防回归 Guard 断言）和复现脚本，在 `base` 上实测 `AC-1 = fail (RED)`、`AC-2 = pass (GREEN)`。过门禁瞬间计算 `ac_digest`、`defect_digest` 与 `scripts_digest` 并锁入 `state.json`，后续任何偷改断言的行为都会立即失败。
3. **`diagnose`（Git 核验根因）**：独立 `fixctl-diagnoser` 产出 `diagnosis.json`，精确标注 `first_wrong_decision`（如 `src/billing/pricing.ts:42@a9f31c2`）。`gate_diagnose` 调用 `git show` 在锁定 `base` 上核验该文件与行号真实存在，杜绝 AI 编造代码位置。
4. **`scope`（全仓同类扫描 + 盲审方案）**：独立 `fixctl-scanner` 调用 `fixctl scan` 搜索全仓相似扣减逻辑，把每处命中归类为 `same` / `related` / `false_positive` 并写入 `scope.json`；在 `standard`/`strict` 档位下，自动派发独立 `fixctl-reviewer` 对方案做 `P1-plan` 盲审并加盖 SHA-256 印章。
5. **`fix`（2-Hop 导航包 + 最小修复 + 风险升档 + 关联回归 + 测试质量审计）**：
   - 引擎自动为 `fixctl-fixer` 生成 `context-pack-fix.md`（2-Hop 调用者/状态地图 + 匹配的历史领域 Checklist）。
   - `fixctl-fixer` 在独立 worktree 提交最小根因补丁与单测，`SubagentStop` 自动对 Commit HEAD 加盖 Fixer 印章。
   - 运行 `fixctl risk`（命中 `money_billing` 自动升档至 `T2`）、`fixctl related`（自动发现关联单测；若失败会自动在 `base` 重跑以剔除历史坏测试噪音）与 `fixctl verify-tests`（抓永真测试/死锁/变异逃逸）。
6. **`review`（并行独立双盲审 + 印章核验）**：同一轮并发启动 `R1-attack`（安全/边界/并发攻击审）与 `R1-tests`（测试有效性审）两个盲审 Subagent——**它们不读 Fixer 解释、也不读 `facts.md`**，仅看 Blind Context Pack、Diff 与冻结 AC。若出现 `High/Critical` 发现，必须打回 `fixer` 提交新 Commit（不允许 AI 擅自 defer）。
7. **`verify`（同脚本 `base` vs `fix` 对照）**：`fixctl verify GH-418` 在临时 detached `base` 与 `fix` 上执行**同一份冻结脚本**，确认 `AC-1: fail → pass`、`AC-2: pass → pass`。
8. **`publish`（漂移守卫 + 脱敏扫描 + 诚实 Draft PR）**：先自动检测 `origin/main` 是否修改了重叠文件（防 `STALE_BASE`），再由 `fixctl render` 做确定性脱敏扫描与正文渲染，推送分支、创建 **Draft PR**、回写 Issue 证据评论，并自动触发 `harvest` 复盘。

**你最终看到的**：一个带 **`Fixed`** 诚实标签、`base RED → fix GREEN` 证据表、风险命中项与盲审摘要的 Draft PR——确认无误后，**由你亲自点击 Merge**。

---

### 场景 2：PR Review / CI / QA 打回 → 四轨增量返工（`revise`）

**真实背景**：Draft PR 发出后，同事 Review 留言：“*请顺手把折扣截断抽成 helper 函数，并补上负数税率和空购物车用例*”。此时完全不需要重跑 `intake / repro / diagnose`！

**做法 A：直接在对话里发起增量返工**
```text
# 自然语言：
"PR #419 同事 review 说要把折扣逻辑抽成 helper，并补负数税率和空购物车边界，用 fixctl 增量修一下"

# 或斜杠快捷写法：
/fixctl revise GH-418 Extract clampDiscount helper and handle negative tax rate
```

**做法 B：同事直接在 GitHub PR 下写指令，你拉取执行**
同事在 PR 评论区回复：
```text
/fixctl revise unit: Extract clampDiscount helper without changing behavior
```
你在对话中贴出该评论链接：
```text
/fixctl resume GH-418 https://github.com/org/repo/pull/419#issuecomment-123456789
```

**为什么 `revise` 既极快又绝不漏风？（四轨客观定级 + Hard/Soft 地板）**

即使请求的是轻量 `lite` 或 `unit` 轨，控制面也会在 `gate_fix` 审查 `baseline_head..head` 的真实 Diff，**按客观风险自动升轨，绝不允许“借小修夹带私货”**：

| 轨道 | 适用场景 | 实际执行的步骤 | 不可绕过的升轨地板（Floor） |
| --- | --- | --- | --- |
| **`lite`** | 纯测试文件改动（0 行生产代码变化） | `fix → publish`（继承基线 `Fixed` 证明） | 一旦改了任意生产代码，自动升至 `unit` 及以上 |
| **`unit`** | 原受影响包内的普通非敏感重构 | `fix → review (recheck) → publish`（可由人类显式 `--no-ai-review` 跳过 AI 审） | **Soft Floor**：命中 `auth_permission`、`money_billing`、`concurrency_lock`、`destructive_delete` 或契约文件（`openapi`/`*.proto`/`*.graphql`/`schema/`），自动升至 `proof`（仅人类显式 `--no-proof` 可覆盖） |
| **`proof`** *(默认)* | 修改业务逻辑或敏感域 | `fix → review → verify → publish`（**自动复用 SHA-256 匹配的 `base` 证明**，只重跑 `fix` 侧！） | 若改坏既有 Guard AC，立即触发 Hard Floor 升至 `full` |
| **`full`** | **Hard Floor（不可绕过）** | 强制重开 `scope → fix → review → verify → publish` | 触发条件：新增/修改 DB Migration、触碰原 `baseline_packages` 之外的 Monorepo 新包、破坏既有 Guard AC、或显式 `--escalate` |

---

### 场景 3：动手改代码前先审视根因——L0 架构级消除拍板（`ARCHITECTURE_CHOICE`）

**真实背景**：很多生产 Bug 并不是“漏写了一个 `if`”，而是某个过时的兼容层或手写轮子本身就是隐患，而仓库里**已经存在**一个更干净的标准替代方案。如果让裸跑 AI 直接动手，它往往顺手打个补丁糊弄过去，留下一堆技术债；或者擅自大重构把整个模块掀翻。

**`fixctl` 的解法（L0 证据驱动的架构消除检查）**：
1. 在 `diagnose` 阶段，如果 `fixctl-diagnoser` 发现了**仓库内真实存在**的替代机制，会在 `diagnosis.json` 中填写 `premise_check`：
   - `elimination_viable: true`
   - `existing_alternative`（具体存在的标准实现证据）
   - `option_a_local`（最小局部修补方案）
   - `option_b_architectural`（架构级移除/替换方案）
2. `gate_diagnose` 校验这三项必须有具体内容后，**在写任何一行修复代码之前**，引擎自动停下并发出 **`STOP: architecture_choice`**，向你清晰呈现 Option A 与 Option B 的利弊对比。
3. **由你（人类）拍板选型**（终端或 GitHub 评论均可）：
   ```bash
   # 在你自己的本地终端拍板选择方案 B（或方案 A）：
   fixctl accept GH-418 architecture --reason "option_b: migrate to existing unified Money.clamp() helper"
   ```
   然后回到对话输入 `/fixctl resume GH-418`（或说 *“我已确认走 option_b，继续推进 GH-418”*），后续 `scope` 和 `fixer` 就会严格按你批准的架构方向执行。

> **为什么这很关键？** 它既避免了“只治标不治本的补丁”，又杜绝了“AI 未经批准擅自大重构”——把架构决策权 100% 留给工程师。

---

### 场景 4：零 Token 自动抓“水测试”——确定性测试质量与 Hunk 变异审计（`verify-tests`）

**真实背景**：AI 写测试最常见的四大造假/翻车姿势：
1. **永真测试（Tautology）**：测的根本不是 Bug 路径，在没修代码的 `base` 上竟然也通过。
2. **异步死锁（Deadlock）**：在 `base` 上遇到 Bug 时测试不报错而是无限 `await` 挂起直到 CI 超时。
3. **全局状态污染（Global Leak）**：JS/Node 测试往 `globalThis` 挂了脏属性或抛出 `unhandledRejection`。
4. **死代码 / 漏测分支（Survived Mutant）**：补丁改了 3 个 Hunk，测试只覆盖了第 1 个，第 2、3 个改坏了测试竟然全绿。

**`fixctl verify-tests` 用纯确定性脚本、零 LLM Token 一次抓全**：
```bash
# 通常由 Fixer/Reviewer 流程自动触发，也可随时单独运行：
fixctl verify-tests GH-418
# 示例输出：
# VERIFY-TESTS: GH-418 passed=True (tests=2, base_fast_fail=True, mutants_killed=3/3) -> .fixctl/tickets/GH-418/test-quality.json
```

它依次执行 3 层硬检查，并把结果写入 `test-quality.json`（自动汇入盲审 `context-pack` 与 `scorecard.json`）：
1. **Head 运行 + JS 泄漏守卫**：在 `fix` worktree 跑新增/修改的测试文件；对 Node/JS 测试自动注入 `--import leak-guard.mjs`，捕获 **`GLOBAL_LEAK`** 与 **`UNHANDLED_REJECTION`**。
2. **Base 快速失败校验**：拉起临时 detached `base` worktree，把新测试覆盖上去并加严格超时（默认 `15s`）：
   - 全绿 → 报高危 **`TAUTOLOGY_ON_BASE`**（测试未覆盖缺陷！）
   - 超时挂起 → 报 **`DEADLOCK_ON_BASE`**（需改用有界超时/竞态断言）
   - 快速报错退出 → `base_fast_fail = true`（合格！）
3. **Hunk 级反向变异验证（Mutation Verification）**：把生产 Diff 拆成独立 Hunk，逐个 `git apply -R` 反向撤回单个 Hunk 后重跑测试——如果撤回某个生产改动后测试仍然全绿，立即报 **`SURVIVED_MUTANT`**，精确指出哪个文件哪几行是弱测试或死代码！

> 可在 `.fixctl.toml` `[governance]` 中按需调节 `verify_tests_timeout_seconds = 15` 与 `verify_tests_mutation = true`（或临时传 `--no-mutation` / `--timeout 30`）。

---

### 场景 5：多语言混合 Monorepo（TS + Go + Python + Java）与跨包升级

**真实背景**：仓库同时包含 TypeScript 前端（`apps/web`）、Go 网关（`services/api`）和 Python 计费服务（`services/worker`）。

**第一步：零手写自动探测**
在仓库根目录运行 `fixctl init`，`fixctl` 会自动识别 `pnpm-workspace.yaml`、`package.json` `workspaces`、`go.work` 及 `apps/*`、`packages/*`、`services/*`，为每个子包生成独立配置：

```toml
version = 1

[project]
name = "acme-monorepo"
default_branch = "main"
worktree_setup_cmd = "pnpm install --frozen-lockfile --prefer-offline"

[[packages]]
name = "apps-web"
path = "apps/web"
preset = "typescript"
test_cmd = "pnpm exec vitest run --reporter=junit --outputFile={junit}"
related_cmd = "pnpm exec vitest related {files} --run --reporter=junit --outputFile={junit}"

[[packages]]
name = "services-api"
path = "services/api"
preset = "go"
test_cmd = "go test -json ./..."

[[packages]]
name = "services-worker"
path = "services/worker"
preset = "python"
test_cmd = "uv run pytest -q --junitxml={junit}"
related_cmd = "uv run pytest -q --junitxml={junit} {files}"
```

**运行时跨包治理优势**：
- **精准局部回归**：只改了 `services/api` 时，`fixctl related` 只在 `services/api` 内将文件路径转成包内相对路径并跑 Go 关联测试，绝不拖慢前端和 Python 子包。
- **跨包自动升档 `T3`**：只要生产 Diff 同时触碰 **`>= 2` 个子包**（如同时改了 `apps/web` 和 `services/api`），`fixctl risk` 立即将其自动升档至最高风险级别 **`T3`**。
- **返工跨包 Hard Floor**：后续 `revise` 如果触碰了原 `baseline_packages` 之外的新子包（例如又改了 `services/worker`），立即触发 **Hard Floor** 强制升级为 `full` 轨并重开 `scope`。

---

### 场景 6：依赖数据库 / Redis / 浏览器的全栈 E2E 验证（`ephemeral` 模式）

**真实背景**：某些生产 Bug 只在真实 Postgres 事务锁、Redis 过期策略或真实 HTTP/浏览器链路下复现，纯单测（`worktree` 默认模式）抓不到。

**第一步：在 `.fixctl.toml` 配置 `ephemeral` 容器生命周期**（如果仓库根目录已有 `docker-compose.test.yml`，`fixctl init` 会自动识别并生成！）
```toml
[verifier]
mode = "ephemeral"
timeout_seconds = 600
up = "docker compose -f docker-compose.test.yml -p fixctl-{run_id} up -d --wait"
health = "curl -sf http://127.0.0.1:{port}/healthz"
health_retries = 30
health_interval_seconds = 2.0
down = "docker compose -f docker-compose.test.yml -p fixctl-{run_id} down -v"
```
`fixctl` 会自动安全注入占位符 `{run_id}`、`{port}`、`{worktree}`、`{side}`、`{ticket}`，同时注入环境变量：`FIXCTL_RUN_ID`、`FIXCTL_PORT`、`FIXCTL_WORKTREE`、`FIXCTL_SIDE`、`FIXCTL_TICKET`、`FIXCTL_TICKET_DIR`、`FIXCTL_AC_LOG`。

**第二步：复现脚本按规范写入 `$FIXCTL_AC_LOG`（JSONL 格式）**
> 注意字段名必须是 **`ac`**、**`status`**（`pass` | `fail` | `skip`）、**`level`**（`unit` | `api` | `ui` | `job`）和可选的 **`detail`**：

```bash
#!/usr/bin/env bash
set -euo pipefail

# AC-1（defect）：优惠券大于小计时应返回 200 且 total >= 0
resp=$(curl -sS -w "\n%{http_code}" -X POST "http://127.0.0.1:${FIXCTL_PORT}/api/checkout" \
  -H 'Content-Type: application/json' -d '{"subtotal":1000,"coupon":1500}')
code=$(echo "$resp" | tail -n1)
body=$(echo "$resp" | sed '$d')

if [ "$code" = "200" ] && echo "$body" | grep -q '"total":0'; then
  echo '{"ac":"AC-1","status":"pass","level":"api","detail":"HTTP 200 total=0"}' >> "$FIXCTL_AC_LOG"
else
  echo "{\"ac\":\"AC-1\",\"status\":\"fail\",\"level\":\"api\",\"detail\":\"HTTP ${code} body=${body}\"}" >> "$FIXCTL_AC_LOG"
fi

# AC-2（guard）：正常优惠券计算不受影响
resp2=$(curl -sS -X POST "http://127.0.0.1:${FIXCTL_PORT}/api/checkout" \
  -H 'Content-Type: application/json' -d '{"subtotal":1000,"coupon":200}')
if echo "$resp2" | grep -q '"total":800'; then
  echo '{"ac":"AC-2","status":"pass","level":"api","detail":"normal checkout total=800"}' >> "$FIXCTL_AC_LOG"
else
  echo '{"ac":"AC-2","status":"fail","level":"api","detail":"normal checkout broken"}' >> "$FIXCTL_AC_LOG"
fi
```

**强隔离与防泄漏保障**：
- `fixctl verify` 分别对 `base` 与 `fix` 拉起完全隔离的容器命名空间 `fixctl-{run_id}` 和独立随机空闲端口 `{port}`。
- 无论 `up` 失败、探活超时还是测试脚本崩掉，`try / finally` **100% 保证执行 `down` 清理容器与匿名卷**，绝不在宿主机留下僵尸容器。

---

### 场景 7：遇到 `STOP` 与人类红线拍板（`waive` / `accept` / `decide`）

当 `fixctl` 遇到任何超出 AI 权限的红线时，**绝不胡编过关**，而是触发清晰的结构化 `STOP`，把拍板权交给人类：

#### 情况 A：独立盲审给出 `High` / `Critical` 发现，但你确认是已知业务取舍
AI 尝试自己 `defer` 或 `dispute` 高危发现时，门禁直接拦截。你在**自己的本地终端**执行：
```bash
fixctl waive GH-418 review \
  --finding R1-attack:F1 \
  --reason "Legacy webhook payload format kept for v1 clients until Q3 deprecation"
```
> **精准防滥用**：该豁免严格绑定当前 `head_sha` 与发现项 ID，后续如果提交了新 Commit，旧豁免不会自动延续；且 PR 正文的结论标签会诚实降级为 `Partly fixed` 并记录豁免审计日志。

完成后回对话继续：`/fixctl GH-418`。

#### 情况 B：存在无法在本地自动验证的项（`NV-xxxx`）或待确认开放点（`OP-xxxx`）
在 GitHub PR 或 Issue 评论区直接回复（**必须以 `/fixctl ` 开头，且必须是具备 `OWNER/MEMBER/COLLABORATOR` 权限的真实人类 GitHub User，Bot 与 `agent_accounts` 会被拒绝**）：
```text
/fixctl accept NV-a1b2: Stripe webhook signature verified manually in staging
```
复制该评论链接，在对话里恢复：
```text
/fixctl resume GH-418 https://github.com/org/repo/pull/419#issuecomment-987654321
```

#### 情况 C：某条 AC 因环境限制处于 `unproven` 或 `not_on_page`
在 GitHub 评论里明确拍板可达性（`yes` 或 `no`）：
```text
/fixctl decide AC-2 unproven no: External payment sandbox is unreachable in CI; covered by staging smoke
```
再用 `/fixctl resume GH-418 <comment-url>` 恢复即可。

> **安全防提示词注入**：评论解析器会自动忽略 Markdown 代码块（```` ``` ```` / `~~~`）和引用块（`>`），防止恶意 Issue 正文或引用文本伪造 `/fixctl` 指令！

---

### 场景 8：高频主干协作——自动防过期主干漂移（`base_drift` & `STALE_BASE`）

**真实背景**：主干每天合并几十个 PR。AI 花 8 分钟修完一个 Bug，期间同事刚好改了同一个文件的核心逻辑——如果没有漂移检测，发出的 PR 要么隐藏逻辑冲突，要么基于过期 `base` 证明了一套不再成立的假设。

**`fixctl` 内置两道主干漂移防线**：
1. **编码前自动对齐（`base_drift`）**：在首次提交修复 Commit 之前，`fixctl next` 自动检查 `origin/<default_branch>` 是否改动了 `diagnosis.json` / `scope.json` 引用行 **±10 行**以内的代码。一旦漂移且 worktree 干净，自动将 worktree 对齐到最新主干并重开 `repro / diagnose / scope`。
2. **发布前强制漂移门禁（`STALE_BASE`）**：`fixctl publish` 前自动运行漂移检测（由 `governance.drift_check = true` 控制；也可随时手动执行 `fixctl drift GH-418 --fetch`）。若主干改动了与本单重叠的文件（或落后超过 `drift_max_commits` 阈值），发布立即熔断为 **`STOP: stale_base`** 并列出冲突提交列表：
   - 正常做法：rebase/同步最新主干后重跑 `fixctl verify` 与 `fixctl publish`。
   - 确认无逻辑冲突的特殊情况：人工显式运行 `fixctl publish GH-418 --allow-drift` 放行。

---

### 场景 9：调查后证实“不是 Bug / 主干已修 / 设计如此”（`T0` 通道）

**真实背景**：排查 `#502` 后，复现阶段发现 `origin/main` 上周已经修过了，或者现象完全符合产品设计规范，根本不该改代码。

**在对话里直接说明**：
```text
"帮我用 fixctl 查一下 #502 是不是主干已经修过或属于设计如此；确认不用改码就走 T0 通道留证据回复 issue"
```
Skill 查明后会执行后置归类（支持以下 **5 种标准 `Verdict`**）：
```bash
fixctl classify GH-502 --t0 fixed_on_main
# 合法取值：by_design | config_or_data | fixed_on_main | duplicate | wontfix
```
- 对于 `by_design`、`config_or_data`、`fixed_on_main`，流程切换至 `intake → repro → review (conclusion) → publish`：**独立盲审 Reviewer 仍会审核“不改代码的证据是否站得住脚”**（防止 AI 偷懒敷衍），通过后自动向 GitHub Issue 回写带证据引用的说明评论，不创建多余 PR。
- 对于 `duplicate`、`wontfix`，直接走精简 `intake → publish` 通道回复并收口。

---

### 场景 10：纯离线 / 内网隔离 / 未建 Issue 的本地排查（`--offline`）

**真实背景**：你在高铁/飞机上、内网隔离环境，或者只想先在本地用完整防线修一个还没提 GitHub Issue 的 Bug。

1. 在 `.fixctl.toml` 将 `[tracker]` 和 `[forge]` 设为 `"local"`（或保持 `"github"` 但在 `intake` 传 `--offline`）：
   ```toml
   [tracker]
   provider = "local"

   [forge]
   provider = "local"
   ```
2. 在对话里直接触发：
   ```text
   # 自然语言：
   "别连 GitHub，离线用 fixctl 帮我修一个本地 bug：空数组求平均时会触发除零崩溃"

   # 或斜杠快捷写法：
   /fixctl BUG-101 --offline 修复空数组求平均时除零崩溃
   ```
3. 隔离 worktree、冻结 AC、Git 引用核验、双盲审、测试质量变异审计与 `base vs fix` 对照**全部照常运行**；最后 `publish` 会把脱敏后的 `pr_body.md`、`issue_comment.md` 和本地回执写入 `.fixctl/tickets/BUG-101/render/`，恢复联网后随时推送发 PR。

---

### 场景 11：提速降本——2-Hop 上下文包、Smart Delta Pack 与角色模型路由（`pack` & `[models]`）

**真实背景**：大模型盲审最浪费 Token 和时间的环节，是每个子 Agent 反复 `rg`/`grep` 找调用方、找状态读写点；而返工第 2 轮时如果又全量重审整个 Diff，更是白烧预算。

**`fixctl` 自动替你做好的 3 项确定性加速**：
1. **确定性 2-Hop 上下文导航包（`fixctl pack`）**：
   - 自动提取本单 Diff 改动的**函数名**与**共享状态键**（如 `state.x`、`store.x`、`self.x`），用 `rg` 生成 2-Hop 调用者与读写点地图 + 最近 8 条相关 Git 提交 + `test-quality.json` 摘要，写入 `context-pack-*.md`。
   - **盲审物理隔离**：给 `fixer` 的 `context-pack-fix.md` 包含匹配的历史领域 Checklist；给盲审 `reviewer` 的 `context-pack-R1.md` 开启 `--blind`，严格剔除 Fixer 解释与 Checklist 偏置。
2. **返工轮 Smart Delta Pack（`delta` / `expanded_delta`）**：
   - 返工第 2 轮起，自动传入上一轮的 `--prev-head`，生成增量导航包（仅聚焦 `prev_head..head`）。
   - 如果返工时**新增了生产文件或新的共享状态键**，自动升级为 `expanded_delta` 并展开新的 2-Hop 影响面，既省 Token 又绝不漏审副作用！
3. **角色分级模型路由（`[models]`）**：
   在 `.fixctl.toml` 中按角色定制模型与推理强度：
   ```toml
   [models]
   diagnoser = "fixctl-diagnoser model=inherit effort=high"
   fixer = "fixctl-fixer model=inherit effort=high"
   reviewer = "fixctl-reviewer model=inherit effort=high"
   delta_reviewer = "fixctl-reviewer model=inherit effort=medium"  # 增量复审自动切中档！
   harvester = "fixctl-harvester model=inherit effort=low"
   ```

---

### 场景 12：工程记忆复利与团队质量大盘（`harvest --promote-checklists` & `scorecard`）

修完 100 个 Bug 后，普通团队只留下 100 个关掉的 PR；使用 `fixctl` 的团队会沉淀出一套**越修越稳的自动化防呆知识库**与**客观质量度量大盘**。

```bash
# 1. 自动提炼本单高信号盲审发现，晋升为 <= 15 行的领域 Checklist（写入 .fixctl/checklists/<domain>.md）
fixctl harvest GH-418 --promote-checklists

# 生成示例（.fixctl/checklists/pricing.md）：
# <!-- globs: **/pricing.ts -->
# # Checklist: pricing
# - [src/billing/pricing.ts] Clamp coupon discount floor at 0 before tax calculation
# 下次任何工单改到 pricing.ts 时，fixctl pack 会自动把这份 Checklist 注入 Fixer 上下文！

# 2. 查看全团队历史工单的客观质量大盘（等级、诚实结论、门禁失败次数、返工次数、耗时）
fixctl scorecard --all
# 示例输出：
# GH-418      tier=T2  label=Fixed                     fails=1  rework=1  sec=412
# GH-425      tier=T1  label=Fixed                     fails=0  rework=0  sec=168
# GH-430      tier=T3  label=Partly fixed              fails=2  rework=1  sec=690

# 3. 聚合跨工单沉淀的 facts / shapes（同类缺陷模式）/ gaps（文档与测试缺口）
fixctl harvest --all
```

> 单单 `scorecard.json` 还自动记录：`first_round_pass`（是否一轮盲审即过）、`l0_elimination_triggered`、`drift_detected`、`seals_files_count`、`test_quality`（变异杀伤数与逃逸数），让你用客观工程指标而非体感评估 AI 修 Bug 的真实 ROI。

---

## 五、看懂可审计交付物：诚实结论标签 & 工单目录解剖

### 5.1 全部诚实结论标签（纯代码计算，Agent 无法手改）

#### 代码修复工单（`T1`–`T3`）的 5 种结论标签

| 标签 | 精确计算条件 | 人类 Review 推荐动作 |
| --- | --- | --- |
| **`Fixed`** | 全部 active defect AC 实测 `base=fail → fix=pass`，全部 guard AC `pass → pass`，关联测试通过，盲审结案，CI 通过（或本地跳过），无未结豁免 | 快速审阅 Diff 后直接合并 |
| **`Fixed under injected condition`** | 同 `Fixed`，但至少一条 defect AC 依赖故障注入（`injected`）复现 | 确认注入假设在生产成立并回复 `/fixctl accept AC-X injected: ...` 后合并 |
| **`Unit verified (UI/API not exercised)`** | defect AC 声明为 `ui`/`api` 级别，但实际仅在 `unit` 级别完成实测 | 视风险在 Staging 补一次冒烟验证后合并 |
| **`Partly fixed`** | 核心证明已完成，但存在 `waive` 豁免、`unproven` AC、Guard 未全绿或 CI 仍为 `pending` | 逐条核对 `Not Verified / Open Points` 与 CI 状态后再决定是否合并 |
| **`Not proven`** | 未完成同脚本 `base vs fix` 实测，或 defect AC 未从 `fail` 转为 `pass` | **严禁合并！** 查看 `verify.json` 补齐证明 |

#### 非代码结论工单（`T0`）的 5 种结论标签

| `--t0` 取值 | 自动渲染的结论标签 |
| --- | --- |
| `by_design` | `Not a defect: works as designed` |
| `config_or_data` | `Not a code defect: configuration or data` |
| `fixed_on_main` | `Already fixed on main` |
| `duplicate` | `Duplicate of an existing issue` |
| `wontfix` | `Won't fix` |

### 5.2 工单审计目录全解剖（`.fixctl/tickets/<TICKET>/`）

| 文件 | 写入方 | 审计价值 |
| --- | --- | --- |
| `state.json` | **仅 `fixctl` 引擎** | 唯一真相源：锁定 `base_sha`/`head_sha`、门禁流水、AC 冻结哈希、Agent Seals、修订轨与人类签字记录（Hook 严禁 Agent 直接写） |
| `preflight.json` | `intake` | Issue 原文、锁定主干、worktree 路径与包清单 |
| `ac.json` + `repro/` | `reproducer` | 验收条件与复现脚本，`repro` 过门禁后 SHA-256 冻结 |
| `facts.md` | `reproducer` / `diagnoser` | 精简操作事实备忘（建议 60 行或 6 KB，超出后提供索引并保留原文），杜绝上下文膨胀 |
| `diagnosis.json` | `diagnoser` | 经 `git show` 核验的 `file:line@sha` 根因证据 + 可选 L0 `premise_check` |
| `scan.json` + `scope.json` | `scanner` | 同类缺陷全仓扫描结果与最小修改计划 |
| `context-pack-*.md/.json` | `fixctl pack` | 确定性 2-Hop 调用者/状态导航包与 Smart Delta 增量包 |
| `risk.json` + `related.json` | `fixctl` | 客观 Diff 风险升档记录与关联测试基线对照结果 |
| `test-quality.json` | `fixctl verify-tests` | `base` 快速失败/死锁/永真审计 + JS 泄漏检查 + Hunk 级变异测试报告 |
| `review-*.json` | 独立盲审 `reviewer` | `plan` / `attack` / `tests` / `combined` / `conclusion` / `recheck` 盲审发现（带 SHA-256 印章） |
| `dispositions-<r>.json` | 主控 `main` | 第 `<r>` 轮每条盲审发现的逐条处置记录（`fix` / `defer` / `dispute`） |
| `verify.json` | `fixctl verify` | 同脚本 `base (RED)` vs `fix (GREEN)` 实测对照全记录 |
| `drift.json` + `ci.json` | `fixctl drift` / `publish` | 主干漂移检测快照与 Forge CI 检查状态 |
| `harvest.json` + `scorecard.json` | `harvest` / `scorecard` | 复利沉淀候选（`fact`/`shape`/`gap`）与客观耗时/返工/变异遥测 |
| `render/pr_body.md` 等 | `fixctl render` | 通过零误报脱敏扫描的确定性 PR 正文与 Issue 评论 |

---

## 六、`.fixctl.toml` 配置宝典（三档治理 + 行业红线定制）

### 6.1 三档治理严格度对比

| 档位 | 配置 | 计划盲审 | 代码审查 | Agent Seals（密码学印章） | 适用场景 |
| --- | --- | --- | --- | --- | --- |
| **轻量档** | `profile = "lean"` | `T1` 跳过；`T2+` 开启 | `T1` 单次合并审（`combined`）；`T2+` 拆分为 `attack` + `tests` | 仅当 `agent_seals = true` 且 `FIXCTL_AGENT_SEALS=1` 时生效 | 个人项目、内部小工具、首周试点 |
| **标准档（默认）** | `profile = "standard"` | `T1`–`T3` 全部开启 | 并行双盲审（`attack` + `tests`） | 装配 Hook 后默认启用（`FIXCTL_AGENT_SEALS=1`） | 绝大多数线上业务服务与开源核心库 |
| **严格档** | `profile = "strict"` | `T1`–`T3` 全部开启 | 并行双盲审（`attack` + `tests`） | **代码层强制锁定**（即使设置 `FIXCTL_AGENT_SEALS=0` 也无法关闭！） | 金融、支付、计费、鉴权、医疗等高合规核心系统 |

### 6.2 完整带注释 `.fixctl.toml` 参考模板

```toml
version = 1

[project]
name = "acme-core"
default_branch = "main"
ticket_dir = ".fixctl/tickets"
worktree_dir = ".fixctl/worktrees"
checklists_dir = ".fixctl/checklists"
# 可选：每次新建独立 worktree 或 base 对照 worktree 时自动执行的依赖初始化命令
worktree_setup_cmd = ""

[tracker]
provider = "github"          # github | local | linear
repo = "org/acme-core"

[forge]
provider = "github"          # github | local
repo = "org/acme-core"
draft_pr = true              # 强烈建议保持 true，由人类审核后转 Ready 并 Merge

[channel]
provider = "github-comments"
human_command_prefix = "/fixctl"
agent_accounts = ["acme-bot-user"]  # 额外拉黑的 Agent 账号（[bot] 与 -bot 默认自动拒绝）
allowed_associations = ["OWNER", "MEMBER", "COLLABORATOR"]

[governance]
profile = "standard"         # lean | standard | strict
agent_seals = true
max_gate_failures = 3
max_review_rounds = 5
max_plan_rechecks = 5
max_fix_attempts = 2
size_review_files = 2        # 超过此生产文件数自动升档 T2
size_review_lines = 50       # 超过此生产增删行数自动升档 T2
facts_max_lines = 60
facts_max_bytes = 6000
related_tests_max = 60
drift_check = true           # publish 前自动检测主干漂移（STALE_BASE）
drift_max_commits = 0        # >0 时落后主干超过 N 个提交即触发漂移拦截
parallel_reviews = true      # 并发派发 attack + tests 双盲审
verify_tests_timeout_seconds = 15
verify_tests_mutation = true

# 自定义行业风险词典：命中即自动升档 T2！
[governance.extra_risk_patterns]
pii_compliance = "\\b(ssn|passport|id_card|encrypt_pii|gdpr_erase)\\b"
ledger_settlement = "\\b(settle|reconcile|payout|clearing_batch)\\b"

[models]
main = "main model=inherit effort=medium"
reproducer = "fixctl-reproducer model=inherit effort=medium"
diagnoser = "fixctl-diagnoser model=inherit effort=high"
scanner = "fixctl-scanner model=inherit effort=medium"
fixer = "fixctl-fixer model=inherit effort=high"
reviewer = "fixctl-reviewer model=inherit effort=high"
delta_reviewer = "fixctl-reviewer model=inherit effort=medium"
harvester = "fixctl-harvester model=inherit effort=low"

[privacy]
secret_env_files = [".env", ".env.local"]
# 自定义公司内部凭证格式：命中即以退出码 3 阻断 render/publish！
[privacy.extra_patterns]
internal_corp_token = "\\bacme_live_[A-Za-z0-9]{24,}\\b"

[verifier]
mode = "worktree"            # worktree | ephemeral
timeout_seconds = 600
# 以下仅在 mode = "ephemeral" 时需要：
# up = "docker compose -f docker-compose.test.yml -p fixctl-{run_id} up -d --wait"
# health = "curl -sf http://127.0.0.1:{port}/healthz"
# health_retries = 30
# health_interval_seconds = 2.0
# down = "docker compose -f docker-compose.test.yml -p fixctl-{run_id} down -v"

[[packages]]
name = "root"
path = "."
preset = "python"            # typescript | python | go | java | custom
test_cmd = "uv run pytest -q --junitxml={junit}"
related_cmd = "uv run pytest -q --junitxml={junit} {files}"
```

---

## 七、两张随手查速查卡（GitHub 评论指令 & CLI 命令全览）

### 速查卡 A：GitHub PR / Issue 人类红线评论指令

以下指令写在 GitHub PR 或 Issue 的独立正文行中（**不要包在代码块或引用块内**），随后在对话中运行 `/fixctl resume <TICKET> <comment-url>` 拉取生效：

```text
# 1. 接受某项未验证项（NV-xxxx）、开放点（OP-xxxx）、故障注入条件或架构方案选择：
/fixctl accept NV-a1b2: Staging 实测确认 webhook 验签通过
/fixctl accept architecture: option_b — 统一迁移到现有 Money.clamp()

# 2. 拍板某条 AC 的可达性（unproven 或 not_on_page，选 yes 或 no）：
/fixctl decide AC-2 unproven no: 外部支付沙箱无法在 CI 访问，已由预发回归覆盖

# 3. 发起增量返工（可选轨道 lite|unit|proof|full，可选 --no-proof / --no-ai-review）：
/fixctl revise unit: 抽取 clampDiscount 工具函数并补空列表单测
/fixctl revise proof: 修复负数税率计算逻辑

# 4. 强制从指定步骤级联重做（repro|diagnose|scope|fix|review|verify|publish）：
/fixctl redo repro
```

### 速查卡 B：`fixctl` CLI 子命令全景（按职责分类）

| 分类 | 命令 | 作用 |
| --- | --- | --- |
| **初始化与体检** | `fixctl init` / `fixctl setup <claude\|codex\|antigravity>` / `fixctl doctor` | 自动探测生成配置、安装 Skill/角色/Hook、检查就绪状态 |
| **主流程控制面** *(通常由 Skill 自动调)* | `intake` · `classify` · `next` · `done` · `status` · `stop` · `resume` · `revise` | 状态机流转、门禁校验、T0 归类、四轨返工与恢复 |
| **确定性验证与审计** | `verify` · `verify-tests` · `risk` · `related` · `scan` · `drift` · `pack` | 同脚本对照、测试质量变异审计、风险升档、关联回归、同类扫描、漂移检查、2-Hop 导航包 |
| **渲染与发布** | `render` · `publish [--dry-run] [--allow-drift]` | 脱敏扫描 + 确定性渲染 + 创建/更新 Draft PR 与 Issue 评论 |
| **人类独占红线命令** *(Agent Hook 拦截)* | `waive` · `accept` · `decide` | 豁免盲审发现、接受未验项/架构选择、拍板 AC 可达性 |
| **复盘与指标** | `harvest [--all] [--promote-checklists]` · `scorecard [--all]` | 沉淀领域 Checklist 与汇总客观质量大盘 |

---

## 八、生产排错与故障应对手册（FAQ Runbook）

| 报错 / 现象 | 真正原因 | 正确处理动作 |
| --- | --- | --- |
| **`GATE FAIL: cannot pass <step> out of order`** | 试图跳步（如尚未通过 `review` 就执行 `publish`）。 | 运行 `fixctl next <TICKET>`，按控制面指示补齐前置步骤即可。 |
| **`missing fixer seal` 或 `modified after the reviewer finished`** | 主控自己直接 `git commit` 或改动了 `review-*.json`，未通过隔离 Subagent + `SubagentStop` 落盘印章。 | 确认已执行 `fixctl setup <runtime>` 安装了子 Agent 与 Hook，重新派发对应角色执行。 |
| **`ac.json changed after repro freeze`** | `repro` 过门禁冻结 AC 后，有人修改了 `ac.json` 或 `repro/` 下的脚本。 | 若验收标准确需调整，走正规途径：`fixctl resume <TICKET> --redo repro` 重新复现并重新冻结。 |
| **`STOP: architecture_choice`** | `diagnoser` 发现仓库已有可替代实现，触发了 L0 架构级消除评估。 | 对比 Option A（局部修补）与 Option B（架构消除），在本地终端运行 `fixctl accept <T> architecture --reason "option_a|option_b: ..."` 后 `/fixctl resume <T>`。 |
| **`STOP: stale_base`** | `publish` 前发现 `origin/<default_branch>` 修改了与本单重叠的文件。 | 在 worktree 中 rebase/同步最新主干后重跑 `verify` 和 `publish`；确认无逻辑冲突时可显式 `fixctl publish <T> --allow-drift`。 |
| **`VERIFY-TESTS: TAUTOLOGY_ON_BASE` 或 `SURVIVED_MUTANT`** | 新增测试在未修复的 `base` 上也通过（水测试），或反向撤回某个生产 Hunk 后测试仍全绿。 | 补强断言使其在 `base` 上稳定失败、并覆盖每一个生产改动 Hunk，再重跑 `fixctl verify-tests <T>`。 |
| **`PRIVACY BLOCKED`（退出码 `3`）** | 待发布的 PR 正文或评论命中了本地 `.env` 真实密钥值或已知 Token / 私钥 / URL 凭证正则。 | 清理 `summary.json` / 复现输出中的敏感字符后再 `fixctl render`（`fixctl` 永不放行含密钥的文本）。 |
| **`PERMISSION DENIED: Comment author ...`** | GitHub 评论作者是 Bot、在 `agent_accounts` 中，或仓库权限不在 `allowed_associations`（默认 `OWNER/MEMBER/COLLABORATOR`）内。 | 由具备权限的真实人类维护者账号重新回复 `/fixctl ...` 评论。 |
| **Hook 拦截 `git add .` / `git push --force` / `--no-verify` / `gh pr merge` / `fixctl waive`** | `PreToolUse` 安全护栏正常工作——阻断危险 Git 操作与越权代签。 | 按文件名显式 `git add <file>`；涉及豁免（`waive`）或合并 PR，请由人类开发者自己在本地终端或 GitHub 网页完成。 |
| **`STOP: gate_stuck` 或 `STOP: second_fix_failed`** | 单步门禁连续失败达到 `max_gate_failures`（默认 3），或评审返工超过 `max_fix_attempts`（默认 2）。 | 查看 `state.json` 中最后几次失败原因，补充人类指导或决定拆单后，用 `fixctl resume <TICKET> --redo <step>` 恢复。 |
