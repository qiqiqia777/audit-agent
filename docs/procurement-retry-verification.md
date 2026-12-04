# 入站重试、恢复和依赖验收（#66 / 父 #54）

用户于 2026-12-03 明确推迟时间源问题并授权继续开发。此前 #60 的会话签名负年龄失败仍保留，不以本票绿测宣称修复，不把父 #56/#53 验收自动结项。前置 #65 / PR76 已合并；本票从 main `46140fe4681ee648255212b02c1db53083fafe74` 独立开发，不包含前票差异。产品审查提交 `43a6e2e599efbbb3828f6d66b70a2477e6a3223d`。

## 行为与操作

- 同数据库/schema 单消费者 session advisory lock 与业务连接相同。只有取得锁的新消费者才恢复 processing；有效旧消费者存在时第二进程拒绝，不靠超时判死。连接丢失后不能换连接继续写业务。
- pending → processing → succeeded；失败回滚业务，再以 state/attempt 条件写 retry/error。默认最多3次，等待 `retry_delay * attempts` 秒（默认30秒），到期才领取；达到上限进入 manual。重启中断也计入已消耗尝试，避免无限重启重试。
- 人工重试要求 event_id、actor、reason；审计表保留此前累计尝试数，业务成功也不删除记录。人工授权不重置累计 attempts，下一次仍失败则再次进入 manual。不提供跳过或自动丢弃业务功能。
- 顺序扫描，已知同申请的早期未完成事件阻塞后续；明确独立的新申请或已验证归属的其他申请可依接收顺序串行继续。无法验证的归属、引用或多个候选保守阻塞，worker.blocked/CLI 输出 event_id 与原因。不能仅凭邮箱关联申请。未设置多 worker、租约或模型并发。
- PostgreSQL schema v4 新增 inbound_resolutions，原有事件和邮件保留；v1/v2/v3 升级原子执行。导入拒绝非空审计/队列表。

```sh
# Ubuntu 独立检出，使用已有私有配置，不打印或提交配置内容。
PROCUREMENT_PG_TEST_CONFIG=/private/test-client.json .venv/bin/python -m pytest -q evals/integration
.venv/bin/python -m ruff check --config pyproject.toml minihermes evals email_agent scripts/procurement_demo.py
.venv/bin/python scripts/validate_skills.py
MINIHERMES_HOME="$PWD/data/gate-final" .venv/bin/python -m minihermes.ops.release_gate

# 应用入口读取既有环境中的 PostgreSQL 配置；不是本次运行库切换指令。
.venv/bin/python -m email_agent.procurement_consumer --roster /private/fictional-roster.json --once
.venv/bin/python -m email_agent.procurement_consumer --roster /private/fictional-roster.json \
  --retry-event EVENT_ID --actor OPERATOR --reason '已核对并修复原因'
```

长驻入口失败后按策略继续调度，记录异常类别，不打印 payload/数据库凭证；失去连接时退出。`--once` 保留错误退出便于检查。人工处置与消费共用独占保护。没有模型、SMTP 或其他网络业务调用持有事务。

## VMware Ubuntu 实测

Windows 仅编辑、协调、GitHub 交付。Ubuntu 24.04.4 LTS / Python 3.12.3 / PostgreSQL 16.14，专用容器 healthy。只连接 procurement_test，角色 procurement 的 superuser/CREATEDB/CREATEROLE 均 false。每个测试使用随机自有 schema，清理仅限该 schema。没有清空共享库、操作实际运行库或迁移真实数据。独立 venv 通过 dependencies.pth 只读复用已有依赖，解释器与 email_agent import 来自本票检出。

| 验证 | 真实执行结果 |
| --- | --- |
| 基线 + 新功能红测 | 原 consumer 7 passed，新 retry 3 failed（缺策略参数/阻塞诊断/恢复） |
| 初次全量 PG | 138 passed / 2 failed；旧版本夹具删表遗漏新 FK，修正夹具，不降低业务断言 |
| 修正后 PG | 140 passed / 38.53s |
| Standards 回归红测 | None/list references 两项 failed；证明调度异常会绕过尝试记账 |
| 最终产品 PG | 142 passed / 38.98s |
| Ruff / skills | 均通过 |
| 离线 release gate | 377 passed / 11 既有 live skipped；judge 无 Anthropic key 跳过 |

原失败日志 retry-red.log、integration.log、review-red.log 与最终日志分别保留，并同步 Windows 交接目录；不把本地路径作为唯一验收摘要。

## 验收映射和独立审查

1. 真子进程在短领取提交后、业务提交前 os._exit(17)，留下 processing/attempt1，新的独占消费者恢复后仅产生一个申请和一个 review_job；既有跨进程第二消费者拒绝测试仍覆盖活跃所有者。
2. 业务完成按 processing/attempt CAS，失败回滚；注入同事务尝试变化证明旧业务不能提交。此测试不等于模拟单独提交的新回调；本消费者没有异步回调接口。既有旧审查结果/version 测试保留。
3. 同申请8席失败等待期间6席不越过，另一明确独立申请可以串行处理；人工修复后8再6，最终6。未知引用与畸形字段阻塞后续且给诊断。畸形事件到上限进入 manual，而非无限调度异常。
4. 人工理由不可为空，inbound_resolutions 保留 actor/reason/previous_attempts；v3 升级两次后待处理邮件仍在。已有去重、事务原子性、部门和发送保护随全量PG回归。

两个独立 Standards / Spec 代理固定 baseline/head 审查并复审最终产品。Standards 发现畸形字段 preclaim 异常，先红测后修复；最终两轴无剩余发现。代理执行静态审查，测试由协调者在 Ubuntu 执行。

父 #54 映射：验收3重启恢复、5恢复独占、8重试/依赖/人工；其他业务边界为继承回归。#67 故障矩阵、积压指标、固定负载最终验收未做。没有端到端 exactly-once、真实模型/SMTP/IMAP服务器/浏览器/人工QA验证。历史时间源风险仍影响 wall-clock 到期及会话，未改时间设置或鉴权。没有自动合并、Issue关闭、运行库切换或真实业务外发。

## 2026-12-04 独立审查 P2 修复

旧发布9d9014c的依赖函数按References反复递归计算祖先，长引用线程呈指数增长；深链可能在领取和重试记账前抛RecursionError，阻塞独立申请。公开Consumer.work_once离线回归与Ubuntu真实PostgreSQL回归各先2 failed，保留失败，不把旧CI/集成绿测当作本问题已覆盖。

本次改为按接收ID升序扫描，用当前快照的source索引、已解析依赖与一次解码的metadata复用前序结果。不递归、不跨快照缓存；保留严格更早ID、发送人/部门、缺失或多义依赖的原有保守检查。工作量随已扫描记录与实际引用边增加，不再反复展开每个祖先。

回归包含28封携带全部祖先的References线程、1100层逐封回复链；首事件为远期retry，同线程后续保持pending/attempt0，后面的独立申请必须提交且仅创建一个申请/任务。用确定性的解码工作预算防止旧实现让CI长时间卡死，没有添加wall-clock吞吐阈值。新增离线用例的SQL边界替身不算数据库验收，另有同场景真实PostgreSQL测试。最终固定SHA结果与独立复审记录补充到PR正文；本轮不重复真实模型或邮件外发。
