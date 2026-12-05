# `fixctl` 用户手册（实战场景指南）

> **「2 分钟上手」让你跑通第一单；本手册通过 8 个真实生产场景，讲清楚怎么在日常研发中把 `fixctl` 用到极致。**

---

## 一、先建立正确的心智模型（3 条原则）

1. **终端只做 1 次装配**：在一个仓库里跑一次 `fixctl init` + `fixctl setup <runtime>` + `fixctl doctor` 即可，以后不用反复配置。
2. **日常修 Bug 用 `/fixctl` 唤起 Skill，不手敲流程 CLI**：在 Claude Code / Codex / Antigravity 对话里输入 `/fixctl <issue>`（或自然语言），由 Skill 自动调度隔离 Subagent 并在后台组合调用 `intake / next / verify / risk / related / scan / done / render / publish`。
3. **只有遇到红线拍板（`STOP`）才需要人类介入**：涉及“接受未验证项、拍板可达性、豁免 High/Critical 审查发现、触发增量返工”时，人类通过 GitHub PR 评论（`/fixctl accept|decide|revise|redo`）或在自己终端执行 `fixctl waive` 来授权——Hook 会阻止 Agent 越权替代人类。

```text
你（对话输入 /fixctl #418）
  └─► /fixctl Skill（编排主控 + 6 个隔离角色）
        └─► fixctl CLI（确定性状态机、冻结 AC、盲审印章、脱敏渲染）
              └─► Draft PR + 诚实结论标签 + 可审计证据表
```

---

## 二、两种日常唤起方式：自然语言（零记忆）& `/` 斜杠快捷指令

你**完全不需要背任何 CLI 命令或参数**。只要仓库做过一次 `fixctl init` + `fixctl setup`，在 Claude Code / Codex / Antigravity 中有两种等价用法：

### 1. 自然语言直接说（最推荐，像跟资深工程师对话）

| 你想做的事 | 直接在对话里这样说（中英文均可） | Skill 背后自动组合执行什么 |
| --- | --- | --- |
| **修一个 GitHub Bug** | *“帮我用 fixctl 修这个 issue：https://github.com/org/repo/issues/418”*<br>*“按 fixctl 流程修一下 #418，走完盲审和验证发 Draft PR”* | `intake` → `next` → 6 角色隔离执行 → `verify` → `publish` |
| **处理 PR Review / QA 打回** | *“PR #419 同事 review 说要处理空列表和负数税率，帮我增量修一下，不用重跑全套”* | `revise --source review`（客观定轨 + 复用 `base` 证据）→ `next` → `publish` |
| **查看进度与卡点** | *“GH-418 现在跑到哪一步了？盲审过了吗？有没有等我拍板的？”* | `status GH-418` + 读取 `state.json` / `review-*.json` 汇总汇报 |
| **人类评论授权后恢复** | *“我已经在 PR 评论里回复同意 NV-0001 了（贴评论链接），继续把 GH-422 跑完”* | `resume GH-422 --reply <url>` → `next` → `publish` |
| **确认是不是真 Bug（T0）** | *“先帮我查下 #502 是不是主干已经修过或设计如此，不用改代码就给 issue 留证据回复”* | `intake` → `repro/diagnose` → `classify --t0` → 盲审结论 → 回复 Issue |
| **纯离线本地排查** | *“先别连 GitHub，离线用 fixctl 帮我修个本地 bug：空数组求平均会除零崩溃”* | `intake BUG-xxx --offline` → 完整隔离修复验证 → 本地生成 `pr_body.md` |
| **复盘与质量度量** | *“帮我汇总一下最近 fixctl 修过的所有 bug 的耗时、返工次数和常见缺陷模式”* | `scorecard --all` + `harvest --all` 生成复盘总结 |

### 2. 三大宿主装配路径 & `/` 斜杠快捷指令

