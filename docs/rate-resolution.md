# 费率定位与升级流程设计

> 版本 0.1 · 2026-12-02 · 配套 `docs/agent-flows.md`（计算层）与 `design.md`（总体架构）
> 事实依据已核对 Microsoft Learn（2026-12-02），逐条标注。

---

## 0. 为什么这块比计算更容易出错

计算错了，差异金额不对。**合同匹配错了，整张发票的结论都是错的 —— 而且是自信的错。**
它和"用错计费基数"属于同一类失败：下游每一步都正常运行，只是建立在错误的前提上。

几十个物流合同意味着：同一个承运商可能有多份合同（不同法人实体、不同模式、不同有效期），
同一条航线可能同时存在年度协议价与临时报价，而发票上印的承运商名称往往是某个子公司。

所以这套设计的第一原则是：

> **宁可拒绝，不可猜测。** 定位不唯一就升级，不选"最像的那个"，不选"最新的那个"，
> 更不选"最便宜的那个"。

---

## 1. 范围：仓储与物流分开

| | 物流（本文范围） | 仓储（另行设计） |
|---|---|---|
| 合同结构 | 主协议 + 费率附件 + 修订 + 临时报价 | 主协议 + 费率表 + 服务水平附件 |
| 计费维度 | 航线、服务、重量档位 / 箱型 / CBM、附加费 | 储位天数、CBM·月、进出库单位、增值服务 |
| 定位键 | 承运商 + 实体 + 模式 + 航线 + 运单日期 | 仓库 + 实体 + 期间 |
| 时间维度 | 按**运单日期**定位 | 按**账期**定位 |

两者的费率维度几乎没有交集，**不能共用一张费率表**。因此：

- 合同与费率表都带 `domain` 列（`logistics` / `warehouse`），当前只实现 `logistics`
- 仓储不是"再加一个 module"，而是一套独立的费率模型与定位规则 → `references/extension-points.md`
- 本文后续只讨论物流

---

## 2. 整体流程

两条流水线，交汇于**费率中间库**。左侧是录入（低频、有人把关），右侧是核对（高频、尽量自动）。

```
【录入流水线 —— 低频，必须有人审核】

  合同 / 费率附件 / 报价单 (PDF, Excel)
            │
            ▼
   ① 抽取  Rate Librarian agent（+ task agent 逐份文档）
            │  产出 DRAFT 行，每行带出处：文档、页码、原文片段
            ▼
   ② 审核  人工 maker-checker（录入人 ≠ 审核人）
            │  approve / reject，留审核人与时间
            ▼
   ③ 入库  ████ 费率中间库 (Dataverse) ████   ← 只有 approved 行对核对可见
                        ▲
【核对流水线 —— 高频，自动】      │
                                  │
  物流发票 ──▶ ④ 定位合同 ──▶ ⑤ 定位费率 ──┤
                   │              │
                   │              ├─ 唯一命中 ──▶ ⑥ 计算与比对 ──▶ ⑦ 报告 + 落档
                   │              │
                   └──────────────┴─ 0 条 / 多条 / 仅 draft
                                            │
                                            ▼
                                  ⑧ 升级流程（去重 → 邮件 → 跟踪）
                                            │
                                  发票置为 PARKED，不批不拒
```

**关键控制点**：核对路径**只能看到 approved 行**。未经审核的费率绝不参与判定 ——
否则抽取模型的一个读数错误会直接变成一个付款决定。

---

## 3. ① 抽取：从原文档到 DRAFT 行

### 3.1 为什么必须先抽取成结构化数据，而不是每次让模型读合同

你的判断是对的，理由有三条：

1. **可回归。** 费率一旦是结构化行，就能被查询、被比对、被测试。每次重读 PDF 则每次结果
   可能不同，而且无法回答"上个月我们是按哪个费率核的"。
