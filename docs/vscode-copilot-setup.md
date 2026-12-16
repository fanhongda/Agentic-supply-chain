# 在 VS Code + GitHub Copilot agent 模式里试用

> 版本 0.1 · 2026-12-13 · 路径、字段与设置项均已核对官方文档（2026-12-13）：
> VS Code《Agent Skills reference》与 GitHub Docs《Adding agent skills for GitHub Copilot》

---

## 0. 好消息：skill 不用重写

Copilot agent 模式支持的 **Agent Skills 就是同一套开放标准**，`SKILL.md` + YAML
frontmatter + 同目录支持文件。所以本仓库的两个 skill 不需要为 Copilot 重写，只需要
**放在它认的目录里**。

| | 我们的权威源 | Copilot 读的位置 |
|---|---|---|
| 目录 | `skills/<name>/` | **`.github/skills/<name>/`** |

`.github/skills/` 是**生成的镜像**，已在仓库里，由 `tools/sync_skills.py` 维护。
`skills/` 保持为唯一事实源，因为评测套件跑的是那一份。

---

## 1. 前置条件

| 项 | 要求 |
|---|---|
| VS Code | 装 GitHub Copilot 扩展并已登录 |
| Agent 模式 | Chat 面板里选择 agent 模式（而非 ask/edit） |
| Harness | 选 **Copilot** harness。⚠️ **Local harness 已弃用，将于 2027-02 移除**，不要用它 |
| Python | **3.11 或更高**，用于跑规则测试。见 §2 —— 要用虚拟环境，别全局装 |

> 组织启用了企业托管设置时，部分 harness 可能被管理员限制。若 harness 选项不全，
> 找部署这些设置的 IT 团队。

---

## 2. 拉下来，建虚拟环境

```bash
git clone https://github.com/fanhongda/Agentic-supply-chain.git
cd Agentic-supply-chain
code .
```

`.github/skills/` 已在仓库中，**skill 本身无需任何安装步骤** —— 在 VS Code 里打开这个
工作区，Copilot 就能发现它们。

但跑规则测试需要 `pytest` 和 `pyyaml`。**用虚拟环境，不要全局 `pip install`：**

- 公司机器通常禁止往系统 Python 里装包
- 较新的 Python 在系统环境里直接拒绝，报 `externally-managed-environment`（PEP 668）
- 虚拟环境装在 `.venv/`，已在 `.gitignore` 里，删掉重建没有任何代价

### Windows（PowerShell）

```powershell
py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

```powershell
.venv\Scripts\python.exe -m pytest calc/ -q
.venv\Scripts\python.exe tools/sync_skills.py --check
```

> **刻意不用 `Activate.ps1`。** 公司机器的 PowerShell 执行策略常常禁止运行脚本，
> 激活会失败。直接调 `.venv\Scripts\python.exe` 完全绕开这个问题，效果一样。
>
> 另外：**Windows 上通常没有 `python3` 这个命令**。本文档其余部分写的 `python3`，
> 在 Windows 上请换成 `.venv\Scripts\python.exe`，或在激活后的终端里用 `python`。

### macOS / Linux

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
```

```bash
.venv/bin/python -m pytest calc/ -q
.venv/bin/python tools/sync_skills.py --check
```

### 预期输出

```
152 passed
15 files in .github/skills/ are up to date
```

### 让 VS Code 和 Copilot 用上这个环境

VS Code 的 Python 扩展会自动识别工作区根目录下的 `.venv/`，新开的终端也会用它 ——
所以 **agent 模式里 Copilot 执行的 `python` 命令会落在这个虚拟环境里**，不会污染系统 Python。

没自动识别的话：命令面板 → `Python: Select Interpreter` → 选 `.venv` 里那个。
选完**重开终端**。

---

## 3. 开启两个设置

| 设置项 | 作用 | 必需？ |
|---|---|---|
| `github.copilot.chat.skillTool.enabled` | 允许 skill 在 **forked 上下文**（独立子 agent）中运行 | **是** —— `rate-librarian` 用了 `context: fork` |
| `chat.agentHost.mcpSkills.enabled` | 允许 MCP server 提供 skill，默认关闭 | 否，本项目用不到 |

在 `设置` 里搜索设置项名称即可。改完设置**要开新会话**才生效 —— 对已在运行的会话无效。

> `context: fork` 目前标注为**实验性**，可能变更或移除。它只写在生成的镜像里
> （来自 `skills/rate-librarian/copilot.yaml`），没有污染权威源 ——
> 所以万一这个字段被移除，删掉 overlay 重新同步即可，skill 本身不受影响。

---

## 4. 确认 skill 被发现

两条路，都做一遍：

**A. 看自定义编辑器**
命令面板（`Ctrl+Shift+P` / `⇧⌘P`）→ `Chat: Open Customizations` → 选 **Skills**。
应该能在 Workspace 下看到 `logistics-billing-reconciliation` 与 `rate-librarian`。
点开可以看到它们的指令内容。

**B. 看斜杠命令**
在 Chat 输入框里敲 `/`，列表里应出现这两个。

> **没出现？** 先查 §8。最常见的原因是 `name` 与目录名不一致，或 `name` 里有非法字符 ——
> 官方明确说明这种情况下 skill 会**静默加载失败**，不报错。`tools/sync_skills.py` 会在
> 同步时就挡掉这两类问题，所以先跑一遍 `--check`。

---

## 5. 第一次试：核对发票