| 宿主 | 安装命令（项目级 / 全局级） | 安装的 `/` 斜杠入口 | 斜杠快捷写法 / 自然语言 |
| --- | --- | --- | --- |
| **Claude Code** | `fixctl setup claude`<br>（全局加 `--scope user`） | `.claude/skills/fixctl/`<br>`.claude/commands/fixctl.md`<br>`.claude/agents/fixctl-*.md` | `/fixctl https://github.com/org/repo/issues/418`<br>或直接说：*“用 fixctl 修 #418”* |
| **Codex** | `fixctl setup codex`<br>（全局加 `--scope user`） | `.codex/skills/fixctl/`<br>`.codex/prompts/fixctl.md` | `/prompts:fixctl #418` / `$fixctl`<br>或直接说：*“用 fixctl 修 #418”* |
| **Antigravity (AGY)** | `fixctl setup antigravity`<br>（全局加 `--scope user`） | `.agents/skills/fixctl/`<br>`.agents/workflows/fixctl.md`（全局在 `~/.gemini/antigravity/global_workflows/`） | `/fixctl https://github.com/org/repo/issues/418`<br>或直接说：*“用 fixctl 修 #418”* |

> **选 `--scope project` 还是 `--scope user`？**
> - **团队协作推荐 `--scope project`**（默认）：把 `.fixctl.toml` 和宿主 Skill/Hook 提交进仓库，团队成员拉代码即共享同一套防线。
> - **个人跨多仓试用推荐 `--scope user`**：一次安装，在任何已 `fixctl init` 的仓库中都能直接用 `/fixctl`。

---

## 三、8 大真实生产场景实战

### 场景 1：标准 GitHub Issue 端到端修复（最常见）

**背景**：生产监控报 `Checkout` 订单金额在优惠券超过小计时出现负数，有人提了 GitHub Issue `#418`。

**你只需在对话里输入**：
```text
/fixctl https://github.com/org/repo/issues/418
```
（也可以直接自然语言说：*“用 fixctl 修一下这个生产 bug：#418”*）

**后台自动发生的完整闭环（无需人工干预）**：
1. **接单隔离（`intake`）**：Skill 调用 `fixctl intake`，锁定 `origin/main` 为 `base_sha`，在 `.fixctl/worktrees/GH-418` 创建独立工作树（绝不碰你的当前工作目录与未提交改动），并自动通过 `intake` 门禁。
2. **复现并冻结标准（`repro`）**：启动独立 `reproducer` 角色，编写 `ac.json`（含 `AC-1` 缺陷断言 + `AC-2` 正常下单防回归 Guard 断言）与复现脚本，在 `base` 上实测 `AC-1 = FAIL (RED)`、`AC-2 = PASS (GREEN)`；门禁通过瞬间计算 SHA-256 冻结 `ac.json` 及 `repro/` 下全部脚本。
3. **证据驱动根因定位（`diagnose`）**：启动 `diagnoser` 角色，输出带真实 Git 行号引用的 `diagnosis.json`（如 `src/billing/pricing.ts:42@a1b2c3d`），控制面用 `git show` 核验引用行真实存在。
4. **同类缺陷扫描与方案盲审（`scope`）**：启动 `scanner` 用 `fixctl scan` 扫描全仓相似扣减公式，起草 `scope.json`；在 `standard/strict` 下自动派发盲审 `reviewer` 评审方案，且签封审查印章。
5. **最小化修复与关联回归（`fix`）**：启动 `fixer` 在独立 worktree 提交补丁和单测，自动运行 `fixctl risk`（命中 `billing/pricing` 自动升档至 `T2`）和 `fixctl related`（三环发现相关测试，若有失败会自动在 `base` 重跑以剔除历史坏测试噪音），`SubagentStop` Hook 自动签封 Fixer Commit 印章。
6. **独立双盲审（`review`）**：并行启动 `attack`（攻击性边界/安全审查）和 `tests`（测试有效性审查）盲审 Reviewer——它们**不读 Fixer 的解释文案**，只看 Diff 与冻结 AC。若有 High/Critical 发现，自动打回 `fixer` 修复；全部处置完毕才放行。
7. **同脚本 Base vs Fix 验证（`verify`）**：Skill 调用 `fixctl verify GH-418`，用**同一份冻结脚本**对照运行 `base`（RED）和 `fix`（GREEN），确认 `AC-1: fail -> pass`、`AC-2: pass -> pass`，自动通过 `verify` 门禁。
8. **脱敏渲染与发布 Draft PR（`publish`）**：`fixctl render` 扫描所有 `.env` 密钥与凭证正则（零误报），确定性计算结论标签 `Fixed`，`fixctl publish` 推送分支、创建 Draft PR、回写 Issue 证据评论并自动收口。

