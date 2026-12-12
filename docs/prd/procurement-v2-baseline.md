# 采购审批 V1 盘点与 V2 验证记录

2026-12-12 · [主线 da1a8a9](https://github.com/qiqiqia777/audit-agent/commit/da1a8a9979d460d0c2caaf8ad1bbf1e136645a23) · [V2 需求](procurement-v2.md) · [开发任务](procurement-v2-issues.md)

本次按 PostgreSQL、持久化收信和模型审核三个条件同时启用的路径盘点。代码支持多种入口，运行中的服务配置需要现场核实。[原有需求 D7–D20](../08-procurement-approval-requirements.md) 规定了单级审批、发送确认和部门隔离。旧 UI 开发分支的改动不计入此基线。

## 从邮件到通知

| 环节 | 主线行为与限制 | 代码和现有测试 |
|---|---|---|
| 接收 | 收信、入站消费、审查 worker 和 Web 四个入口通过 `PROCUREMENT_POSTGRES_CONFIG` 选库，切换时核对四者使用同库同 schema。收件另需 `--durable-ingress` 才先提交邮件和入站事件再推进游标。按邮箱、文件夹和 Message-ID 去重，缺失时用 UIDVALIDITY 与 UID。同键异文报冲突。 | [选库](../../email_agent/procurement_storage.py) · [收件](../../email_agent/procurement_ingress.py) · [PG 测试](../../evals/integration/test_procurement_ingress.py) |
| 事件消费 | 独占消费者串行领取，领取和业务提交各有事务。申请、补件、审查任务与事件成功同事务。失败按等待时间重试，耗尽转人工，授权重试须留人名和原因。已知独立邮件可顺序绕过待重试项，同申请保序，未知关联保守阻塞。 | [消费者](../../email_agent/procurement_consumer.py) · [重试](../../evals/integration/test_procurement_retry.py) · [长引用链](../../evals/integration/test_procurement_dependency_scan.py) |
| 建单与分派 | 登记发件人、指定主题前缀、无引用和无申请编号才走直接建单。无前缀且无线索时，没有未决单会返回空，有未决单则列候选，即便只有一份也需分派。引用或编号需匹配发件人和部门。事件成功允许申请 ID 为空。 | [采购存储的 _intake](../../email_agent/procurement.py) · [分派测试](../../evals/integration/test_procurement_consumer.py) |
| 记忆 | `review_snapshot` 在一致视图中读取申请，`project` 按业务表和索引还原问答。保留最近 20 条、首条、补件问题、关联回答和引用祖先。另有全部员工原文，20 条并非总长度上限。案例限本部门同类已办结的其他申请，最多十条。 | [会话组装](../../email_agent/procurement_conversation.py) · [快照测试](../../evals/integration/test_procurement_snapshot.py) |
| 审查循环与工具 | 单个本地 worker 同步执行 MiniHermes。每次从新消息列表开始，先读申请、制度、授权案例，再通过 `submit_review` 提交建议。后端核对证据、制度和案例，按分计算总额。工具前置条件、对话、轮次和待提交结果在内存，通用 MiniHermes 记忆库未直接接入这条路径。 | [Loop](../../minihermes/loop/agent.py) · [采购工具](../../minihermes/ops/procurement_review.py) · [金额测试](../../evals/deterministic/test_procurement_amount_evidence.py) |
| 中断与版本 | worker 启动取得本地文件锁后把 running 重置为 pending，重跑整次审查。普通异常进入 failed，需显式重试。成功会写修订并将申请和任务版本一起加一，过期结果转 superseded。统计时必须区分输入版本和可审批版本。 | [worker](../../email_agent/procurement_worker.py) · [finish_review](../../email_agent/procurement.py) · [旧结果回归](../../evals/deterministic/test_procurement_model_review.py) |
| 补件与等待 | 负责人确认草稿，成功发送后计时。已有 `_apply_change` 会关闭等待、撤销草稿并排审查，即使未提取到新字段也升版。持久化收信分支在启动旧催办扫描前返回，详情页又可按访问生成草稿。无人开页面时必须单测。 | [收信入口](../../email_agent/procurement_mailbox.py) · [旧入口测试](../../evals/deterministic/test_procurement_runtime.py) · [补件恢复](../../evals/deterministic/test_procurement_followup_recovery.py) |
| 审批与投递 | Flask 页面校验登录和部门。决定必须绑定当前已审版本，批准还要求材料齐全。决定与待发通知同事务。明确失败可单独补发，结果未知需人工核实，操作保留尝试记录。 | [Web 与 SMTP](../../email_agent/procurement_web.py) · [审批页面测试](../../evals/deterministic/test_procurement_web.py) · [通知恢复](../../evals/deterministic/test_procurement_notifications.py) |

## 数据和迁移边界

| 用途 | 现有 PostgreSQL 表 | V2 迁移时核对 |
|---|---|---|
| 接收与重试 | `inbound_mail`、`inbound_events`、`inbound_resolutions` | 邮箱来源、载荷摘要、重试次数、未完事件、人工授权。另核对库外 IMAP 游标的作用域。 |
| 业务会话 | `original_mail`、`outbound_aliases`、`incoming_changes`、`conversation_index` | 原文、别名、候选和最终归属、回复链。旧数据缺失的顺序和关联保留未知。 |
| 审查与决定 | `applications`、`revisions`、`review_jobs` | 保留主键、版本、材料、决定人和决定时间。恢复前检查旧任务，避免两套执行器同时消费。 |
| 等待与通知 | `followups`、`followup_attempts`、`notification_attempts` | 保留首次发送时间、原截止时间、草稿、收件人、投递结果和核实依据。未知结果禁止自动补发。 |

[schema v1](../../email_agent/procurement_schema_v1.sql) 到 [v5](../../email_agent/procurement_schema_v5.sql) 由 `procurement_schema_version` 记录进度。验证使用 Ubuntu 的隔离测试 schema。切换前核对各表数量、逐字段摘要、序列、引用、游标和未结任务。切换后若已有新写入，须基于最新业务数据恢复，避免回切过期快照。[既有切换演练](../procurement-postgres-cutover-verification.md)

## 本轮实测

Windows，Python 3.12.10，pytest 9.2.0。在基线源码目录执行以下命令，**42 项通过**。范围包括设备规则、线程依赖、消费者使用边界、模拟邮件头、配置和指标参数校验。

```sh
python -B -m pytest -p no:cacheprovider -q evals/deterministic/test_procurement.py evals/deterministic/test_procurement_dependency_scan.py evals/deterministic/test_procurement_consumer_boundary.py evals/deterministic/test_procurement_postgres_config.py evals/deterministic/test_procurement_queue_metrics.py
```

下面四组探测独立于上面的 42 项测试。在仓库根目录使用 Python 3.12 和项目开发依赖，PowerShell 标准输入采用 UTF-8。

<details>
<summary>展开四组离线探测的完整输入和命令</summary>

```powershell
$OutputEncoding = [Text.UTF8Encoding]::new($false)
@"
from minihermes.ops.procurement_evidence import verify_reference
from email_agent.procurement import equipment_fields
from evals.deterministic.test_procurement_model_review import BODY, MATERIALS, script
from minihermes.ops.procurement_review import review_request
from minihermes.ops.procurement import review_subscription
print("首封来信字段", equipment_fields("设计组下个月想加三个账号"))
for q in ["600 元是每席还是三个席位合计？", "报价是每席位价格，还是全部席位合计？"]:
    for a in ["合计", "后者"]:
        question = dict(source="followup_attempt:1", direction="outbound",
                        state="sent", order=1, body=q)
        reply = dict(source="mail:2", direction="inbound", state="received",
                     order=2, body=a, reply_status="unique", reply_to=[question["source"]])
        snapshot = dict(id=1, version=2, category="software", conversation=dict(
            application_id=1, version=2, events=[question, reply]))
        proof = dict(question_source=question["source"], reply_source=reply["source"],
                     question_quote=q, reply_quote=a)
        try:
            print(q,a,verify_reference(snapshot,"price_basis","all_seats",proof)["resolved_value"])
        except ValueError as e:
            print(q,a,str(e))
snapshot = dict(id=1, version=1, category="software", materials={},
                confirmed_materials={}, sources=[BODY], cases=[])
for i in range(2):
    result = review_request(script(), "scripted", snapshot)
    print(i+1, result["iterations"], [call["tool"] for call in result["trace"]],
          result["review"]["estimated_total_cny"])
for seats, basis in [(5,"per_seat"), (5,"all_seats"), (8,"per_seat"), (3,"all_seats")]:
    spec = MATERIALS | dict(seats=seats, price_basis=basis)
    if seats == 3:
        spec.update(amount="600")
        spec.pop("billing_period")
    print(seats, basis, review_subscription(spec)["estimated_total_cny"])
"@ | python -X utf8 -B -
```

</details>

| 输入或断点 | 观察结果 | 边界 |
|---|---|---|
| “设计组下个月想加三个账号” | `equipment_fields` 返回空字典。无前缀建单限制见上表。 | 直接调用字段解析器，建单路径为源码核对。 |
| 同申请、版本相符、唯一关联的已发问句和员工回复 | “600 元是每席还是三个席位合计？”配“合计”或“后者”均被拒。现有标准问句配“合计”也被拒，配“后者”得到 `all_seats`。 | 使用构造的会话直接调用 [verify_reference](../../minihermes/ops/procurement_evidence.py)，没有跨天收发。 |
| 同一快照两次独立调用 `review_request` | 两次各 3 轮，均依次执行 `read_request → read_policy → search_cases → submit_review`，得到 7,200 元。 | [脚本模型](../../evals/deterministic/test_procurement_model_review.py)，未对 V1 worker 实施强杀。 |
| 每月 120 元，12 个月 | 5 席每席 7,200 元、5 席合计 1,440 元、8 席每席 11,520 元。3 席合计 600 元但缺计费周期时总额为空。 | 直接调用 [review_subscription](../../minihermes/ops/procurement.py)。 |

### pi-durable 1.8.0 独立恢复实验

Node 22.20.0，脚本模型，固定只读制度工具，临时 JSONL 开启 fsync。[实验脚本](../../evals/probes/procurement_durable_recovery.mjs) 在独立子进程收到断点标记后强制终止该子进程。新 Harness 重开同一目录，使用相同 requestId 提交，校验 submission ID 相同、一个用户输入、一条工具结果、请求完成及调用顺序。

| 强制终止位置 | 要求查询制度的模型调用 | 制度工具实际执行 | 读取制度结果后的模型调用 |
|---|---:|---:|---:|
| 已进入只读工具、工具结果尚未提交 | 1 | 2 | 1 |
| 制度已进入下轮模型上下文、该轮模型尚未返回 | 1 | 1 | 2 |

第一次中断允许重放显式标记为安全的只读工具。第二次中断复用已提交的工具结果，重试进行中的模型请求。两组都只核验执行记录。建议写入 PostgreSQL、版本变化、真实模型计费、SMTP 投递和全局串行调度另需集成验收。

**复现**。从仓库根目录打开 PowerShell。下列命令只在全新临时目录安装测试依赖，禁用安装脚本，无需邮箱、模型密钥或业务数据库。

```powershell
$probeDir = New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) ('audit-v2-pi-' + [guid]::NewGuid().ToString('N')))
npm install --prefix $probeDir.FullName --ignore-scripts --no-fund --no-audit --no-save --package-lock=false '@earendil-works/pi-durable@1.8.0' '@earendil-works/pi-ai@1.8.0' '@earendil-works/chord@1.8.0' '@earendil-works/pi-schema@1.8.0'
Copy-Item -LiteralPath evals/probes/procurement_durable_recovery.mjs -Destination $probeDir.FullName
node (Join-Path $probeDir.FullName 'procurement_durable_recovery.mjs')
```

已在独立 npm 目录用发布包复跑，两个断点的调用序列均符合上表，退出码 0。此前在本地 v1.8.0 学习副本直接导入时遇到 pi-ai 缺少 dist，通过临时源码解析钩子完成初测。另跑上游 `38-signals.ts`，提前送达、重复、非法、未知任务、已关闭与休眠唤醒分别得到预期状态。Signal 示例使用内存存储，跨进程人工审批仍待验证。

### 证据缺口

- [既有队列验收](../procurement-queue-final-verification.md) 的四个强杀点覆盖收件和业务提交前后。旧提交的真实模型与邮件结果有独立记录。本轮 SSH 连接超时，重试时连接关闭，VMware 显示运行中的虚拟机为 0 台，未复跑 PostgreSQL 集成套件。
- 本轮未连接真实模型或邮件服务，未做浏览器及人工验收。V1 运行库当前进程和投递状态未核实。
- 2026-12-12 查阅 GitHub，[#53 会话](https://github.com/qiqiqia777/audit-agent/issues/53)、[#54 入站](https://github.com/qiqiqia777/audit-agent/issues/54) 已关闭。[#56 迁移](https://github.com/qiqiqia777/audit-agent/issues/56)、[#60 切换验收](https://github.com/qiqiqia777/audit-agent/issues/60) 仍打开，需补齐其原有验证记录。后续需求与 [#51 邮件来源](https://github.com/qiqiqia777/audit-agent/issues/51)、[#52 等待](https://github.com/qiqiqia777/audit-agent/issues/52)、[#55 意图](https://github.com/qiqiqia777/audit-agent/issues/55) 对照，复用已有验收条件。