2. **可审核。** 抽取只做一次并经人工确认；重读则等于每张发票都在重新做一次未经审核的抽取。
3. **精确查询不是检索。** 费率定位的参数是精确的（承运商、航线、箱型、生效日区间），
   这是键值查询，不是语义检索。向量检索会返回"看起来很像"的邻居 ——
   对一个即将拿去跟承运商争的数字，这是最糟的失败方式。

### 3.2 DRAFT 行必须携带的出处

每一行费率都要能回答"这个数字是从哪来的"：

| 列 | 内容 |
|---|---|
| `source_document` | 文件名 + 文档哈希（防止文档被换掉而费率还在） |
| `source_page` | 页码 |
| `source_text` | 该费率在原文中的**原始片段**，照抄不改写 |
| `extracted_by` | 模型标识 + 抽取时间 |
| `extraction_confidence` | 模型自评；低于阈值的行强制走人工逐条确认 |

`source_text` 是最有用的一列。审核时不必翻原文件就能核对，争议时也能直接引用。

### 3.3 抽取的难点，以及对应处置

| 难点 | 处置 |
|---|---|
| 航线粒度各模式不同（快递按分区、海运按港口对、空运按机场对） | 费率行带 `lane_type`（`zone` / `port_pair` / `airport_pair` / `global`）与 `lane_key`；抽取时必须确定 lane_type，确定不了则置 draft 并标注 |
| 一份附件里混着多个服务、多个币种 | 抽取产出多行，每行单一服务 + 单一币种；不允许"一行覆盖多种" |
| 重量档位以表格形式给出，边界写法不一（"45kg+" / ">45kg" / "45–99kg"） | 统一规范化为 `min_kg` 单边界，`RateBreak` 表；规范化规则写进抽取提示并有测试向量 |
| 修订件只改几行 | 修订**不覆盖原行**，新增行 + 把被取代的行置 `superseded`，保留历史。按运单日期查历史值依赖这一点 |
| 附加费口径散落在正文条款里 | 单独抽到 `SurchargeNotice`，**`basis` 列不可为空**（见 `agent-flows.md` §4.3） |
| 扫描件、手写批注 | 低置信度 → 强制人工；不要让模型硬读 |

---

## 4. ② 审核：maker-checker

| 规则 | 说明 |
|---|---|
| 录入人 ≠ 审核人 | 抽取由 agent 发起、由人提交；审核必须是另一个人 |
| 逐行 approve | 不允许"整份附件一键通过"。一份附件几十行，一键通过等于没审 |
| 审核留痕 | `reviewed_by`、`reviewed_on`、`review_note` |
| 拒绝要给原因 | `rejected` 行保留，并反馈给抽取环节，用于改进提示 |
| 生效日区间重叠即拒 | 同一 `(carrier, entity, service, lane_key, container/break)` 下区间重叠是数据错误，审核时就要挡掉，而不是留给定位阶段去纠缠 |

状态机：

```
draft ──提交──▶ in_review ──approve──▶ approved ──被修订──▶ superseded
                     │                     │
                     └──reject──▶ rejected └──到期──▶ expired
```

只有 `approved` 且 `运单日期 ∈ [effective_from, effective_to]` 的行参与定位。

---

## 5. ④ 定位合同

### 5.1 定位键，按强度排序

| 强度 | 键 | 说明 |
|---|---|---|
| 1 | 发票上印的**报价单 / RFQ 编号** | 直接命中临时报价，优先级最高（见 §6.2） |
| 2 | **承运商账号 + 我方法人实体** | 账号是承运商侧的强键，几十个合同里通常能唯一定位 |
| 3 | 规范化承运商 + 我方实体 + 模式 | 候选集，再按日期与航线过滤 |

### 5.2 承运商名称规范化（几十个合同的真正痛点）

发票上印的是 "DHL Express (Hong Kong) Limited"，合同签的是 "DHL Express"。
硬匹配必然失败，模糊匹配必然出错。做法是显式别名表：

