# Windows 本地 stdio MCP

MCP 和 CLI 共用查询代码。MCP 是由客户端启动的普通子进程，不是 Windows
系统服务，也不监听网络端口。本版本内存密钥入口仅支持 Windows 微信 4.x。

## 安装和启动

在项目虚拟环境中安装可选依赖：

```powershell
.\.venv\Scripts\python.exe -m pip install -e '.[mcp]'
```

客户端应直接启动 Python，避免经过额外 shell 层：

```powershell
C:\work\research\wechat-cli\.venv\Scripts\python.exe -m wechat_cli.mcp_server
```

这是协议入口，不是交互式终端，不要向它输入普通文字。可以用
`wechat-mcp --help` 查看启动参数。

## Codex 配置示例

以下配置仅供复制；本次实现未修改用户的 Codex 配置。

```toml
[mcp_servers.wechat]
command = 'C:\work\research\wechat-cli\.venv\Scripts\python.exe'
args = ['-m', 'wechat_cli.mcp_server']
startup_timeout_sec = 60
tool_timeout_sec = 120
```

需要微信已登录，且 MCP 进程具有读取微信进程内存和数据库的权限。
不会自动提权。检测到多个账号时拒绝自动选择；在 args 中追加
`'--db-dir', '实际账号的 db_storage 完整路径'`。
目录参数只指定账号，不指定或保存密钥。无需执行 CLI 的 `init`。

## 生命周期和数据边界

- 启动时扫描一次微信进程，在内存中保存数据库密钥。MCP 不读取 CLI 的配置
  或密钥文件，不创建 `all_keys.json`，也不写明文数据库缓存。
- 连续请求共用当前密钥。遇到密钥缺失或可能失效的错误，当前调用最多重新
  提取一次再重试；损坏/不兼容数据库仍会报错，不能保证重取总能解决。
- 联系人缓存和增量游标属于当前进程。同账号刷新密钥时保留增量游标，进程退出后重置。
- stdin EOF 会关闭协议会话并释放上下文，正常空闲断开已通过子进程测试。
  正在执行的同步查询可能需要先结束；单连接 SQL 执行设有 10 秒进度中断阈值，
  这不是整个跨库请求的统一耗时上限。未保证强杀或系统崩溃时的清理回调。
- 退出时删除 Python 引用，不声称能安全擦除不可变字符串、分页文件或崩溃转储。
- stdout 仅承载 MCP 协议；扫描日志、SDK 日志及原始异常不转发。工具结果仍会
  包含用户请求的真实聊天内容，交给客户端后会进入其上下文，不等于自动脱敏。
- 查询使用只读 SQLCipher 和内存临时存储。WAL 的 SHM 协调元数据可能被访问或更新。
- CLI 的 `init` 和文件导出方式保持原样；MCP 不提供初始化、任意 SQL、文件输出路径
  或媒体路径解析参数。MCP 导出仅返回文本，不写文件。

## 工具

`wechat_sessions`、`wechat_unread`、`wechat_contacts`、`wechat_members`、
`wechat_history`、`wechat_search`、`wechat_stats`、`wechat_favorites`、
`wechat_new_messages`、`wechat_export`。

工具参数沿用共享命令参数名：例如历史使用 `chat_name`，群成员使用 `group_name`，
搜索使用 `keyword` 和数组 `chat`。普通查询固定 JSON；导出 `fmt` 可为 markdown/txt。
传入 limit 必须为 1–500，offset 为 0–10000，多聊天搜索最多 20 个对象。
这只限制返回/分页参数，不保证全局搜索底层工作量很小。

### 增量消息的计数

`wechat_new_messages` 返回每个更新会话的 `last_message`（最新消息预览）和
`new_message_count`（自上次成功检查以来的本地新增消息记录数）。未读数与新增数
相互独立，读过的消息也计入；发送、接收及系统消息记录都计入。

顶层 `new_count` 保留原义，表示更新会话数；`total_new_message_count` 为这些会话
新增记录数之和。例如一个群新增 3 条，返回 `new_count: 1`、总条数 3 和该群的
`new_message_count: 3`，预览只展示最后一条。

首次调用建立基线并返回当前未读预览，新增条数为 null；找不到匹配的标准消息表
时，该会话的条数也为 null，含未知会话时总条数为 null，不用未读数代替。
无更新时总条数为 0。旧版 CLI 状态文件首次使用新逻辑时重新建立基线。

实现按分库、消息表记录 `local_id` 上界，并在只读事务内统计新记录，因此能识别
同一秒内的多条消息。新分库会触发需要时的密钥重取。同账号重取不丢弃基线。
失败不会推进状态。若检测到 ID 上界回退，会报错要求重新建立基线。

这是本地数据库记录增量，不是服务器实时投递保证：依赖消息 ID 单调增长，
历史导入/分库迁移可能影响条数；多个数据库和会话预览不构成同一个原子快照。
为计数，每次需读取各消息表的游标并计算增量，开销高于仅查询会话预览。

## 验证

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
```

合成测试覆盖重复查询只扫描一次、内存增量状态、密钥重取、账号缓存隔离、
参数边界、无密钥日志/文件，以及真实子进程的握手、工具列表、连续调用和 EOF 退出。

2026-12-02 本机微信实际 stdio 验证：全部 10 个工具成功，启动约 2.9 秒，后续
样本调用约 4–98 毫秒，EOF 正常退出，没有生成默认密钥文件。仅为样本验证，
未做长期并发、异常崩溃及 OS 冷缓存性能测试。

协议实现使用官方 Python SDK 受维护的 v1 分支，固定 `mcp==1.30.0`：
https://github.com/modelcontextprotocol/python-sdk/tree/v1.x
