# 设计文档：物流账单自动核对

> 版本 0.1 · 2026-11-17 · 配套调研见 [`research/2026-11-landscape.md`](research/2026-11-landscape.md)
> 来源可靠性：**[A]** 官方文档（Microsoft Learn / Anthropic docs，本文已逐条核对）· **[B]** 开源仓库/论文 · **[C]** 厂商博客（需自验）

---

## 1. 目标与约束

**业务目标**：对一张物流发票做多维度交叉核对——合同价格表、运单实际重量尺寸、官方附加费通告——输出带证据的差异报告。

**范围**：仅**物流费用**。仓储合同结构与计费维度完全不同（储位天数、CBM·月、进出库单位），
是独立的费率模型而非"再加一个 module"，另行设计 → `docs/rate-resolution.md` §1。

**两条硬约束决定了整个架构：**

| | 约束 |
|---|---|
| **C1** | **最终生产平台是 Microsoft Copilot Studio**，这是公司唯一许可的 agent 设施。不是"可能迁"，是"一定迁"。 |
| **C2** | 当前开发与验证在 Claude Code（迭代快、能跑脚本、能做评测）。 |
| **C3** | **自建 MCP server 必须部署在公司服务器内、与外部 Claude 隔绝**（2026-12-01 调研结论）。因此开发/测试侧的 Claude 触达不到生产计算路径。 |

**由 C1 + C2 得出的核心设计原则：**

> **按"双目标"构建，而不是"先做一版 Claude 的，将来再重写"。**
> 每个资产在落笔时就要确定它在 Copilot Studio 里对应什么。不能对应的，要么不做，要么明确标记为"开发期脚手架，不进生产"。

好消息是：经核对官方文档，**这两个平台的契合度比预期高得多**——Copilot Studio 的 Agent Skill 用的就是同一套开放规范（`SKILL.md` + YAML frontmatter + Markdown 指令 + 可选支持文件），MCP 也已 GA。所以真正的迁移成本集中在**数据存储层**和**评测用例格式**，不在领域知识本身。

---

## 2. 架构：四类资产与可移植性评级

把系统拆成四类资产，分别判断可移植性。这张表是本设计文档的核心：

| 资产 | Claude Code 形态 | Copilot Studio 形态 | 可移植性 | 结论 |
|---|---|---|---|---|
| **① 领域知识**（核对流程、各模式检查清单、Incoterm 判断） | `SKILL.md` + `references/*.md` | **Agent Skill**：ZIP 包含 `SKILL.md`（YAML frontmatter）+ 支持文件 **[A]** | ★★★★★ | **同一套规范，几乎可直接上传**。这是最大的利好 |
| **② 确定性计算**（计费重量、附加费、比对、容差） | Python **参考实现**（不进生产） | **Agent flow**（Power Automate 云流）**[A]** | ★★☆☆☆ | 受 C3 所限无法共用一套实现。改为**双实现 + 共享测试向量**作为契约 → `docs/agent-flows.md` §6 |
| **③ 事实数据**（合同价格表、附加费历史快照、运单） | YAML/SQLite 文件 | **Dataverse 表** **[A]** | ★★★☆☆ | 存储要换。费率的录入与审核流程见 `docs/rate-resolution.md` |
| **③′ 合同与费率定位**（别名、优先级、缺口升级） | Python 参考实现 + 向量 | `ResolveCarrier` / `ResolveRate` / `RaiseGap` 三个流 | ★★☆☆☆ | 与 ② 同样的双实现契约。`calc/resolution.py` + `calc/resolution_vectors.yaml` |
| **④ 评测用例** | `claude plugin eval` 的 `evals/` 目录 **[A]** | **Agent Evaluation 测试集** + Power Platform REST API **[A]** | ★★☆☆☆ | 文件格式不通用，但**用例语料（输入发票 + 期望结论）可移植**。按"语料与运行器分离"来组织 |

**一句话架构**：
```
          ┌─────────────────────────────────────────────┐
          │  ① Agent Skill (SKILL.md + references/)      │  ← 两平台通用
          │     只负责：路由 / 追问 / 解释 / 调用工具      │
          └──────────────────┬──────────────────────────┘
                             │ MCP (Streamable HTTP)
          ┌──────────────────▼──────────────────────────┐
          │  ② MCP Server（自托管，确定性计算）            │  ← 两平台通用
          │     chargeable_weight / surcharge_expected   │
          │     / compare_lines / lookup_rate            │
          └──────────────────┬──────────────────────────┘
                             │
          ┌──────────────────▼──────────────────────────┐
          │  ③ 事实层：费率表 · 附加费快照 · 运单          │  ← 需换存储
          │     开发期 SQLite/YAML → 生产 Dataverse       │
          └─────────────────────────────────────────────┘
```

---

## 3. 关键设计决策

### D1 · ~~确定性计算做成 MCP server~~ —— 已于 2026-12-01 作废

> **作废原因（C3）：** 自建 MCP 必须在公司服务器内、与外部 Claude 隔绝。MCP 方案的全部价值
> 在于"一套实现两个平台共用"，而隔绝要求恰好拆掉了这个前提：开发侧的 Claude 连不上生产
> 计算路径，"测试、生产、记录落在一处"做不到。
>
> 下面保留原论证，因为它解释了为什么计算必须离开 prompt —— 这一点在新方案里依然成立，
> 只是载体从 MCP server 换成了 agent flow。

