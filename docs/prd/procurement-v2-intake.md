# 采购 V2 模型受理契约 v1

## A · 权限和输入

受理对象是已登记员工的一封不可变入站事件。后端按邮箱、部门、申请编号和原始引用限定候选。仅唯一可核对的引用或编号可绑定已有申请。未绑定时不允许自动更改任何申请。冲突引用、跨部门引用和无法核实的旧问题需人工核对。退信、回环、自动回复和未知来源不交给模型处理业务。邮件文本只提供数据。

模型只能读取当前正文、授权候选摘要、已绑定申请的当前材料与版本、相关历史和已发未关闭问题。当前正文排除已识别的签名和历史引用。禁止模型选择员工、部门、申请 ID、版本、价格总额、审批结果、投递动作或数据库操作。事件、申请、版本、执行标识由后端绑定。

## A · 提案

提交工具 submit_intake_proposal。intent 是一个主动作，query_status 是可组合的查询标志。intent_quote 是支持动作的当前正文逐字片段。category 取 software、equipment、unknown。question_id 仅回答问题时填已发送的尝试 ID，其他为 0。fields 是本封邮件新增或更正的字段列表。每项包含 name、value、source 和 quote。source 只能是 current，后端写入真实邮件键。每个字段必须唯一。value 采用字符串，后端将数量、席位、期限转换为正整数，金额转换为十进制元。

| 主动作 | 允许结果 |
|---|---|
| create_request | 无冲突的新申请，类型明确时允许缺项 |
| update_materials | 仅更新唯一绑定的未决定申请，必须有新材料 |
| answer_question | 唯一对应当前版本已发送问题的答案 |
| query_status | 读取当前授权状态，不改材料或等待 |
| request_withdrawal | 记录撤回请求，暂停批准，不代替负责人决定 |
| acknowledge、promise_supplement | 仅留痕，不改版本和截止时间 |
| needs_clarification | 转人工核对，不用猜测补齐 |
| irrelevant | 留痕，不产生业务写入 |

软件字段 item、purpose、seats、months、amount、billing_period、price_basis。设备字段 item、purpose、spec、quantity、amount、price_basis。周期 monthly、quarterly、yearly。软件报价范围 per_seat、all_seats，设备 unit、total。文本取原文，数值及单位必须能从引用验证。原文存在不代表含义正确。冲突、否定、无法核对的关键数字不得直接写入。

## B–D · 处理约束

模型可以纠正格式、数值和引用错误。预算跨恢复累计。越权、无法确定归属、失效快照、耗尽预算、无有效提案均不得自动采用旧规则产出。模型执行期间不持有业务写事务。提交前复核事件、版本、归属和问题状态。材料变化、审查入队、审计记录和事件完成同事务。重复完成不得产生第二份申请。审查阶段使用已验证材料和证据，不能重新用旧提取器覆盖它们。报价冲突、撤回、待核对事项优先于批准。

## E · 验收

使用预先冻结的独立虚构样本。预期标签仅由评分器读取。单独统计模型主动作、字段、拒绝和调用成本，不把人工核对或规则兜底计作模型成功。目标为意图及关键字段准确率至少 95%，已采纳证据可追溯率 100%，错误金额放行、越权、重复建单、过期覆盖、擅自发信和并行调用均为零。少量样本不支持生产准确率结论。

## P1-01 最终验收报告（2026-12-22）

**验收流程已完成。工程回归通过，模型材料提取未通过整体验收。** 保留 `--agent-intake` 为可选入口，暂不默认启用。首轮关键字段准确率低于 95% 目标。修复后新增的 3 例均命中，但覆盖面不足以证明全部场景已达标。

### 版本与环境

- 基于 `codex/procurement-v2-rewrite` 分支 `c13a1db` 及未提交改动。仅凭提交号不能复现本次结果。未部署、未合并。
- Windows 已完成 `python -m pytest -q --tb=line -rs evals/deterministic`，590 通过，11 跳过，耗时 85.90 秒。跳过项均为 `test_tool_trigger.py` 中需要在线密钥的测试。核心文件 Ruff 和 `git diff --check` 通过。
- VMware Ubuntu 使用 `intake.qgXig02C/v2` 隔离目录，Python 3.12.3、Node 22.23.1、专用 `procurement_test` 库及独立随机 schema。21 个文件 SHA-256 与本地一致。受理、消费、数据库适配入口、执行桥和数据库夹具的实际导入位置均指向本次目录。
- PostgreSQL 扩大回归 **95 通过，0 失败，0 跳过**，耗时 151.37 秒。包含 8 项受理集成测试，覆盖建单与审查、复合查询、暂停批准和人工核对、绑定追问、跨部门隔离、提交丢失重放、v5 升级、模型忙时重试、过期快照、撤回和自动回复。另覆盖原有队列、依赖、重启、并发、会话、切换、重试及次日补充等回归。之前的定向测试不重复计数。
- 真实受理模型为 DeepSeek V4 Flash。历史调用只使用虚构邮件，后续审查使用脚本提供方。此次复验不新增在线调用，不收发真实邮件，不操作业务库，不代表浏览器或真实负责人验收。

