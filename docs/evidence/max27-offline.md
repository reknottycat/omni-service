# GH-27 离线执行证据 · 2026-12-10

原单：[reknottycat/omni-service #27](https://github.com/reknottycat/omni-service/issues/27)。交付分支 `codex/omni-max-27`，目标 `codex/public-release`，不关闭 Issue。GitHub 前置读取确认分支不存在、关联的 open/closed PR 为 0、原单回执为 0；配置 publisher 的 `/user` 为 `reknottycat`（ID 53971979）。发布前再次核对，回执只使用 `<!-- symphony:omni-service:27 -->`。

执行来源：当前 DGX 风格 Linux aarch64 受限 workspace 的 Codex 工具调用；`OMNI_SYMPHONY_CODEX_BIN` 指向 `symphony-omni-pilot/codex-app-server-pilot.sh`，工作区 `GH-27`。运行标识使用实际 `CODEX_THREAD_ID=01a25e85-f203-74d3-8016-22d1436339a8`，不是另造的 Symphony 任务 ID。GitHub Issue 的 assignee 为空，当前未获得自动认领事件或调度运行 ID，因此**自动认领未证实**；没有人工认领来冒充自动。未调用该脚本、未运行原生 pstack 或跨厂商 panel。

基线 `3b191bf75d20ce4bf3aea345a7a596a78e9cec7c`，测试时加本 PR 源码工作树；源清单指纹 `36604ec2bbfe80a15d423d55b08482b730a20d55930130e1d01715ac2ac85ff0`，运行前后一致。精确测试文件指纹与逐项结果见 [JSON 摘要](max27-offline.json)。环境 Linux `6.17.0-1031-nvidia` / aarch64、CPython 3.12.3、SQLite 3.45.1。工作区 `.git` 只读；在 `/tmp/omni-gh27-git` 用现有本地对象建立独立 Git 元数据，不改原 `.git`，不替换远端分支、不强推。shell 的 GitHub 代理连接失败；发布通过配置的 GitHub API，遇到不明确响应必须先回读。

| 实际命令 | 观察结果 |
|---|---|
| `PYTHONPATH=src python3 -m unittest discover -s tests -p test_driver_bridge.py -v` | 退出 1；16 tests，14 passed，2 errors，均在创建假 HTTP 平台 socket 时被拒绝 |
| `bash scripts/acceptance.sh` | 退出 1；293 tests、1 failure、66 errors、0 skipped；逐测试记录 227 passed、65 error、1 failed（unittest 可为同一 case 多次记 error） |
| `python scripts/demo.py` | 退出 127；环境无 `python` 命令 |
| `python3 scripts/demo.py` | 退出 1；同一 socket 权限错误 |

`artifacts/acceptance.json` 和 `artifacts/acceptance.log` 在本地保留，未提交完整临时日志、数据库或账号数据；归档摘要如实保留 `passed: false`。归档的本地报告 source_commit 是基线，源码差异由上述 source_sha256 绑定；发布后已对精确 head `cc0b293263eac4ff6ccd8c2db3f8a377505b5ca0` 复验，本地结果仍为 293 项、1 failure、66 errors，指纹相同。远端后续成功结果另列如下，不覆盖这份失败报告。

| 合同 / AC | 离线可观察结果 | 状态 |
|---|---|---|
| AC-03/04：私聊、账号、群、成员隔离 | 错账号/私聊/人员/群、回声、空 ID 无外发；直接 Service 入站旁路拒绝；已排队后对象换群无投递 | passed（内存假驱动） |
| AC-05：翻译失败 | 保留客户原文并显示翻译不可用；员工翻译失败无对客投递；模拟输出标记 | passed（固定短语） |
| AC-07：手工会话 | 不自动向 MAX 回复，普通授权员工文字进入队列 | passed（内存假驱动） |
| AC-08/09/12：重放、持久队列、unknown | 重启后重复不发送，pending 可恢复，六类未知/异常回执始终一次请求、unknown 保留；受理提示非已读 | passed（内存假驱动） |
| GH-27：停用/换绑与并发 | 持久 revoke 取消队列；启动时换绑拒绝；已开始发送可先完成，撤销返回后不能新增发送 | passed（受控线程与 SQLite） |
| GH-27：第二独立 HTTP 假驱动 | 本地 loopback 受限；CI 日志确认原始收件人、一次平台请求及译文断言通过 | passed（远端 CI） |
| GH-27：独立 Telegram 与 MAX 故障隔离 | CI 完整执行 MAX poll 失败、飞书继续投递和独立 Telegram HTTP 外发断言 | passed（离线调度边界） |
| AC-01/02/15：完整 HTTP 入口及公开行为 | 同一源码在 CI 完成公开 HTTP、SQLite 和本地假平台回归；既有渠道路径未修改 | passed（远端 CI，模拟范围） |

阻塞负责人：执行环境维护者。复现：执行上述完整验收或 `python3 -c 'import socket; socket.socket()'`，错误 `PermissionError: [Errno 1] Operation not permitted`。解除：在允许 loopback HTTP 的独立 Linux 环境复验相同 PR head；不得通过删除/跳过 HTTP 测试消除红灯。此门禁随后在 GitHub 独立 Linux runner 解除，见下节；本地 sandbox 本身仍受限。

本次仅交付 review 代码，不合并、部署、改账号绑定或发真实消息。PyMax SDK facade、固定版本依赖、真实授权失效/断线补拉、唯一飞书消费者与多渠道生产调度尚未实现/验收；真实启用必须另由授权测试端完成 10 次双向文字、错账号/群/重复为 0、逐条飞书回执及 Telegram 回归。没有独立实机收发证据，也没有独立审查人签字；自审只核对了身份隔离、撤销锁、unknown 和源码范围，不能冒称独立复验完成。

## 远端 Linux CI 复验

2026-12-10 重新读取 GitHub job 日志，核实 [PR run 48485593566](https://github.com/reknottycat/omni-service/actions/runs/48485593566) / job `148943542420` 的实际命令为 `bash scripts/acceptance.sh`，报告 **321 tests、0 failures、0 errors、0 skipped、passed=true**，专项 16/16 全部 `ok`；第二个 HTTP 假驱动与独立 Telegram HTTP 隔离用例均在日志中通过。环境 Ubuntu 24.04.5 LTS、CPython 3.12.16 x64。相比本地 293 项，CI 还执行了本地初始化受限而未能加载/执行的回归；不混用两个环境的统计。

关联 PR head 是 `cc0b293263eac4ff6ccd8c2db3f8a377505b5ca0`。PR workflow 实际 checkout 合成 merge commit `f879a88252523d9cca2152856bc55a12a7fc74cc`，已用 GitHub commit API 核实其 tree 与 head 均为 `9157bdb17af2efae843f2de30813cf71d755acc0`。脚本报告源指纹 `36604ec2bbfe80a15d423d55b08482b730a20d55930130e1d01715ac2ac85ff0` 与本地相同；[push run 48485511166](https://github.com/reknottycat/omni-service/actions/runs/48485511166) 对该 head 的检查也 completed/success。

[结构化摘要](max27-offline.json) 的 `remote_ci` 保留 GitHub 日志中的 16 项专项、汇总与 checkout 行，以及 artifact ID `16371833131` 和摘要 `sha256:e1c17b35eabe58397b5c0b9aa73c854bd51718dac1cbb261429c7b8ed8efc569`；未归档完整 runner 环境/鉴权日志。CI 是独立执行环境的复验，不是独立人工审查签字。

本次续跑仅同步文档证据与进度，不改源码/测试；后续文档提交的 head 与 CI 将在同一 PR/唯一回执核对。MAX27-01/02/03 仅在上述离线合同和 review 交付范围 done。MAX27-SDK 保持 todo，MAX27-LIVE 因没有分别授权的真实测试环境 blocked（负责人：独立 DGX 验收人），MAX27-CLAIM 因未取得调度自动认领事件 blocked（负责人：Symphony 调度维护者）。不得通过人工改 assignee、访问账号或发真实消息消除这些停止条件；本单不关闭、不新增 PR。