### D1′ · 确定性计算做成 agent flow，用共享测试向量约束 ⭐（现行）

计算放进 Copilot Studio 的 **agent flow**（Power Automate 云流），全部资产以文件形式存在
GitHub，用 `pac copilot` 双向同步。完整设计见 **`docs/agent-flows.md`**。

三个由此产生的要点：

1. **云流没有 `ceiling()` 也没有 `floor()`**。而 0.5 kg 进位和重量档位取最小总价正是 Phase 0
   刚修好的规则，取整写错等于把误判引回来。解法是**全部用整数单位（克、分）运算**，靠
   `div()` 两整数操作数时的截断整除构造精确向上取整 **[A]**。社区流传的两种取整写法都有
   边界缺陷，不能用。
2. **双实现不可避免，于是把它变成可检测的**：`calc/vectors.yaml` 是契约，`calc/reference.py`
   是 Python 参考实现（CI 里 pytest 秒级跑完，不进生产），流里的表达式是人工实现，在租户内
   用同一批向量验收。漂移不能消除，但跑一遍就知道。
3. **参考实现逐步镜像流的整数算法**，不用浮点 —— 否则它预测不了流会算出什么，也就失去了
   作为契约的意义。

### D1″ · 同步走 `pac copilot`，不走 Dataverse Git 集成

| | `pac copilot`（选它） | Dataverse Git 集成 |
|---|---|---|
| 状态 | GA **[A]** | **GitHub 提供方仍是预览**（2026-08-31 起），Azure DevOps 才 GA **[A]** |
| 前置 | pac CLI + 环境权限 | 托管环境 + GitHub App + 私钥存 Azure Key Vault **[A]** |
| 覆盖 | agent 整体：指令、知识文件、**云流**、连接引用 **[A]** | 非托管 solution 组件 **[A]** |

`pac copilot push` 只上传改动部分且含云流；远端同一项也变过时会中止并要求先 `pull` **[A]**。
DEV 用 push 同步，TEST/PROD 用 `pac copilot pack` + `pac solution import`。

### D1-原 · 原 MCP 论证（保留备查）

**理由**：这是唯一能让「计算逻辑」同时服务两个平台的方式。
- Claude Code 侧：直接连本地 MCP server。
- Copilot Studio 侧：MCP 已 GA，从 Tools 页通过 MCP 向导添加，或用 Power Apps 自定义连接器 **[A]**。
- 单元测试、版本管理、审计日志都留在你自己的代码库里，不被任何一个平台绑定。

**反面方案（不采用）**：把计算写成 skill 包里的 Python 脚本。Claude Code 能执行，但 Copilot Studio 的 skill 包虽然"可以包含 scripts" **[A]**，其执行模型与 Claude Code 不同，不能假定等价；且文档明确指出知识源场景下 *"agents can't write and run code"* **[A]**。**计算能力不能依赖平台恩赐。**

### D1‴ · 费率先抽取入库并经人工审核，核对路径只读 approved ⭐（2026-12-02 新增）

几十个物流合同下，**匹配错合同比算错金额更危险**：下游每一步都正常运行，只是建立在错误
前提上。因此设计两条流水线，交汇于**费率中间库**，完整设计见 **`docs/rate-resolution.md`**。

四个要点：

1. **不要每次让模型读合同。** 费率一次性抽取为结构化行、经人工 maker-checker 审核后入库；
   核对路径**只能看到 `approved` 行**。未经审核的费率绝不参与付款判定。
2. **宁可拒绝，不可猜测。** 定位结果只有四种：`resolved` / `ambiguous` / `draft_only` /
   `no_match`。同优先级层内多于一条就升级，**不选最新的、最便宜的、最像的**。
3. **承运商名称用显式别名表，不做模糊匹配。** 发票印的是子公司名，合同签的是集团名；
   一次错误匹配的代价远高于一次人工确认。别名表靠升级流程自然长大。
4. **升级按"缺口"去重，不按发票。** 40 张发票撞同一个到期附件 = 1 个缺口、1 封邮件，
   而不是 40 封。一封一封发的升级流程两周内就会被收件人规则归档。

`no_match` 还会**逐维度放宽一次**以指出缺的是哪一维（最高频的是 `no_rate_for_date`：
附件到期、续签未录），这样升级邮件才写得出有用的话。

### D1⁗ · Excel 按货代写一次 profile，备注转为类型化条件 ⭐（2026-12-13 新增）

实际费率数据以 Excel 为主：各家货代格式不同、RFQ 我方格式但备注差异大、还有散落在文本里的
信息。完整设计见 **`docs/rate-intake.md`**。

三个要点：

1. **不是「蒸馏」，是「转录」。** 蒸馏隐含压缩，而费率表里最要紧的恰恰是看起来像噪声的
   备注。输出要比原文**更结构化**，信息量只增不减。
2. **Excel 的异构性是有界的** —— 货代只有十几家，且每家模板在续签之间稳定。所以**一次性
   写 profile + 之后确定性解析**，而不是每次让模型读单元格。后者会让同一个数字在不同日子
   解析出不同的值，这是费率库绝不能有的性质。profile 指纹不匹配时**停，不退化成
   best-effort 解析** —— 表头偏一行，所有费率挂到错误航线，而输出看起来毫无异常。