**你最终看到的汇报**：
- Draft PR 链接 + 诚实结论标签 **`Fixed`**
- 冻结 AC 对照表（`base RED -> fix GREEN`）、盲审摘要、CI 状态与 `scorecard.json` 耗时/返工指标
- 一切符合预期后，由**你亲自在 GitHub 点击 Merge**（Hook 严禁 Agent 合并 PR）。

---

### 场景 2：PR Review / CI / QA 打回 → 四轨增量返工（`revise`）

**背景**：PR 发出去之后，同事 Review 留言说 *"请顺手补一个空购物车边界测试"*，或者 *"把折扣校验抽成一个 helper 函数，并处理负数税率"*。如果重跑整套 intake/repro/diagnose 太浪费时间！

**做法 A（直接自然语言或 `/fixctl revise`）**：
```text
# 自然语言直接说：
"PR #419 同事 review 说要处理负数税率边界并补单测，用 fixctl 增量修一下，复用之前的 base 证据"

# 或斜杠快捷写法：
/fixctl revise GH-418 Handle negative tax rate edge case
```

**做法 B（同事直接在 GitHub PR 下面评论指令，你用自然语言或 `/fixctl resume` 拉取执行）**：
- 同事在 PR 评论写：
  ```text
  /fixctl revise unit: Extract clampDiscount helper without changing behavior
  ```
- 你在对话里直接说：
  ```text
  # 自然语言：
  "同事在 PR 评论发了 revise 指令，帮我按这条评论继续处理 GH-418：https://github.com/org/repo/pull/419#issuecomment-123456789"

  # 或斜杠快捷写法：
  /fixctl resume GH-418 https://github.com/org/repo/pull/419#issuecomment-123456789
  ```

**控制面如何防止“借小改夹带私货”？（四轨客观定级）**：

| 轨道 | 适用变更 | 自动执行什么 | 能否绕过？ |
| --- | --- | --- | --- |
| **`lite`** | 纯测试文件改动（0 生产代码变动） | `fix → publish`（继承基线 `Fixed` 结论与已验证 `base` 证据） | 一旦改了生产代码自动升轨 |
| **`unit`** | 仅改原受影响包内的非敏感重构 | `fix → review → publish`（跑关联单测 + 盲审） | 触碰 `auth/billing/lock/sql` 等敏感模式自动升至 `proof` |
| **`proof`** | 改了业务逻辑或敏感域（默认） | `fix → review → verify → publish`（**自动复用已验证的 `base` 证明**，只重跑 `fix` 侧） | 仅人类显式 `--no-proof` 可降级 |
| **`full`** | **Hard Floor**：新增 DB Migration、触碰 Monorepo 新包、或破坏了 Guard AC | 强制重开 `scope → fix → review → verify → publish` | **Hard Floor 不可绕过** |

---

### 场景 3：多包 Monorepo 与多语言混合仓库

**背景**：仓库同时包含 TypeScript 前端（`apps/web`）、Go API（`services/api`）和 Python 计费任务（`services/worker`）。

**第一步：自动探测生成 `.fixctl.toml`**
在仓库根目录跑 `fixctl init`，`fixctl` 会自动识别 `pnpm-workspace.yaml` / `package.json workspaces` / `go.work` / `apps/*` / `services/*` 并为每个子包生成配置：

