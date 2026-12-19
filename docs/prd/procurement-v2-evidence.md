# 采购 V2 隔离验证记录

重写分支 codex/procurement-v2-rewrite，起点 826f2b0。首个本地里程碑 f34d107。对应[本地任务](procurement-v2-issues.md)和[设计草案](procurement-v2-design.md)。本页不作为生产切换或真实服务验收。

## 复演条件

Windows Python 和 Node 22.20.0 经临时 SSH 转发访问 Ubuntu PostgreSQL。仅允许 PROCUREMENT_PG_TEST_CONFIG 指向 test_db 为 procurement_test 的私有配置。每个测试创建自己的随机 schema，结束只清理该 schema。未在 Ubuntu 独立检出运行客户端。固定依赖见 email_agent/durable/package-lock.json。脚本模型用 pi-ai fauxProvider，实际执行 pi-durable 1.8.0；Flask 通过 test_client 登录。无需真实邮箱或模型凭证。

- python -m pytest -q evals/integration/test_v2_review.py
- python -m pytest -q evals/integration/test_v2_intake.py evals/integration/test_v2_scope.py
- python -m minihermes.ops.release_gate 在隔离 MINIHERMES_HOME、无模型密钥环境运行。未启用 judge。

## P2 验证范围

| 切片 | 可复核行为 | 边界 |
|---|---|---|
| 01 | test_display 重复投递办公显示器，2 台每台 1200 元。read_request → read_policy → search_cases → submit_review，3 次模型请求，输入 1、结果 2，页面 2400.00，决定与通知均为零。错误版本、伪造引文、越权案例、缺制度均拒绝。 | 合成入站，未走 IMAP。|
| 02 | test_recovery 在制度提交前、后和完成后强杀 Node。制度实际执行次数依次为 2、1、1，提交记录各一次，模型调用 3、4、3。预算耗尽不重置。缺少制度结果的提交重启后仍拒绝。 | 脚本模型无法验证真实模型纠错能力。|
| 03 | test_handoff 模拟领取后、绑定后未提交、已执行未写回、提交后调用方异常。重复完成只升版一次。test_superseded_subscription 在完成尚未写回时改为 8 席，旧 7200.00 留在失效任务且无结果版本，新 11520.00 为当前，登录页面可查。 | 提交返回后抛异常模拟回执丢失，未在 PostgreSQL COMMIT 期间物理断网。|
| 04–05 | 仅显式 --v2-intake 启用。test_unprefixed_request 经入站、消费、pi 和网页保留“设计组下个月想加三个账号”三席，不推断期限。编号与引用冲突保留两份候选。模拟投递前无尝试，篡改收件人无效，二次点击 409，重开存储保留 48 小时截止。 | 无前缀识别是保守规则，草稿由详情访问生成。未验证真实模型或测试邮箱。|
| 06 | test_next_day_scope 两单各报三席 600 元，模拟成功发送后重开存储，用时钟参数推进一天。直接回复 A 的“合计”仅改变 A，期限与周期缺失时总额为空。test_v2_scope.py 离线覆盖未发送、跨单、已关闭、长会话裁剪。 | 仅处理明确直接回复，未验证原生 pi 等待、跨进程 Signal 或模型压缩。|
| 07–08 | V2 入站把已识别的收到、承诺、纯查询和自动回复留作记录，退信只关联唯一发送尝试。消费者循环在每轮处理后检查到期请求，按申请版本和类型复用草稿。 | 撤回、复合意图的查询答复、部分补齐、并发竞态仍需补测。|

## 审查及下一步

- 首轮双轴审查发现旧 owner 测试不足、否定和疑问报价可误算、指代继承旧口径、案例列表漂移。已加离线防重与证据用例。恢复只采用原绑定案例，若已不在当前授权的最近十例内则保守拒绝。新增无关案例不改变已绑定请求。
- 01–03 初始 10 项通过，新增 5 项在修复前失败，修复后 15 项通过。后续分组复跑入站、交接、失效和新增恢复测试 8 项通过，隔天短答独立 1 项通过。分组有重叠，不相加统计。
- 09 前需验证锁连接中断时残留 Node 的退出、意图和压缩共享串行调度、等待释放与唤醒去重。10–14 仍依赖后续验证。未调用付费模型，未发信，未访问运行库，未做浏览器和人工 QA。
- 最后复测 test_v2_scope.py 和 test_v2_intake.py 共 2 项通过，包含隔天答复 HTTP 原文、无人访问的到期扫描、旧草稿提交 409 和模拟投递。离线 gate 415 通过、11 跳过。Ruff 和运行时技能校验通过。