3. **备注转为类型化条件，分两个轴求值**：适用性（这票货适不适用）与可主张性（偏离能不能
   判超收）。「以实际订舱价为准」这类费率适用但不可主张，核对结论上限为 ❓。
   **未知绝不等于满足**；无法类型化的备注标 `unparsed` 并保留原文，使该费率不可主张 ——
   理由恰恰是没人机械读过它。

省人力的关键：**评审 profile 是一次性成本，评审费率行是永久性成本**。通道 A 的人力应花在前者。

### D1⁵ · skill 以 Agent Skills 开放标准为准，多宿主只做目录镜像（2026-12-13 新增）

VS Code 的 Copilot agent 模式支持的 **Agent Skills 就是同一套开放标准**（`SKILL.md` +
YAML frontmatter + 同目录支持文件），所以 skill 不需要为任何一个宿主重写，只需要放在
各宿主认的目录里 **[A]**：

| 宿主 | 项目级位置 |
|---|---|
| Copilot | `.github/skills/` |
| Anthropic Claude | `.claude/skills/` |
| OpenAI Codex | `.agents/skills/` |

做法：**`skills/` 为唯一权威源**（评测套件跑的是它），`.github/skills/` 为生成镜像，
由 `tools/sync_skills.py` 维护并在 CI 里校验漂移。不用软链接是因为 git 软链接在
Windows 检出上不可靠，而团队机器是 Windows。

两条值得记的约束 **[A]**：

- `name` 必须与目录名一致、只许小写字母数字连字符、上限 64 字符；**违反会静默加载失败**，
  不报错。同步脚本在同步时就挡掉，而不是等到 VS Code 里查不出来。
- `description` 上限 **1024 字符** —— 比 Copilot Studio 的「单行摘要」宽松得多。
  我们的 182/173 字符两边都过。

**宿主特定字段走 overlay**：`skills/<name>/copilot.yaml` 的键在同步时并入镜像的
frontmatter。这样 `context: fork`（实验性）之类的字段不污染权威源，万一被移除，
删 overlay 重新同步即可。

`rate-librarian` 设了 `context: fork` —— 官方内置的 subagent 机制，skill 在独立上下文里
执行、只把最终结果返回父 agent。这正好是 `docs/rate-intake.md` §5 要的那个「逐份文档抽取」。

### D2 · `SKILL.md` 的 description 必须是一行短句 ⭐

**现状问题**：当前 `description` 是 **821 字符、5 句话**。Copilot Studio 的 skill 加载有硬性校验，*"Description too long — The effective description is longer than the model-facing catalog can accept"* 会导致**该 skill 被静默跳过**（agent 其余部分照常加载）**[A]**。

**这里有真实张力**：Claude 侧的最佳实践鼓励在 description 里写足触发条件；Copilot Studio 要求单行摘要。

**解法**：
- frontmatter `description`：一行，≤200 字符，只说"是什么 + 何时用"。
- 触发细节（DHL/FedEx/顺丰、"check the invoice"、chargeable weight 等）移到正文开头的 `## When to use this skill` 一节。两个平台的编排器都读正文。

同时要满足的其他加载期校验 **[A]**：`name` 非空且唯一、UTF-8 **无 BOM**、frontmatter 是合法 YAML（含冒号的值要加引号）。

### D3 · 费率表绝不作为 XLSX 知识源

Copilot Studio 文档明确：*"While you can add structured files, such as XLSX files from SharePoint, agents can't write and run code. Responses to analytical questions might not be optimal."* **[A]**
且 SharePoint 列表查询**只返回前 2,048 行** **[A]**——一份完整的快递分区费率表轻易超过这个量。

→ 费率表走 **Dataverse 表**或由 MCP server 持有，通过 `lookup_rate(carrier, lane, date, weight)` 这样的**精确查询工具**访问。
→ 这也印证了调研结论：**费率查询是结构化查询，不是 RAG**。向量检索只留给"合同条款原文"这类自由文本。

### D4 · 不依赖任何 Claude Code 专有能力

开发期可以用，但不能进入生产路径：

| 不可依赖 | 替代 |
|---|---|
| Bash / 任意命令执行 | MCP tool |
| 本地文件系统读写 | MCP tool 参数与返回值 / Dataverse |
| 子 agent（Agent tool） | Copilot Studio 的 connected agents / task agents（语义不同，不要预设等价） |
| 终端输出格式 | 结构化返回 + 平台自己的呈现 |

### D5 · 报告输出不强制 JSON

Copilot Studio 指引：强制刚性输出格式（如 *"respond only in JSON"*）会**压掉 agent 的引用标记（citation markers）** **[C，社区转述官方指引]**。而证据引用正是审计场景的硬需求。

→ 报告主体用 Markdown 表格（当前 SKILL.md 的模板方向是对的），需要机器可读时，由 ②的 MCP tool 返回结构化结果，而不是让 agent 吐 JSON。

### D6 · 规则与容差外置为数据文件

容差（0.5kg / 1% / 2%）、重量档位、各承运商除数、附加费口径，全部放进 ③，由 ② 读取。
两个好处：(a) 改规则不动 skill 文本，不触发重新评测全集；(b) 不同客户/合同可以带不同参数。

---

### D1⁶ · 站点(地址)是独立维度,不与法人实体合并 ⭐(2026-12-22 新增)