```
CarrierAlias:  as_billed_name (原样)  →  carrier_id
```

- 命中别名表 → 得到 `carrier_id`
- 未命中 → **升级 `no_carrier_alias`**，由人确认后新增一条别名
- 别名表就是这样长大的；**不要让模型做模糊匹配**，一次错误匹配的代价远高于一次人工确认

> 同理，我方法人实体也要有别名表（发票上的 "Bill to" 写法不统一）。

---

## 5b. 站点识别:地址定价,实体收款

法人实体不定价。决定前段拖车的是**提货地址**:真实卡上 Wuxi 与 Shanghai 同实体、
同港对、同有效期,20FT 提货费差 USD 61.50。所以站点是独立维度,见 design.md D1⁶。

```python
index = sites.load_registry("sites/example-cn.yaml")
sites.resolve_site("No.5 Xinhua Road, Wuxi, Jiangsu", index)   # -> cn_wuxi_01
```

归一化只去噪音,不改语义:大小写、空白、逗号句点、`Road`/`Rd` 这类**整词**缩写
(所以 `Broadstreet` 不会变成 `Broad st`)。**括号保留** —— `(Bonded)` 是身份。

三种结果,和定位一样只有确定的几种:

| 结果 | 含义 | 处置 |
|---|---|---|
| `resolved` | 恰好一个站点认领 | 用它 |
| `unknown` | 没有站点认领 | 缺口。人加一条别名 —— **不要**顺手新建一个站点,除非它真是新的 |
| `ambiguous` | 不止一个站点认领 | **拒绝裁决**,升级 |

### 5b.1 只有起运点进键

`MATCH_DIMENSIONS` = `(carrier_id, entity_id, service, lane_key, origin_site_id, currency)`。

目的点**不进键,也不存在**:很多航线是 CIF,卖方义务止于目的港,没有目的门点地址
可言。编一个出来只会制造解析不出来的缺口。

| 行 | 发票 | 结果 |
|---|---|---|
| 无站点 | 无站点 | 照常匹配(迁移期) |
| 有站点 | 该站点 | 匹配 |
| 有站点 | **无站点** | 缺口 `no_origin_site` |
| 有站点 | 别的站点 | 缺口 `no_origin_site` |

第三行是关键:一条航线上有了 Wuxi 和 Shanghai 两个价,而发票没说从哪提货,挑任意
一个都会把另一个点的货计错价,且无人能察觉。所以升级,不猜。

> **代价**:给一条航线加站点,就等于要求发票侧也能给出站点。两边必须一条航线一条
> 航线同步推进 —— 只在费率侧铺开会把能解析的发票变成不能解析的。

`ambiguous` 是这个模块存在的理由。若 `Shanghai` 同时被普通厂区和保税库认领,挑任意
一个都会把另一个点发出的货静默计错价。注册表宁可不登记这条别名,让它变成 `unknown`
—— 一个有人去问「这张卡指的是哪个点」的缺口,好过一个没人会发现的错价。

## 6. ⑤ 定位费率

### 6.1 候选集过滤（全部为精确条件，逐条可测）

```
candidates = SELECT * FROM RateCard WHERE
      domain      = 'logistics'
  AND status      = 'approved'
  AND carrier_id  = <resolved>
  AND entity_id   = <resolved>
  AND service     = <invoice service>
  AND lane_key    = <normalized per lane_type>
  AND currency    = <invoice currency 或合同币种>
  AND <shipment_date> BETWEEN effective_from AND effective_to
```

### 6.2 优先级（写成数据，不写成代码里的 if）

多个来源可能同时合法。优先级作为 `rate_source.precedence` 整数列存在数据里，便于审阅与变更：

| precedence | 来源 | 说明 |
|---|---|---|
| 10 | 本次运单的**临时报价** | 发票上印了报价编号，或报价明确指向该运单 |
| 20 | **合同费率附件**（含修订后的现行行） | 常规路径 |
| 30 | 公开运价 / tariff | 兜底，通常只用于判断"是否按协议价计费" |

