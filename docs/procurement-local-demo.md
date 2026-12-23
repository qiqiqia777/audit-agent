# 本地演练采购审批 V2

在仓库根目录使用 Python 3.12 和 Node.js 22.20.0，运行以下命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e '.[dev]'
npm ci --prefix email_agent/durable --ignore-scripts --no-audit --no-fund
.\.venv\Scripts\python -B -m evals.probes.v2_human
```

打开 http://127.0.0.1:18762/ ，用账号和密码 `demo` 登录。核对软件从 5 席改为 8 席后年费从 7200 元变成 11520 元，然后批准或驳回。使用临时库和模拟通知，无需接入邮箱。按 Ctrl+C 结束。

## 历史参考 · V1 设备采购

以下收信和 Web 命令仅记录旧版操作。V1 审查入口已退役，单靠 SQLite 收信和页面无法完成 V2 审批。请勿按下文启动真实收信。测试库审查见下方“V2 审查任务”。

在 audit-agent 仓库根目录使用 Python 3.12 安装项目。安装包同时包含邮箱流程和 MiniHermes 材料检查。

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e '.[dev]'
.\.venv\Scripts\python -m pytest -q evals/deterministic/test_equipment_intake.py evals/deterministic/test_procurement_web.py
```

在本地创建名册文件，路径放在仓库外。将员工地址替换为允许测试的邮箱。名册的 managers 键为登录账号，department 与员工所在部门匹配。

```json
{
  "staff": {"employee@example.test": "设计部"},
  "managers": {"design-lead": {"department": "设计部", "password_hash": "替换为生成的哈希"}}
}
```

用以下命令为演示负责人生成密码哈希。输入时不会回显密码。

```powershell
.\.venv\Scripts\python -c "from getpass import getpass; from werkzeug.security import generate_password_hash; print(generate_password_hash(getpass()))"
```

在本地环境文件配置 IMAP_HOST、IMAP_USER、IMAP_PASSWORD、SMTP_HOST 和 SEND_WHITELIST。
DATA_DIR设为独立数据目录的绝对路径，三个进程使用同一个DATA_DIR和同一份名册。
IMAP_FOLDER默认INBOX，隔离复演可指定已创建的专用文件夹；POLL_INTERVAL_SECONDS默认60且须大于0。
SMTP_USER/SMTP_PASSWORD默认复用IMAP账号/密码，默认IMAP_PORT=993、SMTP_PORT=465。
演示可让登记的员工地址与测试邮箱相同，SEND_WHITELIST只列授权测试地址。凭据不提交仓库。
分别在两个终端运行收信服务和负责人页面。

```powershell
.\.venv\Scripts\python -m email_agent.procurement_mailbox --roster C:\demo\roster.json --env-file .env
.\.venv\Scripts\python -m email_agent.procurement_web --roster C:\demo\roster.json --env-file .env
```

打开 http://127.0.0.1:8091/ 。服务启动后，从登记的测试邮箱发送主题以「设备采购申请」开头的邮件。正文示例：

```text
采购对象：显示器
业务用途：设计校色
规格：27 英寸
数量：2
报价：1200.55
费用口径：单价
```

负责人登录后可核对预计总额 2401.10 元和演示制度条款，预览通知，然后点击批准或驳回。数据库在 DATA_DIR/procurement/applications.sqlite。送达验收需要在收件箱核对唯一申请标记和决定正文。

## V2 审查任务

先停旧进程和自动拉起，按 [交接清单](prd/procurement-v2-intake.md) 核对在途任务。旧命令已停用，禁止批量重排。旧安装仍可能写库。
在源码目录使用 Node 和独立 PostgreSQL procurement_test 测试库，配置仅指向虚构数据。单次离线审查命令为
`python -m email_agent.purchase.worker --env-file .env --offline --once`。
该命令会写测试库并推进等待，不会启动收信或 Web。文中的 SQLite 示例属于历史流程。

