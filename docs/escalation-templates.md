# 升级邮件模板

> 配套 `docs/rate-resolution.md` §7。由 `RaiseGap` 流与每日汇总流使用，
> Office 365 Outlook 连接器发送，**从共享邮箱发出，不从个人账号发出**。

---

## 设计约束（先读这几条，再改模板）

1. **一个缺口一个线程。** 同一 `gap_key` 的重复撞击**不再发邮件**，只累加
   `hit_count` 与 `blocked_amount`。一封一封发的升级流程两周内就会被收件人规则归档。
2. **主题行可排序、可搜索、可去重。** 主题里带 `gap_key` 前 8 位，便于回邮归线程。
3. **第一句话就说清要谁做什么。** 不要用"系统检测到异常"开头 ——
   收件人只想知道"是不是找我、要我做什么、什么时候之前"。
4. **给出受阻金额。** 这是收件人排优先级的唯一依据，也是向业务要资源的证据。
5. **不要在邮件里塞发票明细。** 给链接回 Dataverse 记录，邮件只承担"引起行动"。

---

## 模板 1 · 缺口首次产生

**收件人**：`owner`（按 reason 路由）  **抄送**：流程负责人
**主题**：`[费率缺口][{{reason}}] {{carrier}} {{service}} {{lane_key}} — {{blocked_amount}} 受阻 · {{gap_key前8位}}`

```
{{owner_name}}，

有 {{hit_count}} 张物流发票因为找不到可用费率而无法核对，需要你处理。

缺口类型：{{reason_human}}
承运商：  {{carrier_as_billed}}（合同主体 {{carrier_id}}）
我方实体：{{entity_ref}}
服务/航线：{{service}} / {{lane_key}}
运单月份：{{date_bucket}}
受阻金额：{{blocked_amount}} {{blocked_currency}}
需要在：  {{sla_due}} 之前处理

{{reason_detail}}

受阻发票：{{invoice_count}} 张，清单见记录
记录链接：{{dataverse_url}}

发票已置为 PARKED —— 不会被批准，也不会被拒付。缺口解决后会自动通知，
重跑核对即可。

此邮件由账单核对流程自动发出。同一缺口不会重复发信，只会在每日汇总里出现。
```

### `reason_detail` 按类型填

| reason | reason_human | reason_detail |
|---|---|---|
| `no_rate_for_date` | 费率已过期，续签未录 | `合同 {{contract_id}} 的费率附件有效期至 {{expired_on}}，而运单日期为 {{shipment_date}}。系统能找到这条航线的费率行，但没有一条覆盖运单日期。请确认续签是否已签署；若已签署，请把新附件交给费率录入。` |
| `draft_only` | 费率已录入但未审核 | `这条航线的费率行已存在，状态为 {{status}}，尚未审核。核对路径只读取已审核的费率行，所以它目前挡着 {{hit_count}} 张发票。请审核：{{review_url}}` |
| `no_carrier_alias` | 承运商名称未映射 | `发票上的名称 "{{carrier_as_billed}}" 不在别名表中。请确认它对应哪个合同主体，确认后系统会记住，以后同一写法不再询问。不要让系统猜 —— 一次错误映射会把该子公司之后所有发票套到错误合同上。` |
| `ambiguous` | 存在多条候选费率 | `有 {{candidate_count}} 条费率行同时适用，对这张发票算出的金额不同，或有的算不出来，所以系统不会自行选择。候选：{{candidates}}。其中尚未审核：{{pending_candidates}}。请先确认它们是不是同一件事：如果是同一条航线的新旧两个价，保留在执行的那条，把另一条置为 superseded；如果是不同的提货地或目的地，两条都要保留，请告诉我们这票货适用哪一条。` |
| `ambiguous`（临时报价情形） | 发票未印报价编号 | `该航线该期间存在临时报价 {{quote_ref}}，但发票未印报价编号，无法判断本票是否适用该报价。请向承运商索取报价编号，或确认本票按合同费率计费。` |
| `quote_mismatch` | 发票引用的报价不适用于这票货 | `发票注明按报价 {{quote_ref}} 开具，但该报价与实际运输不符：{{mismatched_dimensions}}。请向承运商索取适用于这票货的报价，或书面确认按原报价执行。` |
| `several_mismatches` | 有合同，但没有适用的费率 | `{{carrier_id}} 与 {{entity_ref}} 之间有费率在库，但没有一条适用于这票货。最接近的一条差在：{{mismatched_dimensions}}。请确认是漏录了费率，还是这票货不在合同范围内。` |
| `no_contract` | 无有效合同 | `{{carrier_id}} 与 {{entity_ref}} 之间没有找到任何有效的物流合同。可能是新承运商、新实体，或合同尚未录入。` |
| `no_lane` | 新航线未录 | `合同 {{contract_id}} 下没有 {{lane_key}} 这条航线的费率。这条航线是新增的吗？` |
| `no_surcharge_basis` | 附加费计费基数不明 | `{{charge_type}} 的计费基数未知。基数不同结果可以差好几倍（例如海运 BAF 按 TEU 计 vs 按运费百分比计），所以系统不会默认取百分比。请向承运商索取带基数的正式通告。` |

