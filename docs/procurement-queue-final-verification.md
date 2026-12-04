# 入站队列故障矩阵、指标与验收（#67 / 父 #54）

日期：2026-12-03。叠加依赖 #66 / PR77，固定 baseline `9d9014c558b6ec32335947684d9f837469402895`，base `codex/issue-66-retry-recovery`；前置已验收、独立审查、最新 CI 成功但未合并。本票不计前票差异。用户明确推迟时间源工作并要求继续开发，历史失败保留，不代表父 #56/#53 完成或实际运行库切换。最终产品审查提交 `ced601eea317bd6405ea1d1ab9d8a201900870c4`。

## 指标定义和运行

schema v5 仅增加 first_attempt_at、completed_at；领取短事务记录首次时间，业务与完成时间原子提交。已有尝试而无历史时间的迁移记录保持 unknown，包括迁移后的重试；不以当前时间补造首次时间。

`queue_metrics(config, limit=100)` 使用同一只读 REPEATABLE READ 事务获取状态总数、unfinished、attempts、retries、最老未完成事件年龄及事件样本。retries 是所有事件 `max(attempts-1,0)` 之和，首次失败不算再次尝试。waiting 是接收到第一次领取的等待；未领取事件是截至观测时间的等待；无法知道历史首次时间则为 null。age 是尚未完成事件的存活时间，succeeded 为 null。manual 仍计入未完成和最老年龄。

样本优先未完成事件、再按服务端 id 排序；默认100、最大1000，截断时明确 events_truncated，汇总仍覆盖全表。输出无邮件原文、邮箱、载荷、凭据或连接串。只读入口不建表、不启动消费者、不恢复事件、不抢占消费锁。

```sh
# Ubuntu 私有 JSON 字段对应 PostgresConfig：database/user/password/host/port/schema。
# 使用本地既有配置，禁止打印或提交配置内容；先完成授权的 schema 初始化。
.venv/bin/python -m email_agent.procurement_queue_metrics --config /private/queue-metrics.json --limit 100

# 仅在 procurement_test 创建本次自有随机schema；不要对整个共享库执行清理。
PROCUREMENT_PG_TEST_CONFIG=/private/test-client.json .venv/bin/python -m pytest -q -s \
  evals/integration/test_procurement_queue_faults.py \
  evals/integration/test_procurement_queue_metrics.py
PROCUREMENT_PG_TEST_CONFIG=/private/test-client.json .venv/bin/python -m pytest -q evals/integration
.venv/bin/python -m ruff check --config pyproject.toml minihermes evals email_agent scripts/procurement_demo.py
.venv/bin/python scripts/validate_skills.py
MINIHERMES_HOME="$PWD/data/gate-final" .venv/bin/python -m minihermes.ops.release_gate
```

计时使用数据库 wall clock，received_at 沿用 UTC 秒精度。负年龄/负等待展示为0并统计 clock_anomalies；这只是有限观测，不能检测全部历史回拨，也不能说明 VM 时间源修复。亚秒数字受秒精度与环境波动影响，仅作本次运行观测，不作吞吐/性能 SLA 或性能比较。

## 父 #54 全部验收映射