## 等待与催办

PROCUREMENT_WAIT_SECONDS 默认 172800（48 小时），演示设为 60。补件请求确认发送成功后开始计时。
采购收信进程内每秒检查已到期的等待，生成一条待确认催办草稿，负责人打开页面后确认发送。
检查本身不发邮件，也不需要负责人保持页面打开；重启后沿用数据库保存的截止时间。
运行 --once 时，完成一次收信后也检查一次到期等待。

员工回复先提交到数据库时，本轮等待结束，未发草稿撤销。后续收到相同邮件不会再改动版本。
如果回复没有新增可识别材料，也会结束原等待并重新检查材料；仍有缺项时，形成新一轮待确认补件请求。
如果负责人已经先领取了发送任务，随后才接收到员工回复，保留该次可能在途的发送记录，同时结束原等待。
这两种顺序以数据库事务提交和发送领取为界；系统不能撤回已经交给邮件服务器的邮件。
审批完成后，本申请的未发草稿取消，历史补件、截止时间和等待结束标记继续保留。

## 通知恢复

审批决定先保存，随后记录一次独立的发送尝试。发送前已保存邮件编号，用它在邮箱或服务器记录中核对投递。审批决定保留原负责人及决定时间。

- 服务器明确拒收或发件配置被拒绝时，页面显示通知发送失败，保留该次记录。负责人核对页面上的同一份通知后点击「确认补发通知」，新增发送尝试。
- 连接中断或进程退出后发送结果不明时，页面显示发送结果待核实。负责人先核对收件箱和服务器记录，填写核实依据，并选择已送达或未送达。确认未送达后才出现补发入口。
- 若在决定保存后、发信认领前进程退出，页面保留待发送通知，可以确认继续发送。重复提交旧页面不能重复领取同一次发送。

通知恢复已有离线回归、实际IAB浏览器与用户核心页面QA，并在受控注入故障后核对六项真实SMTP/IMAP恢复；
详见[恢复报告](procurement-send-recovery-verification.md)。故障为适配层注入，不代表服务商实际故障。
用户已接受：缺历史等待时长且已送达的旧补件记录保留待核实、不自动催办、不重发；不要用当前配置猜历史截止。

## 安装包与重启复演

开发方式采用上面的editable安装。也可构建wheel，在另一全新环境安装；以下为PowerShell命令，
路径由使用者选定，不覆盖原运行数据：

```powershell
.\.venv\Scripts\python -m pip wheel --no-deps --wheel-dir dist .
python -m venv .venv-package
.\.venv-package\Scripts\python -m pip install 'dist/mini_hermes-0.1.0-py3-none-any.whl[dev]'
.\.venv-package\Scripts\python -m pip check
.\.venv-package\Scripts\procurement-review-v2 --help
```

验证包导入时从源码目录外运行，打印模块`__file__`应位于新环境site-packages。
这里只检查命令注册，未验证安装包内的执行器及其依赖。

重启时先停止本次运行的三个服务，保留DATA_DIR，重新执行相同命令；Web重启后重新登录。
V2 启动前先停止旧程序及自动拉起，确认旧写入者已经退出。按任务 ID 核对申请版本、状态和执行记录。旧 running 或标记不完整会阻止领取，先由原环境排空或人工核实，禁止批量重置。V2 在途任务使用原模型、原执行目录和原配置恢复。failed 逐笔查明原因并人工确认后处理，旧重试命令已退出。
不要删除数据库、游标或运行目录。核对原申请编号、材料版本、决定、通知尝试、补件sent_at/due_at均保留；
未知发送结果按“通知恢复”节先核实，不直接重复批准或发送。

本机Windows/Python3.12的实际安装、真实链路与受控旧库迁移结果见[最终报告](procurement-final-acceptance.md)。
报告区分wheel进程重启、历史迁移回归和#17真实60秒链路，不声称执行过生产旧库升级。
