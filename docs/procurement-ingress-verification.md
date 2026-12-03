# 入站持久化验收（#64 / 父 #54）

日期：2026-12-03。基线 main `1c8a4dc48c54ed097f9f074a775daffa2276f0ed`；产品验收提交 `04e53778f970fb974e3ce1b38c8a4ced1ada32b2`。
用户明确要求进入 #64，允许暂缓 #53 剩余验收；这不表示父 #56/#53 完成。PR74 仍未合并；本票从最新 main 开发，不包含其指代解析 diff。

## 行为与启用

新增 schema v3：`inbound_mail` 保存完整现有 Event 解码载荷（正文、主题、来源/回复头和传输标识）；`inbound_events` 引用其来源键，保存稳定 event_id、接收序号、可空申请、pending 状态、尝试次数、下次尝试时间和错误字段。不是 RFC822/附件归档。原有 original_mail/业务表不改写；v1/v2 事务升级到 v3，旧业务记录保留。

显式启用 `python -m email_agent.procurement_mailbox --env-file /private/test.env --roster /private/test-roster.json --durable-ingress --once`，要求配置 `PROCUREMENT_POSTGRES_CONFIG=/private/application-postgres.json`（PostgresConfig 字段）。不设置新参数时保持现有直接 intake。此入口只接收落库，不审查、不审批、不 SMTP、不创建业务申请；尚未实现消费者，待处理事件由 #65 后续处理。不要在实际运行目录试切换。

邮箱作用域为 host、port、user、folder；INBOX 大小写规范化，其他文件夹保留大小写。Message-ID 为去重标识；无 Message-ID 使用 UIDVALIDITY+UID，内容哈希只负责检测冲突，不代替身份。相同来源相同内容返回原 event_id；同来源不同内容明确报 IngressConflict，原记录保留、游标不推进。生成 Event UUID/时间、运输 UID/epoch 不参与 Message-ID 内容指纹；已存解码载荷完整保留。

原文与事件同一个 PostgreSQL 事务提交，短 advisory transaction lock 按本 schema 串行化接收提交；网络拉取在事务外。同一拉取批次按 UID 排序，事件 id 表示接收顺序（不保证无间隙）。游标 JSON 用原子替换写在提交之后；与数据库不是跨资源原子提交，重放由库约束和内容校验保证安全。

持久化入口有独立游标文件，绑定邮箱和目标 PG host/port/database/schema，不采用旧入口的 cursor/seen_ids 跳过逻辑。首次接入/UIDVALIDITY 改变时拉取 ALL，无一分钟窗口基线跳过，可能导入整邮箱积压；只在已授权测试邮箱启用。读取新 epoch 后低 UID 可重新接入。日常仍应一个收信进程/一个数据目录，不提供多收信进程游标协作保证。

历史 SQLite 导入仍只导入原业务表；目标空库检查和锁扩展到新增入站表，拒绝向已有入站事件的目标导入，避免混写。

## VMware Ubuntu 实际验证

数据库命令均在 Ubuntu 24.04.4 LTS 独立 issue-64 检出执行，Python3.12.3，PostgreSQL16.14 healthy；实际 procurement_test，普通角色 superuser/CREATEDB/CREATEROLE 全 false。解释器为本票 .venv，import 来自本票检出；依赖只读复用已有环境。测试仅随机自有 schema，源为虚构隔离数据；不清空共享库、不操作运行库/持久卷。

```sh
PROCUREMENT_PG_TEST_CONFIG=/private/test-client.json .venv/bin/python -m pytest -q evals/integration
.venv/bin/python -m ruff check --config pyproject.toml minihermes evals email_agent scripts/procurement_demo.py
.venv/bin/python scripts/validate_skills.py
.venv/bin/python -m pytest -q evals/deterministic
MINIHERMES_HOME="$PWD/data/gate-final" .venv/bin/python -m minihermes.ops.release_gate
```

私有 test-client.json 字段为 host/port/user/password/test_db，测试断言 test_db=procurement_test，随机 schema。产品04e5377真实PG96 passed/25.44s；离线340 passed/11 skipped/12.58s；gate340 passed/11 skipped/12.25s，judge无key跳过；Ruff/skills通过。Windows未执行数据库测试。

先失败证据：新入口初始2失败（模块缺失）；独立Standards发现目标schema切换复用游标，真实PG1失败；Spec发现无Message-ID不同UID被合并，真实PG1失败。修复后各项通过，失败原日志保留。两名独立审查者固定基线到04e5377复审均无剩余发现；审查是静态检查，不替代运行验收。

## 子票与父项映射

| 条件 | 实际证据 |
|---|---|
| #64 来源键/冲突 | mailbox/folder/noMID，重复接入与重启、不同内容拒绝、不同UID不合并、UID epoch重置 |
| #64 提交前失败 / 父54验收1 | PG CHECK故障在原文插入后、事件插入时失败，事务回滚后原文计数0，游标不存在；再拉可成功 |
| #64 提交后游标失败 / 父54验收2入站部分 | 注入JSON保存失败，库已有1事件；重拉仍1事件，之后游标推进；业务效果由65验收 |
| #64 旧记录和结构 | 旧original_mail保留，v1/v2升级、顺序/载荷/可空申请/state/attempt字段断言 |
| #64 独立接收 | 落库后 applications=0，未启动业务worker；真实PG+假IMAP，不是实际邮箱验证 |

父54的消费独占、业务原子提交、重试恢复、依赖阻塞、积压指标及最终故障矩阵属于65–67，未完成。没有真实模型/SMTP/IMAP服务/浏览器/人工QA；installed imap-tools UIDVALIDITY接口通过源码核实，实际服务器调用未验。历史VM时钟回拨未修复，有限绿测不证明环境永久稳定。不自动合并/关Issue/实际切库；保留未验项。