规则：取 precedence 最小（最高优先）的那一层；**同层内若仍有多条 → 升级 `ambiguous`，不自动选**。

**临时报价有一条额外规则**（写参考实现的测试时发现的漏洞，已修）：

> 临时报价是**按单签**的，所以一条**未被发票引用**的临时报价**不能凭优先级胜出** ——
> 否则等于把另一票货的报价悄悄套到这票上。

正确处置：

| 情形 | 结果 |
|---|---|
| 发票印了报价编号，且命中唯一一条 | `resolved`，`pinned_by_quote = true` |
| 发票未印报价编号，但该航线该期间**存在**临时报价 | **`ambiguous`** —— 候选里同时列出临时报价与合同费率，并在 trace 里注明「存在覆盖本航线本期间的临时报价，但发票未印引用编号，请确认适用哪一个」 |
| 发票未印报价编号，且不存在临时报价 | 按常规优先级走合同费率 |

第二种情形常见原因是发票漏印了报价编号。**这只能由人判断，不能由规则猜**。

### 6.3 定位结果只有四种

| 结果 | 条件 | 下一步 |
|---|---|---|
| `resolved` | 最高优先层内恰好 1 条，**且没有未审核的行与它竞争**（§6.3.1）；或全部候选对整张发票算出同样金额（§6.3.2） | 进入计算 |
| `no_match` | 候选集为空 | 升级 `no_contract` 或 `no_rate_for_date`（按缺失维度区分） |
| `ambiguous` | 最高优先层内 ≥ 2 条，**或**存在未被引用的临时报价，**或**有未审核的行与之竞争 | 先试 §6.3.2；仍不能定则升级，报告列出全部候选 |
| `draft_only` | approved 为空，但存在同维度的 draft / in_review 行 | 升级 `draft_only` —— 告诉录入方"你的待审行正在卡发票" |

`draft_only` 这个区分很有价值：它把"数据还没录"和"数据录了没审"分开，指向不同的人。

#### 6.3.1 未审核的行也参与竞争

两条重叠的行里只批准一条（另一条带阻断旗标时很容易发生），以前会直接用已批准的那条，
**完全不提另一条**。现在：如果一条 `draft` / `in_review` 行一旦获批就会造成 `ambiguous`，
那它现在就造成 `ambiguous`，并列在 `trace.pending_candidates` 里。

- 优先级**低于**获胜层的待审行不算竞争，它获批了也赢不了。
- `rejected` / `superseded` 不算。
- 发票引用的临时报价若还在审核中，同样是 `ambiguous`，不会悄悄退回合同费率。

#### 6.3.2 候选金额完全相同时自动了结

`settle_by_amount`：给每个候选算出**这张发票每一项费用**的金额（整数分）。全部逐项相同，
就返回 `resolved`，`trace.settled_by = "same_amount"`，并记下全部候选。

这不是 tie-break，没有偏向任何一条：

- 比**整张发票的每一项**，不只比运费。两行可能运费相同、提货费差 USD 61.50。
- 差一分钱、多一项费用、总额相同但拆分不同，都保持 `ambiguous`。
- 任何一条算不出来，也保持 `ambiguous`。**不知道不等于相同。**
- 引用的一定是已审核的行。

所以重叠不必先清完：不影响金额的自动通过，影响金额的等发票碰到时再由人裁决。

### 6.4 `no_match` 的细分

候选集为空时，**逐维度放宽一次**以定位缺失的是哪一维，用于生成有用的升级信息：

```
放宽 shipment_date 后有命中  →  no_rate_for_date   （附件到期 / 续签未录）← 实务中最高频
放宽 lane_key 后有命中       →  no_lane            （新航线未录）
放宽 service 后有命中        →  no_service
放宽 currency 后有命中       →  no_currency
单放宽哪一维都不命中，但该承运商+实体有费率  →  several_mismatches
该承运商+实体没有任何费率                    →  no_contract
```

