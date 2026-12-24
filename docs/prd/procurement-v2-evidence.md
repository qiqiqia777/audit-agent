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

复审后补充每次投递的确认动作、申请、收件人和类型校验，并对 V2 业务代码和夹具做运行前后版本检查。test_v2_compare.py 顺序复跑两项通过，耗时 230.12 秒。归档已替换为这轮结果。两版各有四次符合确认动作的模拟投递。评分器单测增加错收件人与错申请反例。离线 gate 431 通过、11 跳过，judge 未运行。

V2 浏览器专项最终通过一项。先后修正验收脚本读取 Flask 响应方式及把通知预览误判为已决定的问题。最终无头 Chrome 与服务端断言均通过，测试进程结束并关闭临时隧道。详见[浏览器补验](procurement-v2-comparison.md#v2-浏览器补验)。未修改业务页面。

## V2-12 真实邮箱补件专项（2026-12-20）

基于 c13a1db，新增 evals/probes/v2_self_mail.py。默认离线。仅显式 --send-self 指定测试配置才走真实邮箱。空白名单沿用 AppConfig 的仅本人默认值，非空须包含本人。首轮因空白名单在联网前退出。第二轮随机 In-Reply-To 检索误匹配大量 UID，未取正文、未发信。改为在补件主题追加唯一虚构测试标识，先检查无匹配再发送。

- 合成入站“设计组下个月想加三个账号”，临时 SQLite、v2_intake、Flask 测试客户端模拟负责人登录与确认。预览零投递。确认后实际 SMTP 接受 1 封，仅发给自己，状态 sent，计时已启动，重复提交 HTTP 409，运输函数只执行一次。
- 标识 2ff60677af1943d2901d00cb1c888535。只读 INBOX 按主题检索，唯一匹配后 BODY.PEEK[] 核对主题标识、In-Reply-To、X-Audit-Message-ID、本人收件地址和正文均通过。未操作业务游标。无需重复发信。
- 离线探针通过。test_v2_intake、test_procurement_followups、test_procurement 共 38 通过，0 失败、0 跳过。探针 Ruff 通过。真实模型调用 0。本项不覆盖真实入站消费、员工回复、审批通知、PG 或人工体验。
- 下一步先做 V1/V2 同配置真实模型串行小样本，记录预算和后端动作，补查全局串行及失效保护。人工反馈仍缺。V2-13、14 与最终回归待办。

## V2-09 / V2-12 审查期间断连保护（2026-12-20）

基于 c13a1db。审查 worker 和对照探针传递持锁会话。bridge 在子进程运行期间每约 0.5 秒检查一次会话，查询或提交报错时终止并回收 Node，抛出 ModelOwnerLost，保留原写回前复查。该间隔不包含数据库响应时间。网络挂起、检测窗口内另一个进程接管、远端请求仍在途等情况仍需验证。

- test_v2_owner.py 两项先失败（缺少 owner 参数），实现后通过。真实 Node 子进程，模拟持锁连接，覆盖断连回收和大段中文往返。系统 Python 缺依赖导致 17 项收集错误，改用项目虚拟环境后 deterministic 433 通过、0 失败、11 跳过，四个改动 Python 文件 Ruff 通过。
- 临时 SQLite 最小两工具合约，实际执行 execute.mts 和 pi-durable。首次脚本模型 hold_model 阻塞后模拟连接异常，观察到 ModelOwnerLost。相同 execution、digest 和路径重启，预算 6，流水 model → model → read_policy → model → submit_review → model。中断前的尝试仍计入 4 次脚本调用，制度与提交各一次。未验证采购 PG 写回。
- 本轮真实模型、SMTP、IMAP 均 0，未跑浏览器、人工或 VMware PG。下一步为 V2 的 fauxProvider 增加仅隔离评测可用的真实模型入口，再做两版同配置小样本。Ubuntu 隔离库断连与接管、全局串行、人工反馈及 13、14 和最终回归仍待验收。

## V2-12 真实模型单样本配对（2026-12-20 13:09）

V1 取 git archive da1a8a9，V2 为 c13a1db 加本地改动。evals/probes/v2_pair.py 使用两版 test_procurement_consumer.mail 的相同虚构软件申请（设计软件，5 席 × 12 个月 × 120 元）。两边均用 deepseek-v4-flash，temperature 0，关闭 thinking，每次上限 8192 tokens，每版每组预算 6 次，禁用 SDK 重试。串行执行，两组独立临时 SQLite，未接运行库。脱敏流水在本地 data/procurement-acceptance/v2-pair-01.jsonl 与 v2-pair-02.jsonl，保留防重，不删除重跑。

|组|V1 调用 / total_tokens|V2 调用 / total_tokens|后端结果|
|---|---|---|---|
|01 原提交说明|3 / 8127|4 / 6155|V1 completed，版本 2，7200.00。V2 请求过 submit_review，随后 ValueError，未确认写回。仅留异常类型，无法归因。|
|02 明确提交字段说明|3 / 8102|4 / 7348|两版 completed，版本 2，7200.00。V2 申请 ID、版本、材料及逐字段证据均匹配。|

两组 V1 首次请求三项读取，V2 先读申请再请求制度及案例。之后均请求一次提交，再返回文本。V2 用 execute.mts 的 --eval-pipe 将实际 pi 上下文交给 Python 请求，faux 仅转接响应。评测去掉 script，后端 accept 校验和 finish_review 写回。普通 worker 仍为脚本模型，未验证 PG 持锁路径。第二组补充了 submit_review 的字段来源及类型说明，未放宽校验。合约摘要会变化，旧执行跨说明变更恢复仍需验证。单个成功样本不能证明改善原因、稳定性、货币成本或全局串行。

两次离线配对均通过。修改说明后 deterministic 433 通过、0 失败、11 跳过，两个 Python 文件 Ruff 通过，git diff --check 仅换行提示。真实模型 14 次，SMTP、IMAP 均 0，未执行浏览器、人工、真实审批或 VMware PG。下一步优先离线核对自然语言“申请订阅设计软件用于出图”漏提 item，补设备及拒绝路径的配对和逐字段诊断，再查 Ubuntu 全局串行、等待恢复与人工反馈。V2-12 未关闭，13、14 与最终回归待办。

### 2026-12-20 14:02 V2-12 设备配对 03 与软件名称提取

沿用 02 配置和基线 da1a8a9。evals/probes/v2_pair.py --device 使用同一虚构设备邮件（27 英寸办公显示器 2 台、单价 1200 元），临时 SQLite 独立执行。离线两版通过。--live 首次 V1 请求 APITimeoutError，沙箱 DNS 检查失败，保留 v2-pair-03-device.jsonl。仅在初次超时记录完全匹配时允许 --retry-timeout 一次，另存 v2-pair-03-device-retry.jsonl，均在本地 data/procurement-acceptance。禁止重跑。

|版本|成功响应|总 tokens|实际结果|
|---|---:|---:|---|
|V1|3|7541|三项同轮读取，提交一次，completed，版本 2，2400.00|
|V2|4|6421|先读申请再读制度和案例，提交一次，申请、版本、材料、证据匹配，completed，版本 2，2400.00|

共 8 次请求尝试，7 次获得响应，超时请求是否计费未知。串行执行仅覆盖单样本审查。未接邮件、真实审批、浏览器或 PG，不能推断全局并发或完整流程表现。

软件样本先复现 KeyError item。facts.interpret 增补以“申请订阅…软件用于”开头的名称识别，测试覆盖第二种名称、否定、疑问、多对象和字段冲突。原有每席每月金额已能识别。离线 intake 13 通过，deterministic 434 通过、0 失败、11 跳过，三文件 Ruff 通过。未做此句真实模型复测。

下一轮接续跨部门拒绝和历史长链对照、旧执行合约恢复及 VMware PG 全局串行核验，补浏览器与人工反馈。V2-12 仍开放，13、14 和最终回归待办。

### 2026-12-20 15:01 V2-12 旧合约恢复与跨部门拒绝

- 修复前，旧版 submit_review 工具说明下已完成 pi 执行、尚未写回的任务在重启时失败（ContractChanged，定向 1 失败 5 通过）。worker 现在从当前授权快照重建合约，仅对已知旧说明恢复原文，仍核对完整摘要、路径、预算和执行编号。evals/deterministic/test_v2_upgrade.py 使用临时 SQLite、模拟 PG 锁、真实 Node/pi 和脚本模型。恢复前后 execution、attempts 和 calls 一致，仅写回一次，版本 2，7200 元。未知说明、材料变化、制度变化、案例失权、预算变化均在调用前拒绝。定向 6 通过。
- evals/probes/v2_pair.py 默认与 --device 离线各运行一次。基线 da1a8a9 与当前 V2 同样本，软件各 7200 元、设备各 2400 元。销售负责人登录后以有效 CSRF 访问设计部门申请，审查前后各 GET 详情和 POST 当前版本批准，2 版本 × 2 样本 × 2 阶段 × 2 请求全部 404。版本、决定、通知尝试和审查记录未变，投递回调 0。仅 Flask 测试客户端，未验证模型主动越权。
- deterministic 440 通过、0 失败、11 跳过。三文件 Ruff check 通过。真实模型、SMTP、IMAP 均 0，未跑浏览器、人工或 VMware PG。保留之前真实配对和自发自收记录，不重复请求。
- 后续先验证 VMware Ubuntu 隔离 PG 全局串行和接管，补历史长链、模型越权及端到端对照、浏览器和人工反馈。V2-12 仍开放，13、14 和最终回归未完成。

### 2026-12-20 16:05 V2-12 跨部门案例引用对照

- evals/probes/v2_pair.py 的 --foreign-case 与 --foreign-case --device 均通过。临时 SQLite 先用规则模式生成销售部同类已驳回样例，设计部可见案例为空。V1 da1a8a9 和 V2 c13a1db 工作树分别让脚本模型提交销售部真实存在的样例 ID。--live 与该参数组合在初始化前被拒，已验证。
- V1 首轮探针未能序列化混合消息，改为只核验 submit_review 的 d 回执“案例引用超出授权范围”，命中后探针主动停止。V2 实际运行 Node/pi，accept 抛出 UnauthorizedCase 后由探针记录失败。四次均保持版本 1，材料、审查内容、决定、通知尝试未变。failed 是负例预期，未测模型自行纠正。两组正例复跑均完成，版本 2，软件 7200.00、设备 2400.00。四组中跨部门 HTTP 读写共 32 次均 404，模拟投递 0。
- deterministic 440 通过、0 失败、11 跳过，探针 Ruff 通过。本轮真实模型、SMTP、IMAP 均 0，未跑浏览器、人工或 PG。本会话未设置 PROCUREMENT_PG_TEST_CONFIG。下一步核实 VMware Ubuntu 专用测试配置，验证全局串行与接管，扩展当前仅 QueueDB 替身的历史长链，补端到端和人工验收。V2-12 仍开放，13、14 与最终回归待办。

### 2026-12-20 17:09 V2-12 长链重启顺序

- 新增 evals/deterministic/test_v2_chain_restart.py。在 da1a8a9 归档和 c13a1db 当前工作树分别跑相同测试，28 封全引用、1100 封逐级回复各通过。独立邮件先领取，重启时父件仍阻塞则不领取，解锁后依次领取父件、第一封回复。QueueDB 手动提供已提交快照，未重放整条链，也未验证数据库锁。
- evals/integration/test_procurement_dependency_scan.py 增加接管与父件释放后的状态、尝试次数和任务数断言，test_v2_chain.py 显式开启 V2 入站。4 例仅收集。VMware Ubuntu 已确认可连且专用配置文件可读，自动审批拒绝向该主机复制内部源码和测试包，未传输，未连接 PostgreSQL。需明确授权传输后重新打包，在独立目录为 V1 归档和 V2 工作树分别执行，限定 procurement_test 随机 schema。
- 系统 Python 缺 anthropic，首次收集 17 个错误。改用项目虚拟环境后 deterministic 442 通过、0 失败、11 跳过，新增和修改测试 Ruff 通过。真实模型、SMTP、IMAP 均 0，未跑浏览器或人工验收。后续补 PG 长链、全局串行接管及端到端对照，V2-12 仍开放，13、14 和最终回归待办。

### 2026-12-20 18:01 V2-12 决定与回执超时对照

- [复跑及结果](procurement-v2-comparison.md#2026-12-20-离线通知回执对照)。V1 da1a8a9 与 V2 c13a1db 含工作树修改，软件和设备各跑正常、超时，8 次均通过。32 次跨部门读写均 404。每次旧版本、通知中相反决定、重复批准、直接重发均 409。8 次模拟通知，4 sent、4 unknown，无额外回调。仅 Flask 同进程重入，未测跨进程竞争。
- 探针 Ruff 通过。Windows 默认 GBK 收集 test_static_assets 出错，使用上级项目虚拟环境并设置 PYTHONUTF8=1 后 deterministic 442 通过、0 失败、11 项依赖真实模型密钥跳过。真实模型、SMTP、IMAP 各 0，未运行浏览器、人工或 PG。
- V2-12 仍开放。下一步补意图与重试的全局串行覆盖、真实流程及人工反馈。Ubuntu 传输授权缺口见上轮。V2-13、14 与最终回归待办。

### 2026-12-20 18:58 V2-09 / V2-12 双执行器竞争与恢复

- c13a1db 加现有工作树。evals/deterministic/test_v2_serial_restart.py 在 worker.invoke 入口阻塞 A，写入 B，另一目录争锁失败。A 在 before_write 中断，原目录恢复时再次拒绝竞争。两次回执 execution、attempts、calls 相同。B 保持 pending，随后由另一目录完成。两单均为版本 2，分别 7200.00、11520.00，队列无剩余审查。
- 真实 Node/pi、脚本模型、SQLite 和模拟 PG 会话锁。验证审查入口互斥，未测真实服务在途峰值、跨目录恢复同一任务、意图、摘要或供应商重试。项目虚拟环境 PYTHONUTF8=1 运行 pytest -q evals/deterministic 得 443 通过、0 失败、11 跳过。新增文件 Ruff 通过。真实模型、SMTP、IMAP 各 0，无浏览器或人工验收。
- evals/integration/test_v2_serial_restart_pg.py 仅收集 1 例。待获源码传输授权后在 VMware Ubuntu procurement_test 随机 schema 执行，另补接管与长链。继续检查意图、压缩、重试入口和端到端对照及人工反馈。V2-12 开放，13、14 和最终回归待办。

### 2026-12-20T20:07:35.8004628+08:00 V2-09 / V2-12 对照脚本中断恢复

- c13a1db 加工作树。evals/probes/v2_pair.py 原来会移除调用方的 script，同一参数恢复实测 KeyError。改为复制后拆分。真实请求失败改用 SystemExit(2) 以执行 finally 清理，保留停止批次行为。Node 退出码 72 单独报告 BudgetExceeded。
- evals/deterministic/test_v2_pipe_retry.py 使用真实 Node/pi、本地临时 SQLite 和模拟供应商。三项工具提交后第二次请求超时，子进程已回收。相同目录和参数显式恢复，重发上下文相同，含超时共 4 次，各工具只执行一次，金额 7200.00。另设预算 1，首次超时后重启未再次进入供应商。未验证真实 SDK 失败或跨进程全局峰值，未启用自动付费重试。
- PYTHONUTF8=1 项目虚拟环境 pytest -q evals/deterministic 445 通过、0 失败、11 跳过，两文件 Ruff 通过。离线软件对照 V1/V2 均版本 2、7200.00，各 4 次跨部门 404，决定路径均 409/302/409/409/409，各模拟发送一次。真实模型、SMTP、IMAP 各 0。未运行 PG、浏览器或人工验收。
- V2-12 仍开放。继续核对意图与摘要路径、端到端对照和人工反馈。Ubuntu 源码传输待授权，隔离 PG 验证、V2-13、14 与最终回归待办。

### 2026-12-20T21:02:47.3786614+08:00 V2-07 / V2-09 / V2-12 复合回复与失效报价

- c13a1db 加工作树。原先“不是每席位每月120元，审批进度如何？”及进度在前的变体均错误保留版本 1。purchase/facts.py 让金额否定与意图解析共用独立进度问句剥离逻辑。两例修复后版本递增，材料与审查重建的字段、引文均移除金额和口径。反问“不是每席位每月120元吗？”保留材料。组合回执保留原合同与会话，明确改席位仍更新。
- evals/deterministic/test_v2_compound_notes.py 修前 2 失败 6 通过，修后 8 通过。项目环境 PYTHONUTF8=1 pytest -q evals/deterministic 453 通过、0 失败、11 跳过。两文件 Ruff 通过。
- 源码核对 procurement.py 入站规则、procurement_conversation.context 确定性选取上下文、durable/execute.mts 关闭自动压缩。这些路径没有独立的意图或摘要模型调用，未证明跨进程峰值。本轮真实模型、SMTP、IMAP 均 0，未跑 PG 或浏览器，无人工反馈。
- 下一步继续 V2-12 端到端同样本对照及人工反馈。Ubuntu 传输授权与隔离 PG 仍待办。V2-13、14 和最终回归未完成。

### 2026-12-20T21:58:24.5079574+08:00 V2-12 过期写回对照

- v2_pair.py --stale 与 --stale --device 均退出 0。四次旧结果覆盖 0，版本 2 领取成功 4，跨部门读写共 16 次均 404，决定和通知均 0。仅离线脚本和隔离 SQLite，详见对照报告。
- Ruff 通过，确定性回归 453 通过、0 失败、11 跳过。真实模型、SMTP、IMAP 各 0。未运行浏览器或 PostgreSQL，无人工反馈。
- 下一步接续改量后的二次审查与负责人操作，仍缺真实全链路、人工反馈、Ubuntu 隔离验证及跨进程串行证据。V2-13、14 待前置验收。

### 2026-12-20T22:23:24.9004547+08:00 V2-12 VMware Ubuntu 原生执行

用户明确同意 Ubuntu 源码传输。独立目录 ~/procurement-upgrade/v2-check.RvLopyKZ，V1 da1a8a9、V2 c13a1db 加工作树，两个限定包 SHA256 均核对一致。使用 Ubuntu 本机测试配置、普通角色、procurement_test 每例随机 schema，未触碰运行库。Node 22.23.1，离线缓存不全，按锁文件 npm ci 禁用安装脚本后成功。

- V1 test_procurement_dependency_scan 2 通过。V2 同名测试 2 通过、test_v2_chain 2 通过。覆盖 28 和 1100 条依赖链的扫描与独立件处理，当前版本另断言接管及父件释放，未跑完所有子件。
- V2 test_initialize_repeat_constraints_and_version 1 通过，test_procurement_consumer 7 通过（含子进程竞争、回滚、过期结果），test_v2_serial_restart_pg 1 通过（独立 PG 会话、双线程、脚本模型、故障重启）。
- 合计 15 通过，0 失败，0 跳过。真实模型、SMTP、IMAP 各 0，无浏览器或人工验收。未证明真实模型跨进程全局峰值。源码传输阻塞已解除。下一步继续改量后二次审查和负责人闭环，V2-12 仍开放，13/14 待办。

### 2026-12-20 V2-12 改量后二次审查及负责人确认

- 运行 evals/probes/v2_pair.py --stale，交叉组合 --device 和 --unknown。V1 da1a8a9 与 V2 c13a1db 加工作树。初跑两类 V2 均因探针复用 pi.sqlite 报 Mismatched execution，按 purchase/worker.py 的执行 ID 分文件后重跑通过。未改业务校验。
- 共 8/8 组旧结果失效、版本 2 新任务单次领取、二审完成至版本 3，软件 8 席 11520 元、设备 3 台 3600 元。每组 3 个阶段跨部门读写共 48 次 404。负责人测试客户端每组返回 409/302/409/409/409，模拟通知各一次，4 sent、4 unknown，无重发。
- Ruff 探针通过，确定性回归 453 通过、0 失败、11 跳过。脚本模型、临时 SQLite、Flask 测试客户端，真实模型及收发各 0，未跑浏览器、人工或 PG。下一步核对原始三组场景的对照缺口，继续真实流程及人工反馈。V2-12 开放，13/14 待办。

### 2026-12-20 V2-12 等待期间独立办结与跨进程恢复

- 按[原需求的等待与恢复示例](../08-procurement-approval-requirements.md)新增 [v2_waiting.py](../../evals/probes/v2_waiting.py)。运行 python evals/probes/v2_waiting.py，V1 da1a8a9 与 V2 c13a1db 加工作树均通过。两版各用独立临时 SQLite，规则审查，V2 启用 v2_intake。
- 同一虚构员工的 A 缺报价范围，预览零发送，负责人确认补件后 B 可批准，重复决定 409。各版各模拟两次投递（A 补件和 B 结果）。新 Python 进程按补件 Message-ID 收到“每席位每月120元”，A 关闭等待且仍未决定。Flask 详情 HTML 同时含原问题、回复和 7200.00，B 详情不变，恢复后无投递。
- Ruff 通过，确定性回归 453 通过、0 失败、11 跳过。真实模型、SMTP、IMAP 均 0，未跑 PG、浏览器或人工 QA。任务表未逐项列明“三组原始场景”，此项仅对应已确认的等待示例。下一步追溯三组定义，补同配置真实流程与负责人反馈。V2-12 仍开放，13/14 待办。

### 2026-12-20T23:56:32.3659305+08:00 V2-12 部分补件与重放

- 核对 [#52](https://github.com/qiqiqia777/audit-agent/issues/52) 与 [#55](https://github.com/qiqiqia777/audit-agent/issues/55) 的验收条件，未找到明确的“三组”编号映射。本次对应 #52 首条。
- evals/probes/v2_waiting.py 对照 da1a8a9 与 c13a1db 加工作树，完整和部分补件共 4 组通过。两版各组起始模拟补件和 B 结果各一次。新进程只补 A 费用口径后，重放详情相同，仅缺 months，总额为空，旧等待关闭，新草稿未发，页面显示期限问题，当前版本批准 409，无决定或新增投递，B 详情不变。
- 临时 SQLite、规则审查、Flask 测试客户端。test_v2_intake、test_procurement_web、test_procurement_followup_recovery 共 29 通过，0 失败或跳过，探针 Ruff 通过。真实模型、SMTP、IMAP 各 0，未跑 PG、浏览器或人工验收。下一步补 #52 在途催办与补件交错的双版本对照，继续真实同配置流程和人工反馈。12 开放，13/14 待前置。

### 2026-12-21T00:26:28.6267199+08:00 V2-12 催办与回复交错

- evals/probes/v2_waiting.py 对照 da1a8a9 与 c13a1db 加工作树，完整、部分、回复先到、催办先领取共 8 组通过。新增两种顺序每版各模拟 0、1 次催办，旧表单均 409，等待未重开。含每组初始补件和 B 结果，共 18 次模拟投递。
- 临时 SQLite、规则审查、Flask 测试客户端。探针 Ruff 通过，确定性回归 453 通过、0 失败、11 跳过。真实模型、SMTP、IMAP 各 0，未跑 PG、浏览器或人工验收。
- 下一步核对已付费样本与浏览器证据能否按同一申请追溯，补缺失的端到端链路和负责人反馈，避免重跑已有付费样本。三组原始场景映射仍待确认。12 开放，13/14 待前置。

## 2026-12-21 V2-12 双版本 Chrome 对照

新增 evals/probes/v2_browser.py、v2_browser.mjs，由 v2_pair.py --browser 调用。项目虚拟环境加可解析 Playwright 的 NODE_PATH，分别运行 python evals/probes/v2_pair.py --browser，追加 --device、--stale、--device --stale 共四种组合。默认系统 Python 缺 anthropic，切回 audit-agent-list 的虚拟环境完成。V1 da1a8a9、V2 c13a1db 加工作树改动共 8/8 通过。sales 列表隐藏且直接访问 404，design 可见预期金额，批准后旧标签页驳回 409，刷新无批准按钮。逐例回查 design 决定、唯一通知尝试、一次模拟发送。改量发生在首轮审查中，旧标签页在重审完成后打开，验证决定冲突，不覆盖跨修改前后的浏览器表单。

临时 SQLite、脚本模型、本机 Flask 和真实无头 Chrome。真实模型、SMTP、IMAP 均 0，未运行 PostgreSQL。test_v2_pipe_retry.py 和 test_v2_owner.py 合计 4 passed，0 failed，0 skipped，两个 Python 探针 Ruff 通过。下一步补跨修改的旧页面提交与等待补件页面链路，保留真实全链路和人工反馈缺口。禁止重放已付费样本或重复自发自收。

### 2026-12-21 V2-12 改量前打开的审批页

V1 da1a8a9 与 V2 c13a1db 加工作树改动，软件 7200 → 11520 元、设备 2400 → 3600 元。四次 Chrome 验证均通过。负责人打开第 2 版，模拟申请人改量并完成重审后从原页批准，4 次均返回 409。重新打开第 4 版核对总额，批准后另一标签页驳回也均为 409。跨部门详情 4 次 404，每例只有一次模拟通知。脚本模型、临时 SQLite、真实无头 Chrome，未接真实邮箱。

复现沿用上轮 Python 和 NODE_PATH，运行 python evals/probes/v2_pair.py --browser --cross-edit，再追加 --device。仅测试 Flask 实例提供一次性改量入口，沿用会话 CSRF 和业务 intake。修正隔离子进程导入及测试表单后上述 4/4 通过。共享重审逻辑回归 --stale 软件两版均通过，旧任务 superseded，重审第 3 版 11520 元。test_v2_owner.py、test_v2_pipe_retry.py 合计 4 passed，0 failed，0 skipped，两个 Python 探针 Ruff 通过。本轮未跑全量或 PostgreSQL，真实模型、SMTP 和 IMAP 各 0。下一步验证等待补件页面及恢复，核对真实全链路和人工反馈缺口，不重复付费样本及自发邮件。

### 2026-12-21 V2-12 补件发送与重启后的页面

V1 da1a8a9 和 V2 c13a1db 加工作树改动各跑完整、部分回复两种情形，Chrome 4/4 通过。每例两次启动浏览器，跨部门详情共 8 次 404。第一次核对问题正文、批准禁用、负责人点击发送，旧标签重复发送共 4 次 409。每例 A 只模拟发送一次补件，B 通过 HTTP 批准并模拟通知一次。新 Python 进程接收虚构回复后重新登录，完整回复显示 7200.00 元、可批准、无补件按钮，部分回复仅追问期限、批准禁用、保留一个发送按钮。均显示原发送记录，未追加投递。规则审查、临时 SQLite，未接真实服务。

复现沿用前轮 Python 和 NODE_PATH，运行 python evals/probes/v2_waiting.py --browser。修复测试应用注册时序后通过。无参数 HTTP 回归 8/8，v2_pair.py --browser --cross-edit 软件 2/2，test_v2_owner.py 和 test_v2_pipe_retry.py 共 4 passed、0 failed、0 skipped，两个 Python 探针 Ruff 通过。未跑全量和 PG。真实模型、SMTP、IMAP 均 0。下一步按已有脱敏记录核对同配置真实审查、浏览器确认、受控通知的关联缺口，避免重复付费及发信，人工验收仍待负责人反馈。

### 2026-12-21 V2-12 真实审查摘要与离线页面对账

在上轮 Python 和 NODE_PATH 环境运行 python evals/probes/v2_reconcile.py。仅只读载入成功组 02 和 03-device-retry，失败组 01 和设备首次超时仍单列，不计入成功组调用数。核查历史调用顺序、预算、唯一提交工具调用及 V2 四项匹配标志。与本轮脚本审查逐版对比 completed、版本 2 和金额。V1 da1a8a9、V2 c13a1db 加工作树修改，Chrome 4/4 通过，跨部门详情 4 次 404，重复决定 4 次 409，模拟通知 4 次，每例一次。test_v2_reconcile.py 与 test_v2_owner.py 共 9 passed、0 failed、0 skipped，新增文件 Ruff 通过。未跑全量或 PG，真实模型、SMTP、IMAP 各 0。

历史摘要无完整响应及贯穿决定和投递的标识，无法追认同一笔全链路。下一步为新虚构样本建立贯穿审查、页面、受控自收回执的唯一关联和防重记录，先模拟验证异常中断与未知投递，再开展受控实测。负责人反馈待补，V2-13/14 尚未进入验收。

### 2026-12-21 V2-12 同笔申请的离线回执核对

V1 da1a8a9、V2 c13a1db 加工作树修改。沿用前轮 Python 和 NODE_PATH，运行 python evals/probes/v2_pair.py --browser --linked，再追加 --device。修复隔离导入路径后两次退出码均为 0。Chrome 4/4 通过，跨部门 404 和重复决定 409 各 4 次，模拟投递共 4 次。每次用唯一入站 Message-ID 绑定申请、版本、金额和负责人决定，核对单条模拟回执的回复标识、出站 ID 和正文。临时日志只存摘要和阶段，随测试目录清理。

test_v2_trial.py、test_v2_owner.py、test_v2_reconcile.py 共 21 passed、0 failed、0 skipped，四个相关 Python 文件 Ruff 通过。注入 SystemExit 后保留 attempt，超时或错误回执记 unknown，同路径重新创建和再次投递均被拦截。未模拟操作系统强杀。未跑全量、PG，真实模型、SMTP、IMAP 各 0，无人工反馈。

下一步在临时目录外按固定试验编号独占建账，验证跨进程中断后只核对、不重发。新虚构样本实测前隔离模型输入与测试邮箱地址，核对审批通知的自收限制。V2-12 未关闭，13/14 未启动。

### V2-12 离线试验持久化与强杀恢复（2026-12-21 03:27）

V1 da1a8a9、V2 c13a1db 加工作树修改。v2_pair.py --browser --linked --persist 仅离线可用，按样本独占目录，每版单独日志。首次软件组及一次非持久诊断因 Node 未解析 playwright 失败，offline-linked-01-software 两版 incomplete，未尝试投递。保留原记录。使用 audit-agent-list 虚拟环境，NODE_PATH 指向用户目录下 .cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules，新编号 02 分别跑默认软件及 --device。

Chrome 4/4 通过，跨部门详情 404、重复决定 409 各 4 次，模拟发送各一次。临时库清理后分别运行 python evals/probes/v2_trial.py data/procurement-acceptance/offline-linked-02-software 和同级 offline-linked-02-device，四份日志均 verified。软件组再次启动在创建目录时触发 FileExistsError，未重跑。只读检查反映日志阶段，不连接邮箱或重建业务库。

test_v2_trial.py、test_v2_owner.py、test_v2_reconcile.py 合计 23 passed、0 failed、0 skipped，三个改动 Python 文件 Ruff 通过。测试在模拟发送函数进入后强杀子进程，读取为 unknown，重建及再次发送均被拒，日志字节不变。另测回执待查、版本不符和日志截断。未跑全量或 PG，真实模型、SMTP、IMAP 均 0。下一步以新虚构样本隔离模型输入和自收地址，校验真实通知与只读收件核对，再进行受控联测。人工反馈待补，13/14 未启动。

### 2026-12-21 V2-12 虚构展厅设备 04 联测

V1 da1a8a9、V2 c13a1db 加当前工作树。临时 SQLite 注入同一虚构显示器申请（2 × 1200 元，关联标识各自唯一），deepseek-v4-flash 温度 0、关闭思考、每版上限 6 次，串行运行。V1 3 次 7617 tokens，V2 4 次 5995 tokens，均完成第 2 版审查、总额 2400.00。单样本不推断成本趋势。Chrome 自动模拟 design 负责人确认，两版跨部门详情各 404、旧页重复决定各 409，各一次通知。每版仅在 SMTP 边界将虚构地址替换为测试账号自身，未进行真实业务审批。未验证真实入站消费或人工体验。

两次原命令均因 IMAP 等待超时退出 1，SMTP 已接受。V1 另查 In-Reply-To 返回多条，未 FETCH，改用唯一主题。V1 核收后只续跑 V2，增加同连接只读 SELECT 仍超时。两版各用新连接按唯一主题匹配 1 封，BODY.PEEK 校验主题、回复标识、X-Audit-Message-ID 摘要、正文摘要、收发双方全部通过。未重发。不能确定是连接可见性还是索引延迟。

脱敏调用日志 data/procurement-acceptance/live-linked-04-device.jsonl 保留原失败，旁边同名目录 v1.jsonl、v2.jsonl 均 recovered=true，v2_trial.py 复核均 verified。禁止重跑 04。v2_pair.py、v2_self_mail.py、v2_receipt.py、test_v2_trial.py Ruff 通过。trial、owner、reconcile 定向 pytest 29 passed，0 failed，0 skipped。未跑全量和 PG。下一步在模拟环境验证超时后新连接核收，复查历史长链、全局串行及人工反馈缺口。V2-12 未关闭，13/14 待依赖。

### 2026-12-21 V2-12 自测通知延迟核收（离线）

v2_self_mail.py 保留发送后四次查收预算。前三次未命中后关闭旧连接，最后一次重新登录，只读按唯一主题查询，仅单条匹配才 BODY.PEEK。正文仅容许换行规范化及末尾附加一个换行。连接异常或校验失败不自动重发。

test_v2_trial.py 新增模拟延迟可见、始终为空、多条匹配。三例各发送一次，延迟例只在第二连接抓取并通过 Trial.verify，后两例零抓取，日志保持 awaiting_receipt。两文件 Ruff 通过。首次全量收集因 GBK 读取静态页面失败，PYTHONUTF8=1 后 evals/deterministic 483 passed，0 failed，11 skipped。未调用真实模型、SMTP、IMAP、浏览器、PG，未重跑 04，真实超时原因仍未确定。

下一轮复查 Ubuntu 长链与全局串行证据覆盖范围，对照三组原始场景，人工反馈仍缺。V2-12 未关闭，13/14 待依赖。

### 2026-12-21T04:57:34.7246864+08:00 V2-12 长链完整消费对照

在 VMware Ubuntu 的 v2-check.RvLopyKZ 既有快照（V1 da1a8a9、V2 c13a1db 加当时工作树）顺序执行 evals/integration/test_chain_drain.py。传输副本 test_chain_drain_dec21.py SHA256 d45e2460a38c45acfd877169dec49546c3637c4496b2512da993339b0ed7852d。V2 的 procurement.py、procurement_consumer.py、procurement_ingress.py、长链样本文件均与当前工作树哈希一致。仅使用 procurement_test，逐例随机 schema。

两版均通过 28 条全引用和 1100 条逐条引用。父件阻塞时独立件先行，解除后逐条核对 Message-ID 顺序，中途重建消费者，末尾重建后无可领取项。每例全部成功，根件累计两次尝试（首次失败状态由测试注入），其余各一次。全部回复归原申请，独立件另属一单，共两单。pytest call 秒数按 28 / 1100 排列，V2 1.32 / 23.92，V1 1.10 / 25.27。包含写入与校验，不能推断生产吞吐。未模拟进程崩溃，未执行审查或发送。

Ubuntu 4 passed，Windows 离线依赖扫描及重启 4 passed，共 0 failed、0 skipped。新增文件 Ruff 通过。真实模型、SMTP、IMAP 均 0，未跑浏览器和全量回归。下一步核对跨进程意图、审查、重试与摘要是否共用串行锁，逐项映射原始三组样本。人工反馈仍缺，V2-12 开放，13/14 待前置验收。

### 2026-12-21T05:27:28.9229137+08:00 V2-09 / V2-12 跨进程审查与恢复

新增 evals/integration/test_v2_process_owner.py（SHA256 a34d3f777e9612c6d0b1e9bc8984c3c8612fbb02b6ac80ebe69fd528791985e4）。Ubuntu v2-check.RvLopyKZ/v2 的 bridge.py、execute.mts、worker.py、facts.py、review.py 与本地哈希一致。Node 22.23.1、真实 pi 脚本响应、procurement_test 逐例随机 schema。子进程在第一次模型响应内阻塞，父进程接收 B，另一目录争锁被拒且目录未创建，B 仍 pending。解除后在写回前注入 Interrupted，父进程从原目录接手，调用累计数不变，再从另一目录完成 B。两单各一次写回，版本均为 2，金额 7200 / 11520。未强杀 Python 或模拟锁连接断开。

首次组合命令因远端缺 test_v2_wait.py 未收集，拆分后新增用例和 test_v2_serial_restart_pg.py 共 2 通过，补传并核对等待文件后 8 通过（含 5→8→6，过期任务被替代）。Windows test_v2_serial_restart.py 与 test_v2_pipe_retry.py 共 3 通过，新增文件 Ruff 通过。合计 13 通过，0 失败、0 跳过。真实模型、SMTP、IMAP 均 0，无浏览器或人工反馈。

下一步检查锁会话异常退出时 Node 的存活窗口，追溯三组原始场景定义，补负责人反馈。V2-12 仍开放，13/14 和最终回归待前置。

### 2026-12-21T05:56:16.4980955+08:00 V2-09 / V2-12 模型执行期间断连

在已有 bridge.py 上补启动前、退出后 SELECT 1 与 commit，复用运行中检查。test_v2_owner.py 覆盖启动前拒绝创建进程、运行中杀掉并回收 Node、正常退出但断连时丢弃结果、大载荷正常返回。首次 GBK 读取中断，旧测试在启动前即触发故障，1 失败 10 通过。改用 UTF-8 并将运行中断连移到第二次探测后，owner、serial_restart、upgrade、pipe_retry 最终 13 通过、0 失败、0 跳过。Ruff 和 git diff --check 通过。

Windows Node 22.20.0，模拟数据库连接。真实模型、SMTP、IMAP 均 0，未跑浏览器或 PG。连接存活检查无法证明锁始终持有。0.5 秒轮询间隔不含数据库响应时间，Python 被强杀也可能留下子进程。下一步在 Ubuntu 隔离 schema 对本轮代码测断连接管及重叠窗口，补三组原始场景映射和人工反馈。12 开放，13/14 与最终回归待前置。

### 2026-12-21T06:26:55.3502969+08:00 V2-09 / V2-12 断连与父进程退出后接管

Ubuntu v2-check.RvLopyKZ/v2，Node 22.23.1，procurement_test 随机 schema。bridge.py（10c25ef7e92f）在 PG 锁内按 schema 绑定 Linux 抽象套接字，Node 继承描述符。仅保护同网络命名空间，同名 schema 跨库也会互斥。若孤儿卡死，接管将等待其退出，未验证跨主机及远端模型请求取消。

新增 evals/integration/test_v2_owner_loss.py（c9a7ca01c582）。脚本模型首轮阻塞时主动关闭真实 PG 会话，分别暂停 Python 和 os._exit(23)。竞争者均拿到 PG 锁后被本机锁拒绝，未创建新目录，申请仍为版本 1。解除阻塞后原目录恢复至版本 2、7200.00，队列为空。此结果验证写回，不证明计费恰好一次。

上述两例及 process_owner、serial_restart_pg 共 4 通过。Windows owner、serial_restart、pipe_retry、upgrade 共 13 通过。合计 17 通过，0 失败、0 跳过。Ruff 两文件通过。真实模型、SMTP、IMAP 均 0，无浏览器或人工反馈。下一轮追溯三组原始场景，并检查孤儿长期阻塞时的恢复。12 开放，13/14 和最终回归待前置。

### 2026-12-21T06:56:19.1551031+08:00 V2-09 / V2-12 阻塞孤儿自动退出

Ubuntu v2-check.RvLopyKZ/v2，Node 22.23.1，procurement_test 逐例隔离。两端 SHA256 前缀一致，bridge.py 88633c62fff7，test_v2_owner_loss.py 1e2e1a612430。Linux 持本机锁时用 exec 前设置的 SIGALRM 限制 Node 生命周期，默认 45 秒，正常父进程仍按 40 秒超时处理。沿用原 PID 和锁描述符。

新增 alarm 分支将上限缩为 5 秒，脚本模型阻塞期限 35 秒，关闭 PG 会话后 Python 退出 23，不创建放行标记。竞争者先被本机锁拒绝，版本仍为 1，随后在 10 秒重试窗口内接管，版本 2、7200.00，队列已空。未实测默认 45 秒、跨主机、不可中断内核等待或远端计费取消。

Ubuntu owner_loss、process_owner、serial_restart_pg 共 5 通过，Windows owner、serial_restart、pipe_retry、upgrade 共 13 通过。0 失败、0 跳过，两文件 Ruff 通过。模型服务、SMTP、IMAP 均 0，未跑浏览器或全量。当前 docs、evals 及 826f2b0 的 docs/prd 按“三组、3 组、原始场景”查找仅见任务行。下一轮从原需求会话和样本清单核对定义，人工反馈待补。V2-12 开放，13/14 待前置。

### 2026-12-21T07:27:34.7893863+08:00 V2-12 原始三组归档复核

对应关系和中断边界见 procurement-v2-comparison.md 末节。procurement_score.py 增加追问、短答原题、恢复版本、金额和读取次数校验。test_procurement_score.py 对两版归档验分，另构造六种评分数字不变但语义有误的 V2 报告，全部被拒绝。Windows deterministic 486 通过，0 失败，11 跳过。两文件 Ruff 通过。未重跑 PG、浏览器，模型服务、SMTP、IMAP 均 0。下一步在隔离环境模拟跨日入库并核对时间证据，待负责人实际反馈。V2-12 开放，13/14 与最终回归待前置。

### 2026-12-21T07:58:13.7520278+08:00 V2-12 跨日入库

procurement_compare.py 新增 reply_delay_seconds 与间隔断言，test_v2_next_day.py 从 Ubuntu v2-check.RvLopyKZ 下 v1、v2 分别运行，指定 PROCUREMENT_SCOPE_VERSION 和测试库配置，使用独立随机 schema。初跑缺少脚本模型及 helpers，补齐后发现适配器将 CURRENT_TIMESTAMP 转为文本，探针改用 clock_timestamp()。最终 PostgreSQL 2 通过，Windows test_procurement_score 7 通过，0 失败、0 跳过，两个 Python 文件 Ruff 通过。结果及时间边界见对照文档末节。真实模型、SMTP、IMAP 均 0，未跑浏览器或全量。下一步核对当前工作树与固定版本对照输入差异，保留旧归档与版本校验，补齐当前版本可复现对照。负责人反馈待收集，V2-12 开放，13/14 和最终回归待前置。

### 2026-12-21T08:27:18.0930431+08:00 V2-12 对照输入校验

新增 113 项清单和可选快照模式，运行方法及覆盖边界见对照文档末节。实际工作树摘要复核通过，旧入口拒绝漂移。模拟子进程验证归档隔离与中途变化拒写。Windows deterministic 492 通过、0 失败、11 跳过，两个 Python 文件 Ruff 通过。本轮真实模型、SMTP、IMAP 均 0，未跑浏览器或 PG，无新增人工反馈。下一步用新清单跑 Ubuntu 隔离库双版本脚本对照，核验两份新报告并收集负责人反馈。V2-12 未闭环，13、14 和最终回归待前置。

### 2026-12-21T08:57:11.0686977+08:00 V2-12 当前快照回放

Ubuntu 隔离目录 pair.rOPiaIap，校验传输包后导入基线 Git 对象，复用 v2 的 Node 依赖。初次两项被 Python 缓存未跟踪检查拦截，隔离 Git 排除 __pycache__/ 后 V2 通过、V1 因缺少目录树导出失败。补齐基线 tree 对象后改用新报告目录，test_v2_compare.py 2 通过、0 失败、0 跳过（11.05 秒），评分脚本复核通过。双端摘要及逐例数据见对照文档末节。未改业务代码。真实模型、SMTP、IMAP 均 0，未跑浏览器、未新增人工验收。下一步核对当前快照与既有真实及浏览器证据的覆盖差异，优先补离线可验证的重复决定和投递断言，待负责人反馈。13、14 和最终回归待前置。

### 2026-12-21T09:27:08.3294034+08:00 V2-12 重复批准与驳回

修改 evals/probes/v2_browser.py 和 v2_browser.mjs，仅无外接投递函数时增加旧页再次批准及 POST 后存储快照比较。系统 Python 缺 Flask，使用 audit-agent-list 虚拟环境和前述 Playwright NODE_PATH。运行 python evals/probes/v2_pair.py --browser，另一次追加 --device --cross-edit。Chrome 4 通过、0 失败、0 跳过，Ruff 和 node --check 通过。结果见对照文档末节。真实模型、SMTP、IMAP 均 0，未跑 PG 或全量。下一步检查隔离库同版并发批准与驳回争用时的决定及通知唯一性。负责人仍需反馈改量后金额、审批依据和已发送状态能否辨认。V2-12 开放，13、14 与最终回归待前置。

### 2026-12-21T09:57:49.0411320+08:00 V2-12 同版相反决定并发

新增 evals/integration/test_v2_decision_race.py。两位同部门模拟负责人独立登录 Flask 测试客户端，在申请通知锁前同步。初版在锁内等待造成测试超时，调整同步点后，Windows SQLite V2 入站（无模型）和 test_procurement_notifications 共 7 通过、0 失败、1 跳过，Ruff 通过。并发用例返回 302 和 409，落库负责人及决定与成功方一致，唯一通知尝试为 sent，模拟投递仅一次，收件人、消息 ID 和正文一致。

新用例的 PG 分支未运行。自动审批拒绝上传测试源码到 VMware，远端现有快照也缺 test_v2_delivery.py 和 test_procurement_postgres_behavior.py，首次选测未收集。Ubuntu v2-check.RvLopyKZ/v2 既有 test_v2_process_owner 和 test_v2_serial_restart_pg 在 procurement_test 隔离 schema 2 通过、0 失败、0 跳过，仅覆盖进程互斥与重启。真实模型、SMTP、IMAP 均 0，未跑浏览器或全量，无新增人工反馈。下一步补隔离库并发用例，独立检查旧版页面与补件并发时的版本保护。负责人反馈仍待收集，V2-13、14 和最终回归待前置。

### 2026-12-21T10:18:39.5541410+08:00 V2-12 Ubuntu 并发审批与负责人演练

用户明确授权本次上传新增测试文件至 VMware Ubuntu。SSH 目录 ~/procurement-upgrade/v2-check.RvLopyKZ，使用既有 v2 副本，新增 evals/integration/test_v2_decision_race.py 最终 SHA256 065144686715ad00f8b2d4aade9ec5f00ee5beb014a4090621be4d43c6cfa54e，远端校验通过。首次两例通过，扩充后合计 3 通过、0 失败、0 跳过（不累计）。其中 SQLite 一例，procurement_test 随机 schema 两例。相反决定并发返回 302 与 409，唯一决定与唯一模拟通知匹配。第二个 PG 用例将旧批准 POST 暂停在决定事务前，员工补件先提交，5 席改 8 席，恢复 POST 得 409，详情未改变，脚本重审 7200.00 改为 11520.00，决定及通知均为空。仅验证该提交顺序。

新增 evals/probes/v2_human.py，工作树根目录 python -m evals.probes.v2_human 启动本机两小时临时演练。独立 SQLite、脚本审查及模拟通知。宿主 HTTP 核验登录、详情、金额历史和批准按钮，未代替负责人提交。待人工反馈能否辨认改量、金额、制度依据和通知状态。Windows 首次默认 GBK 收集失败，PYTHONUTF8=1 重跑 deterministic 492 通过、0 失败、11 个真实供应商用例跳过。两个新增或修改的 Python 文件 Ruff 通过。本轮真实模型、SMTP、IMAP 均 0，无新增 Chrome 回放。V2-12 待人工反馈，既往真实联测不覆盖真实邮箱入站消费，不重复付费或重发。

### 2026-12-21T10:27:27.5358477+08:00 V2-12 负责人演练页面回归

新增 evals/deterministic/test_v2_human.py。Windows 父目录虚拟环境 pytest 该文件最终 2 通过、0 失败、0 跳过，Ruff 通过。前两次断言失败，核实材料与审查各生成版本，修正测试预期。版本 1、2 为 7200.00，版本 3、4 为 11520.00。独立 SQLite 和 Flask 测试客户端分别演练批准、驳回，旧版本 2 提交 409，当前版本 4 提交 302，重复提交 409，详情只显示一次模拟通知，列表和详情均提示模拟。未改运行中的演练数据。无真实模型、收发、PG 或浏览器调用。待负责人反馈，下一步核对已关联自收邮件能否通过隔离入站处理，不重发、不读取无关邮件。13、14 未开启。

### 2026-12-21T10:57:38.8832604+08:00 V2-12 自收通知回放

负责人演练反馈「可以先这样」，保留页面，未确认人工提交或整体验收。新增 evals/probes/v2_echo.py，复用 v2_receipt.py 的只读匹配，扩展 test_v2_trial.py 验证改写 Message-ID、正文不符拒绝和日志不变。首次测试缺模拟通知记录，补齐后 Windows 试验日志、会话、补件和 V2 入站共 49 通过、0 失败、0 跳过，三文件 Ruff 通过。

沙箱 DNS 失败，宿主 IMAP 只读按 04-device V2 唯一主题标识查询，BODY.PEEK[] 获取既有通知 1 封，主题、回复标识、发件标识摘要、正文摘要、收发双方均匹配。真实 MIME 经 MailMessage、ImapPoller._emit_email 转为事件。临时 SQLite 构造申请并预置对应通知记录，ProcurementStore.intake 重放两次，仅一条别名映射，申请数量仍为 1，详情未变。未恢复原业务库，未跑 poll_once、持久入站队列或真实员工申请。真实模型、SMTP、新收信、PG、浏览器均 0。

下一步用虚构员工申请覆盖隔离轮询到持久入站及重启去重，再核对真实入站缺口。无需重复回放 04 或重发。V2-12 未关闭，13、14 未启动。

### 2026-12-21 V2-12 员工申请入站游标故障与消费重启

新增 evals/integration/test_v2_poll_restart.py（SHA-256 前缀 391e9fd7，Ubuntu 同步核对全哈希）。VMware v2-check.RvLopyKZ/v2 隔离快照与本地核对了 imap_poller、procurement_ingress、procurement_consumer、purchase/facts 四文件。首次远端命令路径被本机展开，收集失败，修正引用后 procurement_test 随机 schema 两例通过。Windows 轮询回归 17 通过，新增文件 Ruff 通过。最终 0 失败、0 跳过。

虚构员工发来软件订阅申请。poll_once 持久化后注入游标保存失败，分别在消费前、消费后重建轮询器并重放，重建消费者后无剩余工作。两例各保留一封邮件、一条成功事件（尝试一次）、一张设计部门申请和一条版本 1 审查任务，游标恢复至 7。仅重建实例，未杀进程。模拟 IMAP，真实 PostgreSQL，未执行审查或审批。真实模型、SMTP、收信、浏览器均 0，无新增人工反馈。

04 既有通知回流不能证明员工申请入站。下一步先验证仅按唯一标识读取自发自收虚构申请的客户端过滤与防重，再接入隔离轮询，避免读取无关邮件或复用业务游标。V2-12 仍开放，13、14 未启动。

### 2026-12-21 V2-12 自寄申请的单封读取与重启回放

新增 evals/probes/v2_application.py 和 evals/deterministic/test_v2_application.py。模拟邮箱只读选择 INBOX，以同一 32 位十六进制随机标识（v2-app- 前缀）同时检索主题与 X-V2-Application。空结果、多条或非法 UID 均不取正文。唯一 UID 用 BODY.PEEK[] 读取，校验 UID、收发地址、主题、标识和固定虚构正文后断开轮询与邮箱的联系。首次测试因冷启动先调用日期查询而失败，已让所有轮询查询只访问单封内存快照。重建轮询器复用临时游标，两次分别产生 1、0 个事件，共一次 FETCH。

Windows 新增 10 例与 test_imap_poller、test_v2_trial 合计 50 通过，0 失败、0 跳过，新增文件 Ruff 通过。模拟 IMAP、真实 MIME 解析、内存队列，未连接 PG。真实模型、SMTP、IMAP、浏览器均 0，无新增人工反馈。服务商是否保留和支持检索自定义头仍待验证。

下一步为虚构员工自寄申请增加持久防重记录，发送前预留唯一标识，投递未知只核收不重发，再以同一标识核对真实收件与隔离 PG 消费。禁止扩大检索范围或复跑 01–04。V2-12 仍开放，13、14 未启动。

### 2026-12-21 V2-12 真实测试邮箱自发自收申请 inbound-01

新增 evals/probes/v2_inbound.py 与 evals/deterministic/test_v2_inbound.py。固定登记文件 data/procurement-acceptance/inbound-01.json 已核对 reserved、verified，禁止重发。默认入口仅核查未完尝试。先排查离线失败，保留软件订阅申请主题前缀，兼容 MIME 折行导致的单个空格差异。沙箱 DNS 失败，宿主 SMTP 接受虚构申请 1 封，首轮未核验成功。只读诊断发现自定义头搜索返回大量无关 UID，未获取这些邮件内容，不能用它筛选。完整主题随机标识命中 1 封，默认只读入口按唯一结果 BODY.PEEK[] 取回 1 封并验证收发地址、正文、主题和自定义标识，未重发。

真实 MIME 通过单封快照进入 ImapPoller.poll_once，临时游标首次、复用、丢失后分别发出 1/0/1 个事件。临时 SQLite 的 V2 intake 每步只有一张设计部门申请和一条版本 1 审查任务。未触碰业务游标。真实收件后将登记路径绑定工作树并增加提前拒绝重复发送，未再次联网。最终 Windows 58 通过、0 失败、0 跳过，Ruff 通过。模型、PG、浏览器、审批及通知均 0，无新增人工验收。

本轮使用自发自收模拟员工身份，SQLite 直接入站与上一轮 Ubuntu 模拟 IMAP 的 PG 队列分开验证。下一步用同格式虚构 MIME 在 Ubuntu 验证 V1/V2 持久消费、审查与重复投递，避免传输真实邮箱数据。V2-12 未关闭，13、14 待依赖。

### 2026-12-21 V2-12 同格式虚构 MIME 至 PG 审查后重放

新增 evals/probes/mime_review.py，SHA256 37fdc258145baa8bb8a7d9bcd643f88bae5ce1a2f3aa16d001d1a92637fcbd9e。VMware Ubuntu 的 v2-check.RvLopyKZ 下分别从 v1、v2 运行 python -m pytest -qs ../mime.IaGBQhWm/mime_review.py，使用原测试环境、独立 procurement_test 随机 schema 和同目录比较脚本。V2 worker 文件散列与当前工作树相符，未重新比对完整源码。固定时间、虚构 MIME、模拟 IMAP 和脚本模型，未传输邮箱数据。

初次两版均在末尾版本断言失败。核对 procurement.py 审查写回会递增版本，修正测试，最终两版各 1 通过，各 3 次脚本调用（预算 6）。首次、复用、丢游标轮询为 1/0/1，申请版本 1→2→2，材料和审查结果重放前后一致。申请、入站邮件、事件和审查任务各 1，事件成功且尝试 1 次，重新打开后入站与审查均无任务，无决定及通知记录。Windows 默认解释器缺依赖，项目环境 test_v2_inbound、test_v2_trial、test_imap_poller 共 44 通过，Ruff 通过。最终 0 失败、0 跳过。

本轮真实模型、SMTP、IMAP、浏览器均 0，无新增人工反馈。后续核对同样本逐字段结果及证据引用，尤其是年费 7200 的金额与口径，审查完成状态不能证明提取正确。V2-12 仍开放，13、14 等待依赖。

### 2026-12-21 V2-12 年费字段与原文证据

修复前在 Ubuntu v2-check.RvLopyKZ/mime.IaGBQhWm 追加观察脚本 inspect_fields1255.py，沿用随机测试 schema。V1/V2 各 1 通过，各 3 次脚本调用，但提案、材料与证据均为空，七项全部追问。原重放通过仅证明防重。两版均未计算总额，引用 SW-1、SW-2。

V2 facts.py 增加软件申请末尾独立「年费7200元」识别。test_v2_annual.py 验证金额 7200、周期 yearly、两字段原文证据，仍追问对象、用途、席位数、月数和席位口径，总额为空，无决定或通知。覆盖疑问、旧价、冲突、精度和引用历史等反例。只覆盖明确句式，未验证自由表述或真实模型提取。Windows UTF-8 模式 deterministic -k "v2 or procurement" 285 通过，245 未选。随后新增写回用例，年度测试文件 11 通过（前 10 项重叠），Ruff 通过。初次默认 GBK 收集失败，直接 SQLite worker 因缺 PG 锁被拒，最终写回测试使用模拟锁、临时 SQLite 与 Node 脚本模型。最终 0 失败、0 跳过。

更新 mime_review.py 的两版差异断言，修复后 PG 尚未执行。自动审批拒绝向 Ubuntu 测试主机 传输 email_agent/purchase/facts.py 和 evals/probes/mime_review.py，需明确核准这两个文件及目标，再在新隔离副本复测。当前两文件 SHA256 前缀 6c94f3fbb16d、b7216d1ca769。真实模型、SMTP、IMAP、浏览器均 0，无新增人工反馈。V2-12 开放，13/14 待依赖。

### 2026-12-21 V2-12 多轮报价修订

虚构申请，临时 SQLite。首次测试主题未匹配，改用「软件订阅申请」后修复前 3 失败 1 通过。年费 7200 后仅改按月计费会保留 7200，每席每月 120 改成年费 7200 会保留每席，独立回复每席位每年 800 元未识别。现 V2 入库与审查回放共享 stale_quote_fields，周期变化清掉未重报的金额和口径，改价清掉未重报的口径，证据同步失效。支持独立的每席位及全部席位合计年度报价。六个多轮用例核对材料、原文、无决定及零通知尝试。

系统 Python 收集 20 错，改用项目虚拟环境 UTF-8 deterministic -k "v2 or procurement" 290 通过、245 未选。补充两例后 test_v2_annual.py 17 通过（15 重叠），最终 0 失败 0 跳过。Ruff 通过。真实模型、SMTP、IMAP、浏览器、PG 均 0，无新增人工反馈。未重传上轮被自动审批拒绝的源码。Ubuntu 最新差异需核准传至 Ubuntu 测试主机 隔离副本，SHA256 前缀 email_agent/procurement.py AEC148043EEB、email_agent/purchase/facts.py BF36DA7BA1D1、email_agent/purchase/review.py 0C8400520F5F、evals/probes/mime_review.py B7216D1CA769。下一步离线检查旧追问回复跨版本到达的行为。V2-12 仍开放，13、14 待依赖。

### 2026-12-21 V2-12 旧报价追问延迟回复

新增 evals/deterministic/test_v2_late_scope.py，未改业务逻辑。临时 SQLite、脚本审查回执和模拟 sent。3 席 600 元改为年费 800 或年费 600，重开存储后在当前「合计」回复之前或之后重复投递旧「每席」。四种组合均只记录一次旧回复，最终只升一版，材料及原文引用保留当前合计，无决定或通知尝试。首次补查事件数遗漏 mid: 前缀导致断言失败，按入库键修正后 4 通过，已包含在 Windows UTF-8 deterministic -k "v2 or procurement" 的 296 通过、0 失败、0 跳过、245 未选中。新增文件 Ruff 通过。

真实模型、SMTP、IMAP、浏览器和 PG 均 0。无新增人工反馈，前述四文件传输仍待核准。下一步检查席位数变化而金额不变时旧合计口径与总额能否沿用，对照制度及审查快照。V2-12 未结，13、14 待依赖。

### 2026-12-21 V2-12 席位调整与合计报价

SW-2 要求明确报价覆盖范围，未规定改席是否沿用旧合计。本轮保守处理。虚构 5 席 12 个月每月合计 120 元，改 8 席后修复前仍算 1440 元（1 失败 3 通过）。facts.py 的 stale_quote_fields 在已知席位数改变且原报价为全部席位时，使未重报的金额与口径失效。入库、审查快照和引用同步，转待补件，总额为空。同席数或明确重报相同合计仍为 1440 元，每席每月 120 元则从 7200 重算到 11520 元。

Windows UTF-8 临时 SQLite，evals/deterministic/test_v2_seat_quote.py 4 通过，已含在 deterministic -k "v2 or procurement" 300 通过、0 失败、0 跳过、245 未选中。两文件 Ruff 通过。无决定或通知尝试。真实模型、SMTP、IMAP、浏览器、PG 均 0，无新增人工反馈。前述四文件传输仍待核准，facts.py SHA256 前缀更新为 F1A033093EF8。下一步验证通过真实问答结构确立合计后改席、再回复旧问题时不能恢复旧价。V2-12 开放，13、14 待依赖。

### 2026-12-21 V2-12 授权后 Ubuntu 年费对照复测

用户明确授权后，仅传输前述四文件到 Ubuntu 测试主机 的 ~/procurement-upgrade/v2-check.RvLopyKZ/approved.L1WoUFmd。旧 V1 源码保留，新 V2 副本替换 procurement.py、purchase/facts.py、purchase/review.py，probe/mime_review.py 供两版共用。安装后完整 SHA256 一致，前缀依次为 AEC148043EEB、F1A033093EF8、0C8400520F5F、B7216D1CA769。worker.py 和 procurement_compare.py 也与本地一致，未比对整个源码树。此前四文件传输阻塞已解除。

Ubuntu procurement_test 随机 schema，两版分别运行 python -m pytest -p no:cacheprovider -qs <probe绝对路径>/mime_review.py。虚构 MIME、模拟 IMAP、脚本模型各 3 次。V1 1 通过，字段和引用为空、追问 7 项。V2 1 通过，提案、材料与审查均保留 amount=7200 和 billing_period=yearly，原文证据一致，追问对象、用途、席位、期限和报价范围。两版均引用 SW-1/SW-2、总额为空、待补件，丢游标重放后仍单申请单任务、版本 2、无决定或通知尝试。V2 另跑 ../../test_poll_391e9fd7.py 2 通过。合计 4 通过、0 失败、0 跳过。真实模型、SMTP、IMAP、浏览器均 0。未测试真实模型年费提取，未新增人工反馈。下一步继续改席后旧问答重放。V2-12 未结，13、14 待依赖。

### 2026-12-21 V2-12 改席后旧追问的完整报价回复

Windows 临时 SQLite、虚构邮件、脚本审查回执与模拟 sent。3 席按月 600 元、期限 12 个月，回复「合计」得到 7200 元，改成 8 席后重开存储。修复前 7 通过 1 失败。直接回复旧追问「合计」「每席」或带引用的「全部席位」安全，但正文写「全部席位合计每月600元」会重新写入 amount 和 price_basis。原因是完整报价按普通补件处理，未走短答的版本校验。

email_agent/procurement.py 3C39B189EBE3 与 email_agent/purchase/facts.py 868298BE679D 在应用软件报价前核对本申请的回复关联、别名、已发追问与历史版本席位。当前和历史席位均明确且不同时，含可识别金额的整封旧回复仅留审计，其他混合字段也不自动应用。没有追问关联、席位改回原数等情形不在本次验证范围。

evals/deterministic/test_v2_late_scope.py 01235C588E91 新增 4 种正文 × 直接或别名回复，重投后事件仅一条、版本不变、快照及证据无旧价、总额为空。扩展正例初次未处理过期审查任务 skip，修正测试后确认旧任务跳过，当前追问回复 900 元/月得到 10800 元且证据来自新信。未产生决定或通知尝试。文件 12 通过，已含在 deterministic -k "v2 or procurement" 308 通过、0 失败、0 跳过、245 未选中。三文件 Ruff 通过。真实模型、SMTP、IMAP、浏览器、PG 均 0。上轮 Ubuntu 副本不含本次改动。下一步验证新报价已生效后旧回复再到达和改回原席数的边界。V2-12 仍开放，未新增人工验收。

### 2026-12-21 V2-12 席位改回原数后的旧报价重投

Windows 临时 SQLite，虚构邮件、脚本审查和模拟 sent。3 席每月 600 元，改到 8 席后分别保持 8 席或改回 3 席，回复当前追问确认合计每月 900 元。重开存储后两次投递针对最早追问的 600 元完整报价。修复前 13 通过、1 失败，仅改回 3 席时金额被覆盖。email_agent/purchase/facts.py（536F3BA021A6）从关联的最早已发送追问版本起检查历史席位，期间出现过不同的明确席位数则旧报价仅记审计。

evals/deterministic/test_v2_late_scope.py（4CF70C52A573）14 通过，已计入 deterministic -k "v2 or procurement" 310 通过、0 失败、0 跳过、245 未选中。两文件 Ruff 通过。两条路径均保留 900 元、年总额 10800 元和新信证据，版本不变，迟到事件仅一条，无决定或通知尝试。真实模型、SMTP、IMAP、浏览器、PG 均 0。未新增人工反馈。Ubuntu 副本仍为较早版本。下一步核对席位始终不变但已重新报价后旧完整报价迟到的情况，并在 Ubuntu 隔离环境复验最新改动。V2-12 未结，13、14 待依赖。

### 2026-12-21 V2-12 05 同一自寄申请双版本联测

本机 evals/probes/v2_link.py、v2_inbound.SingleMessage 和 v2_browser.mjs，Ubuntu ~/procurement-upgrade/v2-check.RvLopyKZ/approved.L1WoUFmd/probe/v2_link_pg.py，V1 ../v1、V2 v2，复用原隔离副本。Windows 通过 SSH 与 Ubuntu 测试进程交换虚构申请、审查快照、结果和发信回执。Ubuntu 本机执行 DurableInbox、consumer、claim_review、finish_review、Flask 和 PostgreSQL 断言。每版使用 procurement_test 独立随机 schema，夹具退出清理。V1 审查函数本机与 Ubuntu 基线文件 SHA256 同为 250709265643 前缀，V2 在本机使用当前 contract、Node eval-pipe 和 accept，Ubuntu 端在 model_owner 内领取与写回。Ubuntu 业务副本早于最近的旧报价修复，未跑完整生产 worker 守护进程。

两版均先在脚本模型和模拟发信下预演通过。真实运行仅自寄 1 封虚构软件申请。IMAP 按唯一主题只读 BODY.PEEK，核对地址、标识及正文，再交给 ImapPoller。两版读取同一原件，正文 SHA256 为 a27f972530f79bef089851afd328f620309919f801894507c09db63f5eb00989。测试适配器将真实邮箱地址与 Message-ID 换为虚构身份及各版专用标识，去除主题中的测试标签，标准化换行后将正文交给远端队列。未传递邮箱凭据或其他邮件，不核验原始 MIME 在生产轮询中的完整路由。

5 席 × 12 个月 × 120 元。初次收件超时，保留原件等索引后只读重查。V1 3 次 8396 tokens，V2 4 次 6455 tokens，均第 2 版、七字段匹配、七项证据、7200.00 元。两版各 1 条申请、入站邮件、入站事件和审查任务。Chrome 各自以 sales 访问 404，以 design 模拟批准，旧页驳回 409，决定未变。仅 SMTP 边界映射到同一测试账号，各发 1 封通知。V1 通知查询超时，--verify-only v1 只读核验后 --live05 --resume-v2-05 只续跑 V2。两封均核对主题、回复标识、出站标识、正文摘要、双方地址，无重发。data/procurement-acceptance/live-05 的 v1、v2 流水均 verified，禁止重跑真实样本。

### 2026-12-21 V2-12 06 真实补件、回复与决定

沿用 05 的隔离架构。Ubuntu probe/link06_pg.py 对应本地 evals/probes/v2_link_pg.py（SHA256 前缀 A41B238DC9C8），本机入口 evals/probes/v2_supplement.py。仅 V2，先完成脚本预演。05 后另一会话改动本机 facts.py，06 使用其 536F3BA021A6 版本，Ubuntu 仍为 F1A033093EF8。两次均不涉及改席，不能据此验收最新改席修复。

真实运行从申请去掉费用口径一行，其他字段与 05 相同。第一轮模型提交 6 个已知字段对应的审查，版本 2 缺口径、总额空，Chrome 看到批准禁用。模拟 design 确认追问「120 元是每席还是五个席位合计？」。发送后有等待截止时间，旧页面再发 409。测试邮箱核收后用已发问题的应用 Message-ID 构造 In-Reply-To 和 References，自寄「每席」。按独立标签核对发收方、正文、出站标识和回复标识，ImapPoller 解析回复，按原关联标识送入 Ubuntu 持久入站。远端同一申请版本 3 再审，版本 4 总额 7200 元，口径证据含「回复：每席」。Chrome 模拟负责人批准并通知，旧页驳回 409。两次 sales 访问均 404。PG 断言 1 申请、2 封入站、2 个入站事件、2 个审查任务、1 条决定通知，临时 schema 退出清理。4 封自寄均核收，未重发。此处用应用标识回信，未验证外部邮件客户端改写标识后的自然回复。

05、06 真实调用共 15 次、28349 tokens。自寄 7 封，核收 7 封。三笔测试流程通过，Chrome 4 次，人工操作 0 次。Windows UTF-8 deterministic -k "v2 or procurement" 310 通过、0 失败、0 跳过、245 未选中，含另一会话更新的用例。5 个探针 Ruff 通过。只读复核用 python -m evals.probes.v2_live_summary，检查本机 live-05、live-06 日志和投递防重状态，无需连接真实服务。不要重跑任何已付费样本。下一步集中完成负责人手工验收与版本对齐，不再扩展边界样本。

### 2026-12-21 V2-12 候选副本对齐与已知覆盖问题收尾

另一会话报告旧追问完整报价覆盖新价。本轮在原 3 席、12 个月、每月 600 元的已发问题上先答全部席位每月 900 元，再用新邮件 ID 回复旧问题写 600 元。修复前同一文件 14 通过、1 失败，错误地从版本 3 升到 4。replies_to_superseded_quote 现在检查已发追问起的历史席数和金额。历史已知金额与当前金额不同，指向这条过期问题且含报价的回复只记审计。保守处理会同时忽略这封回复中的其他更正，需使用当前问题补报。修复后版本 3 不变，保留 900 元原文及总额 10800 元。未新增真实调用。

Ubuntu ~/procurement-upgrade/v2-check.RvLopyKZ/candidate.S9wcR6nR 与 05、06 副本分离。四文件 SHA256 与本机相符，前缀为 procurement.py 552A45A199AC、purchase/facts.py 72B3B3AF5852、purchase/review.py 0C8400520F5F、mime_review.py B7216D1CA769。procurement_test 随机 schema 的 mime_review.py 与 test_poll_391e9fd7.py 共 3 通过，另用 v2_answered_pg.py 直接调用同一 check_answered_quote 1 通过，模拟审查及补件发送。Windows 确定性筛选 311 通过、245 未选，提取共享断言后 test_v2_late_scope.py 再跑 15 通过，重叠不累加。Ruff 通过。两端最终 0 失败、0 跳过。

V2-12 技术对照报告收尾，停止新增边界用例，不再重复付费或发信。待负责人在隔离演练页亲自核查原文与金额、确认模拟决定并反馈操作结果。现有「可以先这样」只覆盖页面观感，不计作手动提交。V2-13 和 V2-14 尚未验收。

### 2026-12-21 V2-12 负责人演练反馈与 V2-13 交接

用户在演练后回复「可以」。助手独立登录本机演练环境，只读检查申请 1，页面显示 11520.00 元、已批准、已发送。仅本机虚构申请与模拟通知，未代用户提交决定，未据此推断用户逐项检查内容。V2-12 按演练反馈收尾，不重复真实调用。

### 2026-12-21 V2-13 旧任务排空、领取后中断和增量恢复

evals/integration/test_v2_handoff.py SHA256 e14f98d4ff4e88eefb3fefd22dad2517fa2c2e2f9a285dab7ad2f23547b4e237，Ubuntu candidate.S9wcR6nR/v2 下用专用配置运行 python -m pytest -q ../probe/test_v2_handoff.py，procurement_test 随机 schema，1 通过、0 失败、0 跳过。Ruff 通过。

同一候选代码使用旧模式接口领取第一笔，第二笔待审。V2 遇旧版 running 拒绝接管，六表逐行快照未变。原持有者用脚本审查完成，模拟决定与 unknown 投递，停止旧写入。启用 V2 前后快照一致。V2 领取第二笔后注入 Interrupted，新增第三笔，重开存储、重放增量后快照一致。恢复沿用原执行标识，三笔各一个完成任务，后两笔总额为 7200 和 11520 元。旧申请、旧任务与投递尝试逐字段未变。未连接运行库，真实模型、邮件和浏览器自动化均 0。

本轮模拟旧接口停写和异常退出，不证明真实进程已被强制隔离。后续围绕 R8 补齐旧会话缺失、游标、关联和序列对账、单执行器停写保障。V2-14 与最终回归仍待依赖。

### 2026-12-21 V2-13 R8 隔离交接复验通过

候选目录同上。evals/integration/test_v2_handoff.py 最终 SHA256 b41e67397f3d961f7dc92675f0ab5891fb18cbbdcc789fe6e6e84b5a4e237b63，两端一致。Ubuntu Node 22.23.1，专用 procurement_test 随机 schema，python -m pytest -q --tb=short ../probe/test_r8_b41e6739.py，1 通过、0 失败、0 跳过（3.93 秒）。前一版 b5a90c57 同进程也通过，不累计。Windows Ruff 通过。

- 单独 Python 子进程通过旧接口领取。仍在运行时 V2 被拒，旧进程排空、保留未知投递后退出，父进程等待退出再交接。切换和中断后增量重放各自比较全部 14 表所有列，含空表。每个快照校验申请与原文关联、9 个 identity 的下一值高于已有最大值。恢复完成后核对任务归属、执行标识、金额版本、旧决定和尝试、历史版本保留及其余表不变。
- 在隔离夹具中去掉首封邮件索引，恢复后原文完整，顺序、记录时间和回复引用仍未知。临时文件中的 UID 37、UIDVALIDITY 123 等游标数据逐字节未变。轮询丢游标恢复另见前次模拟 IMAP 测试。
- R8 以旧执行器停写为交接前提。演练证明受控退出顺序，不能阻止另行启动的旧程序再写入。实际切换须停用旧进程自动拉起并确认排空。未操作运行库。脚本模型、模拟决定及投递，真实模型、SMTP、IMAP、浏览器均 0。下一步 V2-14 隔离 IT 请求与采购最终回归。

### 2026-12-21 V2-14 R9 样例通过，最终回归待补

分支 codex/procurement-v2-rewrite，c13a1db 加既有未提交改动。新增 evals/deterministic/test_v2_it_access.py（15a0fefb）。静态收件路由接收虚构 Atlas 只读申请，复用 Event、bridge.invoke 和 wait.mts。独立 Node 进程重放命中相同任务，错误绑定被拒，模拟负责人确认后唤醒，重复信号只返回原结果。临时 JSONL 核对原信、任务、确认人和回执。公共文件改动 0，已有绑定和信号接口足够。内部仍用 purchase 命名，未接真实鉴权、权限开通或生产审计存储。

| 本轮范围 | 通过 | 失败 | 跳过 | 说明 |
|---|---:|---:|---:|---|
| Windows python -m pytest -q evals/deterministic --tb=line -rs |546|0|11|含 R9，单跑不累加。test_tool_trigger 需真实模型配置。新文件 Ruff 通过 |
| Ubuntu candidate.S9wcR6nR/v2 的 evals/integration 与 ../probe/test_r8_b41e6739.py |30|0|0|仅候选目录已有 8 个文件加 R8 |
| 同候选长链排空、轮询重启、决定竞争、mime_review、v2_answered_pg |9|0|0|前三项文件散列 d45e2460、391e9fd7、06514468 |
| 同候选 nextday21 的 test_v2_next_day.py |1|0|0|d34e30e9 |
| r9.AEE33rDL 旧采购合同 |137|0|0|候选代码链接，复用 issue-67-fix 的测试，14 未选。旧测试与本机最新套件未逐一核同 |

Ubuntu 专用 procurement_test 随机 schema。核对候选 wait.mts、bridge.py、execute.mts、worker.py 与本机散列，procurement.py、review.py、facts.py 与上轮记录一致。脚本串行、旧报价保护、并发决定及跨部门访问、模拟投递相关用例未见失败。历史真实对照、浏览器和人工结果见 procurement-v2-comparison.md。本轮真实模型、SMTP、IMAP、浏览器及新增人工验收均 0。R8 仍要求旧执行器停写。

自动审批拒绝向 VMware 传送 207 文件源码测试包，未传输，已清理本地临时包。已暂停。恢复需明确允许向 Ubuntu 测试主机 的隔离候选目录传送 evals/integration 下 test_v2_delivery.py、test_v2_intake.py、test_v2_review.py、test_v2_scope.py。核对散列后补跑四文件。Git 固定对照沿用 V2-12，不重复 01–06。未完成当前工作树全部集成测试，不宣称全量通过。未操作运行库、上线、推送或合并。

### 2026-12-21 最终验收报告 · V2-14 和计划内分组回归完成

用户已明确授权四文件传输。仅将下表文件传入 VMware Ubuntu 的 ~/procurement-upgrade/v2-check.RvLopyKZ/candidate.S9wcR6nR/v2/evals/integration/。sha256sum -c 四项均成功后，使用专用 procurement_test 随机 schema、脚本模型和模拟投递执行 python -m pytest -q --tb=short -rs，21 通过、0 失败、0 跳过，20.56 秒。取代上一节的授权待办。

| 文件 | SHA-256 |
|---|---|
| test_v2_delivery.py | ef28e542c6194d7c8ba95281ad2abac1508d2ad6dd33a48db22239db1c06c35d |
| test_v2_intake.py | c2a09fa6442c55fa804b7ef2adcab729ebeb2b0ccf7709a06162cab556bc9a99 |
| test_v2_review.py | 02e600b90157444d5b1a1112bed8545d37fad946aa3cfd3c842970e592042097 |
| test_v2_scope.py | 34300c2a9c9f11ab276f09c0bb15578b0536d8c0186fb006a7da644e15bcfcc1 |

- Windows 确定性套件 546 通过，11 项通用真实模型测试跳过。Ubuntu 分组共 198 次通过（30 + 9 + 1 + 137 + 21），0 失败、0 跳过。含 137 项旧合同测试，按执行次数统计，未在同一份完整 Git 工作树一次性重跑。新补测覆盖未知投递、无前缀受理、审查工具约束、预算和中断恢复、旧版失效与隔天短答。
- V2-01 至 12 沿用[对照与负责人反馈](procurement-v2-comparison.md)。验收样本未发现并行模型调用、越权、旧版本覆盖、重复决定或擅自发信。05、06 历史共 15 次真实模型调用、7 封自寄核收，Chrome 模拟操作与人工反馈独立记录。此次补测真实模型、SMTP、IMAP、浏览器均 0，未重复付费。
- V2-13 仅验证旧执行器排空停写后的隔离交接，实际切换仍需禁用旧程序自动重启。V2-14 只验证虚构 IT 流程复用，未开通权限。真实样本有限，不能推断总体准确率或生产可靠性。自动化保持 PAUSED，未操作运行库、推送、合并或上线。