---

## 模板 2 · 每日汇总（工作日 08:30）

**收件人**：所有有 `open` 缺口的 owner（各自只看自己的）
**抄送**：流程负责人（全量）
**主题**：`[费率缺口汇总] {{open_count}} 个未处理 · {{total_blocked}} 受阻 · {{date}}`

```
{{owner_name}}，你名下有 {{owner_open_count}} 个未处理的费率缺口。

按受阻金额排序：

金额          天数  类型                承运商/航线                     记录
{{amount}}    {{age}}  {{reason_human}}  {{carrier}} {{lane_key}}        {{url}}
...

合计受阻：{{owner_blocked}} {{currency}}，涉及 {{owner_invoices}} 张发票。
其中 {{overdue_count}} 个已超过 SLA。

全部缺口：{{dashboard_url}}
```

汇总邮件按 `blocked_amount` 降序。**不按时间排序** —— 金额才是优先级。

---

## 模板 3 · 超过 SLA

**收件人**：`owner` 的上级  **抄送**：`owner`、流程负责人
**主题**：`[OVERDUE][费率缺口] {{carrier}} {{lane_key}} — 已逾期 {{days_overdue}} 天 · {{gap_key前8位}}`

```
以下费率缺口已超过 {{sla_business_days}} 个工作日的处理时限。

类型：    {{reason_human}}
负责人：  {{owner_name}}
首次出现：{{first_seen}}（{{age_days}} 天前）
应处理于：{{sla_due}}
受阻：    {{blocked_amount}} {{blocked_currency}}，{{invoice_count}} 张发票

{{reason_detail}}

记录链接：{{dataverse_url}}
```

每个缺口**只发一次**超期邮件（`overdue_notified_at` 控制），之后只在每日汇总里保留。

---

## 模板 4 · 缺口已解决

**收件人**：触发过该缺口的各发票处理人
**主题**：`[费率缺口已解决] {{carrier}} {{lane_key}} — {{invoice_count}} 张发票可重跑 · {{gap_key前8位}}`

```
下列缺口已解决，相关发票可以重新核对。

类型：  {{reason_human}}
解决于：{{resolved_on}} by {{resolved_by}}
说明：  {{resolution_note}}

可重跑的发票（{{invoice_count}} 张）：
{{invoice_list}}

这些发票仍处于 PARKED 状态，重跑核对后才会给出结论。
```

---

## 本地化与语气

- 中英双语环境下，建议主题行中文、正文中文、字段名保留英文（`gap_key`、`PARKED`
  等），因为这些词会出现在系统界面里，翻译反而增加对照成本。
- 不要写"请尽快处理"。写具体日期。
- 不要为自动发信道歉，也不要加"如有疑问请联系我们"之类的空话 ——
  把记录链接放在固定位置即可。

---

## 待办

- [ ] `reason_human` 与 `reason_detail` 的最终文案需业务确认用词
- [ ] 共享邮箱地址待定
- [ ] owner 到实际邮箱地址的映射表（`calc/resolution.py` 的 `OWNERS` 只给到角色名）
- [ ] 汇总邮件的发送时间需确认是否避开月结高峰