`several_mismatches` 在 `gap.mismatched_dimensions` 里列出**最接近的那条费率差在哪几维**。
以前这种情况报 `no_contract`，会让人去找一份其实已经在库的合同。

**发票引用了报价编号，而那份报价在库但不适用** → `quote_mismatch`，同样列出差在哪几维。
即使合同附件能覆盖这票货，也不退回合同费率：发票说它按那份报价开，就该先问那份报价。

### 6.5 先核报价单，再核发票

发票总额等于报价总额，只说明承运商照抄了报价。`calc/quote_check.py` 先核报价本身：

1. **算术**：每行单价 × 数量、换算、合计，逐层重算。哪一行错就点名哪一行。
2. **范围**：起运港、目的港、箱型、箱数、有效期，对的是**提单**，不是被审的发票。

缺输入的检查进 `not_checked`，结论是 `incomplete`，不会当作通过。

升级邮件里写"XX 合同的费率附件已于 11-30 到期，续签费率尚未录入，已有 7 张发票受阻"，
比写"找不到费率"有用得多。

---

## 7. ⑧ 升级流程

### 7.1 核心设计：按"缺口"去重，不按发票

40 张发票撞上同一个到期附件，应该产生 **1 个缺口、1 个邮件线程**，而不是 40 封邮件。
一封一封发的升级流程，两周内就会被收件人规则直接归档。

```
gap_key = hash(reason | carrier_id | entity_id | domain | service | lane_key | charge_type | date_bucket)
```

`date_bucket` 取运单日期所在月，避免同一到期附件按天裂成许多缺口。

### 7.2 `RateGap` 表

| 列 | 说明 |
|---|---|
| `gap_key` | 去重键，稳定可复算 |
| `reason` | `no_carrier_alias` / `no_contract` / `no_lane` / `no_service` / `no_rate_for_date` / `ambiguous` / `draft_only` / `rate_conflict` / `no_surcharge_basis` / `no_origin_site` / `several_mismatches` / `quote_mismatch` |
| `first_seen` / `last_seen` / `hit_count` | 撞击统计 |
| `affected_invoices` | 受阻发票清单（关联 `AuditRun`） |
| `blocked_amount` | 受阻金额合计 —— 排序用，也是跟业务要资源的依据 |
| `owner` | 按 reason 路由，见 §7.3 |
| `status` | `open` / `in_progress` / `resolved` / `wont_fix` |
| `sla_due` / `resolved_on` / `resolution_note` | 跟踪 |
| `candidates` | `ambiguous` 时记下全部候选，便于人直接裁决 |

### 7.3 路由与 SLA

| reason | 负责人 | SLA | 为什么 |
|---|---|---|---|
| `no_rate_for_date` | 物流采购（合同续签） | **1 个工作日** | 发票在堆积，账期在走 |
| `draft_only` | 费率录入审核人 | 1 个工作日 | 数据已在手上，只差一次点击 |
| `no_carrier_alias` | 费率录入人 | 2 个工作日 | 一次人工确认即可 |
| `ambiguous` / `rate_conflict` | 费率录入审核人 | 2 个工作日 | 数据质量问题，需裁决 |
| `no_contract` / `no_lane` / `no_service` | 物流采购 | 3 个工作日 | 可能涉及谈判，不只是录入 |
| `no_surcharge_basis` | 费率录入人 | 2 个工作日 | 需向承运商索取通告 |

### 7.4 通知节奏

| 时点 | 动作 |
|---|---|
| 缺口首次产生 | 立即邮件给 owner，抄送流程负责人 |
| 同缺口再次撞击 | **不再单独发邮件**，只累加 `hit_count` 与 `blocked_amount` |
| 每日 08:30 | 汇总邮件：所有 `open` 缺口，按 `blocked_amount` 降序 |
| 超过 SLA | 升级给 owner 的上级，邮件标题带 `[OVERDUE]` |
| 缺口解决 | 通知当初触发的各发票处理人：可以重跑核对了 |

