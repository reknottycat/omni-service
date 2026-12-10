# GH-27：可选 MAX 私聊驱动离线契约

关联 [原 Issue #27](https://github.com/reknottycat/omni-service/issues/27)。这是首阶段的离线协议实现，**没有 PyMax SDK 绑定或真实启动入口**。没有安装、导入 SDK，没有读取真实凭据、修改已有账号绑定、运行 lark-cli、连接 MAX 或发送真实消息。官方 MAX Bot 模拟和 Telegram runner 未修改。

`driver_bridge.TextDriver` 隔离 `start/stop/poll/send_text`。未来 PyMax facade 在该边界内做版本固定、SDK 消息归一化和异常分类；SDK 的方法、鉴权与补拉语义尚未独立核验，不能把假驱动合同当作已集成 PyMax。本次不为此添加未核验的依赖或凭据读取代码。

## 冻结合同

- `PrivateText`：平台原始账号、私聊 ID、发送者 ID、不可变消息 ID、原始时间戳、文字、会话类型和回声标志。只接收明确绑定的一个账号、私聊及客户；群聊、回声、陌生来源与不完整消息丢弃。无附件、编辑、删除、历史回灌或自动外发。
- `PrivateBinding`：账号、私聊、客户、飞书 app、群、授权人员元组；首次在专用 SQLite 测试库保存，后续启动必须完全匹配。不存在换绑接口；修改任一身份直接拒绝启动，不能把旧队列改投新客户。`revoke()` 持久取消待投递任务且不可在本原型恢复。
- 内部身份为 `max` + `private-driver:["max",account]` + `["private",chat]`，与官方 Bot 账号空间隔离；平台事件键仅由私聊类型、原始 chat ID、消息 ID 组成，按账号隔离。重放必须保留原始字段；同 ID 内容冲突拒绝，不能用每次拉取时间代替原始时间。
- 只有 `receive_customer()` 和 `receive_feishu()` 是合法入站路径。复用 `InboundEvent`、`Service` 的翻译、成员校验、消息追踪、SQLite inbox/outbox 与重启恢复；普通授权员工文字进入现有发送队列。会话固定为人工，不启用 AI 自动回复；模拟翻译显式标记，翻译失败提示且不对客发送原文冒充译文。
- 飞书对象兼容 `FeishuLive` 的 pinned-group `preflight()/send()`；单条发送前核对当前对象 app/群/授权集合及本会话成员，再执行飞书当前成员检查。消息队列只保存内部路由，`send_text()` 只接收原始账号和私聊 ID。
- `SendReceipt` 必须对应原始账号、私聊，并有有效平台消息 ID 和 `accepted` 状态。飞书逐条提示“平台已受理，非已读确认”，保留内部消息与平台 ID；异常、缺字段、身份错配全部保留 `unknown`，不自动重发。SQLite 重启将遗留 inflight 转为 unknown。撤回能力未提供，返回 unsupported，不能声称已删除。

## 生命周期、并发与隔离

`PrivateTextBridge(..., enabled=True)` 才能构造；缺省拒绝且不创建数据库、不启动驱动。构造也不连接平台；显式 `start()` 后才允许发送。SDK facade 必须采用有限 I/O 超时，不在内部自动重试发送。`poll_once()` 失败关闭发送资格；重新显式启动后才恢复。入站重放依靠不可变消息键去重；不提供自动历史补拉或 cursor 协议。重连与授权失效的真实平台行为仍需正式验收。

绑定锁覆盖撤销和平台发送，撤销返回后不能开始新的外发；已经进入调用的请求可先完成，撤销不能倒流取消。进程锁限制同一 SQLite 文件只能由一个此类 bridge 打开；数据库必须专用，不能共享 Telegram 的库。它不构成飞书远端消费租约，也不阻止其他程序另开库消费相同飞书 app。

本次**不创建飞书事件消费者、不挂接 Telegram runner、不提供生产启动命令**。正式接入必须先实现并验证单一飞书入口及跨渠道分发，各渠道有独立工作线程和有限超时；不得将 MAX 加入当前 Telegram 连接失败可跳过飞书/队列的循环。本次两个独立 service 的隔离测试只覆盖离线调度边界，不能证明尚不存在的多渠道生产 supervisor。

## 复验与启用门禁

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p test_driver_bridge.py -v
bash scripts/acceptance.sh
python3 scripts/demo.py
```

`MemoryDriver` 与 `HTTPDriver` 两个独立假驱动走相同业务路径；后者只调用现有 loopback 假 MAX HTTP 服务。测试观察原始收件人、一次外发、飞书通知、拒绝错误账号/群/人员、持久撤销、重启、未知回执、撤销与发送并发、断线及独立 Telegram 服务。

实际结果见 [GH-27 离线证据](evidence/max27-offline.md)。本地沙箱禁止 socket，原始失败仍保留；同一源码的 GitHub Linux CI 后续完成 321 项回归，GH-27 专项 16/16 通过，包括两个 HTTP 用例。该结果仅解除离线复验门禁，不能替代真实 SDK/账号验收。

后续负责人：正式接入维护者 / 独立 DGX 验收人。须另行授权测试账号、私聊、飞书测试群后，验证固定 PyMax 版本、唯一飞书消费者、并发撤销/换绑、断线补拉、消息重放、授权失效和未知回执；DGX 做 10 次双向文本、错误账号/群/重复均 0、逐条飞书回执及 Telegram 回归。当前没有该授权环境或独立实机证据。Chatwoot/NextBridge 联调、真实翻译质量和完整媒体也未验证。