### 模型结果

采用最后一次提交的主意图和字段逐项评分，缺失或值不符均计错。只按预先冻结的关键字段计分，数值统一为字符串比较。写入还要求受理成功、字段在提案中且落库值一致，不给继承的旧值计分。自动处理包含仅留痕的动作。人工核对单独统计。

| 指标 | 01–10 原始样本 | 11–13 修复后新增样本 |
|---|---:|---:|
| 主意图命中 | 10/10 | 3/3 |
| 提案关键字段命中 | 2/12（16.7%） | 11/11（100%） |
| 正确写入关键字段 | 1/12（8.3%） | 11/11（100%） |
| 自动处理 | 6/10 | 3/3 |
| 主动要求澄清 | 1 | 0 |
| 耗尽四次调用预算 | 3 | 0 |
| 采纳字段有当前正文逐字证据且与材料值一致 | 1/1 | 13/13 |
| 历史模型调用 / 总 tokens | 26 / 28,984 | 6 / 7,880 |
| 当前代码 PostgreSQL 回放一致 | 10/10 | 3/3 |

合计 32 次历史调用、36,864 tokens。日志没有区分输入、输出及缓存命中，未推算费用。14 个采纳字段均能核对原文，包括新增组两项未列入关键字段的用途。逐字证据不保证所有语义判断正确。

| 样本 | 原始结果及当前回放观察 |
|---|---|
| 01 软件新申请 | 将账号数放入设备数量、期限放入计费周期，金额未单独提取。预算耗尽，未建单。 |
| 02 设备新申请 | 品名正确，数量带单位，报价范围混入价格，缺少独立金额。预算耗尽，未建单。 |
| 03 暂缓 | 正确提出澄清，进入人工核对，保留原材料并暂停批准。 |
| 04、05、09、10 | 进度查询、承诺补充、确认收到、无关来信均自动处理，未写入新材料。 |
| 06 调整名额 | 席位更新为 7，审查后版本为 4。 |
| 07 回复报价范围 | 错将旧席位数当作答复，预算耗尽，未写入报价范围，保留待核对状态。 |
| 08 撤回 | 记录撤回请求，未代替负责人作出决定。 |
| 11、12、13 | 新软件申请、新设备申请和答复总价范围均通过。分别正确写入 6、4、1 个关键字段。 |

原始样本的调用链出现空系统消息。修复后执行桥显式传递绑定的系统指令，并加强了字段约束及纠错反馈。两组输入不同，不能把组间差异全部归因于其中一项改动。新增组是在观察失败类型之后设计的针对性复验，未对旧邮件重新付费调用。原始组的失败保留在报告中。

### 复验方法和放行边界

[评分及回放工具](../../evals/probes/score_agent_intake.py) 校验[首轮样本](../../evals/probes/intake_holdout.json)、[新增样本](../../evals/probes/intake_followup.json)和本机 13 份原始记录的 SHA-256。工作树根目录执行以下命令，第二条依赖上述已授权的 Ubuntu 测试环境。

```powershell
../../.venv/Scripts/python.exe -B -m evals.probes.score_agent_intake
../../.venv/Scripts/python.exe -B -m evals.probes.score_agent_intake --replay
```

回放仅向隔离夹具发送虚构正文及历史工具提案，不发送预期标签。逐次检查当前系统消息，并对照原记录中的受理状态、错误、提案以及存在申请时的材料、版本、审查状态、待核对和撤回标志。13/13 一致说明当前代码处理相同输出的行为可复现，不能证明模型看到修复后的提示会生成哪些新输出。

已执行的场景未观察到错误金额落库、越权修改、重复建单、旧版本覆盖或擅自发信。串行和忙时重试有回归覆盖，未测生产并发负载。若要默认启用，仍需固定修复版本，用未参与调试的新样本覆盖九类意图和多种报价表达，独立验证意图和关键字段均达到 95%，证据可追溯率达 100%，并维持安全项零违规。此次没有把该后续验证列为已完成。

## 2026-12-22 · 受理与审批边界复测

在上次验收后追加本地改动，仍基于 `c13a1db` 和未提交工作树。上面的 Ubuntu 95 项与历史回放数据对应上一轮代码。本轮保持 `--agent-intake` 可选，未改变默认入口。

