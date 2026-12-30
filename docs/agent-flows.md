# Agent Flow 设计

> 版本 0.1 · 2026-12-01 · 取代 `design.md` 原 D1（MCP server）方案
> 事实依据已核对 Microsoft Learn（2026-12-01），逐条标注。

---

## 0. 为什么不是 MCP

原方案把确定性计算放在自建 MCP server，让 Claude Code 和 Copilot Studio 共用一套实现。
该方案作废：**自建 MCP 必须部署在公司服务器内、与外部 Claude 隔绝**，因此开发/测试的 Claude
触达不到生产计算路径，"测试、生产、记录落在一处" 做不到。

改为：**计算用 agent flow（Power Automate 云流）实现，全部资产以文件形式存在 GitHub，
用 `pac copilot` 双向同步进 Copilot Studio。** 记录写入 Dataverse，留在租户内。

这带来一个必须正面解决的后果：**生产计算逻辑无法在租户外执行**，也就无法被我们现有的
pytest 或 `claude plugin eval` 直接测试。§6 的"双实现 + 共享测试向量"就是为此设计的。

---

## 1. 同步机制：`pac copilot`，不是 Dataverse Git 集成

两条路都查了，结论是走 `pac copilot`：

| | `pac copilot`（选它） | Dataverse Git 集成 |
|---|---|---|
| 状态 | GA 命令集 **[A]** | **GitHub 提供方仍是预览**（2026-08-31 起公共预览，无 GA 日期）；Azure DevOps 才是 GA **[A]** |
| 前置条件 | 装 pac CLI，有环境权限 | 托管环境（Managed Environments）+ GitHub App + **私钥存 Azure Key Vault** **[A]** |
| 覆盖范围 | agent 整体：指令、知识文件、**云流**、连接引用 **[A]** | 非托管 solution 内的组件 **[A]** |
| 双向 | `pull` 下行合并，`push` 上行且只传改动 **[A]** | 双向 |

命令含义（官方原文要点）**[A]**：

| 命令 | 作用 |
|---|---|
| `pac copilot clone` | 把现有 agent 下载为本地工作区，带上 `pull`/`push` 依赖的同步元数据 |
| `pac copilot pull` | 先拉后改：把远端改动合并进本地文件 |
| `pac copilot push` | 把本地改动推回 Dataverse，**只上传变化的部分，含知识文件、云流、连接引用**；若远端同一项也变了，push 会中止并要求先 pull |
| `pac copilot pack` | 把工作区打包成 solution .zip，供 `pac solution import` 部署（可用于流水线） |
| `pac copilot publish` | 发布 agent |

**工作约定：**

```
GitHub (source of truth)
   │  clone 一次，之后始终 pull → 改 → push
   ▼
Copilot Studio DEV 环境  ──pack──▶ solution.zip ──import──▶ TEST ──▶ PROD
```

- 任何人在 Copilot Studio UI 里改了东西，**必须 `pac copilot pull` 回仓库再提交**，
  否则下一次 push 会被中止（这是好事：它把冲突暴露出来，而不是静默覆盖）。
- DEV 用 `push` 直接同步；TEST/PROD 用 `pack` + `pac solution import`，不在下游环境里手改。
- GitHub Actions 里跑 `pac`，可做到「合并到 main 即部署到 TEST」。

> ⚠️ 未经核实：`pac copilot` 对 skills 等较新组件是否完整往返，官方文档未明确保证。
> **首次 clone 后请立刻比对一次本地文件与 UI 内容**，确认 skill 和流都在。

---

## 2. 核心约束：云流没有向上取整函数

Power Automate 云流的表达式语言**没有 `ceiling()` 也没有 `floor()`**，必须自己用
`div` / `mod` / `int` / 条件拼出来。社区流传的两种做法都有缺陷：

| 流传做法 | 缺陷 |
|---|---|
| 先减 0.1 再取商再加 1 | 在边界值上误判（值恰为增量整数倍时多进一档） |
| 加个略小于 0.5 的数再 `formatNumber` + `int` | 这是**四舍五入到最近**，不是向上取整 |

这正是 Phase 0 刚修好的那条规则（0.5 kg 进位、重量档位取最小总价）。取整写错，等于把
刚修掉的误判重新引回来。

### 解法：全部用整数单位算