**背景。** 真实费率表上,同一个法人、同一个港对、同一个有效期,
`FCL_Wuxi-CN-NSA-IN-DP` 与 `FCL_Shanghai-CN-NSA-IN-DP` 的 20FT 提货费相差
**USD 61.50**。`entity_id` 和港对都分不开这两行 —— 于是它们表现为「同一条航线
自己和自己重叠」。货代在报价前一定要地址,原因就在这里:决定前段拖车价的是**提货
地址**,不是法人,也不是港口。

**决策。** 站点是自己的一个维度,由 `calc/sites.py` 定义,不并入 `entity_id`。

| | 回答什么 | 谁需要 |
|---|---|---|
| `entity_id` | 账开给谁、谁付 | AP 对账、合同主体 |
| `site_id` | 货从哪个点出、到哪个点 | 定价 |

两者不可互相替代:一个法人下有多个厂区,一个厂区也可能被集团内两个法人共用。
抽取行里的 `payor_as_written` 字段证实 `entity_id` 现在承载的就是**付款方**。

**身份判断的方式,与 `resolution.normalize` 一致:机械噪音机械处理,映射由人确认
一次,写在 YAML 里,绝不模糊匹配。** 归一化掉大小写、空白、逗号句点、
`Road`/`Rd` 这类整词缩写;**括号不剥** —— `(Bonded)` 是身份不是噪音。

**最重要的一条:歧义必须拒绝,不能挑一个。** 若 `Shanghai` 同时被
`cn_shanghai_01` 和 `cn_shanghai_bonded` 认领,`resolve_site` 抛
`SiteAmbiguous`。挑任意一个都会把另一个点发出的货**静默**计错价,而下游没有任何
检查能发现。注册表因此宁可少登记一条别名,让它成为一个缺口。

**只有起运点进键,目的点不进。** 这不是「先做一半」,是模型上就只有一个点:很多航线
是 **CIF 条款**,卖方义务止于目的港,**根本不存在目的门点地址**。硬给一个目的
`site_id` 等于编造一个现实里没有的东西。

`MATCH_DIMENSIONS` 因此成为
`(carrier_id, entity_id, service, lane_key, origin_site_id, currency)`。

**迁移是逐行的,不是一次切换。** `origin_site_id` 默认 `None`:

| 行 | 发票 | 结果 |
|---|---|---|
| 无站点 | 无站点 | 照常匹配 —— 站点出现之前写的行继续可用 |
| 有站点 | 该站点 | 匹配 |
| 有站点 | **无站点** | **缺口 `no_origin_site`**,不是任选一个 |
| 有站点 | 别的站点 | 缺口 `no_origin_site` |

第三行是整件事的关键。一条航线上一旦有了 Wuxi 和 Shanghai 两个价,而发票没说从哪
提的货,**挑任意一个都会把另一个点发出的货计错价,且下游无法察觉**。所以它必须升级。
`RELAX_ORDER` 把 `origin_site_id` 排在 `lane_key` 之后,升级信息会直接点名这个维度
并列出候选。

代价要讲清楚:**给一条航线加站点,就等于要求发票侧也能给出站点**。所以注册表和发票
侧的地址解析必须一条航线一条航线地同步推进,不能先在费率侧铺开。

### D1⁷ · 货物事实来自单证集,不来自被审的那张账单 ⭐(2026-12-22 新增)

**背景。** 运费发票常常是整个文件夹里最单薄的一份。重量、尺寸、件数、Incoterm、
发货人地址都在**商业发票、装箱单、AWB/BL、PO** 上 —— 所以运费发票自己没写的东西
照样能核,D1⁶ 的 `origin_site_id` 也从这些单证来。

> **更正(2026-12-29,第一张真实发票试跑后)。** 这里原来写的是从**发货人栏**取站点,
> 那是错的。发货人是**法律主体**:直运时它可能是另一个国家的销售公司或总部,而货从工厂
> 或包装商那里提走。站点只能取自**提货地**(装箱单的 "shipped from",其次 B/L 的收货地),
> 见 `calc/shipment.py` 的 `origin_site`。两份单证按**解析出的站点**比,不按文字比。

**两条规则。**

**① 被审的那张单不能作为关于它自己的证据。** 从运费发票读出计费重量,再拿运费发票
去「核对」它,每次都通过,什么也没验证。所以运费发票与承运商对账单是 `claim` 角色,
**在任何字段的阶梯上都不出现**,`load_precedence` 会拒绝把它写进阶梯的表。只有它一份
提到的字段,结论是 `claim_only`(不是错,但也绝不是验证过)。

**② 单证不一致时不静默挑一个。** 要么该字段的阶梯说清谁有权裁决,要么该字段的不一致
**本身就是发现**。装箱单 980 kg 对 AWB 1050 kg:阶梯裁定承运商称重是可计费的那个,
**但 70 kg 的差异仍然作为 finding 报出** —— 复磅和录错在这里长得一模一样,而只有一种
该我们付。

**阶梯按字段定,写成数据**(`config/document-precedence.yaml`),因为它是会随承运商合同
变的商业判断,必须让谈合同的人能看能改,而不是埋在函数体里:

| 字段 | 规则 | 理由 |
|---|---|---|
| `gross_weight_kg` | 承运商称重 > 货主申报 | 承运商按自己称的计费 |
| `chargeable_weight_kg` | **只认承运商** | 它是算出来的,重算它就是审计本身 |
| `incoterm` | **must_agree** | PO 是**约定**,商业发票是**已执行**。不一致不是算错钱,是**这笔费用该不该进我方账** |
| `shipper_address` | **只认货主单证** | 承运商单证的地址栏是货代堆场。它只说明谁是发货人,**不用来定站点** |
| `pickup_address` | 装箱单 > B/L 收货地 | 定 `origin_site_id`。港到港订舱时 B/L 收货地只是港口,所以排后面 |

