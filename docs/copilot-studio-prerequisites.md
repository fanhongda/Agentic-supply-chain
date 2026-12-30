# Copilot Studio 落地前置条件

> 版本 0.3 · 2026-12-30 · 平台事实已核对 Microsoft Learn（2026-12-30），每条附链接。
> 早先的自建 MCP server 方案已作废（2026-12-01），计算改用 agent flow，见 `docs/agent-flows.md`。

## 开工前必须有的

| # | 请求 | 为什么 |
|---|---|---|
| 1 | **一个专用开发环境（Sandbox），带 Dataverse 数据库** | 没有数据库的环境可能不出现在 Copilot Studio 里（[依据](https://learn.microsoft.com/en-us/microsoft-copilot-studio/environments-first-run-experience)）。默认环境不保证备份、不应用于生产（[依据](https://learn.microsoft.com/en-us/power-platform/admin/environments-overview)） |
| 2 | **Copilot Studio 用户许可 + 租户许可** | 试用许可能建能测，**不能发布**（[依据](https://learn.microsoft.com/en-us/microsoft-copilot-studio/requirements-licensing-subscriptions)） |
| 3 | **能建 agent、流和表的角色** | 官方页面分别提到 agent author 与 Environment Maker，两处说法没有对齐，由 IT 按实际环境确认，并确认含建表权限 |
| 4 | **DLP 放行 Dataverse 与发票入口连接器**（SharePoint 或 Outlook），且在同一数据组 | 数据策略约束 agent 的连接器与发布渠道（[依据](https://learn.microsoft.com/en-us/microsoft-copilot-studio/admin-data-loss-prevention)） |
| 5 | **本机安装 Power Platform CLI** | `pac copilot` 是同步机制，不开放入站端口。手册见 `docs/pac-copilot-setup.md` |

## 需要 IT / 合规决定的

| 事项 | 事实 |
|---|---|
| 发票内容能否跨区处理 | 环境开关 **Move data across regions**，由 Power Platform 或 Dynamics 365 管理员控制；部分模型即使关闭仍可能区外处理（[依据](https://learn.microsoft.com/en-us/power-platform/admin/geographical-availability-copilot)） |
| 能否用外部模型（Anthropic 等） | 需在 Power Platform 与 Microsoft 365 两个管理中心分别开启（[依据](https://learn.microsoft.com/en-us/microsoft-copilot-studio/authoring-select-external-response-model)）。不允许则换内置模型、重跑评测 |
| Copilot Credits 预算 | 按用量计费、租户共享。agent action 5 credits；agent flow 每 100 个动作 13 credits（[依据](https://learn.microsoft.com/en-us/microsoft-copilot-studio/requirements-messages-management)） |
| 数据保留期限 | 决定表的清理规则 |

## 上线前再办的

- TEST 与 PROD 环境，以及 solution 导入权限
- CI 用的服务主体。经管理接口添加的应用用户**总是 System Administrator**
  （[依据](https://learn.microsoft.com/en-us/power-platform/admin/create-dataverseapplicationuser)），
  所以先人工部署，权限范围谈妥再办

## 我们这边的状态

| 项 | 状态 |
|---|---|
| 计价与核对规则 | 参考实现与向量完成，见 `calc/`。`AuditInvoice` 目前有单元测试，还没有写成 YAML 向量 |
| Dataverse 表规格 | 16 张表，`dataverse/tables.yaml` |
| 流 | 12 个，已设计，**租户内一个都没建** |
| skill | 在 VS Code Copilot 里试用过；上传包在 Copilot Studio 里的往返**未验证** |

## 环境到位后的顺序

1. `pac copilot clone` 一个空白 agent，立刻比对 skill 与流是否完整往返。
2. 建 `Carrier`、`RateCard`、`RateBreak`、`RateCharge`，导入一家货代**已审核**的费率。
3. 先做 `CalcBilledWeight` 和 `PriceRateRow` 两个流，用向量逐条验收。
4. 用 5 张已知答案的发票走通全程，再扩展。