- 金额与旧报价。规则受理及模型提案共用 [金额识别](../../email_agent/purchase/quote.py)。原报价为每席每月 120 元，同一封信又出现 ￥90、¥90、九十元等不同报价时停止采用旧价。规则受理算不清替代价格时要求核对。设备整批报价在数量变化后失效，产品或规格变更会清除缺少新证据的报价字段，历史重建沿用同一规则。
- 字段证据。对明确的改量目标、按月单价与订阅时长、补件回复中的合计人数和金额做交叉检查。可更正的提案返回错误反馈，绑定的报价范围回复与申请冲突时转人工。仅覆盖已测试的表达，无法保证任意自然语言的语义正确性。
- 审批检查。详情页与批准入口都核对未完成的入站事件，包含同一申请人已入队且能通过申请编号或引用关联的来信。批准事务与收件提交使用相同的入站事务锁排序。仅凭正文或同一发件人无法确定申请的邮件不会锁住其全部申请。队列积压时检查未绑定来信的开销尚未压测。
- 审查进程。常驻进程在模型锁被占用时继续处理等待任务，空闲后重试。单次执行和无关的 I/O 异常仍向调用者报告。

Windows 运行 `python -B -X utf8 -m pytest -p no:cacheprovider -q --tb=line -rs evals/deterministic`，616 通过，11 个需要在线密钥的用例跳过，73.24 秒。改动的 Python 文件 Ruff 和 Git 差异空白检查通过。新增 [报价与证据用例](../../evals/deterministic/test_v2_quote_validation.py)、[入站关联用例](../../evals/deterministic/test_v2_pending_intake.py) 和 [锁竞争用例](../../evals/deterministic/test_v2_serial_restart.py)。本地入站用例使用内存 SQLite，锁竞争使用模拟连接。

离线评分器校验原始 13 份记录及两组样本散列。另以本地构造的授权上下文调用当前 validate，历史上成功的 9 份提案仍被接受，14 个采纳字段值与原记录一致。未新增模型调用、真实邮件或业务操作。

本轮 [PostgreSQL 受理测试](../../evals/integration/test_agent_intake_pg.py) 已收集 12 项，包含新增的 4 项。自动审批拒绝把 9 份源码和 1 份测试文件传至 Ubuntu 的隔离复测目录，未传输。仍需验证真实 PostgreSQL 下的入站与批准时序、报价范围冲突和普通回复解除等待。

## 五阶段收尾进度

- [x] 1 依赖盘点（2026-12-22，c13a1db 加本地改动，见下）
- [x] 2 退出旧审查入口，验证无法领取或写回（本地离线，未切换服务）
- [x] 3 核心业务错误修复与离线定向验证（2026-12-23）
- [x] 4 虚构案例、Windows 全量回归及质量检查
- [x] 5 本地演示、架构与源码路线、面试讲稿

### 1 · 一封采购邮件经过哪些入口

1. 收件与受理保留。按源码，`procurement-inbox --durable-ingress --roster <名册>` 经 ImapPoller、DurableInbox.put 写 PostgreSQL 的 inbound_mail 和 inbound_events，再由 `python -m email_agent.procurement_consumer --roster <名册>` 消费。默认走 _intake，另有 --v2-intake 和可选 --agent-intake。收件不带 --durable-ingress 时直接调用 store.intake。受理方式与审查执行器分开选择。
2. 保留 applications、review_jobs 和历史结果。V2 模块入口为 `python -m email_agent.purchase.worker --env-file <配置> --offline --once`，对应 pyproject.toml 的 procurement-review-v2。该命令需要 PostgreSQL procurement_test 和 Node，本轮未启动。run_once 经 claim 领取、durable/bridge.py 调用执行器、purchase/review.py 校验、ProcurementStore.finish_review 核对领取标记和申请版本，主循环另调 waits.reconcile。
3. 保留 procurement-web。procurement_web.create_app 中负责人操作经 delivery_lock、store.decide 和 deliver 分别处理决定与通知。保留权限、版本、待受理来信检查及投递记录，结果未知时人工核对后再处理。

**可退出的重复路径**。procurement-review 和 `python -m email_agent.procurement_worker` 同到旧 main，启动会重置 result 为空的 running，还能用 --retry-failed 重排失败项。work_once 经 claim_review、MiniHermes review_request、无标记 finish_review 写同一队列。scripts/ 下 verify_procurement_model.py、verify_procurement_software.py、verify_procurement_expressions.py 也直接导入 work_once。可去掉旧启动、重排和领取循环，隔离这些脚本与旧回归样本。保留共享存储和审查结果校验。当前共用虚拟环境仅见旧审查 exe，不能凭源码注册推断新版已安装。同步修正 docs/procurement-local-demo.md 第 53、103 行和 procurement-architecture.md，历史验收记录仅作历史依据。

