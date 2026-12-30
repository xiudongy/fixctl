# fixctl

[English](README.md) · [证据协议](docs/TECH-DESIGN.md) · [本地对照](docs/DELIVERY-COMPARISON.zh-CN.md)

Agent 定位并修复问题。fixctl 检查原问题能否复现、同一份验证在补丁上能否通过、独立 reviewer 是否认可当前证据。提交变化后重新验证和审查。

## 安装

使用 macOS 或 Linux、Python 3.12+、Git、Bash。GitHub 模式需要已登录的 `gh`，且 origin 指向同一个 GitHub 仓库。从此版本源码安装。

```sh
uv tool install .
cd /path/to/project
fixctl doctor
fixctl setup --runtime codex
```

项目集成支持 `codex`、`claude`、`antigravity`，只用 CLI 可省略 `--runtime`。先设置[独立审查渠道](docs/TECH-DESIGN.md#independent-review)。在 Agent 中调用 `$fixctl 468` 或 `/fixctl 468`。

| 命令 | 行为 |
| --- | --- |
| `fixctl setup` | 补齐项目配置，忽略本地工单数据。用 `--runtime NAME` 安装项目集成 |
| `fixctl update` | 同步当前项目已安装的集成。用 `--dry-run` 预览 |
| `fixctl doctor` | 只读检查项目、测试入口、review 渠道、已安装文件和 Hook |
| `fixctl start 468` | 固定 Issue 与基准提交，创建或恢复隔离的 worktree |
| `fixctl next 468` | 只读返回下一步和工单路径 |
| `fixctl verify 468` | 执行复现脚本与项目测试。指定 `--review` 可调用预先配置的独立 reviewer |
| `fixctl publish 468` | 在用户授权后创建或更新 Draft PR。用 `--dry-run` 预览 |

从原 checkout 操作控制器。在返回的 worktree 内修代码。参数可用数字、`GH-468` 或完整 GitHub URL。Shell 中的 `'#468'` 要加引号。离线演练用 `fixctl start 468 --offline --title "合计错误"`，此模式只记录本地结果。

## 项目维护

`init` 保留为 `setup` 的兼容别名。重复执行会保留已有配置和本地修改。查看返回的诊断结果后，按团队需要提交共享配置。

用原来的包管理器升级一次 CLI。如果最初使用 `uv tool install .`，先更新 fixctl 源码，再从源码目录运行 `uv tool install --force .`。然后在每个已配置的项目中运行 `fixctl update --dry-run` 预览，确认后执行 `fixctl update`。两个命令只使用当前安装的模板。列在 `customized` 的文件会保留，需要手动合并，其中包括无法确认来源的旧版文件。

## 接入与原生回归测试

`doctor` 只读检查 Git、已配置的测试目录、runtime 文件、Hook 和 review 配置。参考项目文档和 CI 选择测试命令。确认项目可信后，可选用 `doctor --run-setup` 在本地 HEAD 的临时 checkout 运行配置的 setup。它会执行项目代码，不能替代工单验证。

新增一条独立的 pytest 或 Node `node:test` 单元测试时，可省去 `ac.json` 和 `run.sh`。在 `.fixctl/468/artifacts/repro/` 下放置这两个文件。

`native.json`

```json
{"runner":"pytest","file":"tests/test_total.py","test":"test_total","failure":"wrong sum"}
```

`tests/test_total.py`

```python
from calc import add

def test_total():
    assert add(2, 3) == 5, "wrong sum"
```

pytest probe 默认调用 `python3`。使用 uv 的项目可在 `.fixctl.toml` 的 `[verifier]` 下设置 `python = ["uv", "run", "python"]`。每个临时 checkout 都需要能访问解释器和依赖。

先配置项目测试，或在同一个 repro 目录提供 `tests.sh`。在 base 上执行 `fixctl verify 468`。只有指定测试在断言处产生预期错误才获得 RED。修复时将测试原样复制到工单 worktree 的 `tests/test_total.py` 并一同提交。重新验证会核对提交中的测试、执行结果和项目测试。[Node 示例与适用边界](docs/TECH-DESIGN.md#native-regression-tests)。

## 调查与截图对比

Investigator 自主阅读代码、准备本地环境、做实验和复现。向 Fixer 交接时，用代码和实测证据说明 **What、Where、Why、Proof**，即实际现象、代码位置、原因和可重复的证据。Fixer 修复根因并补回归测试。Reviewer 独立寻找反例，核实四问和修复。四问无需在 `ac.json` 中逐项填表。无法复现时，说明试过什么、观察到什么、还缺什么。

同一目录里完全相同的测试命令只运行一次。Issue 标题首尾空白、正文首尾空行和换行格式变化可以沿用证据。主干快进且文件内容不变，或仅新增、修改与补丁不重叠的普通 Markdown 文档时，也可以沿用证据。[适用范围](docs/TECH-DESIGN.md#when-to-refresh)限根目录的 `README.md` 和 `docs/` 下的 `.md` 文件，排除 `AGENTS.md`。若文档参与构建或执行，先整合主干并用 `start --refresh` 重新验证。

UI 工单按 AC 配对截图。Reviewer 逐对查看，并用 `share` 或 `private` 标记。默认只在本地保存。需要把对比图放进 PR 时，在 `start` 前[配置可信的图片上传程序](docs/TECH-DESIGN.md#ui-comparisons)，然后在审查通过后执行以下命令。

```bash
fixctl publish 468 --screenshots --dry-run  # 本地预览，不上传
fixctl publish 468 --screenshots            # 获得图片分享授权后执行
```

只有标为 `share` 的图片会进入 PR。截图不写入 Git。离线工单只能预览。程序会检查图片完整性与元数据，画面中的敏感信息由 Reviewer 人工或视觉审查。

## 缩短返工

Reviewer 在同一会话中先读需求，写下预期行为和一个反例，再读完整 diff，最后核对原始证据。缺少关键观测时，`next` 保持 `review` 并返回 `needs_evidence`。用 `fixctl verify 468 --supplement FILE` 提交[补证 JSON](docs/TECH-DESIGN.md#focused-evidence-requests)，同一 HEAD 无需额外 commit。补证会改变 evidence digest，仍需独立审批。已确认的代码问题继续走 `changes_requested`。

| 场景 | 命令 |
| --- | --- |
| 预览下次验证会复用或重跑的检查及原因 | `fixctl next 468 --explain` |
| 等待运行中的工单，最多 300 秒 | `fixctl next 468 --wait 300`，仍繁忙时返回 `task=wait` |
| 恢复角色上下文 | `fixctl next 468 --role fixer`，另支持 `main`、`investigator` 和 `reviewer` |
| 定位当前验证失败的日志 | `fixctl next 468 --failed` |

需要[事后分析](docs/TECH-DESIGN.md#local-views-and-measurements)时，在 fixctl 源码目录运行 `python3 -m tools.ticket_report --repo /path/to/project 468`。加 `--timeline` 查看原始事件。

派发 reviewer 前查看 `review_ready`、`blocker` 和 `next_action`。出现 `HOST_CAPABILITY_UNVERIFIED` 时，先确认宿主会发送具名 agent 身份和完成事件。具名 fixer 要从第一次修改开始接手。同一 HEAD 且两次都要求 seals 时，refresh 保留当前作者凭据，仍需重新验证和审批。CLI 运行失败时 stderr 输出含 `code`、`message`、`next_action` 的 JSON。独立检查失败或按下 Ctrl-C 时，控制器会停止剩余任务。重试时可复用已完成且仍有效的结果。仅完整结果可授权 review。

默认按顺序验证。仅当 probe 和各项测试能分别在干净 checkout 中运行，且服务、数据和端口均隔离时，在 `.fixctl.toml` 中启用[独立重试](docs/TECH-DESIGN.md#isolated-checks)。环境、依赖或 fixture 变化时更新 `environment_id` 并执行 `start --refresh`。临时需要全量重跑可用 `verify --rerun`。

```toml
[verifier]
isolated_checks = true
environment_id = "fixture-v1"
workers = 2
```

## 升级

旧版命令与工单格式已变更。[迁移说明](docs/ADAPTIVE-DELIVERY.md) 列出了替代操作。旧工单和证据保留在原目录，不能用于批准新补丁。fixctl 不会合并 PR。

运行前检查项目配置、脚本和 reviewer。worktree 用于隔离代码变更，项目命令仍以本地用户权限运行。对于不可信代码，另用受控沙箱。
