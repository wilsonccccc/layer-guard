<div align="center">

<img src="docs/butterfly.png" width="84" alt="" />

# Layer Guard

[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-ztxtech-layer-guard-c391fc17/badge.svg)](https://www.tensorblock.co/mcp/servers/github-ztxtech-layer-guard-c391fc17)

**测试通过了，怎么写进了 `src/`？**

Layer Guard 在 AI 创建文件前检查路径。把测试目录设为 `tests/`，接入写入前 Hook，就能拦下 `src/test_cart.py`，建议改用 `tests/test_cart.py`。

[试一次路径检查](https://ztxtech.github.io/layer-guard/#problem) · [终端试用](https://ztxtech.github.io/layer-guard/#install) · [看讲解版 · 60 秒](https://ztxtech.github.io/layer-guard/#studio) · [看漫画版 · 60 秒](https://ztxtech.github.io/layer-guard/#story) · [接入指南](skills/layer-guard/SKILL.md)

A test in the wrong folder can still pass. Layer Guard checks file paths before a coding agent writes. With a pre-write hook and the sample rules, you can keep tests, scripts and notes out of `src/`.

[Try all three paths](https://ztxtech.github.io/layer-guard/#problem) · [Run the example](https://ztxtech.github.io/layer-guard/#install) · [Watch the demo](https://ztxtech.github.io/layer-guard/#studio) · [Watch the motion comic](https://ztxtech.github.io/layer-guard/#story) · [Setup guide](skills/layer-guard/SKILL.md)

<a href="https://ztxtech.github.io/layer-guard/#problem"><img src="docs/clean.webp" width="920" alt="两个项目都通过了测试。左边的测试、脚本和笔记混在 src/，右边分别放进 tests/、scripts/ 和 docs/。" /></a>

<p>
  <a href="https://github.com/ztxtech/layer-guard/actions/workflows/ci.yml"><img src="https://github.com/ztxtech/layer-guard/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI" /></a>
  <img src="https://img.shields.io/badge/version-0.3.0-3DDC97?style=for-the-badge" alt="version 0.3.0" />
  <img src="https://img.shields.io/badge/Python-3.13%2B-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.13+" />
  <img src="https://img.shields.io/badge/License-MIT-3DDC97?style=for-the-badge" alt="License MIT" />
  <img src="https://img.shields.io/badge/status-beta-F5B84B?style=for-the-badge" alt="status beta" />
</p>

[为什么](#-为什么) · [快速开始](#-快速开始) · [规则](#-规则) · [接入 Harness](#-接入-harness) · [MCP API](#-mcp-api) · [边界](#-边界) · [开发](#-开发)

</div>

---

## 🧭 为什么

Agent 写文件很快，但「写到哪」往往只是一句提示词里的建议。等到提交前再审查，文件已经在仓库里了。

Layer Guard 把判断前移到创建之前：

| 层 | 作用 |
| --- | --- |
| **规则** | 全局与项目两级 TOML。类别映射到允许的 glob、首选目录和严重级别。 |
| **MCP** | `check_file_creation(category, path)` 负责声明与判定；合法时签发 10 分钟回执。 |
| **Hook** | 在各 Harness 的 `PreToolUse` 里查回执。没有回执的新文件直接拒绝。 |
| **macOS 沙箱** | `layer-guard run` 限制进程及子进程的写入范围。Shell、Python、Node.js 也受约束。 |

> **MCP 单独不够。** Agent 可以选择不调用 MCP 工具，直接使用原生 Write / Edit。
> 所以强制点必须落在 hook 上，MCP 只负责规则问答和签发回执。

---

## ⚡ 快速开始

<details>
<summary>先在终端试一次 · Try the checkout test without changing your rules</summary>

在 macOS 或 Linux 上准备好 uv 和 Git，把整段粘贴到 Bash 或 Zsh。先看 `src/test_cart.py` 被拒绝，再看 `tests/test_cart.py` 通过。演示使用临时空目录，退出时移除。uv 会缓存下载的工具。无需先写全局规则，也不会创建测试文件或签发回执。

With uv and Git available, run this in Bash or Zsh on macOS or Linux. The demo uses a temporary directory and a pinned revision. Look for `decision: deny` with `suggested_path: tests/test_cart.py`, then `decision: allow`. Your project and global rules stay untouched.

```bash
(
  demo=$(mktemp -d) || exit 1
  trap 'rmdir -- "$demo"' EXIT
  rules='version = 1
categories.test = { allowed = ["tests/**"], preferred = "tests" }'
  revision=51f0434e50668ad0917626c8ea825981705a39f5
  check=(uvx --isolated --python 3.13
    --from "git+https://github.com/ztxtech/layer-guard@$revision"
    layer-guard check --root "$demo" --rules /dev/stdin
    --category test --json)
  result=0
  first=$("${check[@]}" --path src/test_cart.py <<< "$rules") || result=$?
  printf '%s\n' "$first"
  test "$result" -eq 2 && [[ $first == *'"decision": "deny"'* ]] || exit 1
  "${check[@]}" --path tests/test_cart.py <<< "$rules"
)
```

</details>

### 1. 从源码安装

```bash
git clone https://github.com/ztxtech/layer-guard.git
cd layer-guard
python -m venv .venv && source .venv/bin/activate
python -m pip install -e .
```

### 2. 准备全局规则

把下面的示例保存到 `~/.agents/layer-guard/rules.toml`。如果已有规则，请保留原有配置，只合并需要的类别和禁止项。

```toml
version = 1

[defaults]
mode = "enforce"
unknown_category = "deny"
missing_category = "deny"
deny_globs = [".git/**", "**/node_modules/**"]

[categories.test]
allowed = ["tests/**"]
preferred = "tests"

[categories.source]
allowed = ["src/**", "lib/**"]
preferred = "src"

[categories.script]
allowed = ["scripts/**"]
preferred = "scripts"

[categories.docs]
allowed = ["docs/**", "*.md"]
preferred = "docs"

[categories.temp]
allowed = ["tmp/**"]
preferred = "tmp"
severity = "block"
```

### 3. 复现演示

在没有覆盖上述规则的项目里，分别运行下面两条命令。第一条返回 `2` 并建议改用 `tests/test_cart.py`，第二条返回 `0`。命令只检查路径，不创建文件，也不签发回执。

```bash
layer-guard check --category test --path src/test_cart.py
layer-guard check --category test --path tests/test_cart.py
```

要复现短片里的另外两次重试，把命令中的 `--category` 和 `--path` 换成表里的值。

With the [sample rules](skills/layer-guard/SKILL.md#step-2-confirm-the-rules-vocabulary), try each row in the two commands above. Add `--json` to see `decision` and `suggested_path`. A CLI check issues no receipt and writes no target file.

| 类别 `--category` | 拒绝 · DENY `--path`（退出码 2） | 重试 · ALLOW `--path`（退出码 0） |
| --- | --- | --- |
| `test` | `src/test_cart.py` | `tests/test_cart.py` |
| `script` | `src/debug.py` | `scripts/debug.py` |
| `docs` | `src/notes.md` | `docs/notes.md` |

同样可以检查文档位置。

```bash
layer-guard check --category docs --path src/design.md
```

```text
拒绝：类别「docs」不允许「src/design.md」。允许的位置：docs/**、*.md。建议改放到「docs/design.md」。
建议位置：docs/design.md
规则文件：/Users/you/.agents/layer-guard/rules.toml
```

退出码 `2`。把路径换成 `docs/design.md`，同一份规则会返回 `允许` 和退出码 `0`。

### 4. 接入你的 Harness

只想检查一批计划新建的文件，可以用[路径审查技能](.github/plugins/layer-guard/README.md)。例如两个模块的测试都被建议放进 `tests/test_cart.py`，单独检查都能通过，合在一起就会重名。技能会让助手保留模块目录，逐个复查，再核对整批路径。它只做审查，不注册 Hook。

The [file plan review](.github/plugins/layer-guard/README.md) guides the agent through a check that spans multiple files. Two suggestions can pass separately and still point to the same file.

需要在写入时强制检查，请按[接入指南](skills/layer-guard/SKILL.md)注册 Hook 和 MCP 服务。支持 `gh skill` 的 GitHub CLI 可以先预览这份安装指南，确认内容后再用第二条命令把它锁定到当前项目。安装技能本身不会启用拦截。

```bash
gh skill preview ztxtech/layer-guard layer-guard@49a1ba3a4e690524302f077c5c9f06a707ad8da1
gh skill install ztxtech/layer-guard layer-guard --pin 49a1ba3a4e690524302f077c5c9f06a707ad8da1 --scope project
```

---

### 5. 在 macOS 项目沙箱中启动

在项目根目录运行下列任一命令。快捷入口与右侧命令等价，参数会原样传递。

| 快捷入口 | 完整命令 |
| --- | --- |
| `lg-pi` | `layer-guard run -- pi` |
| `lg-codex` | `layer-guard run -- codex` |
| `lg-claude` | `layer-guard run -- claude` |
| `lg-dsh headless "任务"` | `layer-guard run -- dsh headless "任务"` |

需要系统提供 `/usr/bin/sandbox-exec`，并在 `~/.local/bin/safehouse` 安装 [Agent Safehouse v0.14.0](https://github.com/eugene1g/agent-safehouse/releases/tag/v0.14.0) 的 `safehouse.sh`（Apache-2.0，单独安装）。启动前核对 SHA-256。校验方法见[安装技能](skills/layer-guard/SKILL.md)。四个 CLI 的适配还要求本机 Magpie 在 `127.0.0.1:3425` 提供模型和 MCP，并已分配 Layer Guard 和共享写入前 Hook。单独运行 `layer-guard run -- git status --short` 无需模型或网关。

- **文件**　从当前目录向上定位最近的 Git 或项目规则标记。可写范围为当前项目和本次私有临时目录。保护 Git 元数据、配置目录、环境文件、禁止路径、启动时已存在的嵌套项目及多重硬链接。不能转换的禁止规则会阻止启动。提交和推送留给宿主原有审查流程。
- **网络**　受管 CLI 只能连接本次回环网关。网关仅转发指定模型接口和两个 Layer Guard 工具，项目根由启动器绑定。模型请求仍会发送到 Magpie 所选供应商。普通命令无模型入口。联网安装依赖、其他外部 MCP、Orca 调度和直接推送在此模式下不可用。
- **状态**　正常退出会删除临时会话配置和缓存，不保存聊天恢复状态。宿主 MCP 仍按原设计签发最长 10 分钟有效的回执，回执文件可能在到期后保留。受管进程可读取运行所需的工具、Hook、共享规则和部分 Magpie 配置。使用前核对配置中是否含敏感信息。
- **DSH**　从项目根启动。针对 0.2.2-rc.5 的 `runnerCommand` 接口，在继承外层 Seatbelt 的进程中执行匹配当前项目的 `workspace-write` 请求。额外写入目录、不同的工作区或无法确认内核限制的请求会被拒绝。保留原有 Magpie 命令 Hook。

## 🧩 规则

### 加载顺序

1. **全局**：`~/.agents/layer-guard/rules.toml`（必需）
2. **项目**：`<项目根>/.agents/layer-guard/rules.toml`（可选）

项目规则优先，但只覆盖它显式声明的内容：

- **同名类别整类替换**，不做字段级深合并。项目想改 `docs`，就重写整个 `docs` 类别。
- `deny_globs` 合并全局和项目的禁止路径，项目不能删除全局禁止项。`[defaults]` 下其他键按项目设置覆盖。
- **非法即失败关闭**。项目规则存在但解析失败时直接报错，不静默退回全局。
- **项目根发现**：从起始目录向上，先找含项目规则文件的目录，其次含 `.git` 的目录。

### 判定顺序

```text
路径合法？ → deny_globs 命中？ → 类别存在？ → 类别允许该路径？
```

拒绝时返回结构化结论：

```json
{
  "decision": "deny",
  "category": "docs",
  "path": "src/design.md",
  "reason": "类别「docs」不允许「src/design.md」。允许的位置：docs/**、*.md。建议改放到「docs/design.md」。",
  "suggested_path": "docs/design.md",
  "rule": "docs",
  "severity": "block",
  "allowed": false,
  "blocked": true
}
```

### 类别配置参考

可用类别取决于加载的 TOML。下表列出可选写法，安装时不会自动生成这些规则。若要求测试只能放在 `tests/`，请使用快速开始中的配置。下表里更宽松的 `**/test_*.py` 也会放行 `src/test_cart.py`。

| 类别 | 允许位置（摘要） | 首选 | 语义 |
| --- | --- | --- | --- |
| `source` | `src/**` `lib/**` `app/**` `cmd/**` `internal/**` `pkg/**` | `src` | 源码 |
| `test` | `tests/**` `test/**` `**/__tests__/**` `**/test_*.py` `**/*_test.py` | `tests` | 测试 |
| `docs` | `docs/**` 根级 `*.md` `**/README.md` `**/CHANGELOG.md` | `docs` | 文档 |
| `config` | `config/**` `.github/**` `.agents/**` 根级配置与构建文件 | `config` | 配置与工程元数据 |
| `script` | `scripts/**` `bin/**` `tools/**` | `scripts` | 脚本与命令行工具 |
| `asset` | `assets/**` `static/**` `public/**` `resources/**` `images/**` | `assets` | 静态资源 |
| `data` | `data/**` `fixtures/**` `testdata/**` `samples/**` | `data` | 数据与样本 |
| `migration` | `migrations/**` `alembic/**` `db/**` `migrate/**` | `migrations` | 数据库迁移 |
| `infra` | `infra/**` `deploy/**` `terraform/**` `k8s/**` `helm/**` | `infra` | 部署与基础设施 |
| `notebook` | `notebooks/**` 根级 `*.ipynb` | `notebooks` | Notebook |
| `agent` | `.agents/**` `.claude/**` `.codex/**` `.cursor/**` `CLAUDE.md` | `.agents` | Agent 配置与指令 |
| `temp` | `tmp/**` `.tmp/**` `.cache/**` | `tmp` | 临时产物 |

> `allowed` 使用 `PurePosixPath.full_match` 语义：`src/**` 匹配多层，`src/*.py` 只匹配一层，`**/test_*.py` 也匹配根目录。glob 必须相对项目根，禁止绝对路径和 `..`。
> `deny_globs` 优先于类别规则。未设置时，路径检查的禁止列表为空。上面的示例显式禁止 `.git/**` 和 `**/node_modules/**`。可选的 macOS 沙箱另有进程级限制。

### 严重级别

- `block`：拒绝写入，hook 返回 `deny`。
- `warn`：返回原因和建议位置，但允许通过（退出码仍为 `0`）。
- `mode = "warn"` 仅将类别不匹配等问题降为警告。越界路径和 `deny_globs` 始终拒绝。

---

## 🔌 接入 Harness

以原生 `Write` 为例，宿主在写入前把事件送到 Hook 的标准输入。`cwd` 要用项目的绝对路径。

```json
{
  "hook_event_name": "PreToolUse",
  "cwd": "/abs/project",
  "tool_name": "Write",
  "tool_input": { "file_path": "/abs/project/docs/design.md" }
}
```

hook 输出：

```json
{
  "hookSpecificOutput": {
    "hookEventName": "PreToolUse",
    "permissionDecision": "deny",
    "permissionDecisionReason": "新建文件「docs/design.md」尚未声明类别和位置。……"
  }
}
```

| Harness | 注册方式 | 状态 |
| --- | --- | --- |
| **Claude Code** | `~/.claude/settings.json` → `hooks.PreToolUse` | 2.1.332 已实测原生 `Write` 拒绝和重试 |
| **Codex CLI** | `$CODEX_HOME/hooks.json`，默认 `~/.codex/hooks.json` | 在 `/hooks` 审阅并信任命令，再验证 `apply_patch` |
| **DeepSeek Harness** | 经 Magpie `before-tool` 注入 | ✅ 载荷已对齐 |
| **Magpie** | `~/.config/magpie/library.json` + `magpie library sync` | ✅ 支持持久注册 |
| **Cursor / Cline / Pi / 其他** | 转发同名 JSON 的适配器 | 🧩 由宿主适配器决定 |

MCP server 使用 stdio，不依赖网络或常驻进程：

```json
{
  "mcpServers": {
    "layer-guard": {
      "command": "layer-guard-mcp"
    }
  }
}
```

> 不同宿主的 MCP 配置文件位置不同。照着 [SKILL.md](skills/layer-guard/SKILL.md) 做，不要直接覆盖已有的 hooks 数组。

### 怎么确认真的拦住了写入？

用示例规则和一个空项目，按[接入指南第 5 步](skills/layer-guard/SKILL.md#step-5-verify-the-full-path)检查磁盘。先让原生工具写 `src/test_cart.py`，再向 MCP 申报 `test`。MCP 会建议 `tests/test_cart.py`。这时直接写建议路径仍会被拦下。用新路径申请回执后，只有 `tests/test_cart.py` 能创建，`src/test_cart.py` 仍会被拒绝。

在 macOS 上用本机固定请求驱动 Claude Code 2.1.332，实际执行了 Hook、MCP 和 `Write`。测试、脚本和笔记各有三次写入被拒、一次写入成功，最终目录与短片一致。此检查没有测试模型能否主动选对工具。Codex CLI 0.177.3 在全新配置中将该 Hook 列为已启用、未信任，需先[审阅命令](https://learn.chatgpt.com/docs/hooks#review-and-trust-hooks)。

With the sample rules, a suggested path still needs its own receipt. In a fresh project, try a native write before and after requesting one. Check both paths on disk. In Codex CLI, review the command in `/hooks` first. An untrusted hook can be enabled and still be skipped.

---

## 🧪 MCP API

| 工具 | 参数 | 返回 |
| --- | --- | --- |
| `check_file_creation` | `category: string`、`path: string`、`root?: string` | 判定结论；允许时附带回执与过期时间，有可用建议时返回 `suggested_path` |
| `list_categories` | `root?: string` | 当前项目可用的类别、允许位置与首选目录 |

通过 Magpie 等共享进程运行时，在 MCP 服务环境中设置 `LAYER_GUARD_REQUIRE_ROOT=1`。两个工具都会要求传入已存在的项目绝对目录 `root`，避免按服务进程的工作目录签发回执。独立启动时默认沿用当前工作目录。

工具调用成功不等于写入成功：MCP 只签发回执，真正的拦截发生在 hook 查回执的那一步。

回执按真实目标路径索引，记录签发项目、类别和有效期。写入前再次核对项目和当前规则。0.2.0 之前的回执缺少项目根目录，升级后需要重新声明。默认有效期 **10 分钟**，固定存放在
`~/.local/state/layer-guard/receipts`。路径写死、不接受环境变量覆盖：回执只在能证明
只属于当前用户的目录里才可信，共享目录给不出这个保证。过期后需要重新声明；过期回执
不会被主动删除，下次声明同一路径时覆盖。

目录由本工具以 `0700` 创建，回执文件在创建时就是 `0600`。已经存在的目录不会被改权限，
而是逐层校验到文件系统根：任何一层不属于当前用户或 root、或对组与其他用户可写又没有
sticky 位，签发和查询都会被拒绝——改权限无法证明目录里已有的回执不是别人放的。

校验落在打开后的描述符上：先打开目录，再用 `fstat` 判断它自己，然后逐层判断它的真实上级，之后所有读写都通过这个描述符进行。请求的路径在校验之后被换掉，也只会落到已经校验过的那个目录。

回执文件用 `O_NOFOLLOW` 与 `O_NONBLOCK` 打开，必须由当前用户拥有、是普通文件、权限不含组和其他用户的位；符号链接不跟随，FIFO 之类的特殊文件按不存在处理。

取不到目录描述符的真实路径时（例如系统不提供 `fcntl(F_GETPATH)` 或 `/proc`），签发和查询直接拒绝：无法确认上级，就不放行。

创建目录时临时把 umask 置零，直接建成 `0700`，所以再严的 umask 也不会建出自己都打不开的目录。`umask` 是进程级状态。CLI 与 MCP 都是单线程同步执行，不受影响；把包嵌进多线程进程时，需要把目录创建与同进程的其他文件创建、以及任何改写 `umask` 的代码串行化。如果中间某一层在我们创建时已经被别人抢先建好，同样会用描述符校验一次，不合格就拒绝。改权限只发生在描述符上，代码里没有任何按路径的 `chmod`。

路径在判定前会解析符号链接：声明 `docs/alias/a.md` 而 `docs/alias` 指向 `private/` 时，规则看到的是 `private/a.md`，回执也按真实路径签发。

---

## 🛡️ 边界

Layer Guard 对接入 Hook 的原生写入工具执行以下检查。

- **所有目标必须在当前项目内。** 工作目录由宿主提供。拒绝项目外路径、`..`、跨入嵌套项目、链接指向项目外、禁止路径及非普通文件。多个硬链接共享同一文件，无法证明其他名称都在项目内，因此也拒绝编辑。项目内普通文件的编辑无需回执。补丁中的每个目标都要通过检查。
- **认不出目标就拒绝。** 写入工具的载荷里既没有 `file_path` / `path` / `notebook_path`，`apply_patch` 也没有补丁原文时，hook 直接拒绝——无法确认它是不是新建文件。宿主适配器需要把目标路径传进来。
- **Shell 与原生工具的检查不同。** `run` 约束进程写入范围。项目内普通路径上的 Shell 重定向不经过类别回执检查。直接使用原始 CLI、已有会话或没有启动包装的宿主不会自动获得这个沙箱。
- **无法确认范围时拒绝。** 缺少绝对工作目录、全局规则缺失或规则解析失败时，Hook 拒绝写入。
- **不是内容审查。** 它只判断类别与位置，不检查文件内容、密钥或依赖。
- **回执只防同机其他用户，边界是专用目录。** 回执目录在 `$HOME` 下、由本工具创建，校验
  的是 Unix 权限位。它不识别 macOS ACL：如果一个 `0700` 目录另外带了 `everyone allow
  add_file` 的 ACL，本工具看不出来。共享目录、多人共用的状态目录都不在支持范围内。

### 安全模型

宿主负责传入真实的工作目录、工具名和完整目标，并执行拒绝决定。回执适用于单用户机器，要求 `$HOME` 和回执目录只由本人写入。回执不区分同一用户的不同会话。Hook 检查与宿主最终执行分开，无法保证两者之间目录和链接不发生变化。

沙箱只约束本次启动的进程树。调用方在启动前打开的标准输入输出、其他宿主进程、同一用户对受信配置的修改，以及启动后发生的目录或链接变化仍需单独考虑。不要在宿主将命令输出重定向到项目外文件。

---

## 🗺️ Roadmap

- [x] 全局 / 项目两级规则与合并语义
- [x] 路径规范化、deny_globs、建议位置与 JSON 输出
- [x] MCP stdio server 与 10 分钟回执
- [x] Claude Code 风格 `PreToolUse` hook
- [x] 79 项单元测试与 GitHub Actions CI
- [ ] PyPI 发布
- [ ] 更多 Harness 的原生适配器
- [x] macOS 项目沙箱与独立会话网关

---

## 🛠️ 开发

```bash
python -m unittest discover -s tests -v
ruff check src tests
ruff format --check src tests
```

规则、MCP 和 Hook 使用 Python 标准库。CI 在 Python 3.13 上执行以上检查，并在 macOS 上单独验证沙箱内的 Shell 写入。

```text
src/layer_guard/
├── rules.py      # TOML 解析、校验、全局/项目合并
├── check.py      # 路径规范化与位置判定
├── receipts.py   # 短期回执
├── hook.py       # PreToolUse 适配器
├── mcp.py        # stdio MCP server
├── sandbox.py    # Safehouse 策略与进程启动
├── gateway.py    # 限定模型路由和项目的会话网关
├── dsh_runner.py # DSH 的继承沙箱检查
├── cli.py        # layer-guard check / run
└── __main__.py
```

设计原则：**最小依赖、失败关闭、拒绝可执行**。所有对外函数带 Google 风格 docstring。欢迎 issue 与 PR。

---

## 📄 License

[MIT](LICENSE) © 2026 ztxtech

<div align="center">
  <sub>Built for agents that write files — and the repos that have to live with them.</sub>
</div>
