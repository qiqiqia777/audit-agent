# 采购 V2 两项 P0 修复与回归

2026-12-21 · codex/procurement-v2-rewrite · 基于 c13a1db 和现有未提交修改。未合并、未部署。以下结果只覆盖本轮验证范围。

## 模型执行入口

运行 `python -m email_agent.purchase.worker --env-file <本机私有配置路径> --live --once`。安装更新后的包也可用 `procurement-review-v2`。原 `procurement-review` 是 V1，切换前须停止旧执行器，关闭其自动拉起。运行依赖 PostgreSQL 和 Node 22.20+，在 email_agent/durable 下根据锁文件安装 Node 依赖。不带 --once 会持续消费任务。

- 必须显式选 --live 或 --offline。前者按现有 DeepSeek 配置读取 DEEPSEEK_API_KEY、DEEPSEEK_BASE_URL、DEEPSEEK_MODEL，要求官方 API 根地址。后者仅接受 procurement_test。均需 PROCUREMENT_POSTGRES_CONFIG 指向私有数据库配置，DATA_DIR 应保持稳定。不要将私有配置提交到仓库。
- 两种模式共用 run_once、任务归属锁、授权快照、执行指纹、调用预算、pi-durable、结果校验和版本化写回。已领取任务需用同模型恢复。真实模式移除脚本提案，Python 调用模型，Node 通过管道接收模型消息。默认 6 次调用，SDK 自动重试为 0。配置缺失或服务错误不会回退到脚本模型。
- PostgreSQL 联测由 Ubuntu Worker 自己领取和写回，客户端只返回模型消息。新版脚本需双方协议 2。PROCUREMENT_V2_TRIAL_DIR 可指定已备好新版代码的隔离目录。旧 SQLite 对照夹具只共享 execute_review、传输和校验，不用于证明数据库锁或任务归属。
- 模拟与真实模式均需后端核实证据。意图和字段理解仍以现有规则为主。真实模型负责工具调用、引用和建议。V1 与 V2 进程互斥、队列异常治理等 P1 仍未处理。

## 报价冲突

首封申请和后续补件都检查本次正文中的多笔金额、报价范围和周期。发现冲突时保留原信与可确认的非报价材料，清除金额、范围和周期，重建证据时同步排除，合同总额留空并提示补充确认。已完成审查的旧版本在批准前也复核金额和周期的原文证据。不会自动改写已决定的申请。

- 原问题中，3 席、12 个月、每席每月 120 元又出现报价 360 元。修复前误算 12960 元，修复后阻止批准。明确更正为全部席位合计每月 360 元后，总额为 4320 元。
- 已覆盖同一正文两笔报价、口径冲突、周期冲突、设备标签重复、引用历史、询问式冲突、旧结果拦截、后续澄清与重放。检测采用保守规则，无法覆盖所有自然语言和币种，复杂报价仍需人工核对。

## 回归证据

- Windows · `python -m pytest -q --tb=line -rs evals/deterministic`，562 通过，0 失败，11 项通用真实模型测试因无对应提供方密钥跳过。新增 P0 确定性测试 16 项。Ruff 和 git diff --check 通过。另跑 v2_pair.py 离线对照，两版均为 7200 元，跨部门 404，重复决定 409，各一次模拟通知。
- Ubuntu · 新隔离目录 p0.5XaqpsVV，Node 22.23.1，专用 procurement_test 随机 schema。仅同步本次改动与测试，复用虚拟机已有依赖和测试。整树复制被自动审批拒绝，未执行。首次装配补齐了缺少的 SQL 与旧 Worker 模块引用。扩展回归首次 62 通过，1 项 MIME 测试因包入口软链接指向旧目录未通过来源检查。将包入口改为本地同内容副本，未改断言。MIME 与两个 P0 集成测试复跑 3 通过。最终合并运行 63 通过，0 失败，0 跳过（109.08 秒），含旧交接、决定竞争、轮询恢复、长链排空、MIME、迟到报价和隔天短答。重叠测试未累加。
- 真模型 · 新虚构 07 样本，4 席 6 个月，每席每月 90 元又出现 360 元。Ubuntu 的 run_once 使用隔离 PostgreSQL 和 Node，由本机 live_provider 调用 deepseek-v4-flash，4 次请求分别 587、988、1805、2533 tokens，共 5913。依次调用 read_request、read_policy、search_cases、submit_review。结果版本 2，needs_clarification，总额为空，无决定或通知。未重复 01–06，未发信，未打开浏览器，未操作运行库。
- 真实联测后提取了共享执行函数，调整等价口径识别、旧评测协议和测试。最终版本用离线与 PostgreSQL 回归覆盖，未重复付费。--live CLI 集成测试替换了外部 HTTP 客户端，真实联测的密钥保留在 Windows。没有在 Ubuntu 直接配置真实密钥。