邮件从**共享邮箱**发出，不从某个人的账号发出。Agent flow 用 Office 365 Outlook 连接器发送。

### 7.5 受阻发票的状态

必须有一个明确的中间状态，否则发票会悄悄消失：

```
received → auditing → ┬─ passed        （可付）
                      ├─ discrepancy   （有差异，待争议）
                      └─ parked        （定位失败，等缺口解决）← 不批，不拒
```

`parked` 的发票在报告里要写清：哪些行被阻、缺口编号、谁在处理、预计何时可继续。
**已能核对的行照常给出结论** —— 不要因为一行查不到费率就把整张发票搁置。

---

## 8. Agent 与 subagent 划分

Microsoft 对三种组件的官方定义 **[A]**：

| 组件 | 官方定位 |
|---|---|
| **Task agent** | 在父 agent 的工作中委派一项有界任务；**各自独立的上下文窗口**；通过 agent 指令或 skill 指令来引导，**无需为每项任务单独创建并发布 connected agent** |
| **Skill** | 打包可复用的任务指令与资源；可以引导何时、如何委派给 task agent |
| **Connected agent** | 调用一个独立配置的 agent，可有自己的归属、模型与发布生命周期 |

> ⚠️ **Task agent 目前仅在 early release cycle 环境可用** **[A]**。因此下面每处用到 task agent
> 的地方都给了降级方案。官方也提醒：委派本身有协调开销，小任务直接做更划算，
> 且 task agent 可能**增加** token 与 Copilot Credit 消耗。

### 8.1 划分结果

| 职责 | 机制 | 理由 |
|---|---|---|
| **发票核对**（主路径） | 主 agent 的 **skill**（现有 `logistics-billing-reconciliation`） | 已建成、可移植、在 git 里版本化 |
| **费率录入**（Rate Librarian） | **独立的 connected agent** | 使用者不同（采购/费率管理员 vs 应付）、生命周期不同、**权限不同**（它要写费率库）。最重要的是：它必须**不能**从核对路径被调用到 |
| 单份文档的逐份抽取 | Rate Librarian 委派的 **task agent** | 一份 40 页的费率附件不该污染父 agent 的上下文；独立上下文窗口正是为此。**降级方案**：若环境不支持，改为在 flow 里对文档分段循环调用 prompt |
| **升级流程** | **定时 flow + Dataverse 表，不是 agent** | 它是确定性的：算 gap_key → 去重 → 发邮件 → 跟踪。没有需要判断的地方。放成 agent 只会引入不确定性与额外费用 |
| **附加费通告采集** | **定时 flow** | 同上。按运单日期查历史值依赖快照，采集本身没有判断 |

最后两条是刻意的建议：**不要把确定性的事做成 agent。** 你问的是 subagent 设计，
而其中两项职责的正确答案是"不该是 agent"。

### 8.2 两个 agent 的边界

```
┌─────────────────────────────┐        ┌──────────────────────────────┐
│  Rate Librarian (connected) │        │  Invoice Auditor (主 agent)   │
│  使用者：费率管理员           │        │  使用者：应付 / 物流             │
│  对费率库：读 + 写 draft      │        │  对费率库：**只读 approved**     │
│  工具：文档抽取、提交审核      │        │  工具：定位流、计算流、落档流     │
│  task agent：逐份文档抽取     │        │  skill：logistics-billing-...  │
└─────────────────────────────┘        └──────────────────────────────┘
          │                                          │
          └────────── 费率中间库 (Dataverse) ─────────┘
                       approved 行是唯一接口
```

**核对 agent 绝不写费率库，录入 agent 绝不参与核对判定。** 这条边界是本设计里
最重要的权限约束：它保证"被审计的数据"和"做审计的人"不是同一条路径。