| 父项 | 最终提交的公开边界/真实 PG 验证 |
| --- | --- |
| 1 入站提交前崩溃 | 新增 SIGKILL receive_before_commit：子进程已插入但未提交时被杀，原文/事件均0；重放后各1。继承 ingress IMAP 游标故障测试检查未提交时不推进游标 |
| 2 提交后游标前崩溃 | 新增 receive_after_commit 被杀后原文/事件各1、业务0，再次接入同 event_id；继承 IMAP cursor-save fault/replay，游标成功后无重复业务 |
| 3 领取后业务前中断 | #66 子进程中断恢复及本票 business_before_commit SIGKILL（已执行 intake 更改、未提交），新独占者恢复后业务仅1份 |
| 4 业务/完成原子性 | business_before_commit 杀死后申请/任务/会话0；business_after_commit 杀死后重放不再执行，最终申请/任务/原文/会话各1。继承 consumer CHECK 故障全回滚和补件版本/revisions/jobs回滚 |
| 5 独占与恢复 | 继承 consumer 两会话/真实子进程拒绝第二所有者、#66 仅取得 session lock 后恢复；固定负载再次验证独占。无仅按耗时判死 |
| 6 收信独立/旧结果 | consumer 在业务事务内独立收信；本票延迟 ScriptedClient 时独立接入新邮件；retry attempt CAS 与继承 stale review/version 测试。无异步业务回调接口，attempt测试不冒充独立提交新回调 |
| 7 5→8→6顺序 | 固定4份申请各3事件，原始会话/版本保留，最终均6席/version3；没有跨申请并行 |
| 8 失败依赖/人工 | #66 同申请失败8阻塞6、独立新申请串行继续、未知保守阻塞、上限manual、原因审计；本票固定负载失败一次修复后清空积压 |
| 9 既有业务保护 | 最终全量 PG 包含归属、部门、补件等待、旧版本审批、发送确认/unknown恢复、旧模型结果与会话快照/指代来源测试 |
| 10 真正数据库 | 最终全量测试在 VMware Ubuntu 的 PostgreSQL16.14/普通角色/随机自有schema执行；SQLite/mock 不替代上述结果 |
| 11 固定负载与指标 | 4份申请12事件、一次故障、13次尝试/1次重试，积压12→0；记录首次等待、最老未完成年龄和状态；无吞吐门槛或并行收益宣传 |
| 12 模型/邮箱分层 | 下文分别列脚本模型延迟、真实 DeepSeek 小样本与专用自发自收结果，保留失败。浏览器/人工QA未执行，不据此关闭父任务 |

SIGKILL用例在真实子进程内 `os.kill(os.getpid(), signal.SIGKILL)`，验证退出码-9。故障注入包装公开存储入口与真实事务，没有数据库全局杀进程或提升权限；旧服务端实例/共享库不受影响。

## 固定负载与结果

VMware Ubuntu24.04.4 LTS / Python3.12.3 / PostgreSQL16.14，专用容器 healthy。实际 procurement_test、普通角色 procurement，superuser/CREATEDB/CREATEROLE均false；每用例随机自有 schema、虚构邮件。Windows仅编辑/协调/交付。独立 venv 只读复用既有依赖，解释器及 import来自本任务。

固定负载4份软件申请，每份初始5席、两封补件8/6席。一次 CHECK 故障使首事件进入retry；修复后仍串行逐条消费。第一次观测：unfinished12、最老年龄0.684013秒；失败后retry1；清空后unfinished0、attempts13、retries1，首次等待范围0.708039–0.813984秒。均为一个小型固定样本，不是吞吐基准。

模拟模型延迟由 ScriptedClient 的真实调用入口 sleep0.05秒，期间独立 DurableInbox 提交并观察到unfinished1，随后消费者处理该事件；模型为脚本替身、SMTP/IMAP非真实服务器。本用例有合法submit_review结果，未以未提交/模型失败充当成功。

首次指标红测2 failed，继承consumer/retry14 passed；首次全量PG149 passed/38.89s，gate382 passed/11既有live skipped/12.70s；Ruff/skills通过。Standards发现迁移重试误填首次时间，回归先1 failed再修复；最终产品PG149 passed/38.85s，gate382 passed/11 skipped/12.54s，Ruff/skills通过。默认Anthropic judge无key跳过。原红测和审查失败日志分别保留并镜像回Windows，不覆盖失败。

两名独立 Standards / Spec 代理按baseline/head审查并复审最终产品。Standards唯一有效问题为历史首次时间造值，已修复；最终两轴无剩余产品发现。代理静态审查不代替执行验证。

## 真实模型与邮箱