## 回归复现

Ubuntu 本次目录为 `~/procurement-upgrade/v2-check.RvLopyKZ/candidate.S9wcR6nR/p0.5XaqpsVV/v2`。保留只读依赖引用，源文件 SHA-256 校验见下。执行下列命令之前须确认已进入该目录且测试配置指定 procurement_test。以下选择使用脚本或模拟客户端，不会重跑付费联测。

```sh
export PYTHONPATH=$PWD/../../v2 PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 PROCUREMENT_PG_TEST_CONFIG=~/procurement-postgres/client.json
~/procurement-upgrade/issue-67-fix/.venv/bin/python -m pytest -p no:cacheprovider -q --tb=short -rs evals/integration/test_v2_p0_worker.py ../../v2/evals/integration ../../probe/test_r8_b41e6739.py ../../../test_race_065*py ../../../test_poll_391e9fd7.py ../../../test_chain_drain_dec21.py ../../probe/mime_review.py ../../probe/v2_answered_pg.py ../../../nextday21/evals/integration/test_v2_next_day.py
```

## 最终两端逐文件 SHA-256 核对

- `email_agent/durable/bridge.py` · `a912f590609d35c11555be4fd6741fe1cac82ad09c5d64a28bdba383cc06367d`
- `email_agent/durable/provider.py` · `b53b8ea1ad69dd4d390e843c362d6e3346b3bb2c56daed40e663bb27f22cb0aa`
- `email_agent/durable/execute.mts` · `d6e859211ee144c17dc6fa3e890cb3a3fbb03a508f3a1dcedac06a7c0c6b0c28`
- `email_agent/procurement.py` · `25e28c4ea8277b3f9336446cfa36e8d05a6e196717b23e4ad2460d66cf14c3fa`
- `email_agent/procurement_web.py` · `28f18d0292f5cf5d946aa90ad31be4cf26d5937060f768133939498c8569d610`
- `email_agent/procurement_storage.py` · `f38c1e0a99e1661c87afb2cd66efeac4f0a3d4a42bfc1e9b13ea5b54d410c316`
- `email_agent/purchase/worker.py` · `0e93b04d04fc66465bcae5e56e8556ecdfa7ed397c8218686d305d5054ed3a90`
- `email_agent/purchase/review.py` · `3aad5b095df9d43fe0e1bb33e7cc78b0f26ed1265cad02ed50d4eb8ad16d4096`
- `email_agent/purchase/facts.py` · `f45a7ba4bcf2c4344431d6452c228d8bf87a9fe2cc9df0cecb5a58b358a829a0`
- `evals/deterministic/test_v2_p0.py` · `49c9d2142a95c7aec20ec6b4f70d847c5c57353332d3d88ac57fdd8edb6b6725`
- `evals/integration/test_v2_p0_worker.py` · `d345564dc6fd3beb5a7b665de8e89d7ea179b71468181fb159ee801a2e4a605d`
- `evals/probes/v2_link_pg.py` · `471cbf63dc2f600fafcc6e40e1aa61c58f852e32982b30e4e12956add7b257b2`