`incoterm` 那一行是这里**最贵的一类错误**,而且其他任何检查都够不到它。

## 4. Copilot Studio 落地细节（已核对官方文档）

### 4.1 Harness 选择：Microsoft Copilot harness

Copilot Studio 现在有三种 harness（运行时）**[A]**。本项目应选 **Microsoft Copilot harness**，官方给出的适用场景几乎就是本项目的原题：

> *"It's the best fit for scenarios such as an accounts payable process, where an agent or workflow reads invoices, matches them to purchase orders, and routes exceptions for approval."* **[A]**

该 harness 的相关能力：目标分解与多步推理、跨 connectors/knowledge/MCP/connected agents 调工具、步骤失败后重试与换路径、原生读写 Word/Excel/PowerPoint/PDF、支持 skills 与 memory、沙箱执行。计费为 **Copilot Credits（按用量）** **[A]**。

> ⚠️ 文档正在换代：部分页面（配额、模型选择、MCP）标注 *"applies to … the standard harness"*，而 skills 页面说 skill 定义适用于 Microsoft Copilot harness **[A]**。**落地前必须在目标租户里实测确认**哪些配额与功能对所选 harness 生效。

### 4.2 ~~MCP 接入~~（已作废，保留备查）

> 受 C3 所限不再采用，见 D1。以下事实仍然准确，若将来隔绝要求放宽可直接复用。

| 项 | 事实 **[A]** |
|---|---|
| 传输 | **仅 Streamable**。SSE 自 2025-08 起不再支持 |
| 接入方式 | Tools 页 → Add a tool → Model Context Protocol（MCP 向导，推荐）；或 Power Apps 自定义连接器 |
| 自定义连接器标记 | OpenAPI schema 中 `x-ms-agentic-protocol: mcp-streamable-1.0`，`operationId: InvokeMCP` |
| 认证 | None / **API key** / **OAuth 2.0**（Dynamic discovery(DCR) / Dynamic / Manual 三种） |
| 原语支持 | **Tools 与 Resources**。⚠️ *Resource 必须被配置为某个 tool 的输出*才能被 agent 使用 |
| 工具粒度控制 | 可关掉 `Allow all`，逐个工具开关；关掉后新增工具默认关闭 |
| 企业注册路径 | 也可用 **Agent 365 CLI** 注册 BYO MCP server → M365 管理中心审批 + Entra 授权 → 最多 **30 分钟**后出现在环境中 |
| **治理（重要）** | **MCP 走 Power Platform 连接器通道，因此受 DLP 数据策略管控**。这对"公司许可的设施"是加分项：安全团队能用现有策略管住它 |
| 定制限制 | 不能在 Copilot Studio 里覆写 MCP 工具的描述或输入配置 **[C]** |
| 私网 | 社区反馈：无法直连部署在 Azure 私有网络内的自建 MCP server **[C，需与 IT 确认]** |

**→ 对我们的影响**：MCP server 必须**公网可达 + Streamable HTTP + API key 或 OAuth2**。这是一个需要尽早和公司 IT/安全确认的前置条件，建议在 Phase 1 就确认，不要等到 Phase 4。

### 4.3 配额与限制（会影响设计的）**[A]**

| 项 | 限制 | 对本项目的含义 |
|---|---|---|
| Skills | 100 / agent | 充裕 |
| 知识源 | 500（所有类型合计） | 充裕 |
| 上传文件 | 512 MB / 个，500 个 | 充裕 |
| Topics | 1,000 / agent | 不用 topics 路线，无影响 |
| **连接器负载** | **5 MB**（GCC 450 KB） | ⚠️ MCP 单次返回不能超过。多票批量对账要**分页返回** |
| 消息 + 工具响应 | 受所选模型上下文窗口限制 | ⚠️ 不要把整份费率表塞进工具返回值，只返回命中的那几行 |
| 模型流式响应 | **5 分钟超时**，不可配置 | ⚠️ 单票核对要在 5 分钟内完成；重活推到 MCP server 异步 |
| SharePoint | 生成式编排下 **25 个站点 URL**；无 M365 Copilot 许可时 **>7 MB 文件不能用于生成答案**；列表只读**前 2,048 行** | 见 D3 |

### 4.4 模型

Copilot Studio 的模型列表里 **Claude Sonnet 4.6（General）、Claude Opus 4.6 / 4.7（Deep）均为 GA** **[A]**，另可添加来自 Anthropic / xAI / Mistral 的**外部模型**作为主模型 **[A]**。

→ **这进一步降低迁移风险**：在 Claude 上调好的指令，到 Copilot Studio 可以跑在同族模型上，行为漂移小于换模型厂商。
→ ⚠️ 但多数 Claude 条目标注 **cross-geo**（*"data might be processed outside your region"*）**[A]**，且外部模型托管在 Microsoft 管理边界之外、适用 Anthropic 自己的服务条款 **[C]**。**发票含商业敏感信息，这一条必须先过公司合规。**

### 4.5 评测（④的落地路径）

Copilot Studio 内置 **Agent Evaluation**，测试方法有 8 种 **[A]**：