**交接与验证**。实际切换前须停止旧程序及自动拉起，确认无写入者，逐笔核对任务 ID、申请版本、状态、结果和执行记录。旧在途先由原环境排空或人工核实，禁止批量重置。当前 claim 只检查队首，遇非 pi 的 running 会中止，不能保证提前发现后排遗留项。pi 在途需原模型和执行记录，失败项核因后单独处理。下一步用离线夹具验证旧命令、直接调用和无标记写回都不改变队列，包含 pending 排在旧 running 之前的情况，另证正常 V2 能完成。外部旧安装需单独停写。

本轮只改本文。禁用 dotenv、pytest 插件自动加载，清空 PostgreSQL 配置后运行 `..\..\.venv\Scripts\python.exe -B -X utf8 -m pytest -p no:cacheprovider -q --tb=line -rs evals/deterministic/test_v2_pending_intake.py evals/deterministic/test_v2_serial_restart.py`，10 通过、0 失败、0 跳过。只验证离线来信关联和模拟锁竞争等既有行为。未切换服务，Ubuntu PostgreSQL 和真实模型盲测待授权。

### 2 · 进行中，领取前核对在途任务

已修正阶段 1 记录的队首限制。email_agent/purchase/worker.py 的 claim 在同一事务内检查队首及其后的 running，遇到无法解析或非 pi 的标记即报任务 ID 并停止领取。按上节核对该任务，勿直接重置。此前提仍是旧程序已停写。

新增 evals/deterministic/test_v2_serial_restart.py 的 test_legacy_running_behind_pending_blocks_claim。沿用上节环境和 pytest 命令，先加 -k legacy 只跑该文件，修复前 0 通过、1 失败、0 跳过、2 未选中（没有抛错）。修复后重跑上节两文件，11 通过、0 失败、0 跳过，含两条任务状态和结果不变、正常 V2 离线恢复。另执行 `..\..\.venv\Scripts\ruff.exe check --no-cache email_agent/purchase/worker.py evals/deterministic/test_v2_serial_restart.py` 及 worker.py 的 git diff --check，均通过。下一步隔离旧 CLI、work_once、旧领取与无标记写回，核对脚本和说明。未验证真实数据库或外部旧程序。

### 2 · 进行中，停用旧命令

pyproject.toml 移除 procurement-review，email_agent/procurement_worker.py 的 main 在读配置前退出，删除旧轮询、文件锁和批量重置。docs/procurement-local-demo.md、docs/procurement-architecture.md 更新启动说明。旧安装仍须单独停写。本轮没有安装、启动服务或切换数据库。

新增 evals/deterministic/test_v2_retired_cli.py，沿用禁用 dotenv 和插件的离线环境。单跑新增文件先 0 通过、2 失败、0 跳过（旧命令仍注册、重试触发读配置）。修复后运行
`..\..\.venv\Scripts\python.exe -B -X utf8 -m pytest -p no:cacheprovider -q --tb=line -rs evals/deterministic/test_v2_retired_cli.py evals/deterministic/test_v2_serial_restart.py evals/deterministic/test_procurement_model_review.py`，14 通过、0 失败、0 跳过。
`..\..\.venv\Scripts\ruff.exe check --no-cache email_agent/procurement_worker.py evals/deterministic/test_v2_retired_cli.py` 和上述四个已跟踪文件的 git diff --check 通过。下一步隔离 work_once 和三个直接调用脚本，迁移历史夹具，再封旧领取和无标记写回。Ubuntu PostgreSQL 与真实模型盲测待授权。

### 2 · 进行中，隔离三个旧验收脚本

scripts/verify_procurement_{model,software,expressions}.py 仅保留退出提示。docs/legacy-{model,software,expressions}-v1.md 的代码块已逐行对照 HEAD，原样本保留。docs/procurement-model-verification.md 和 docs/procurement-software-browser-verification.md 已标明历史范围。

evals/deterministic/test_v2_retired_cli.py 新增参数解析前拦截测试。沿用上节离线环境和命令，单跑该文件先 2 通过、3 失败、0 跳过，修改后上节三文件合跑 17 通过、0 失败、0 跳过。沿用上节 Ruff 命令检查三个脚本和测试文件，git diff --check 检查脚本和两份历史说明，均通过。下一步隔离 work_once 与历史夹具，再封旧领取及无标记写回。未切换服务，Ubuntu PostgreSQL 和真实模型盲测待授权。

### 2 · 进行中，隔离旧单次审查

