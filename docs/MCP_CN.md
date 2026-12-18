# Windows 本地 stdio MCP

MCP 和 CLI 共用查询代码。MCP 是由客户端启动的普通子进程，不是 Windows
系统服务，也不监听网络端口。本版本内存密钥入口仅支持 Windows 的微信 4.x
数据库结构；密钥提取是否可用还取决于微信客户端版本和登录状态。

## 推荐：独立安装并自动注册 Codex

支持 Windows x64 / Python 3.12。首次在 PowerShell 运行下载的 `install.ps1`：

```powershell
.\install.ps1
```

脚本仅从 `gdolobg/wechat-cli` 的正式 GitHub Release 下载程序，验证 SHA256 后，
将自带的完整依赖离线安装到 `%LOCALAPPDATA%\wechat-cli`，自动注册当前用户 Codex，
并将管理命令加入用户 PATH。脚本不自动提权，不自动安装系统 Python。
在新终端中使用：

```powershell
wechat-cli doctor
wechat-cli update --check
wechat-cli update
```

Release 提供 Windows ZIP、`install.ps1`、`INSTALL.md`、`AGENT-INSTALL-PROMPT.txt`
和 `SHA256SUMS.txt`。按 [安装说明](../INSTALL.md) 核验附件，或将同一 Release
附件中的安装提示词交给 Codex。两份文档会在构建时写入对应 Release 版本，
并与 ZIP、安装脚本一起纳入 SHA256 清单。源码用户也可先构建，再从本地包安装：

```powershell
.\.venv\Scripts\python.exe scripts/build_release.py
.\scripts\install.ps1 -Archive .\dist\release\wechat-cli-0.3.2-windows-x64-py312.zip
```

缺少正式 Release 时，更新命令明确提示并保留当前安装。仓库旧 npm/PyPI 包
不包含本次独立分发流程，不能用它们替代此安装包。

### 安装与更新行为

- 程序按版本和制品哈希隔离保存于 `versions`。新版本通过依赖检查、SQLCipher
  验证以及合成数据的真实 stdio 握手后，才原子切换 `current.json`。
- Codex 直接启动该版本的 Python，使用 `-I` 隔离用户工作目录；不经过管理命令
  的启动脚本。更新不会终止已连接的 MCP；重新连接后使用新版本。
- 每次仅运行一个安装任务。安装失败保留旧指针，未完成的旧尝试保存在
  `incomplete` 中，不递归删除正在使用的环境。不自动清理旧版本。
- 安装与配置注册是独立事务。注册失败会明确报告部分成功，原配置保留；解决
  同名配置冲突后重试同一安装命令即可，不需要卸载或重新下载。
- 注册尊重 `CODEX_HOME`，否则使用 `~/.codex/config.toml`。仅管理本安装目录
  下的 `mcp_servers.wechat`；其他同名注册拒绝覆盖。保留其他 MCP、注释、env
  和自定义超时，写前备份并检测已发生的并发修改。
- 不要在安装时同时用外部编辑器保存 Codex 配置：摘要检查与替换不是全系统
  文件比较交换，无法排除最后检查之后的外部竞争窗口。备份保存在配置目录。
- `doctor` 只读检查版本、路径和注册元数据，不提取微信密钥，也不读取聊天。
- 分发包及依赖校验保证收到的文件与发布清单一致，信任边界仍包括该 GitHub
  仓库和发布账号；不是抵御发布账号失陷的独立签名系统。

多账号绑定及高级参数：

```powershell
.\install.ps1 -Archive .\release.zip -DbDir 'D:\微信数据\xwechat_files\账号\db_storage'
wechat-cli install --archive .\release.zip --db-dir 'D:\微信数据\xwechat_files\账号\db_storage'
```

明确传入新目录会替换旧绑定；未传入时保留现有绑定。安装脚本另支持
`-InstallDir`、`-ConfigPath` 和 `-NoPath`；管理命令对应 `--install-dir`、
`--config-path`、`--no-path`，以及 `--no-codex` 跳过注册。

### 保留：源码开发方式

```powershell
.\.venv\Scripts\python.exe -m pip install -e '.[mcp]'
.\.venv\Scripts\wechat-mcp.exe --help
```

源码手动配置示例：

```toml
[mcp_servers.wechat]
command = 'C:\work\research\wechat-cli\.venv\Scripts\python.exe'
args = ['-I', '-m', 'wechat_cli.mcp_server']
startup_timeout_sec = 60
tool_timeout_sec = 120
```

微信需要已登录，进程需要读取微信内存和数据库的权限。无需执行 CLI 的 `init`。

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

## 2026-12-18 本机安装验收

0.3.0 已使用本地构建的离线包安装到当前用户目录并注册 Codex，其他 Codex
设置经前后对比保持一致。安装包自检的合成 stdio 握手和 10 工具白名单通过；
35 项自动测试通过。更新检查确认本仓库尚无可用的正式 Release，未修改安装。

0.3.0 当时未通过微信 4.2.1.56 实际查询：可读取进程内存，但旧版明文
十六进制密钥模式未找到候选。后续确认本机 WCDB Config.Cipher 保存的是
编码后的配置，需要定位配置对象、解码候选，再以数据库首页 HMAC 验证。

0.3.1 已加入该只读回退路径，保留旧扫描方式。分块读取具有地址、长度和
候选数量边界，45 秒为协作式扫描预算；目录收集、区域枚举和单次系统调用
不受硬超时中断。该布局已验证于本机 4.2.1.56，未来客户端布局变化仍需适配。

0.3.1 本机安装及 Codex 注册已更新，保留 0.3.0 供回退。45 项自动测试、
独立审查及隔离 QA 通过。安装后的程序对 34 个数据库（34 个 salt）均取得
通过首页 HMAC 校验的密钥；真实 MCP 的全部 10 个工具成功，启动约 7 秒，
样本调用约 3–65 毫秒，EOF 正常退出，未生成默认密钥文件。密钥仅驻内存，
验收输出不包含密钥或聊天内容。尚未提交、推送或发布远程 Release。
