# Copilot Studio 落地前置条件 — 待 IT / 安全确认

> 用途：这三个问题的答案决定架构，不决定进度细节。越早问越好——其中第 1 条若为「否」，
> 计算层方案需要整体换一条路，而那部分工作在 Phase 2 就会开始写。
> 技术事实已核对 Microsoft Learn（2026-11-17），下面每条都附了依据，IT 无需自行查证。

## 背景（一段话）

我们在做物流账单自动核对。生产平台是 Copilot Studio（公司许可的 agent 设施）。
架构上领域知识做成 Copilot Studio 的 **Agent Skill**（官方支持上传 `SKILL.md` + 支持文件的
ZIP 包），确定性计算（计费重量、附加费、费率比对）做成一个**自托管的 MCP server**，
由 agent 作为 tool 调用。费率表落在 **Dataverse**。

---

## 问题 1 · ~~自建 MCP server 能否被访问~~ —— 已有答案：不能

**结论（2026-12-01）：** 自建 MCP 必须部署在公司服务器内、与外部 Claude 隔绝，因此此路不通。
**不需要再回答这一条。**

架构已相应调整：确定性计算改为 **agent flow**（Power Automate 云流），资产以文件形式存在
GitHub，用 `pac copilot` 双向同步。设计见 `docs/agent-flows.md`。

由此产生的新请求，都比原来那条轻得多：

| # | 请求 | 为什么 |
|---|---|---|
| 1a | 开发者本机可安装 **Power Platform CLI (`pac`)**，并对 DEV 环境有 maker 权限 | `pac copilot clone/pull/push` 是同步机制。它走的是常规 Dataverse 认证，不需要开放任何入站端口 |
| 1b | **DEV / TEST / PROD 三套环境**，以及 TEST/PROD 的 solution 导入权限 | DEV 用 push 同步；下游用 `pac copilot pack` + `pac solution import`，不在下游环境手改 |
| 1c | Dataverse **建表权限**（5 张表，见 `docs/agent-flows.md` §5） | 费率卡、附加费通告、核对记录。**记录全部留在租户内**，这正是隔绝要求想要的结果 |
| 1d | GitHub Actions 里跑 `pac` 所需的**服务主体**（client id + secret，或联合凭据） | 做到「合并到 main 即部署到 TEST」。若公司不允许，可退化为人工 `pac copilot push` |

> 顺带说明：我们**没有**采用 Dataverse Git 集成。它的 GitHub 提供方目前仍是预览（2026-08-31
> 起），且需要托管环境 + GitHub App + 私钥存 Azure Key Vault。`pac copilot` 是 GA 且前置条件
> 轻得多。如果你们已经在用 Azure DevOps 做 Power Platform 的源码管理，请告诉我们 ——
> 那条路是 GA 的，我们可以改成那套。

---

## 问题 2 · DLP 数据策略是否放行

**问：** 我们的 Power Platform 环境的 DLP（数据丢失防护）策略，是否允许 agent 使用自定义
连接器 / MCP server？需要走什么审批？

**背景（对你们应是加分项）：** Copilot Studio 访问 MCP server 是**通过 Power Platform 连接器
通道**实现的，因此**现有的 DLP 数据策略天然就能管住它**——不需要为 MCP 单独建一套管控。
依据：Learn 原文 *"Access to MCP servers in Copilot Studio relies on Power Platform connectors
for connectivity. This condition means that if a data policy regulates Power Platform
connectors, it also regulates access to the MCP server and its tools for your agent."*

**顺带确认：** 单次连接器响应上限 **5 MB**（GCC 环境为 450 KB）。我们会据此做分页，但需要
知道我们的环境属于哪一类。

---

## 问题 3 · 模型的跨区数据处理是否过合规

**问：** 账单核对会把**发票内容**（收发货人名称与地址、货值、商业条款）送给模型处理。
Copilot Studio 的模型列表中，Claude Sonnet 4.6 / Opus 4.6 / 4.7 均为 GA，但多数条目标注
**cross-geo**（官方措辞：*"data might be processed outside your region"*）。
另外，来自 Anthropic / xAI / Mistral 的**外部模型**托管在 Microsoft 管理边界之外，适用模型
厂商自己的服务条款。

**需要你们判断：**
1. 发票类商业数据能否接受 cross-geo 处理？
2. 如果不能，我们是否只能用非 cross-geo 的 GPT 系模型？
3. 外部模型（Anthropic 直供）这条路径是否被公司政策允许？

**如果必须换模型：** 我们已经建好了评测集（12 个用例，含对抗与负样本），换模型只需重跑一遍
评测、对比分数。这是我们在开发阶段先建评测的原因之一，所以这一条不会卡住进度，只会影响
最终用哪个模型。

---

## 顺带需要知道的（不阻塞，但影响排期）

| 项 | 问题 |
|---|---|
| Harness 与计费 | 我们需要 **Microsoft Copilot harness**（官方举例即为「读发票、匹配 PO、异常转审批」的应付账款场景），其计费为 **Copilot Credits** 按用量。预算由谁承担、是否需要设上限？ |
| 环境 | 是否已有 dev / test / prod 三套 Power Platform 环境与部署管道？agent 存放在 Dataverse solution 中，走管道发布 |
| Dataverse | 费率表需要落在 Dataverse 表。谁有建表权限？ |
| 评测自动化 | Copilot Studio 的 Agent Evaluation 可通过 **Power Platform REST API** 跑 CI。需要一个有相应 Power Platform API scope 的应用注册（app registration）——由谁创建？ |

---

## 我们这边的状态

- Phase 0（计费口径修正）已完成。
- Phase 1（评测基建）已完成：12 个用例、双臂基线（平均 Δ +0.32）、grader 全部可回归。
- Phase 2（计算层）设计已定稿：7 个流的契约、37 条共享测试向量、Python 参考实现（66 项
  pytest，0.07 秒）。**仍需上面 1a–1d 才能在租户内实现与验收。**
- 现在最可能卡住我们的是 **1a 和 1c**（pac CLI 与建表权限）。问题 2、3 不阻塞设计，但
  在 agent 真正跑起来之前必须有答案。