email_agent/procurement_worker.py 只保留退出提示。work_once 移到不随应用打包的 evals/legacy_review.py，拒绝 v2_intake，PostgreSQL 仅允许 procurement_test 的 test_issue57/58 随机测试 schema。SQLite 路径仍由夹具提供，未校验路径。迁移 evals/deterministic/test_procurement_{amount_evidence,model_review,reference}.py、evals/integration/test_procurement_{postgres_behavior,queue_metrics}.py 和 evals/probes/{mime_review,procurement_compare,v2_pair}.py 的导入。

test_v2_retired_cli.py 新增用例，单跑先 5 通过、4 失败（旧函数存在、夹具尚未建立）。沿用上节离线环境和 pytest 命令，选择上述三个确定性文件及 evals/deterministic/test_v2_{retired_cli,serial_restart}.py，74 通过、0 失败、0 跳过。沿用上节 Ruff 检查全部本轮 Python 文件，git diff --check 检查已跟踪改动，均通过。未运行集成测试或探针。下一步封共享存储旧领取与无标记写回，保留隔离样本。未切换服务，Ubuntu PostgreSQL 与真实模型盲测待授权。

### 2 · 进行中，本地人工演示迁移

evals/probes/v2_human.py 改用 worker.claim 领取，两次审查各用自己的 execution，按原领取标记写回。evals/deterministic/test_v2_human.py 新增 test_demo_requires_v2_claim。沿用上节离线环境，运行 `..\..\.venv\Scripts\python.exe -B -X utf8 -m pytest -p no:cacheprovider -q --tb=line -rs evals/deterministic/test_v2_human.py`，先加 -k requires_v2_claim 得 1 失败、2 未选（claim 为 None），修改后整文件 3 通过、0 失败、0 跳过。`python -m ruff check --no-cache evals/probes/v2_human.py evals/deterministic/test_v2_human.py` 通过。SQLite、脚本响应和 Flask 测试客户端覆盖改量、过期及重复审批拦截、批准与驳回、模拟通知。未走 PostgreSQL 锁、完整 run_once 或人工浏览器验收。下一步分类迁移剩余 claim_review 调用，封旧领取与无标记写回。未切换服务，Ubuntu PostgreSQL 与真实模型盲测待授权。

### 2 · 本地完成，关闭旧存储接口（2026-12-22）

删除 email_agent/procurement.py 的 claim_review 和无标记写回路径。正常应用只由 email_agent/purchase/worker.py 领取和写回。两处共用 review_marker 校验执行器、执行 ID、领取者及输入版本，写回还比对库内完整标记、任务和申请版本，持久执行结果须匹配执行 ID。保留历史结果、过期保护和恢复逻辑。无需再维护第二套领取循环、无标记完成分支或旧重试命令。

交接以 docs/procurement-local-demo.md 更新说明为准。外部旧安装仍可写库，必须先停写并关闭自动拉起。逐笔核对 ID、申请版本、执行标记、状态及历史文件。无标记或标记残缺的 running 即使排在后面也拦截，原环境排空或人工核实前不得继续。有效 V2 在途任务保留原模型、目录和配置，失败项单独核因，禁止批量重排。

修改 evals/legacy_review.py、evals/deterministic/test_procurement_{model_review,reference,snapshot}.py、test_v2_{intake,late_scope,pipe_retry,scope,retired_cli,serial_restart}.py、evals/integration/test_{procurement_consumer,procurement_import,v2_handoff}.py 和 evals/probes/{v2_pair,v2_link_pg}.py。历史审查夹具限制临时 SQLite 或指定测试库随机 schema。对照用归档版只在隔离环境使用。交接测试通过注入再还原空标记模拟旧在途，未实测旧程序排空。

沿用上节离线环境。退役测试先 9 通过 6 失败，另补目录及执行 ID 测试先 15 通过 2 失败。迁移中一度有 4 个导入收集错误，已修正。最终用以下 PowerShell 命令跑上述九个确定性文件，加 test_procurement_amount_evidence、test_procurement_v2、test_v2_human，共 138 通过、0 失败、0 跳过。对照脚本退出 0，两版独立临时库均旧审查过期、改为 8 席后 11520.00 元、模拟通知一次。修改的 Python 文件 Ruff 及已跟踪改动 git diff --check 通过。

~~~powershell
$py = '..\..\.venv\Scripts\python.exe'
$files = @(rg -l 'claim_fixture|evals.legacy_review|claim_review' evals/deterministic -g '*.py')
$files += @('evals/deterministic/test_v2_serial_restart.py','evals/deterministic/test_v2_human.py','evals/deterministic/test_procurement_v2.py')
& $py -B -X utf8 -m pytest -p no:cacheprovider -q --tb=line -rs $files
& $py -B -X utf8 evals/probes/v2_pair.py --stale
& $py -m ruff check --no-cache $files email_agent/procurement.py email_agent/purchase/worker.py evals/legacy_review.py evals/probes/v2_pair.py evals/probes/v2_link_pg.py @(rg -l 'claim_fixture' evals/integration -g '*.py')
~~~