`div()` 在两个操作数都是整数时做**截断整除**（官方示例：`div(10,5)` 与 `div(11,5)` 都返回
整数 `2`；任一操作数为浮点则返回浮点）**[A]**。整数截断整除可以精确构造向上取整：

```
ceil_div(a, b)  =  div(add(a, sub(b, 1)), b)          // a,b 均为正整数
ceil_to(a, inc) =  mul(ceil_div(a, inc), inc)
```

所以所有流**内部一律使用整数单位**：

| 量 | 内部单位 | 换算 |
|---|---|---|
| 重量 | **克 (g)** | kg × 1000 |
| 金额 | **分 (cent)** | 元 × 100 |
| 尺寸 | **厘米 (cm)**，本身即整数 | — |
| 体积 | cm³ | L×W×H |

边界转换只在入口做一次：

```
int(formatNumber(mul(<kg>, 1000), 'F0', 'en-US'))
```

`int()` 接受字符串，`formatNumber` 返回可转型为 int 的字符串 **[A]**。误差只在 1e-9 量级，
四舍五入到最近整数克是安全的。

> **前提：入参最多 2 位小数**（发票上的重量与金额都满足）。更高精度的输入必须先在
> 调用方量化，否则 `F0` 的半值舍入方向会变得不确定。

### 验证表（必须作为流的测试用例）

| 实重 kg | 尺寸 cm | 除数 | 增量 kg | 期望计费重量 kg | 为什么 |
|---|---|---|---|---|---|
| 50.0 | 95×60×55 | 6000 | 0.5 | **52.5** | 体积重 52.25 向上进位 |
| 140.0 | 120×80×75 | 6000 | 0.5 | **140.0** | 实重胜出且已是整数倍，**不得多进一档** |
| 52.5 | — | — | 0.5 | **52.5** | 恰为整数倍的边界 |
| 15.0 | 60×50×40 | 6000 | 0.5 | **20.0** | 体积重 20.0 恰为整数倍 |
| 15.0 | 60×50×40 | 5000 | 0.5 | **24.0** | 错除数会得到此值 —— c04 用例 |

---

## 3. 流清单

7 个流。Copilot Studio 建议编排用工具数控制在 25–30 个以内，所以不要再细分。

| 流 | 类型 | 职责 |
|---|---|---|
| `CalcBilledWeight` | 纯计算 | 件级尺寸重量 → 计费重量、应计费重量 |
| `CalcExpectedFreight` | 纯计算 | 计费重量 + 档位表 → 最低合法运费 |
| `CalcExpectedSurcharge` | 纯计算 | 基数 + 费率 + 计量值 → 期望附加费 |
| `LookupRate` | Dataverse 查询 | 承运商/航线/服务/日期 → 费率卡行 |
| `LookupSurcharge` | Dataverse 查询 | 承运商/航线/费种/日期 → `{basis, value, applies_to, source}` |
| `CompareAmount` | 纯计算 | 实收 vs 期望 + 容差 → 判定符号 |
| `RecordAudit` | Dataverse 写入 | 落档核对结果（**记录留在租户内**） |

整张发票的核对再加 2 个流（2026-12-30）：`PriceRateRow`（纯计算，规则见 `calc/pricing.py`，
向量见 `calc/pricing_vectors.yaml`）把一条费率行的运费和各项本地费用算成应收金额；
`AuditInvoice` 逐行比较并给出原因代码，参考实现是 `calc/invoice_audit.py`。

定位相关的 3 个流见 `docs/rate-resolution.md` §9：`ResolveCarrier`、`ResolveRate`、`RaiseGap`。
合计 12 个工具，仍在编排建议的 25–30 个以内。

设计原则：

1. **纯计算流不查数据，查询流不算数。** 便于单独测、单独授权，也便于日后替换数据源。
2. **每个流都返回它用到的输入与中间值**（`trace` 字段），让 agent 能把算式写进报告的
   "Basis & rate used" 列。没有算式的数字无法拿去跟承运商争。
3. **流不下判断，只给数字。** 判定符号由 `CompareAmount` 给，叙述与追问留给 skill。

---

## 4. 流契约

### 4.1 `CalcBilledWeight`

**入参**
```json
{
  "pieces": [{"count": 1, "actual_kg": 50.0, "l_cm": 95, "w_cm": 60, "h_cm": 55}],
  "divisor": 6000,
  "increment_kg": 0.5,
  "aggregation": "per_piece"
}
```
`aggregation`: `per_piece`（逐件取大后求和）或 `shipment_total`（总量各自求和后取大）。
两者差异可达 10%，取值必须来自合同，不得默认 —— 见 `references/weight-rules.md` §3。

