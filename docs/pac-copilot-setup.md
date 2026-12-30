# `pac copilot` 安装与同步 —— 操作手册

> 版本 0.1 · 2026-12-02 · 命令与参数已逐条核对 Microsoft Learn（2026-12-02）
> 本仓库是 agent 的**源码事实源**。Copilot Studio 里的 agent 是它的部署产物。

---

## 0. 一分钟版

```bash
pac auth create --environment <DEV 环境 URL>     # 一次性
pac copilot clone --bot <agent-id> --environment <DEV 环境 URL> --output-dir agent
```

之后每天只有三个动作，顺序不能换：

```bash
pac copilot pull     # 1. 先拉。把别人在 UI 里的改动合并下来
#                      2. 改文件、跑测试、git commit
pac copilot push     # 3. 再推
```

**为什么必须先 pull：** `push` 会比对本地与"最后已知的服务端状态"。如果同一项在服务端
也被改过，push 会**中止并要求你先 pull** —— 这是好事，它把冲突暴露出来而不是静默覆盖 **[A]**。

---

## 1. 安装

官方提供三种安装方式，可以在同一台机器上同时用多种 **[A]**：

| 方式 | 适用 | 注意 |
|---|---|---|
| **Windows MSI** | 公司 Windows 机器，推荐 | 可管理已安装版本；支持全部命令 |
| **.NET Tool** | 跨平台 | ⚠️ **不支持 `pac data` 和部分 `pac package` 命令**（deploy / show，仅 Windows） |
| **VS Code 扩展** | 在 VS Code 里用 | 默认仅在 VS Code 终端可用，除非额外启用到 CMD / PowerShell |

本项目用到的命令（`pac auth`、`pac copilot`、`pac solution`）三种方式都支持。

### 检查是否已安装

```bash
pac --version          # 应输出形如 Version: 1.30.3+g0f0e0b9
which pac              # Linux / macOS
```

Windows 上若只装了 .NET Tool，用 PowerShell 终端执行。

### 安装（.NET Tool 方式）

```bash
dotnet tool install --global Microsoft.PowerApps.CLI.Tool
```

升级：

```bash
dotnet tool update --global Microsoft.PowerApps.CLI.Tool
```

> Windows MSI 与 VS Code 扩展请走公司软件分发渠道，安装包地址见 Microsoft Learn
> "Install Microsoft Power Platform CLI"。**不要**从非官方镜像下载。

---

## 2. 认证

```bash
pac auth create --environment https://<org>.crm<n>.dynamics.com
```

`pac auth create` 在本机创建一个**认证配置（auth profile）**。可以有多个配置，
用于多个租户或多个环境（dev / test / prod）**[A]**。

常用：

```bash
pac auth list                    # 看有哪些配置，星号是当前激活的
pac auth select --index 2        # 切换
pac auth who                     # 当前连的是哪个环境、哪个账号
```

**约定：为 DEV / TEST / PROD 各建一个配置，并在每次 `push` 前用 `pac auth who` 确认。**
`push` 会**直接改动目标环境里的在线 agent** **[A]** ——
误推到 PROD 没有撤销按钮，只能靠 git 里的上一版重推。

---

## 3. 首次 clone

```bash
pac copilot list --environment <DEV 环境 URL>          # 找到 agent 的 id
pac copilot clone \
  --bot <agent-id 或 schema name> \
  --environment <DEV 环境 URL> \
  --output-dir agent
```

要点 **[A]**：

- `--bot` 接 Copilot ID（GUID）或 schema name
- 文件写入 `<output-dir>/<agent 显示名>/`，**目标子目录必须为空**，否则 clone 直接停止而不覆盖
- 用 `--display-name` 可指定另一个目录名
- clone 同时写入 `pull` / `push` 依赖的**同步元数据**，所以这两个命令后续**不需要 `--environment`**

### ⚠️ clone 之后立刻做一次比对

`pac copilot` 对较新组件（skills 等）是否完整往返，官方文档未明确保证 **[C]**。
所以第一次 clone 完成后，逐项核对本地文件与 Copilot Studio UI：

| 检查 | 期望 |
|---|---|
| `SKILL.md` 与 `references/` 是否都在本地 | 在，且内容与 UI 一致 |
| 云流（agent flows）是否都在本地 | 在。`push` 的说明明确包含 cloud flows **[A]** |
| 知识文件是否都在本地 | 在。`pull` 会下载知识文件 **[A]** |
| 连接引用是否都在本地 | 在 |

**任何一项缺失，先解决再继续**，不要带着未知差异开始迭代 —— 否则一次 push 就可能把
UI 里的东西抹掉。把比对结果记到 `docs/flow-acceptance.md`。

---

## 4. 日常循环

```bash
cd agent/<显示名>

pac copilot pull            # 总是先拉
# ... 改 SKILL.md / references / 流定义 ...
python3 -m pytest calc/ -q  # 规则没被改坏
python3 evals/build.py --check
git add -A && git commit
pac copilot push            # 再推
git push
```

关于 `pull` **[A]**：

- 做**三方合并**，服务端改动与你未触碰的本地文件都会保留
- 只能在 `pac copilot clone` / `init` 创建的工作区内运行（它从同步元数据读取目标环境），
  在别处运行会报 "workspace not found"
- 它**会写你的本地文件**，所以**先 commit 或备份你在意的改动再 pull**
- 用 `--project-dir <path>` 可以从工作区外指定工作区