---

## 9. 定位相关的流

在 `agent-flows.md` 的 7 个流之外新增 3 个（共 10 个，仍在编排建议的 25–30 个工具以内）：

| 流 | 职责 |
|---|---|
| `ResolveCarrier` | 发票上的承运商名 + Bill-to → `carrier_id` + `entity_id`；未命中返回 `no_carrier_alias` |
| `ResolveRate` | §6 的完整定位：候选集 → 优先级 → 四种结果之一，返回命中行或缺口信息 |
| `RaiseGap` | 算 `gap_key`、upsert `RateGap`、按 §7.4 决定是否发邮件 |

原 `LookupRate` / `LookupSurcharge` 退化为 `ResolveRate` 内部的查询步骤，不再单独作为 agent 工具暴露
—— 避免 agent 绕过优先级逻辑直接查表。

`ResolveRate` 的返回契约：

```json
{
  "outcome": "resolved | no_match | ambiguous | draft_only",
  "rate": { "...命中行，含 source_document / source_page / reviewed_by..." },
  "candidates": [ "...ambiguous 时的全部候选 id..." ],
  "candidate_rows": [ "...同上，完整的行，供 §6.3.2 逐条计价..." ],
  "gap": { "reason": "no_rate_for_date", "gap_key": "...", "relaxed_dimension": "shipment_date" },
  "trace": { "filters_applied": {...}, "precedence_layer": 20, "counts_by_layer": {"10":0,"20":2,"30":1} }
}
```

`trace.counts_by_layer` 让报告能写出"临时报价 0 条、合同费率 2 条、公开运价 1 条，
因合同层存在 2 条候选而无法唯一定位"—— 这比"定位失败"有用得多。

---

## 10. Dataverse 表（在 `agent-flows.md` §5 基础上扩展）

| 表 | 关键列 | 新增 |
|---|---|---|
| `Carrier` | carrier_id, legal_name, group | ✅ |
| `CarrierAlias` | as_billed_name, carrier_id | ✅ |
| `Entity` / `EntityAlias` | 我方法人实体及其发票写法 | ✅ |
| `Contract` | contract_id, carrier_id, entity_id, **domain**, msa_ref, effective_from/to | ✅ |
| `RateCard` | → Contract, service, **lane_type**, **lane_key**, currency, divisor, increment_kg, aggregation, **precedence**, **status**, effective_from/to, 出处列（§3.2）, 审核列（§4） | 扩展 |
| `RateBreak` | → RateCard, min_kg, rate_per_kg | 不变 |
| `SurchargeNotice` | carrier, lane, charge_type, **basis**(非空), value, applies_to, effective_from/to, source_url, captured_at, status | 扩展 |
| `RateGap` | §7.2 | ✅ |
| `AuditRun` / `AuditLine` | 增加 `rate_card_id`、`resolution_outcome`、`gap_key` | 扩展 |

`AuditLine.rate_card_id` 让每一条判定都能追到它用的那一行费率，再追到那份合同的那一页。
这是"每个数字都要有出处"原则在数据层的落点。

---

## 11. 待定与风险

| 项 | 状态 |
|---|---|
| Task agent 仅限 early release 环境 **[A]** | 需确认你们环境的 release cycle 设置；不支持则用 §8.1 的降级方案 |
| 航线粒度（zone / port_pair / airport_pair）的规范化规则 | 需要看到真实合同才能定；`lane_key` 的规范化函数要有测试向量 |
| 几十个合同的首轮录入工作量 | 建议按**发票量**排序分批：先录覆盖发票量前 80% 的合同，其余靠升级流程自然驱动 |
| 优先级表是否够用 | 若实际存在"更具体航线优先于更宽泛航线"的需求，应作为 `precedence` 之外的显式规则，并同样写成数据而非代码 |
| 临时报价如何关联到运单 | 发票不印报价编号时如何关联，需要和业务确认实际做法 |
