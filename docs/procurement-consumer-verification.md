# 单消费者与业务原子提交验收（#65 / 父 #54）

日期：2026-12-03。固定 baseline `54c9905a49e958445e1dbc33a96750d47cdf9499`（PR75/#64）；叠加 base `codex/issue-64-durable-ingress`，前置尚未合并。本票 diff 不含 #64。用户继续授权覆盖 #54 阶段开发，父 #53 真实链路验收仍开放，PR74未合并，不把阶段例外写成父验收完成。

## 行为及启用边界

新增 `python -m email_agent.procurement_consumer --env-file /private/test.env --roster /private/test-roster.json --once`。名册格式沿用 mailbox 的 staff 邮箱到部门映射；`PROCUREMENT_POSTGRES_CONFIG` 使用私有 PostgresConfig JSON（database/user/password/host/port/schema）。只连接已批准隔离库；配套接收者是 #64 的 `--durable-ingress`。本次没有切换实际运行入口。

消费者用 PostgreSQL session advisory lock 独占同一数据库/schema；锁与所有消费写入共用同一连接，第二会话/独立进程立即拒绝。没有 TTL、租约和自动抢锁；连接丢失后不能用新连接继续提交。作用域结束后的对象拒绝调用，同对象重入也拒绝。部署维持一个业务消费者、一个模型审查 worker，不提供跨申请并行。

每次只取最早未完成事件，短事务置 processing 并增加 attempts；随后一个业务事务复用原 intake 的字段提取、权限/归属、补件/版本逻辑，同时更新申请/修订/会话、创建 review_jobs、标记 succeeded 和可空申请关联。事件完成条件校验 processing/attempts，条件变化则业务回滚。入站接收使用另一条独立连接、独立锁，可在业务事务期间继续提交原文和待处理事件。消费者本身不调用模型或 SMTP。

异常时业务事务完整回滚，另一个短事务保留异常类型并恢复该头事件 pending；显式再次调用可以重试同一头事件，CLI 发生异常则退出，不自动连续重试。中断留下的 processing、不适合执行的队首保守阻塞，不按时间抢占；重启恢复、退避/次数上限/人工处置和跨申请依赖调度属于 #66，尚未实现。

业务来源键保留 #64 邮箱作用域，回复可关联同作用域来源和已有旧业务；不因 UID 在另一个邮箱相同而合并。若队列回放碰到原 direct intake 的无作用域历史来源，明确报 `Legacy mail source requires explicit reconciliation`、保留事件并阻断，不能无依据猜测旧邮箱或重复创建申请。旧来源对账/正式切换需要后续显式操作，不能直接把新入口开到旧运行目录。

会话和 SMTP 共享 `inbound_message_id` 提取，保留原始 wire Message-ID 的回复头；无 Message-ID 不虚构回复头。旧 mail_history 字段仍保留部分来源键历史语义，不能把该字段当作统一的 wire-ID 接口；本次完整会话投影与 SMTP 边界已适配。

## VMware Ubuntu 验证

Ubuntu24.04.4 LTS 独立 issue-65 检出，Python3.12.3 / PostgreSQL16.14 healthy。实际目标 procurement_test，普通角色 superuser/CREATEDB/CREATEROLE 均 false；只创建和清理随机自有 schema，全部虚构数据。独立 .venv 只读复用既有依赖，解释器和 import 来自本票工作树。Windows 只协调/编辑/审阅/GitHub交付，没有执行数据库验收。

```sh
PROCUREMENT_PG_TEST_CONFIG=/private/test-client.json .venv/bin/python -m pytest -q evals/integration
.venv/bin/python -m ruff check --config pyproject.toml minihermes evals email_agent scripts/procurement_demo.py
.venv/bin/python scripts/validate_skills.py
.venv/bin/python -m pytest -q evals/deterministic
MINIHERMES_HOME="$PWD/data/gate-final" .venv/bin/python -m minihermes.ops.release_gate
```

test-client.json 字段 host/port/user/password/test_db；测试只接受 procurement_test，并生成随机 schema。
产品提交 `e769717f9c43fec7dbe5b22c7bdb6753f7e938c2`：真实PG **103 passed / 28.03s**；全量离线 **345 passed / 11 skipped / 12.97s**；gate **345 passed / 11 skipped / 14.84s**，judge无key跳过；Ruff与skills通过。最早新增3项缺入口失败保留；首次实现2pass/1fail是测试误把 inbox 列表当 detail 读取，修正为公开 detail 获取材料后通过，未弱化业务断言。

## 验收映射与独立审查

| #65 / 父 #54 | 实际证据 |
|---|---|
| 单消费者 / 父验收5独占部分 | 第二数据库会话及独立 Python 子进程拒绝；作用域结束/同对象重入拒绝 |
| 原子业务提交 / 父验收4 | PG CHECK在succeeded标记处真实抛错；初始创建与补件分别断言申请/材料/版本/revisions/jobs/original/conversation/incoming回滚；移除故障后只生效一次 |
| 收信独立 / 父验收6入站部分 | 在业务事务 `_enqueue_review` 内从独立接收连接真实提交新事件，旁观连接可见2事件且尚看不到未提交申请；每次work_once仅消费1条 |
| 顺序 / 父验收7 | 5→8→6逐次断言8、6与version3，保留三份原始载荷、5/8修订和三项review_jobs；wire IDs可从完整会话回查 |
| 隔离和旧状态 / 父验收9 | 两申请歧义保留pending_changes、不误更新；跨部门/伪造归属拒绝；有效旧结果superseded、不覆盖8；旧补件草稿领取失败，无发送尝试 |
| SMTP边界 | 仅替身send_email核对旧mid/新scopedmid/无mid的In-Reply-To和References，无真实发信 |

Standards/Spec两位独立代理按固定baseline/head审查及复审。Standards发现scoped来源导致SMTP回复头丢失，公开边界先1fail/4pass后修复共享提取。Spec发现旧直接入站来源回放会重复处理，真实PG先1fail后加显式对账阻断；并补齐补件回滚、有效旧结果和旧草稿领取的验收缺项。产品e769717两轴无剩余阻断问题；原失败日志不覆盖。独立静态审查不是运行验证。

没有真实模型/SMTP/IMAP服务器/浏览器/人工QA；继承测试里的模型/邮箱为替身。父 #54 的重启恢复/依赖阻塞/积压指标/完整故障矩阵仍归66/67；父53未验项仍保留。历史VM时钟回拨没有被本票修复，有限绿测不证明环境永久稳定。不自动合并或关闭父/子Issue、不提升账号权限、不清空共享数据库、不实际切库或发送真实业务邮件。