关于 `push` **[A]**：

- 只上传发生变化的部分，**含知识文件、云流、连接引用**
- 本地无改动则是 no-op，不触碰环境
- 冲突时中止并要求先 `pull`
- **成功的 push 会改动目标环境里的在线 agent**

### 在 UI 里改了东西怎么办

必须 `pac copilot pull` 回仓库再提交。否则下一次 push 会被中止 ——
这不是故障，是设计如此。**不要为了绕过中止而删掉同步元数据重新 clone**，
那会丢掉本地未提交的改动。

---

## 5. 部署到 TEST / PROD

**下游环境不用 `push`，用 solution 导入。** 下游环境里不手改任何东西。

```bash
# 1. 打包（本地操作，不需要认证、不需要环境，可在流水线里跑）
pac copilot pack \
  --publisher-prefix <你们的发布者前缀> \
  --project-dir agent/<显示名> \
  --output-path out

# 2. 导入
pac auth select --index <TEST 配置>
pac solution import --path out/<solution>.zip

# 3. 查部署状态
pac copilot status --environment <TEST 环境 URL> --bot-id <agent-id>
```

`pac copilot pack` 是纯本地操作，读工作区、写 solution .zip，**不需要认证也不需要环境**，
因此可以安全地放进构建流水线 **[A]**。`--publisher-prefix` 必须是合法的自定义前缀，
否则 pack 在写任何文件之前就停止。

---

## 6. 仓库布局约定

```
Agentic-supply-chain/
├── agent/<显示名>/           ← pac copilot 工作区（clone 产物，纳入 git）
│   ├── ...                    SKILL.md、references、流定义、连接引用
│   └── .<同步元数据>          ← 必须提交，pull/push 依赖它
├── skills/logistics-billing-reconciliation/   ← skill 的权威源（见下）
├── calc/                      ← 计价规则：共享向量 + 参考实现
├── evals/                     ← 评测语料与运行器
└── docs/
```

### skill 的单一事实源问题

`skills/` 下的 skill 是我们在 Claude Code 里开发和评测的那一份；
`agent/` 工作区里也会有一份 agent 侧的副本。**必须有一个方向是权威的，否则两边必然分叉。**

约定：**`skills/` 是权威源，单向同步到工作区。** 理由是评测套件跑的是 `skills/` 这一份，
而评测是我们唯一的回归保障。

```bash
# 发布前同步（单向，覆盖工作区里的副本）
rsync -a --delete skills/logistics-billing-reconciliation/ \
  "agent/<显示名>/<skill 目录>/"
pac copilot push
```

> 若发现有人在 Copilot Studio UI 里直接改了 skill，`pull` 会把改动带回工作区。
> **此时不要直接 push 回去**，而是把改动手工搬到 `skills/` 下、重跑评测、再单向同步。
> 这一步无法自动化，因为需要判断那个改动是否该被接受。

---

## 7. CI（GitHub Actions）

现有 `.github/workflows/ci.yml` 跑的是**免费、无需租户**的两项：计价规则向量与评测用例新鲜度。

要做到"合并到 main 即部署到 TEST"，需要在 CI 里跑 `pac`，这需要一个**服务主体**
（见 `docs/copilot-studio-prerequisites.md`「上线前再办的」）：

```yaml
# 待 IT 提供服务主体后再启用
- run: |
    pac auth create --applicationId "$APP_ID" --clientSecret "$CLIENT_SECRET" \
      --tenant "$TENANT_ID" --environment "$TEST_ENV_URL"
    pac copilot pack --publisher-prefix <prefix> --project-dir agent/<显示名> --output-path out
    pac solution import --path out/*.zip
```

`pack` 不需要认证，所以**即使服务主体还没到位，也可以先在 CI 里只跑 pack 作为冒烟检查** ——
它能挡住"工作区结构被改坏导致打不出包"这类问题。

---

## 8. 故障处理

| 现象 | 原因与处置 |
|---|---|
| `workspace not found` | 不在 clone/init 创建的工作区内。`cd` 进去，或用 `--project-dir` |
| `push` 中止要求先 pull | 服务端同一项也改过。**先 pull、看清合并结果、再 push**。不要删元数据重 clone |
| clone 停止不写文件 | 目标子目录非空。换 `--output-dir`，或用 `--display-name` 改目录名 |
| `pac data` / `pac package deploy` 找不到 | 只装了 .NET Tool。这些命令需要 Windows MSI **[A]** |
| 不确定连的是哪个环境 | `pac auth who`。**每次 push 前都确认一次** |
| push 成功但 UI 没变化 | 查 `pac copilot status`；另外确认是否需要 `pac copilot publish` |
| 本地缺少 UI 里能看到的组件 | 见 §3 的比对步骤。往返不完整是已知风险 **[C]**，不要继续迭代 |

---

## 9. 不要做的事

1. **不要在 TEST / PROD 环境里 `push`。** 下游只接受 solution 导入。
2. **不要在没 `pull` 的情况下 `push`。** 顺序错了会被中止，反复绕过会丢别人的改动。
3. **不要不 commit 就 `pull`。** pull 会写本地文件 **[A]**。
4. **不要删同步元数据来"解决"冲突。** 那是丢工作，不是解决冲突。
5. **不要双向同步 skill。** `skills/` 是权威源，单向覆盖工作区（§6）。
6. **不要从非官方来源装 pac CLI。**