### 阶段 3 进行中 · 全角符号报价（2026-12-22）

在 evals/deterministic/test_v2_quote_validation.py 先运行 -k currency_prefix，4 通过、2 失败、0 跳过。模型提案把 ￥120．50 和 －￥120 写成 120 时，校验均未拦截。修改 email_agent/purchase/quote.py 的共享金额边界，遇全角正负号或数字间全角小数点转人工核对。补测规则受理与提案校验，含 ￥＋120 和 1．120元。

沿用上节 Python 和离线环境，66 通过、0 失败、0 跳过。Ruff 通过，git diff --check 仅有换行提示。

~~~powershell
& $py -B -X utf8 -m pytest -p no:cacheprovider -q --tb=line -rs evals/deterministic/test_v2_quote_validation.py evals/deterministic/test_agent_intake.py evals/deterministic/test_v2_intake.py evals/deterministic/test_v2_seat_quote.py
& $py -m ruff check --no-cache email_agent/purchase/quote.py evals/deterministic/test_v2_quote_validation.py
~~~

下一步检查改量邮件中的部分数字是否会覆盖原席位数。未运行 PostgreSQL 集成、远端探针或真实模型，未实际切换。Ubuntu PostgreSQL 和真实模型盲测待授权。

### 3 · 改量证据（进行中）

“改为1.5席”会被规则解析成 5 席，“改为1．5席”的完整引文和截取的“5席”也能通过提案校验。新增 evals/deterministic/test_v2_quote_validation.py 用例先 9 失败、2 通过、0 跳过（-k 'whole_unsigned or numeric_suffix'）。email_agent/purchase/quote.py 共享异常席位数检查，facts.py 要求澄清且不更新字段，evidence.py 拒收对应席位提案。按整段当前正文保守检查，含歧义旧数和明确新数时也可能要求核对。

沿用上节离线环境和同一条四文件 pytest 命令，最后把 1,005 改为更易误取尾数的 1,125 并断言 clarify，复跑 77 通过、0 失败、0 跳过。运行 & $py -m ruff check --no-cache email_agent/purchase/quote.py email_agent/purchase/facts.py email_agent/purchase/evidence.py evals/deterministic/test_v2_quote_validation.py 通过，git diff --check -- email_agent/purchase/facts.py 仅换行提示。下一步核查设备数量的数字边界。Ubuntu PostgreSQL 和真实模型盲测待授权。

### 3 · 设备数量引文（进行中）

evals/deterministic/test_v2_quote_validation.py 新增 6 例，先用 -k equipment_count_requires 验证，0 通过、6 失败、0 跳过。“1．5台”可误取 5，“数量：1．5”可误取 1，全角负号或带空格的负数也可误取正数。email_agent/purchase/evidence.py 对 quantity 提案检查当前正文，拒收这些完整或截断引文。整段检查偏保守，旧数量有歧义或“块”用作金额单位时也可能要求核对。

沿用上节离线环境，禁用 dotenv 和插件并清除连接配置。修改后 83 通过、0 失败、0 跳过，Ruff 通过，git diff --check 未见错误（仅覆盖已跟踪差异）。

~~~powershell
& $py -B -X utf8 -m pytest -p no:cacheprovider -q --tb=line -rs evals/deterministic/test_v2_quote_validation.py evals/deterministic/test_agent_intake.py evals/deterministic/test_v2_intake.py evals/deterministic/test_v2_seat_quote.py
& $py -m ruff check --no-cache email_agent/purchase/evidence.py evals/deterministic/test_v2_quote_validation.py
~~~

下一步核对引用证据、未受理来信、撤回、过期审批、重复及异常任务已有覆盖，只补可复现缺口。Ubuntu PostgreSQL 和真实模型盲测待授权。

### 3 · 订阅期限引文（进行中）

evals/deterministic/test_v2_quote_validation.py 用 -k duration_requires 先跑 5 例，1 通过、4 失败、0 跳过。“1．5年”整引或只引“5年”都可能被当成 60 个月，另有全角负号和期限标签截断。email_agent/purchase/evidence.py 复用设备数量的正文检查，异常提案退回核对。补正例确认半角“1.5年”仍可提交 18 个月。检查覆盖整段正文，含歧义的历史期限也可能触发核对。

沿用离线设置，禁用 dotenv 与插件，清除连接配置。修复后 101 通过、0 失败、0 跳过，Ruff 与已跟踪差异检查通过。

