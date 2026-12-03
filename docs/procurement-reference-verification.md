# 采购指代回复证据验收（#63 / 父 #53）

日期：2026-12-03。Baseline 5e885930b4e2e0ca09022b12df5377d81f497475（PR73），base codex/issue-62-consistent-snapshot。
产品审查提交 a063e76b2b78fac2e0c1ecc6830d5a792aad5c88。叠加开发沿用用户继续授权；前置70/71/72/73未合并，父56/53未完成。

## 行为与证据边界

报价范围支持有限完整二选一问句的前者/后者；按上次说的仅接受同一已发送问题下唯一明确、紧邻的历史员工选项。完整问句/回复、来源、解析值、快照版本和历史回答原文保存在审查证据；系统问句本身不成为员工事实。
校验实际sent发送尝试、唯一回复关联、申请/部门快照、顺序及最新回复，拒绝unknown/failed/草稿、截断、伪造和旧回答。保留窗口外所有关联回答，避免截断制造唯一性。
直接报价范围也仅支持有限明确子句/标签及既有每席位每月、全部席位合计每月报价；不支持的自然语言保守澄清，存在否定/未确认语句也保守拒绝。这是有意的解析限制，不能宣称通用语义理解。其他字段仍须逐字员工依据，版本保护和工具权限不放宽。

## 实际执行

VMware Ubuntu24.04.4 LTS / Python3.12.3 / PostgreSQL16.14，专用容器healthy；procurement_test，普通角色superuser/CREATEDB/CREATEROLE均false。独立issue-63检出和venv，解释器/import已核对。每测试随机自有schema，SQLite兼容源也为Ubuntu虚构隔离数据；不清空共享库。

```sh
PROCUREMENT_PG_TEST_CONFIG=/private/test-client.json .venv/bin/python -m pytest -q -s evals/integration
.venv/bin/python -m ruff check --config pyproject.toml minihermes evals email_agent scripts/procurement_demo.py
.venv/bin/python scripts/validate_skills.py
.venv/bin/python -m pytest -q evals/deterministic
MINIHERMES_HOME="$PWD/data/gate" .venv/bin/python -m minihermes.ops.release_gate
```

Windows只运行离线检查，复用根venv但import来自本任务；默认系统Python缺依赖，首次全量GBK读取失败，后续使用-X utf8。Ubuntu结果为数据库验收依据，CI另记PR。
审查回归保留：显式历史回答再回指初始1失败/2通过；不确定直接证据3失败后修复。中间有限语法导致既有月费表述4失败已修复，60相关回归通过。最终引用用例Windows29通过；Standards/Spec独立审查与复审无剩余产品发现。
最终产品提交的真实PG、全量离线和gate结果在下文填写，真实模型无运行、通用judge缺key跳过，11项既有live跳过。ScriptedClient是脚本替身，不算真实模型。

## 父 #53 验收映射

| 项 | 证据与状态 |
|---|---|
| 1 二选一→后者 | 本票公开intake→worker→保存完整证据/总额→重启，脚本模型，真实PG；真实模型待验 |
| 2 按上次/歧义 | 唯一代词或明确历史选项可解析；多个历史答案、否定/未确认、无前答继续澄清 |
| 3 窗口外旧问题 | #62快照及本票25条后仍保留冲突历史，不能假造唯一 |
| 4 多封/催办 | #61会话及继承PG全量覆盖，不要求问答交替 |
| 5 发送状态 | #61及本票sent/failed/unknown来源校验；未真实SMTP验收 |
| 6 隔离 | 本票跨申请伪造证据与跨部门拒绝，继承PG部门隔离 |
| 7 重启/重放 | 本票重复intake、重启后证据持久、重复worker不造会话/发送；继承幂等回归 |
| 8 一致快照/旧结果 | #62 PG独立连接注入补件；本票旧结果superseded不能覆盖 |
| 9 旧文本 | #61 unknown关联/时间；本票缺合法关联无法构造员工事实 |
| 10 端到端分层 | 本票公开模块链路+真实PG，脚本模型；真实模型/邮件/浏览器/人工QA未验，父项保持开放 |

## 评审与剩余事项

两名独立代理固定baseline/head审查。Spec发现历史明确回答回指遗漏、不确定直接证据和合计报价兼容缺口，已补回归并修复。Standards产品初审与复审无发现；最终文档继续复核。
历史#60 VM回拨/签名失败未被本票修复，有限绿测不证明环境永久稳定。无实际运行库切换、真实业务发信、自动审批、自动合并或Issue关闭。不启动#54。

最终产品a063e76 Ubuntu实测：真实PG120 passed/32.70s；全量离线368 passed/11 skipped/12.96s；gate368 passed/11 skipped/13.04s，judge无key跳过。Ruff/skills通过。原始日志按提交命名保留，早期失败不覆盖。