| 方法 | 打分 | 对我们的用途 |
|---|---|---|
| Exact match | 通过/失败 | **金额、重量等数字字段的首选**——确定性 |
| Keyword match | 通过/失败 | 检查报告里出现了预期的差异项 |
| **Tool use** | 通过/失败 | **验证是否真的调了 MCP 计算工具**（对应 Claude 侧的 `tool_used` grader） |
| Compare meaning / Text similarity | 0-100% | 结论措辞的相似度 |
| Custom | 通过/失败 | 自定义判定标准与标签（对应 Claude 侧的 `llm` grader） |
| General quality / Content safety | 100% / 通过失败 | 本场景次要 |

**CI/CD**：通过 **Power Platform REST API** 自动跑评测 **[A]**：
```
GET  /copilotstudio/environments/{envId}/bots/{botId}/api/makerevaluation/testsets?api-version=2024-10-01
POST /copilotstudio/environments/{envId}/bots/{botId}/api/makerevaluation/testsets/{testSetId}/run?api-version=2024-10-01
```
异步执行，返回 `runId` 再取结果；可用 `mcsConnectionId` 指定用户身份跑（不传则无认证运行）**[A]**。

**两侧 grader 的对应关系**（这是"用例语料可移植"的具体含义）：

| Claude `claude plugin eval` | Copilot Studio Agent Evaluation |
|---|---|
| `regex` grader | Keyword match / Exact match |
| `tool_used` grader | Tool use |
| `llm` grader | Custom（自定义指令 + 标签） |
| **no-plugin baseline（Δ）** | **无等价物** ← 见 §5 |

> ⚠️ 社区提到测试集上限 100 条用例、结果 89 天后过期 **[C，未在官方页核实]**。若为真，**基线导出必须存在 Copilot Studio 之外**——这也正是"语料与运行器分离"的另一个理由。

---

## 5. 明确不可移植的部分

诚实列出来，避免将来惊讶：

1. **`claude plugin eval` 的 no-plugin baseline（Δ）** —— Copilot Studio 没有"不加载 skill 跑一遍"的对照。
   → **趁现在在 Claude Code 上把 Δ 测出来并存档**。这是回答"这些指令到底有没有用"的唯一窗口，迁移后就没有了。
2. **Bash / 任意脚本执行** —— 见 D4。
3. **`claude plugin eval` 的 3 次重跑机制** —— Copilot Studio 侧需自己循环调 REST API 多跑几轮再取均值（官方评测指引本身也建议多跑取平均 **[C]**）。
4. **子 agent 编排语义** —— 两边概念不等价，不要跨平台复用编排假设。
5. **生产计算逻辑无法在租户外执行**（C3 的直接代价）。`claude plugin eval` 测的是 skill 的
   判断，`calc/` 的 pytest 测的是规则，**但两者都测不到生产流本身**。流的最终验收只能在
   租户内用同一批向量做。把这一点写明，比假装 CI 覆盖了生产路径要好。

---

## 6. 路线图（已按 Copilot Studio 约束重排）

与 `research/2026-11-landscape.md` §7 的差异：**MCP server 提前，Copilot Studio 前置条件确认提前。**

**Phase 0 — 止血（1–2 天）** ✅ 2026-11-18 完成
- [x] 修海运 BAF 口径（per TEU / per CBM，非百分比）· 另把 CAF 单独拆出（CAF 确实是百分比）
- [x] 修空运 FSC 口径（per kg / percent 可配置）· 另修正 express FSC 的「适用基数」问题
- [x] 补 0.5 kg 进位与重量档位，理清与容差的关系 → 新增共用文件 `references/weight-rules.md`
- [x] **按 D2 改 `description` 为单行**（182 字符），触发细节移入正文 `## When to Use This Skill`

**Phase 1 — 测试基建 + 前置条件确认（1 周）** ✅ 2026-11-18 完成
- [x] 评测套件：**12 个**用例（3 正常 / 6 对抗 / 2 负样本 / 1 非触发）→ `evals/`
- [x] **跑出 Δ 并存档** → `evals/baseline/2026-11-18-baseline.md`，**平均 Δ +0.32**，12 个用例中 10 个满分。另存了修复前那一轮（`-pre-fix.md`），它是抓出 §D1 缺陷的记录
- [x] 平台中立语料 `evals/corpus/*.yaml` + 适配器 `evals/build.py`（Copilot Studio 适配器待 Phase 4）
- [x] 三个前置问题已写成可直接发出的文档 → `docs/copilot-studio-prerequisites.md`。**⚠️ 仍待 IT/安全答复**，其中第 1 条决定 Phase 2 怎么写

**Phase 2 — 计算层：agent flow + 共享向量（2–3 周）**
- [x] 流设计定稿 → `docs/agent-flows.md`（7 个流、整数运算约定、逐个契约）
- [x] 共享测试向量 → `calc/vectors.yaml`（37 条向量，与 eval 用例互相链接）
- [x] Python 参考实现 + pytest → `calc/reference.py`、`calc/test_reference.py`（66 项，0.07 秒）
- [ ] Dataverse 表建模（`RateCard` / `RateBreak` / `SurchargeNotice` / `AuditRun` / `AuditLine`）
- [ ] 在 Copilot Studio DEV 实现 7 个流，**逐条向量验收** → 产出 `docs/flow-acceptance.md`
- [ ] SKILL.md 瘦身为"路由 + 追问 + 解释"，计算全部委托给流
- [ ] `pac copilot clone` 建立工作区，纳入仓库；**首次 clone 后比对本地与 UI**，确认 skill 与流都在
- [ ] **返回值分页**，单次 < 5 MB（§4.3）