本次沿用既有授权的 deepseek-v4-flash 与专用白名单自发自收配置；凭据仅经SSH stdin进入进程，不写入文件或报告。真实链路在本次独立测试schema中执行，使用虚构5→8→6材料；不批准、不撤回、不发送业务通知。实际执行结果见PR正文最终核验；在结果明确前本段不代表通过。

首次真实邮件已被SMTP接受，但私有匹配脚本因CRLF与LF比较不一致超时，calls0/received0；保留原证据后只修复私有匹配器，续查同一封已发送邮件，不重复发送初始邮件。产品正文/证据相等校验未改动。其他失败如发生同样保留，不通过多次随机重跑制造成功。

最终真实链路已通过（产品与ced601e相同）：实际SMTP接受3封、IMAP匹配3封，逐封通过公开ImapPoller._emit_email→DurableInbox→独占consumer接入，并各自重放去重；初始5席及8→6之后分别调用真实deepseek-v4-flash审查，保存7200.00与8640.00，重开数据库最终6席且会话3条。共7次模型调用，表示2个串行审查样本，不是7个独立样本；SDK自动重试关闭，未切供应商、无429。最终入站succeeded3、attempts3、retries0、unfinished0。未做系统补件/批准/业务通知发送或真实SMTP故障注入。

首轮超时证据另存first-timeout.json；最终evidence.json的status=passed，旧error_type=TimeoutError作为历史字段仍保留，不能将其误读为最终模型失败。没有在报告公开原邮箱或私有review记录。精确文档提交027b798在Ubuntu独立detached检出PG149 passed/40.80s，后续本文补记仅为文档变化，发布SHA及CI另见PR。

## 恢复操作与限制

先停止/确认旧消费者已退出，使用同schema连接正常启动consumer；只有session锁取得后才会恢复processing。第二实例遇ConsumerBusy即退出，不手改锁、不按锁文件年龄判死。失败事件先检查类别和原始记录，retry到期才继续；manual使用 #66 的 --retry-event/--actor/--reason 命令，原因持久化，不重置累计attempts，不静默丢弃事件。未知依赖需核对来源/申请关联后修复数据，不能凭邮箱猜测或随意跳过。

监控持续查看unfinished、manual、processing、retry、oldest_unfinished_age_seconds与单事件attempts。总计包含历史成功事件，重试总数不是当前待处理个数；样本截断不影响聚合。历史时间缺失用null，时钟异常提示不等于时钟健康证明。

不宣称端到端exactly-once、生产运行库切换或性能提升。没有多worker、跨申请并发、并行模型调用、自动审批/合并/Issue关闭。PR77未合并，父验收/浏览器/人工QA和历史时间源限制保留；所有子任务实际合并、三个父验收闭环之前不暂停自动化或宣称全部交付。

## 2026-12-04 PR77 依赖遍历修复同步

独立复审发现旧PR77的递归References展开会阻塞长线程后的独立申请。本票用普通merge合入修复后的PR77 head `2a2991f9e691ae70e0eb521f890d9af11d1536bc`，保留旧PR78历史，不强推。本文开头9d9014c是原开发基线，当前叠加比较基线改为2a2991f；本票差异不计入前票新增修复。

依赖解析现在按接收ID复用当前快照中已解析的前序结果，消除递归与重复祖先展开；保留严格更早ID、发送人/部门与未知依赖的原有检查。继承新增离线及真实PostgreSQL公开Consumer.work_once回归：28封完整祖先引用、1100层回复链；前序远期retry和依赖事件均不越过，独立申请正常提交。未降低为吞异常后全局阻塞。

旧实现的两项真实PostgreSQL红测保留，修复提交的全量结果、发布SHA和最新CI另记PR。这里的修复不改变指标定义、历史首次时间unknown或单消费者/审批权限。前文DeepSeek与自发自收为2026-12-03旧产品的真实证据，本次没有重新调用模型或发邮件，不将旧真实链路结果冒充新head实测。历史时钟问题仍按用户要求推迟。