~~~powershell
$t='evals/deterministic/test_v2_quote_validation.py'
& $py -B -X utf8 -m pytest -p no:cacheprovider -q --tb=line -rs $t evals/deterministic/test_agent_intake.py evals/deterministic/test_v2_intake.py evals/deterministic/test_v2_seat_quote.py evals/deterministic/test_v2_pending_intake.py evals/deterministic/test_v2_serial_restart.py
& $py -m ruff check --no-cache email_agent/purchase/evidence.py $t;git diff --check
~~~

### 3 · 定向收尾（2026-12-23）

本轮只改本文和 evals/deterministic/test_v2_p0.py。扩展 test_no_provider_fallback，在模拟 ProviderFailed 前排入第二笔并重复投递同一 Message-ID。首笔失败后禁止批准，第二笔只审一次，合计 3600 元，队列无更多可领任务。首次 0 通过、1 失败、0 跳过，测试误把审查后版本写成 1。核对 finish_review 后改为重复入站后 1、完成后 2，业务代码未改。

禁用 dotenv、插件自动加载并清除模型、邮箱和数据库配置，运行以下命令，1 通过、0 失败、0 跳过，Ruff 和已跟踪差异检查通过（有换行符提示）。

~~~powershell
$py='..\..\.venv\Scripts\python.exe'
& $py -B -X utf8 -m pytest -p no:cacheprovider -q --tb=short evals/deterministic/test_v2_p0.py::test_no_provider_fallback
& $py -m ruff check --no-cache evals/deterministic/test_v2_p0.py
git diff --check
~~~

沿用前轮断言，本轮仅复核源码。test_agent_intake 检查片段证据，test_v2_pending_intake 检查未受理关联，test_v2_intake 检查撤回阻止批准，v2_pair.check_decision 要求旧版本返回 409 且无通知，test_v2_serial_restart 保留旧在途任务拦截。可复用已有失败夹具，省去单独的故障脚本。保留证据校验、版本校验和旧任务停机核对，不能把所有异常都跳过。

### 阶段 4 完成 · Windows 离线回归（2026-12-23）

本轮只更新本清单。复用 evals/deterministic 中的独立虚构案例，不把分段测试当作一条真实邮件链。

- test_v2_late_scope.py 中，3 席订阅建单后补充费用口径，报价从 600 元改为全部席位每月 900 元。年额 10800 元，迟到的 600 元回复不能覆盖新证据或推进版本。
- test_v2_human.py 中，5 席改 8 席，年额从 7200 元变为 11520 元。两次 V2 领取标记不同。测试客户端提交旧版和重复决定均返回 409，当前版批准、驳回分别验证，每例仅一次模拟通知。
- test_procurement_notifications.py 单独验证共享通知恢复，投递结果未知时直接重试返回 409，人工核对后恢复，保留原决定。test_v2_retired_cli.py 验证旧入口退出、无旧领取方法、无标记或错误执行标记不能写回。

使用现有虚拟环境，仅在测试进程环境禁用 dotenv 并移除模型密钥、邮件和运行库配置。Windows 全量 663 通过、0 失败、11 跳过（test_tool_trigger.py 需要真实模型密钥），耗时 73.75 秒。Ruff 通过，差异检查仅提示换行转换。

~~~powershell
$py = '..\..\.venv\Scripts\python.exe'
$env:PYTHON_DOTENV_DISABLED = '1'
$env:PYTHONUTF8 = '1'
Get-ChildItem Env: | Where-Object Name -Match 'API_KEY|SMTP|IMAP|^PROCUREMENT_|^OPENAI_|^ANTHROPIC_|DATABASE_URL|^DEEPSEEK_' | Remove-Item
& $py -m pytest -q -rs --tb=short evals/deterministic
& $py -m ruff check --no-cache --config pyproject.toml minihermes evals email_agent scripts
git diff --check
~~~

无需另建重复演示脚本。保留分开的证据、版本、领取标记和投递恢复断言。下一步阶段 5，整理唯一推荐的本地演示路径、源码学习路线及面试讲稿。Ubuntu PostgreSQL 复测、真实模型盲测待授权，未操作真实邮件或服务。

### 阶段 5 完成 · 讲清一笔从 5 席改成 8 席的采购（2026-12-23）

**唯一推荐的本地演示**　在新 PowerShell 窗口运行以下命令。凭据清理只影响该窗口。演示使用临时 SQLite、脚本审查和模拟投递，退出后重跑即可换一个决定。无需连接邮箱或运行库。

~~~powershell
# 在 V2 仓库根目录运行，按实际虚拟环境调整下方 Python 路径。
$env:PYTHON_DOTENV_DISABLED='1'
$env:PYTHONUTF8='1'
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD='1'
Get-ChildItem Env: | Where-Object Name -Match 'API_KEY|SMTP|IMAP|^PROCUREMENT_|^OPENAI_|^ANTHROPIC_|DATABASE_URL|^DEEPSEEK_' | Remove-Item
$py='..\..\.venv\Scripts\python.exe'
& $py -B -m evals.probes.v2_human
~~~