```toml
version = 1

[project]
name = "acme-monorepo"
default_branch = "main"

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

**运行时的跨包优势**：
- 补丁只改了 `services/api` 时，`fixctl related` 只会在 `services/api` 内精确把文件路径转成包内相对路径并跑 Go 关联测试，不会拖慢其他子包。
- 补丁如果同时改了 `apps/web` 和 `services/api`，`fixctl risk` 会自动识别为跨包变更，把验证等级自动升档至 `T2`，并在后续 `revise` 触碰新包（如 `services/worker`）时触发 Hard Floor 重开 `scope`。

---

### 场景 4：依赖数据库 / Redis / 浏览器的全栈 E2E 验证（`ephemeral` 模式）

**背景**：有些生产 Bug 只在真实 Postgres 事务锁、Redis 缓存或浏览器渲染下复现，纯单测（`worktree` 默认模式）覆盖不到。

**第一步：在 `.fixctl.toml` 开启 `ephemeral` 生命周期钩子**
```toml
[verifier]
mode = "ephemeral"
timeout_seconds = 600
up = "docker compose -f docker-compose.test.yml -p fixctl-{run_id} up -d --wait"
health = "curl -sf http://127.0.0.1:{port}/healthz"
down = "docker compose -f docker-compose.test.yml -p fixctl-{run_id} down -v"
```
> `{run_id}`、`{port}`、`{worktree}`、`{side}`、`{ticket}` 均由 `fixctl` 自动安全注入（同时注入 `FIXCTL_RUN_ID`、`FIXCTL_PORT`、`FIXCTL_WORKTREE`、`FIXCTL_SIDE`、`FIXCTL_AC_LOG` 环境变量）。

**第二步：复现脚本输出结构化 `ac.jsonl`（由 `reproducer` 编写，冻结后不可改）**
```bash
#!/usr/bin/env bash
set -euo pipefail
# 例：调用刚拉起的隔离服务，把每条 AC 结果以 JSONL 写入 $FIXCTL_AC_LOG
status=$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:${FIXCTL_PORT}/api/checkout" -d '{"coupon":999}')
if [ "$status" = "200" ]; then
  echo '{"id":"AC-1","status":"pass","evidence":"HTTP 200 and non-negative total"}' >> "$FIXCTL_AC_LOG"
else
  echo "{\"id\":\"AC-1\",\"status\":\"fail\",\"evidence\":\"HTTP ${status}\"}" >> "$FIXCTL_AC_LOG"
  exit 1
fi
```

**强安全保障**：
- `fixctl verify` 分别对 `base`（临时 detached worktree）与 `fix` 拉起完全隔离的容器命名空间 `fixctl-{run_id}`。
- 无论 `up` 失败、健康检查超时、还是测试脚本中途异常退出，`try / finally` **100% 保证执行 `down` 清理容器与数据卷**，绝不残留僵尸容器污染宿主机。

---

### 场景 5：遇到 `STOP` 与人类红线拍板（`waive` / `accept` / `decide`）

`fixctl` 绝不会让 Agent 在卡壳时“胡编乱造强行过关”，而是会触发明确的 `STOP`，把决策权交回给人类。常见 3 种情况：

#### 情况 A：独立盲审给出 High/Critical 发现，但你确认这是已知业务取舍
Agent 试图自己 defer 时会被门禁拦下并 `STOP`。你在**自己的本地终端**执行：
```bash
fixctl waive GH-418 review \
  --finding R1-attack:F1 \
  --reason "Legacy webhook payload format kept for v1 clients until Q3 deprecation"
```
> 该豁免严格绑定当前 `head_sha` 和具体 finding ID（`R1-attack:F1`），如果后续又提交了新代码，旧豁免不会自动延续。

然后回到对话输入：
```text
/fixctl GH-418
```
Skill 会继续从当前步骤无缝跑完。

#### 情况 B：某条非功能项或环境限制无法在本地验证（`NV-xxxx` / `OP-xxxx`）
在 GitHub PR/Issue 评论里直接回复（必须以 `/fixctl ` 开头，且必须是真实人类账号，非 Bot）：
```text
/fixctl accept NV-0001: Stripe webhook signature verified manually in staging
```
复制该评论链接，在对话中恢复：
```text
/fixctl resume GH-418 https://github.com/org/repo/issues/418#issuecomment-987654321
```

#### 情况 C：某条 AC 因环境限制处于 `unproven` 或 `not_on_page`
在 GitHub 评论里明确拍板可达性（`yes` 或 `no`）：
```text
/fixctl decide AC-2 unproven yes: Confirmed reachable in staging via replay script
```
再用 `/fixctl resume GH-418 <comment-url>` 恢复即可。

---

### 场景 6：调查后发现“不是 Bug / 主干已修 / 设计如此”（`T0` 快速通道）

**背景**：开始排查 `#502` 后，复现阶段发现 `origin/main` 上周已经修过了，或者现象完全符合产品规范，不应该强行改代码。

**做法（自然语言即可触发 T0 研判）**：
- 在对话里直接说：
  ```text
  "帮我用 fixctl 查一下 #502 是不是主干已经修过或者属于设计如此；如果确认不需要改代码，就走 T0 流程把证据写清楚并回复 issue"
  ```