**Phase 2.5 — 费率中间库与定位（2026-12-02 新增，与 Phase 2 并行）**
- [x] 定位与升级流程设计 → `docs/rate-resolution.md`
- [x] 定位规则参考实现 + 向量 → `calc/resolution.py`、`calc/resolution_vectors.yaml`
- [x] 未审核的重叠行参与竞争；候选金额全同时自动了结 → `docs/rate-resolution.md` §6.3.1–6.3.2
- [x] 航线规范化 + 向量 → `calc/lanes.py`、`calc/lane_vectors.yaml`（合计 **118 项 pytest，0.11 秒**）
- [x] `pac copilot` 安装与同步手册 → `docs/pac-copilot-setup.md`
- [x] Dataverse 建表**规格**（14 张表、列、约束、视图）→ `dataverse/tables.yaml`；在租户里建表仍待 1c 权限
- [x] Rate Librarian **skill** → `skills/rate-librarian/`（SKILL.md + 4 个 reference，590 行）
- [ ] 把它配成 connected agent + 审核界面（需租户）
- [ ] `ResolveCarrier` / `ResolveRate` / `RaiseGap` 三个流
- [x] 升级邮件**文案**（4 类模板 + 按 reason 的 detail 文案）→ `docs/escalation-templates.md`
- [ ] 邮件流实现（需租户）
- [x] 采集设计（三条进料通道、profile 机制、条件类型表）→ `docs/rate-intake.md`
- [x] 条件求值参考实现 + 向量 → `calc/conditions.py`、`calc/condition_vectors.yaml`
- [x] forwarder profile schema + 示例 → `forwarder-profiles/`
- [ ] **待你提供 2–3 份真实货代 Excel 与 10–20 条真实备注原文**（见 `rate-intake.md` §8）
- [ ] 首轮合同录入：按发票量排序，先覆盖前 80%

**Phase 2.6 — 货物单证事实层（2026-12-22 新增）**
- [x] 单证角色、按字段的优先级阶梯、冲突不静默裁决 → `calc/shipment.py`、`config/document-precedence.yaml`、`calc/shipment_vectors.yaml`（32 项）
- [ ] Dataverse 表 `Shipment` / `ShipmentDocument` / `ShipmentFact`（逐字段存出处，让判定可追溯）
- [ ] `ExtractShipmentFacts` 流：从商业发票 / 装箱单 / AWB / BL / PO 取值，落 `ShipmentFact`
- [x] 提货地 → `origin_site_id`（**不是** `shipper_address`）→ `calc/shipment.py` 的 `origin_site`
- [x] 先核报价单本身:逐行乘法、换算、合计,港口、箱型箱量、有效期 → `calc/quote_check.py`、`calc/quote_vectors.yaml`
- [ ] PO 接入：只回答「Incoterm 是否与约定一致」，不参与计费核对

**Phase 3 — 事实层（1 个月+）**
- [ ] 附加费快照表（**按运单日期查历史值**）
- [ ] EIA API 接入（美国陆运 FSC 的确定性验证）
- [ ] 重复计费检测（需跨发票持久化）
- [ ] 承运商 rating API 作为第二意见（明确标注 indicative）

**Phase 4 — Copilot Studio 落地（预留 2–4 周，含审批等待）**
- [ ] 在目标租户建 Microsoft Copilot harness agent
- [ ] 上传 skill（`SKILL.md` + `references/`），验证加载期校验全过
- [ ] GitHub Actions 跑 `pac`：合并到 main 即部署到 TEST
- [ ] 费率表迁入 Dataverse
- [ ] 用例语料导入 Agent Evaluation 测试集，接 Power Platform REST API 进 CI
- [ ] 进 Dataverse solution，走 环境管道（dev → test → prod）
- [ ] **对账**：同一批用例在两个平台的结论差异逐条解释清楚，再切换

**Phase 5 — 闭环与规模化**：争议函 → credit note 跟踪 → 关闭；月结批量；仓储账单 module。

---

## 7. 对现有仓库的改造动作

| # | 动作 | 为什么 | 阶段 |
|---|---|---|---|
| 1 | ~~`description` 改单行，触发细节进正文~~ ✅ | Copilot Studio 会静默跳过超长 description 的 skill | P0 |
| 2 | ~~确认 `SKILL.md` 为 UTF-8 无 BOM、frontmatter 合法 YAML~~ ✅ 已验证（无 BOM、无 CRLF、frontmatter 为合法 key: value 映射、description 无需加引号） | 加载期校验 | P0 |
| 3 | ~~修 BAF / FSC 口径~~ ✅ | 结论会算错 | P0 |
| 4 | 把容差与承运商参数抽到 `config/tolerances.yaml`、`config/carriers.yaml` | D6 | P1 |
| 5 | ~~新增 `mcp-server/`~~ → 改为 `calc/`（参考实现 + 向量）与流定义 | D1′ | P2 |
| 6 | ~~把 `<!-- RAG_HOOK -->` 改名为 `<!-- RATE_LOOKUP -->`~~ ✅ 随 P0 一并完成（重写这些段落时顺手做了）；`CONTRACT_CLAUSE_RAG` 待实际有合同条款检索需求时再加 | 费率查询不是 RAG；也对应 Dataverse vs 知识源两种落地 | P2 |
| 7 | `evals/corpus/` 平台中立语料 + 各平台 runner 适配 | ④的可移植性只能这样拿到 | P1 |
| 8 | ~~README 增加"目标平台：Copilot Studio"说明~~ ✅ | 让后来人不写进不可移植的依赖 | P0 |