斜杠命令带参数：

```
/logistics-billing-reconciliation 核对这张发票
```

然后把发票内容贴进去，或用 `#file:` 引用。**真实发票不要放进仓库** ——
放在仓库外，用绝对路径引用。

想先用合成样例跑通流程，仓库里有 12 份带已知答案的：

```
/logistics-billing-reconciliation 核对 #file:evals/corpus/c06-sea-baf-as-percentage.yaml
里 documents 字段下的那几份单据
```

`c06` 的正确结论是 **BAF 应按 TEU 计（4 TEU × 120 = 480.00），发票按运费百分比算成了
720.00，超收 240.00**。拿这个对答案，能一眼看出 skill 是否真的生效了 ——
不带 skill 的 Copilot 通常算不出这个基数错误。

其余 11 个用例的预期结论见 `evals/README.md` 的表格。

---

## 6. 第二次试：从 Excel 抽费率

这是你最想试的那一步。

```
/rate-librarian 从这份货代费率表里抽取费率 #file:/绝对路径/某货代费率表.xlsx
```

因为设了 `context: fork`，它会在**独立的子 agent 上下文**里读这份文件，
只把最终结果返回主对话。一份四十页的费率附件不会把你的对话上下文撑爆。

**预期它做什么**（如果它没这么做，就是 skill 没生效）：

1. 先判断文档类型，再抽取 —— 类型决定 `precedence`
2. 对货代自己的 Excel 模板，输出的是一份**profile**（布局映射），不是一堆费率行
3. 每一行带出处：文件名 + 哈希 + 页码/单元格 + **原文片段**
4. 备注转成**类型化条件**，无法类型化的标 `unparsed` 并保留原文
5. **不批准任何一行**，全部是 `draft`，并在最后明确说「需要人来定什么」

第 5 点是最容易验证的：**如果它说「已完成录入」而不是「等待他人审核」，就是没按 skill 走。**

---

## 7. 让它跑规则测试

Copilot agent 模式能执行命令。可以直接让它验证改动：

```
改完 calc/ 以后，用 .venv 里的 python 跑 pytest calc/ -q，并把失败的向量贴出来
```

（在激活了 `.venv` 的终端里 `python -m pytest calc/ -q` 即可；VS Code 通常已经帮你选好了。）

修改计价规则时，提醒它顺序：**先改向量，再改实现**。这条写在
`.github/copilot-instructions.md` 里，agent 每次都会读到。

---

## 8. 故障处理

| 现象 | 原因与处置 |
|---|---|
| `/` 列表里没有 skill | ① 跑 `python3 tools/sync_skills.py --check`；② 确认打开的是仓库根目录而不是子目录；③ 确认 harness 选的是 Copilot；④ 开一个新会话 |
| skill 存在但从不自动触发 | 自动加载靠 `description` 匹配。先用斜杠命令手动调用验证 skill 本身可用 —— 官方明确说「发现与安装只让 skill 可用，不保证每次相关请求都会被选中」 |
| `context: fork` 无效 | 没开 `github.copilot.chat.skillTool.enabled`，或开了但没重开会话 |
| skill 读不到 `references/` 里的文件 | 引用路径必须相对于 `SKILL.md`，用 `/` 分隔符。同步脚本会检查被引用的文件是否存在 |
| 改了 `.github/skills/` 却没效果 | 那是生成目录。改 `skills/` 下的源，再 `python3 tools/sync_skills.py` |
| 行为和 Claude Code 里不一致 | 预期之内。两边模型与编排不同，skill 文本相同。以评测套件的结论为准，不要以某一边的直觉为准 |

---

## 9. 与其它定制机制的关系

官方把这几种分得很清楚，我们各用在不同地方：

| 机制 | 位置 | 何时加载 | 本项目用途 |
|---|---|---|---|
| **Agent Skill** | `.github/skills/<name>/` | 按 `description` 匹配，或斜杠命令 | 两个业务 skill |
| **常驻指令** | `.github/copilot-instructions.md` | **每次请求都加载** | 仓库规则：不要猜、向量是契约、哪些是生成文件 |
| Prompt files | `.github/prompts/*.prompt.md` | 仅显式引用时 | 暂未使用 |
| Custom agents | `.github/agents/*.agent.md` | 显式选择 | 暂未使用 |

常驻指令刻意写得短 —— 它每次请求都占上下文。长的东西都放在 skill 里按需加载。

---

## 10. 这次试验要回答的问题

试用的目的不是「能不能跑」，而是拿真实文件验证三件设计里的假设：

1. **货代 Excel 的布局，现在的 profile schema 够不够用？**
   → 结果写进 `forwarder-profiles/`，`_schema.yaml` 不够就提出要加什么字段
2. **18 种条件类型覆盖得了你们的真实备注吗？**
   → 覆盖不到的会变成 `unparsed`，而 `unparsed` 会让费率不可主张。
     把漏掉的写法收集起来，这决定了类型表要怎么扩
3. **抽取出来的行，审核一遍要多久？**
   → 这个数字决定首轮录入排期，也决定 profile 机制省下的人力到底有多少

> ⚠️ 这是**试验**，不是生产。VS Code 里跑出来的结果不会写进任何费率库 ——
> 真正的费率中间库在 Copilot Studio 的 Dataverse 里，见 `docs/rate-resolution.md`。
> 这一轮产出的是**对设计假设的验证**，以及几份真的 profile。