- Skill 在复现查明后会自动执行后置归类（也可手动触发）：
  ```bash
  fixctl classify GH-502 --t0 fixed_on_main
  # 可选结论：by_design | fixed_on_main | cannot_reproduce | duplicate | invalid
  ```
- 之后流程自动切换至 **T0 通道**（`intake → repro → diagnose → review → publish`）：
  - 跳过 `scope / fix / verify`
  - 由独立 Reviewer 盲审“不改码的证据是否充分”（防止 Agent 偷懒乱标 `cannot_reproduce`）
  - 通过后自动向 GitHub Issue 回写带证据引用的说明评论并收口，不创建多余 PR。

---

### 场景 7：纯离线模式 / 无 GitHub 权限 / 私有本地 Bug（`--offline`）

**背景**：你在飞机上、内网隔离机，或者想先在本地跑通一个还没建 GitHub Issue 的 Bug。

1. 在 `.fixctl.toml` 将 `[tracker]` / `[forge]` 设为 `"local"`（或保留 `"github"` 但传入 `--offline`）：
   ```toml
   [tracker]
   provider = "local"

   [forge]
   provider = "local"
   ```
2. 在对话里直接用自然语言或斜杠唤起：
   ```text
   # 自然语言：
   "先别连 GitHub，离线用 fixctl 帮我修一个本地 bug：空数组求平均时会触发除零崩溃"

   # 或斜杠快捷写法：
   /fixctl BUG-101 --offline  修复空数组求平均时除零崩溃
   ```
3. Skill 依然会完整执行隔离 worktree、冻结 AC、根因定位、盲审与 `base vs fix` 对比；最后 `publish` 会将渲染好的 `pr_body.md`、`issue_comment.md` 和本地 receipt 写入 `.fixctl/tickets/BUG-101/`，你可以直接复制或上线后再推 PR。

---

### 场景 8：团队复盘、知识复利与质量度量（`harvest` & `scorecard`）

每单完成后，Skill 会自动执行收割与遥测记录，团队每周可以直接用自然语言让 AI 复盘，或在终端运行命令：

```text
# 在对话里直接说：
"帮我用 fixctl 汇总最近修过的所有 bug 的耗时、返工次数、门禁失败热点，以及复利沉淀出的高频缺陷模式"
```

```bash
# 1. 查看所有已处理工单的客观质量大盘（耗时、等级、诚实结论、门禁失败次数、返工次数）
fixctl scorecard --all

# 示例输出：
# GH-418      tier=T2  label=Fixed                     fails=1  rework=1  sec=412
# GH-425      tier=T1  label=Fixed                     fails=0  rework=0  sec=168
# GH-430      tier=T3  label=Partly fixed              fails=2  rework=1  sec=690

# 2. 聚合跨工单沉淀的 facts / shapes（同类缺陷模式）/ gaps（文档与测试缺口）
fixctl harvest --all
```

把高频出现的 `shapes` 补进 `.fixctl.toml` 的自定义风险规则，把 `gaps` 补进仓库的 `AGENTS.md` / `CLAUDE.md`，越修越稳、形成工程复利。

---

## 四、看懂交付物：诚实结论标签 & 工单目录

### 1. 4 种诚实结论标签（严格由门禁记录计算，Agent 无法手改）

| 标签 | 含义 | 推荐动作 |
| --- | --- | --- |
| **`Fixed`** | 全部冻结 defect AC 实测 `base=fail → fix=pass`，Guard AC 全绿，盲审与关联回归通过，CI 通过 | 可直接 Review 后合并 |
| **`Partly fixed`** | 核心修复验证通过，但存在人类已 `accept` 的 `NV/OP` 项、或 CI 尚未就绪（`pending`） | 确认备注限制与 CI 变绿后合并 |
| **`Unit verified`** | 仅通过了关联单测（例如人类显式 `--no-proof` 的轻量修订） | 按需补做手工/Staging 冒烟后合并 |
| **`Not proven`** | 未完成 `base vs fix` 完整对比证明或存在未满足项 | **勿直接合并**，查看 `verify.json` 补齐验证 |