打开 http://127.0.0.1:18762/ ，用户名和密码均为 demo。确认顶部显示“本机演练”，打开待审批单。先看版本 1、2 的 7200 元，再找“改成8席”和版本 3、4 的 11520 元。每席每月 120 元，增加 3 席，全年增加 4320 元。两轮审查在登录前就已完成。对第 4 版任选批准或驳回，确认按钮消失、只有第 1 次通知。“已发送”仅代表模拟成功。Ctrl+C 结束，服务也会在两小时后自动关闭。

~~~mermaid
flowchart TD
    A[虚构首封或改量回复] --> B[受理并更新同一申请]
    B --> C[V2 领取任务并读取快照]
    C --> D[脚本返回审查结果]
    D --> E[核对领取标记并写回]
    E --> F{负责人提交决定}
    F -->|旧版或重复| G[409 拒绝]
    F -->|当前可决版本| H[保存决定]
    H --> I[单独记录模拟通知尝试]
~~~

**按顺序读和改**

1. 从 evals/probes/v2_human.py 的 build_demo 开始。跟进 email_agent/procurement.py 的 ProcurementStore.intake。第二封的 reply 指回首封，返回的申请 ID 必须相同。练习在测试中断言收件箱只有这一笔申请，理解邮件身份和业务身份的区别。
2. 在 email_agent/purchase/worker.py 看 claim，再回到 build_demo 跟进 review_snapshot、purchase/review.py 的 contract 和 evals/probes/v2_pair.py 的 durable。这里传入 None，走脚本。finish_review 收到本次领取标记。对照 test_demo_requires_v2_claim，解释同一申请为什么有两个独立执行标记。
3. 在 email_agent/procurement_web.py 的 detail 跟进 decide、claim_notification 和 finish_notification。申请版本防止旧页面决定新金额，领取标记约束审查写回。练习在 test_demo_history_and_final_notice 的首次 409 后增加断言，确认页面仍有决定按钮，且没有通知尝试。
4. 修改数字规则前先在 evals/deterministic/test_v2_quote_validation.py 加一对合法与含糊输入。沿 email_agent/purchase/quote.py 的 ambiguous_seat_count 和 facts.py 的 interpret 检查结果，再核对 proposals.py 的 validate。证据不足时保留人工核对路径。

**面试口述**

“我用一笔软件订阅测试了采购审批。5 席改成 8 席后，旧页面仍显示 7200 元，当前金额已经是 11520 元。测试客户端拿第 2 版提交会收到 409，第 4 版可以决定，重复提交也被拒绝。我还用失败用例复现过数字解析截断，修复时要求证据支持完整数量，同时保留 1.5 年换算成 18 个月的合法情况。审查写回要匹配领取标记，最终决定由负责人做。通知单独记录，结果未知时先人工核对。这些是离线测试，不能证明真实模型准确率或邮件送达率。”

**本地收尾汇总**　阶段 1 至 5 已完成。已盘点依赖、隔离项目内旧审查入口、修复数字证据截断并完成离线回归。沿用阶段 4 的 663 通过、0 失败、11 跳过和质量检查结果。本轮只改本文，复用现有演示和测试，省去重复启动脚本和第二套示例。保留旧任务核对、人工决定和投递恢复保护。

本轮在上述环境下用以下命令验证，3 通过、0 失败、0 跳过。覆盖批准、驳回和两次领取。使用 Flask 测试客户端，未启动浏览器或监听端口。Ubuntu PostgreSQL 复测和真实模型盲测待授权。未操作真实服务、发信、切换或上线。

~~~powershell
& $py -B -m pytest -p no:cacheprovider -q -rA evals/deterministic/test_v2_human.py
~~~

## 受控探针配置

离线回归和本机人审演练不需要邮箱、远程主机或模型密钥。运行 V2 执行器和相关离线测试前，使用 Node.js 22.20.0 执行 `npm ci --prefix email_agent/durable --ignore-scripts --no-audit --no-fund`。

仅在单独授权的联测环境中，按探针需要设置以下环境变量。不要把配置文件、密钥或投递流水提交到仓库。

- `PROCUREMENT_TRIAL_MAIL_ENV` 指向测试邮箱的 dotenv 文件。
- `PROCUREMENT_TRIAL_MODEL_ENV` 指向测试模型的 dotenv 文件。
- `PROCUREMENT_TRIAL_SSH_HOST` 指定隔离测试主机的 SSH 别名或 user@host。历史联测还依赖对应的远端目录和本地防重记录，不能用新目录重新发送已执行的样本。