**算法（整数克）**
```
inc_g      = int(formatNumber(mul(increment_kg, 1000), 'F0', 'en-US'))
每件:
  actual_g = int(formatNumber(mul(actual_kg, 1000), 'F0', 'en-US'))
  vol_g    = div(add(mul(mul(mul(l_cm, w_cm), h_cm), 1000), sub(divisor, 1)), divisor)
  piece_g  = max(actual_g, vol_g)            // per_piece 用这个
per_piece:        chargeable_g = Σ (piece_g × count)
shipment_total:   chargeable_g = max(Σ actual_g×count, ceil_div(Σ vol_cm3×count × 1000, divisor))
billed_g   = mul(div(add(chargeable_g, sub(inc_g, 1)), inc_g), inc_g)
```

**出参**
```json
{
  "chargeable_kg": 52.25, "billed_kg": 52.5,
  "trace": {"divisor": 6000, "increment_kg": 0.5, "aggregation": "per_piece",
            "per_piece": [{"actual_kg": 50.0, "volumetric_kg": 52.25, "chargeable_kg": 52.25}]}
}
```

> ⚠️ `chargeable_kg` 与 `billed_kg` 是**两个不同的量**，不可混用 ——
> 档位升档后 `billed > chargeable` 是正确的。这正是 c10 抓到的那个缺陷。

### 4.2 `CalcExpectedFreight`

**入参**
```json
{"billed_kg": 95.0,
 "breaks": [{"min_kg": 45, "rate_per_kg": 4.20}, {"min_kg": 100, "rate_per_kg": 3.50}],
 "minimum_charge": 0}
```

**算法（整数分）**。候选项必须**同时包含**「按自身重量算」与「升档到更高档位算」：
```
own_break   = 适用于 billed_kg 的最高 min_kg ≤ billed_kg 的档位
cand_own    = ceil_div(mul(billed_g, rate_cents_per_kg(own_break)), 1000)
cand_up[b]  = ceil_div(mul(min_g(b),  rate_cents_per_kg(b)), 1000)   对每个 min_kg(b) > billed_kg
expected_cents = max(min(cand_own, cand_up...), minimum_charge_cents)
```
漏掉 `cand_own` 会丢掉普通情形；漏掉 `cand_up` 会把合法的升档判成超收。两项都要有。

**出参**：`{expected_amount, chosen_break_kg, chosen_basis_kg, trace: {candidates: [...]}}`

`chosen_basis_kg` 是实际计费所依据的重量（升档后即该档位重量），**per-kg 附加费要用它**，
前提是通告写的是 billed weight —— 见 `air-module.md` §5。

### 4.3 `CalcExpectedSurcharge`

**入参**
```json
{"basis": "per_kg", "rate": 0.85, "weight_kg": 100.0,
 "base_amount": null, "teu": null, "cbm": null, "revenue_tons": null}
```

**按 basis 分支**（分支集合必须与 `carrier-surcharge-urls.md` 的 basis 表一一对应）：

| basis | 公式（整数分） |
|---|---|
| `per_kg` | `ceil_div(mul(weight_g, rate_cents_per_kg), 1000)` |
| `percent` | `ceil_div(mul(base_cents, rate_bp), 10000)` （`rate_bp` = 百分比 × 100，基点） |
| `per_teu` | `mul(teu, rate_cents)` |
| `per_container` | `mul(container_count, rate_cents)` |
| `per_cbm` | `ceil_div(mul(cbm_milli, rate_cents), 1000)` |
| `per_revenue_ton` | `ceil_div(mul(rt_milli, rate_cents), 1000)` |

**basis 缺失时流必须报错，不得默认取 `percent`。** 默认成百分比正是 BAF 那个 P0 错误的
来源。错误返回 `{"error": "basis_required"}`，由 skill 转成 ❓ 追问。

### 4.4 `LookupRate` / `LookupSurcharge`

> ⚠️ 这两个流已**退化为 `ResolveRate` 的内部查询步骤**，不再作为 agent 工具单独暴露 ——
> 避免 agent 绕过合同定位与优先级逻辑直接查表。完整的定位设计（承运商别名、优先级、
> 四种结果、升级流程）见 **`docs/rate-resolution.md`**，那里还新增了
> `ResolveCarrier` / `ResolveRate` / `RaiseGap` 三个流。

