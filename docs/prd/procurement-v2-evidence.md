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
| 06 | test_next_day_scope 两单各报三席 600 元，模拟成功发送后重开存储，用时钟参数推进一天。直接回复 A 的“合计”仅改变 A，期限与周期缺失时总额为空。test_v2_scope.py 离线覆盖未发送、跨单、已关闭、长会话裁剪。 | 仅处理明确直接回复，此业务链未接原生 pi 等待、跨进程 Signal 或模型压缩。|
| 07–08 | V2 入站把已识别的收到、承诺、纯查询和自动回复留作记录，退信只关联唯一发送尝试。消费者循环在每轮处理后检查到期请求，按申请版本和类型复用草稿。 | 撤回核对后的处置流程、复合意图的查询答复、部分补齐、并发竞态仍需补测。|

## 审查及下一步

- 首轮双轴审查发现旧 owner 测试不足、否定和疑问报价可误算、指代继承旧口径、案例列表漂移。已加离线防重与证据用例。恢复只采用原绑定案例，若已不在当前授权的最近十例内则保守拒绝。新增无关案例不改变已绑定请求。
- 01–03 初始 10 项通过，新增 5 项在修复前失败，修复后 15 项通过。后续分组复跑入站、交接、失效和新增恢复测试 8 项通过，隔天短答独立 1 项通过。分组有重叠，不相加统计。
- 09 前需验证锁连接中断时残留 Node 的退出、意图和压缩共享串行调度、等待释放与唤醒去重。10–14 仍依赖后续验证。未调用付费模型，未发信，未访问运行库，未做浏览器和人工 QA。
- 第二轮复测 test_v2_scope.py 和 test_v2_intake.py 共 2 项通过，包含隔天答复 HTTP 原文、无人访问的到期扫描、旧草稿提交 409 和模拟投递。离线 gate 415 通过、11 跳过。Ruff 和运行时技能校验通过。


## 复审与等待实验

- 复审发现入站落库早于意图校验、否定金额可能被重新启用、撤回后仍可批准。离线先复现两个失败用例。V2 分派后按申请类别解释本次正文，疑问只留痕，否定金额同时去掉旧金额和口径。撤回标记保留到再次审查后，阻止批准和生成新补件草稿，详情提示负责人核对。尚无单独解除标记或确认撤回流程，系统不会自行决定。
- test_recheck_keeps_withdrawal_on_http_page 在重审提交后直接 POST 批准，返回 409，无决定、无发送。复审修复后离线 gate 418 通过、11 跳过，Ruff 通过。test_v2_intake.py 和 test_v2_scope.py 的 PostgreSQL 集成复测 2 项通过。
- V2-09 使用 wait_probe.mts 做隔离实验。原生 defineTask 提交 sleeping，进程退出后通过另一进程的 Signal 恢复，重复投递返回 closed。测试信号只在实验 SQLite 中传递等待原因，无法批准、补件或发信。尚未把等待任务 ID 持久绑定到申请和版本，未实现 PG 事务发件箱或全部模型入口串行性证明。
- python -m pytest -q evals/integration/test_v2_wait.py 通过 2 项。两种等待原因分别为 materials 和 manager，等待进程退出后，另一份设备申请通过真实 PG 和脚本模型得到 2400.00 元，再启动新进程唤醒测试任务。

## V2-09 与 V2-10 业务绑定增量

基线 f06c9b8。原 wait_probe.mts 已由 wait.mts 替换。以下在 Windows 客户端、真实 Node/pi、Ubuntu PostgreSQL 随机测试 schema 运行。合成入站与脚本模型，HTTP 使用 Flask 测试客户端与模拟发送。分组执行 evals/integration/test_v2_wait.py 共 5 项通过。

- test_business_wait 两项。A 审查完成后分别等待补件或决定，补件草稿不启动等待。登记回执丢失后重开，B 仍可完成审查。收到不唤醒，补件升版或负责人决定唤醒 A。丢失唤醒回执后重复投递返回 closed，与首次任务 ID 和预期结果一致。审批仅一份通知，补件仅更新 A 的材料。
- test_mail_queues_during_model_call 一项。脚本模型首次调用阻塞时，B 和 A 两次更正入队。此时一项 running、三项 pending，第二个工作目录启动的审查者被会话锁拒绝。释放后 A 原执行完成 3 次调用并留痕为失效。版本材料依次为 5、8、6、6 席，最后一次是对 6 席的审核写回。未验证真实模型、锁连接断开、意图和摘要的模型并发上限。
- test_http_decision_wake 两项。登录后跨部门返回 404，旧版本和重复请求返回 409。审批或驳回仅一条决定、一份通知、一次模拟投递。批准前错误绑定信号被拒绝。驳回先于等待登记仍能补送。未做浏览器或真实邮件验收。
- 离线 gate 425 通过、11 跳过，judge 未运行。Ruff、运行时技能校验通过。等待任务只负责持久化休眠和确认事件，后续动作仍由既有业务事务入队。详见[详细设计](procurement-v2-design.md)。

## 等待故障隔离与 V2-11 模拟投递

- 复审发现两处故障。已唤醒但回执丢失时换目录可能重新创建等待；缺失历史会让整轮扫描抛出 WaitHistoryMissing，后续任务无法办理。缺失文件先由 test_missing_wait_does_not_block_other_applications 复现。首次投递前在 PG 固定路径摘要，异常记录转为 manual 并在部门详情页显示错误类型。此时不得推断需要重新审批或重发，仍需人工核对原执行目录与业务记录。
- python -m pytest -q evals/integration/test_v2_delivery.py 分组验证补件和审批结果通知。两种路径分别通过。通过 Flask 测试客户端注入连接中断、明确拒收和成功。未知时补发返回 409，核实依据为空拒绝，确认未送达后须另点补发。每种路径有三条独立尝试，正文与收件人保持不变，消息标识各异，过期重试被拒绝。补件等待在成功后才登记，审批结果通知重试保留原决定。初次通知用例误用补件表单字段，修正为通知页面的 verify=no 后复跑通过。
- 未连接真实 SMTP 或 IMAP。测试使用同一运行目录下的本机投递锁，未证明跨主机投递互斥。真实邮箱、真实模型、人工页面和 V1/V2 同配置对照仍未验收。
- 复审修复后 test_v2_wait.py 全部 8 项通过（含原 5 项），新增缺失历史隔离、登记回执丢失后换目录、提前唤醒回执丢失后换目录。临时隧道已关闭。离线 gate 425 通过、11 跳过。

## V2-12 固定样本对照

[逐样本报告与原始 JSON](procurement-v2-comparison.md)记录两版各 7 组样本。V1 与 V2 分别从 da1a8a9 和 8bc2737 运行。两版均通过设备和软件审批路径，差异集中于无前缀、隔天短答和制度读取恢复。首轮不完整问答与因隧道关闭而中断的复测均未计分。已核对并清理中断复测遗留的独立测试 schema，正式复测正常结束。
评分器及归档验证 5 项通过。全量离线 gate 430 通过、11 跳过，未运行 judge。Ruff 与运行时技能校验通过。