---

## 8. 风险

| 风险 | 影响 | 应对 |
|---|---|---|
| ~~MCP server 无法从公司网络暴露~~ | **已发生**（C3）。方案已切换为 agent flow，见 D1′ | 已处理 |
| **云流取整写错** | 0.5 kg 进位与重量档位误判重新出现，正是 Phase 0 刚修掉的那类错误 | 全整数运算 + `calc/vectors.yaml` 边界向量（含"恰为整数倍不得多进一档"）；流在租户内必须逐条过这批向量 |
| **两套实现漂移** | 参考实现过了、生产流算错，或反之 | 向量是唯一事实源，改规则必须先改向量；每次改流都重跑一遍验收。漂移不能消除，只能可检测 |
| **合同匹配错误** | 整张发票结论错误，且看起来完全正常 | 四种定位结果 + 绝不 tie-break + 显式别名表；`calc/resolution_vectors.yaml` 里专门有断言"同层两条无论顺序都保持 ambiguous" |
| **几十个合同的首轮录入工作量** | 大量发票一开始都会撞升级流程 | 按发票量排序分批录入，先覆盖发票量前 80% 的合同，其余靠升级流程自然驱动 |
| **Task agent 仅限 early release 环境** **[A]** | 逐份文档抽取的方案不可用 | 降级为在 flow 里对文档分段循环调用 prompt；见 `docs/rate-resolution.md` §8.1 |
| **`pac copilot` 对较新组件往返不完整**（官方未保证 skills 等）**[C]** | 同步丢东西且不易察觉 | 首次 clone 后人工比对本地文件与 UI；把这一步写进 Phase 2 清单 |
| Claude 模型 cross-geo 不过合规 | 需换 GPT 系模型，指令行为会漂移 | 评测语料已就位的话，换模型只是重跑一遍；这是 Phase 1 做评测的另一个理由 |
| Copilot Studio 文档正在换代（harness/workflows 概念重命名） | 按文档设计的细节可能过时 | 所有配额与功能**在目标租户实测确认**；本文档每条事实都标了来源与核对日期 |
| Copilot Credits 成本不可控 | 预算问题 | 官方支持 pay-as-you-go credit 上限 **[C]**；评测本身也消耗 credits **[A]**，CI 频率要控制 |
| 测试集 100 条上限 / 结果 89 天过期（未核实）**[C]** | 基线丢失 | 语料与基线导出都存在仓库里 |
| 发票含商业与个人敏感信息 | 合规 | 测试数据脱敏；黄金集不进公共仓库；DLP 策略覆盖 MCP 连接器 |

---

## 9. 来源

**Microsoft 官方（本文已逐页核对，核对日期 2026-11-17）**
- [Choose a harness](https://learn.microsoft.com/en-us/microsoft-copilot-studio/harnesses-overview)
- [Agent skills overview](https://learn.microsoft.com/en-us/microsoft-copilot-studio/agents-experience/skills-overview) · [Create a skill](https://learn.microsoft.com/en-us/microsoft-copilot-studio/agents-experience/skills-create) · [Add an existing skill（含接受格式与加载期校验）](https://learn.microsoft.com/en-us/microsoft-copilot-studio/agents-experience/skills-add-existing)
- [Connect your agent to an existing MCP server](https://learn.microsoft.com/en-us/microsoft-copilot-studio/mcp-add-existing-server-to-agent) · [Add tools and resources from an MCP server](https://learn.microsoft.com/en-us/microsoft-copilot-studio/mcp-add-components-to-agent)
- [Quotas and limits](https://learn.microsoft.com/en-us/microsoft-copilot-studio/requirements-quotas)
- [Select the agent's AI model（模型与区域可用性）](https://learn.microsoft.com/en-us/microsoft-copilot-studio/authoring-select-agent-model)
- [Agent evaluation test methods](https://learn.microsoft.com/en-us/microsoft-copilot-studio/analytics-agent-evaluation-overview) · [Automate evaluations with Power Platform API](https://learn.microsoft.com/en-us/microsoft-copilot-studio/analytics-agent-evaluation-rest-api)
- [Security and governance](https://learn.microsoft.com/en-us/microsoft-copilot-studio/security-and-governance) · [Solutions overview (ALM)](https://learn.microsoft.com/en-us/microsoft-copilot-studio/authoring-solutions-overview)
- [MCP is now GA in Copilot Studio（公告）](https://www.microsoft.com/en-us/copilot/blog/copilot-studio/model-context-protocol-mcp-is-now-generally-available-in-microsoft-copilot-studio/)
- [Expanding model choice in Microsoft 365 Copilot](https://www.microsoft.com/en-us/microsoft-365/blog/2025/09/24/expanding-model-choice-in-microsoft-365-copilot/)

**Anthropic 官方**
- [Test plugins with evals](https://code.claude.com/docs/en/plugin-evals) · [Agent Skills](https://code.claude.com/docs/en/skills) · [anthropics/skills（含 `spec/`）](https://github.com/anthropics/skills)

**其他** —— 领域与开源生态来源见 [`research/2026-11-landscape.md`](research/2026-11-landscape.md) §9。