Dataverse 查询，按**运单日期**落在 `effective_from` / `effective_to` 区间内取行。

```
LookupSurcharge(carrier, lane, charge_type, shipment_date)
  → {basis, value, applies_to[], effective_from, effective_to, source_url, captured_at}
```

硬性要求：
- **按运单日期查历史值，不是查当期值。** 发票常在费率改过之后才到。
- 命中 0 行 → 返回 `{"error": "no_rate_for_date"}`，不要回退到最近一期。
- 命中 >1 行 → 返回全部，由 skill 判 ❓。区间重叠是数据问题，不该由流偷偷选一个。

### 4.5 `CompareAmount`

**入参**：`{billed, expected, tolerance_abs, tolerance_pct, currency}`
**出参**：`{verdict: "match" | "over" | "under", variance, trace}`

- `over` → skill 报 ❌；`under` → ❓（承运商可能补开）
- 重量比对的容差是 **0.01 kg**（仅浮点噪声），不是 0.5 kg —— 进位已在 4.1 建模
- 金额容差默认为货币最小单位

### 4.6 `RecordAudit`

把核对结果写入 Dataverse：发票标识、模式、逐行判定、用到的费率与其来源和生效日、总差异、
结论、运行时间。这是用户提出的"记录"落点，也是后续做重复计费检测的数据基础
（重复检测需要跨发票的历史，没有这张表做不了）。

---

## 5. Dataverse 表

| 表 | 关键列 |
|---|---|
| `RateCard` | carrier, contract_id, service, origin, destination, currency, divisor, increment_kg, aggregation, effective_from/to |
| `RateBreak` | → RateCard, min_kg, rate_per_kg |
| `SurchargeNotice` | carrier, lane, charge_type, **basis**, value, applies_to, effective_from/to, source_url, captured_at |
| `AuditRun` | invoice_no, carrier, mode, shipment_date, verdict, total_variance, currency, created_on |
| `AuditLine` | → AuditRun, charge, basis_used, rate_used, billed, expected, variance, verdict |

`SurchargeNotice` 的 `basis` 列**不可为空**。数据层强制它，流就不必猜。

---

## 6. 两套实现如何保持一致

生产计算在租户内，我们在仓库里测不到它。所以：

```
calc/vectors.yaml          ← 契约：输入 + 期望输出，唯一事实源
   ├── calc/reference.py   ← Python 参考实现，CI 里用 pytest 跑 vectors（免费、秒级）
   └── 流里的表达式         ← 人工实现，在租户内用同一批 vectors 验收
```

- **vectors 是契约。** 任何计价规则变更，先改 vectors，再改两边实现。
- Python 参考实现**不进生产**，它的作用是：(a) 把规则写成可执行、可回归的形式；
  (b) 为流提供逐步中间值，便于排查流为什么算出别的数；(c) 在 CI 上免费挡住回归。
- 流的验收：在 DEV 环境把 vectors 逐条喂给流，比对输出。这一步**只能在租户内做**，
  需要人工或租户内的测试流。`docs/flow-acceptance.md` 待补（Phase 2 产出）。

**诚实说明漂移风险：** 两套实现必然有漂移可能。vectors 把漂移变成可检测的（跑一遍就知道），
但不能消除它。替代方案是只保留流这一套实现、不写参考实现 —— 代价是任何规则变更都只能在
租户内验证，改一次等一次，且 CI 完全失去计价回归能力。权衡之下保留双实现。

---

## 7. 各层最终归属

| 资产 | 归属 | 测试方式 |
|---|---|---|
| 领域知识（`SKILL.md` + `references/`） | 仓库 → `pac copilot push` | `claude plugin eval`（12 用例，Δ 已存档）+ 租户内 Agent Evaluation |
| 计价规则 | `calc/vectors.yaml` | pytest（参考实现）+ 租户内逐条验收 |
| 计算实现 | agent flow JSON，在仓库 | 仅租户内 |
| 费率与通告数据 | Dataverse | 数据约束 + 查询流的错误分支 |
| 核对记录 | Dataverse | — |
| 评测语料 | `evals/corpus/` | 两个平台各自的适配器 |

Claude Code 的角色因此收窄为：写 skill 文本、写流定义、跑参考实现的测试。
生产行为的最终验收只能在租户内进行。这是隔离要求的直接代价，把它写明比假装不存在要好。
