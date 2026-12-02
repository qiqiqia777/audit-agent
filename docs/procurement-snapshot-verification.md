# 采购一致快照验收（#62，父 #53）

本票基于 PR72 / codex/issue-61-conversation-view，baseline
952a1e77ea1ba8c3fe2287545bc2e9cadf3780b6。用户明确继续下一个 PR，
允许依赖未合并阶段的叠加开发；不表示 #56 已完成，不合并前置票。

## 行为及事务边界

公开 `review_snapshot(id, department)` 在后端按部门授权，使用一个连接读取申请、
材料、来源、案例、会话与版本。PostgreSQL 使用 REPEATABLE READ READ ONLY；SQLite
兼容路径使用显式读事务。原 detail 查询复用 `_detail`，没有引入第二个正文事实库。
领取任务仍用原短写事务；领取到快照之间版本改变则跳过旧任务，保存仍走原版本校验。
快照连接关闭后才运行模型。模型参数不能选择申请或部门。

会话保留最后20条、原始邮件、所有补件问题/尝试及已保留消息的回复关联闭包。
对所有补件问题保守视为未有语义解决证明，不凭收到回复或 sent 就判定已解决。
因此上下文不是硬20条上限：旧问句与歧义的全部候选不会被截断。
完整员工来源继续保留，用于现有逐字证据检查；系统问句不加入员工来源。
read_request 增加 conversation，邮件、会话及旧输出仅是工具数据，不提升为系统指令。
本票不实现 #63 指代语义及问答证据校验，不宣称模型能理解“后者”。

## Ubuntu 验证

数据库命令与测试仅在 VMware Ubuntu 独立检出执行，Python3.12.3 / PostgreSQL16.14。
使用独立venv，只读复用既有依赖目录；执行前核对解释器和模块来自对应检出。
普通应用角色，无超级用户/CREATEDB/CREATEROLE，procurement_test 中每例随机自有schema。
SQLite兼容测试也在Ubuntu执行，虚构隔离路径。无共享数据库清空或实际库切换。

```sh
PROCUREMENT_PG_TEST_CONFIG=/private/test-client.json .venv/bin/python -m pytest -q -s evals/integration
.venv/bin/python -m ruff check --config pyproject.toml minihermes evals email_agent scripts/procurement_demo.py
.venv/bin/python scripts/validate_skills.py
.venv/bin/python -m pytest -q evals/deterministic
MINIHERMES_HOME="$PWD/data/gate" .venv/bin/python -m minihermes.ops.release_gate
```

测试提交461da1416bc0b5629079c64fcb019ade07c43530：真实PG91 passed/21.11s；
release gate339 passed/11既有live skipped/12.51s，judge无key跳过。
初始公开边界2 failed（缺snapshot接口及conversation），先失败后实现；日志保留。
先前实现bfcf7d0：真实PG90 passed/21.73s、Ruff与skills通过；追加边界测试后上述最终复验。

## 子票及父验收映射

- #62旧问题/歧义：公开邮件接入，25条后续消息后回复早期问题仍保留实际问句；双回复关联保留两个候选。
- #62一致快照、父#53验收8：PG在材料读取后、会话读取前通过独立连接实际提交新补件；
  旧快照材料/来源/会话/版本均不含新补件，新数据库版本已前进。
- 领取后快照前补件：公开claim_review返回skip，旧job为superseded。
- 模型事务外及旧结果保护：脚本模型回调中真实intake成功；旧job保存后superseded，新增数量不被覆盖。
- read_request：脚本模型通过真实工具注册表读取同快照conversation及sources；不是实时模型验收。
- 部门隔离：公开review_snapshot跨部门拒绝，模型不能传入身份/申请选择参数。

独立Standards/Spec及发布SHA/CI最终信息在PR正文追加。以上运行结果只对应明确提交。
前置#70/#71/#72未合并，#60历史时钟/会话签名失败仍未解决；通过本轮有限测试不能证明环境永久稳定。
无真实模型、SMTP、邮箱、浏览器或人工QA，无自动合并、Issue关闭、实际运行库切换。