### 2. 工单目录解剖（`.fixctl/tickets/<TICKET>/`）

| 文件 | 谁写 | 作用 |
| --- | --- | --- |
| `state.json` | 仅 `fixctl` 引擎 | 唯一真相源：当前步序、锁定的 `base_sha`/`head_sha`、门禁历史、印章、修订轨（Hook 禁止 Agent 直接改） |
| `preflight.json` | `intake` | Issue 原文、锁定分支与包清单 |
| `ac.json` + `repro/` | `reproducer` | 验收条件与复现脚本，`repro` 过门禁后 SHA-256 冻结 |
| `facts.md` | `reproducer` / `diagnoser` | 精简事实摘要（硬限 ≤60 行 / 6KB），防止上下文膨胀 |
| `diagnosis.json` | `diagnoser` | 根因与经 Git 校验的 `file:line@sha` 证据 |
| `scope.json` + `scan.json` | `scanner` | 同类缺陷扫描结果与最小修改计划 |
| `review-*.json` | 独立 `reviewer` | 计划审 / Attack 审 / Tests 审的盲审结论（带 SHA-256 印章） |
| `risk.json` + `related.json` | `fixctl` | 客观 Diff 风险升档与三环关联回归结果 |
| `verify.json` | `fixctl verify` | 同脚本 `base` vs `fix` 实测对照证据 |
| `pr_body.md` + `scorecard.json` | `render` / `publish` | 脱敏后的确定性 PR 正文与客观耗时/返工遥测 |

---

## 五、治理严格度调优指南（`.fixctl.toml`）

| 档位 | 配置值 | 行为差异 | 推荐场景 |
| --- | --- | --- | --- |
| **轻量档** | `profile = "lean"`<br>`agent_seals = false` | T1 跳过独立计划审；代码审查合并为单次盲审；不强制印章 | 个人项目、内部工具、快速试用 |
| **标准档（默认）** | `profile = "standard"`<br>`agent_seals = true` | 独立计划审 + Attack/Tests 双盲审；默认开启 SHA-256 印章 | 绝大多数生产服务与开源核心仓库 |
| **严格档** | `profile = "strict"`<br>`agent_seals = true` | 在标准档基础上**强制锁定 Agent Seals**（环境变量 `FIXCTL_AGENT_SEALS=0` 无效），所有高危域自动升档 | 金融/计费/鉴权/合规要求极高的核心系统 |

---

## 六、常见问题与排错（FAQ）

1. **`GATE FAIL: cannot pass <step> out of order; prerequisite step(s) not passed`**
   - **原因**：试图跳步（例如还没过 `review` 就直接 `publish`）。
   - **处理**：让 Skill 跑 `fixctl next <TICKET>`，按控制面指示补完前置步骤即可。

2. **`GATE FAIL: missing Fixer head seal` 或 `review seal mismatch`**
   - **原因**：主控自己直接 `git commit` 或改写了 `review-*.json`，没有通过隔离 Subagent 落盘印章。
   - **处理**：确认已执行过 `fixctl setup claude`（安装 6 个 `.claude/agents/fixctl-*.md` 与 `SubagentStop` Hook），由对应子 Agent 重新执行该步骤。

3. **`STOP: base_drift`**
   - **原因**：在首次改码前，`origin/main` 更新了 `diagnosis.json` 引用行 ±10 行附近的代码。
   - **处理**：`fixctl` 已自动同步 worktree 到最新 `base` 并重开 `diagnose + scope`，只需 `/fixctl resume <TICKET>` 继续即可。

4. **`fixctl render` 退出码 `3`（Privacy check blocked）**
   - **原因**：渲染出的 PR 正文或评论命中了 `.env` 里的真实密钥值或已知 Token / 私钥 / URL 凭证格式。
   - **处理**：清除复现日志或证据文本中的敏感值，再重新渲染发布（`fixctl` 绝不会放行含密钥的 PR）。

5. **Hook 拦截了 `git push --force` / `gh pr merge` / `fixctl waive`**
   - **原因**：这是 `PreToolUse` 安全护栏在正常工作——防止 Agent 强推覆盖历史、越权合入 PR 或冒充人类豁免。
   - **处理**：涉及豁免或合入 PR 时，请由人类开发者自己在本地终端或 GitHub 网页操作。
