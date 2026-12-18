# WeChat CLI：Windows 安装与更新

正式附件来自 [gdolobg/wechat-cli Releases](https://github.com/gdolobg/wechat-cli/releases/latest)。
支持 Windows x64 和 **Python 3.12 x64**。请先从 [python.org](https://www.python.org/downloads/windows/)
安装 Python；安装器不会自动安装 Python、提权或关闭 Codex/微信。

## 交给 Codex 安装

下载同一 Release 的 `AGENT-INSTALL-PROMPT.txt`，将内容交给 Codex 执行。
它会下载并核验安装材料，安装到当前用户目录并注册 `wechat` MCP。
安装后的诊断不读取微信聊天；真实微信查询需另行授权。

## 手动安装

从同一个 Release 下载以下五个附件，放进同一个空目录：

- `wechat-cli-<版本>-windows-x64-py312.zip`：程序和锁定版本的依赖 wheels。
- `install.ps1`：当前用户安装脚本。
- `INSTALL.md`：本说明。
- `AGENT-INSTALL-PROMPT.txt`：Codex 安装提示词。
- `SHA256SUMS.txt`：其余四个附件的 SHA256 清单。

ZIP 包含程序及依赖，**不包含 Python 解释器**，也无需解压。先核验全部附件，
再执行脚本。以下命令在附件目录的 PowerShell 中运行；任一检查失败就停止：

```powershell
$ErrorActionPreference = 'Stop'
$archives = @(Get-ChildItem -LiteralPath . -Filter 'wechat-cli-*-windows-x64-py312.zip' -File)
if ($archives.Count -ne 1) { throw 'Expected exactly one release ZIP in this directory' }
$archivePath = $archives[0].FullName
$expectedNames = @($archives[0].Name, 'install.ps1', 'INSTALL.md', 'AGENT-INSTALL-PROMPT.txt')
$seen = @{}
foreach ($line in Get-Content -LiteralPath .\SHA256SUMS.txt) {
    if ($line -notmatch '^([0-9a-fA-F]{64})  ([A-Za-z0-9_.+-]+)$') { throw 'Invalid checksum list' }
    $expected = $Matches[1]
    $name = $Matches[2]
    if ($name -notin $expectedNames -or $seen.ContainsKey($name)) { throw 'Unexpected or duplicate asset' }
    $seen[$name] = $true
    $stream = [IO.File]::OpenRead((Join-Path $PWD $name))
    $sha256 = [Security.Cryptography.SHA256]::Create()
    try { $actual = [BitConverter]::ToString($sha256.ComputeHash($stream)).Replace('-', '') }
    finally { $stream.Dispose(); $sha256.Dispose() }
    if ($actual -ne $expected) {
        throw "Checksum mismatch: $name"
    }
}
if ($seen.Count -ne 4) { throw 'Incomplete checksum list' }
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Archive $archivePath
if ($LASTEXITCODE -ne 0) { throw 'Installation failed' }
```

`Bypass` 仅作用于这一次 PowerShell 子进程，不修改系统执行策略。
哈希检查用于发现损坏或附件不一致，不替代对发布账号及下载来源的信任。

## 安装结果与验证

默认位置是 `%LOCALAPPDATA%\wechat-cli`。安装器创建独立版本虚拟环境，
检查依赖、SQLCipher 和使用合成空数据的 stdio MCP 握手，通过后切换当前版本。
它会将 `bin` 加入用户 PATH，并在 `$CODEX_HOME\config.toml`（未设置时为
`%USERPROFILE%\.codex\config.toml`）注册 `[mcp_servers.wechat]`，保留其他设置。
配置发生修改时生成备份；已有不属于本安装器的同名注册发生冲突时停止。

在新终端运行，或直接调用完整路径：

```powershell
& "$env:LOCALAPPDATA\wechat-cli\bin\wechat-cli.cmd" version
& "$env:LOCALAPPDATA\wechat-cli\bin\wechat-cli.cmd" doctor --json
```

确认 `installed`、`codex_registered`、`mcp_runtime_exists`、
`registration_matches_current` 均为 `true`，且版本与下载的 Release 一致。
这些检查只核验安装与注册，不证明本机微信查询可用。
重新连接微信 MCP，或在方便时重启 Codex，让它启动新版本；不要强制结束现有进程。

## 更新

```powershell
wechat-cli update --check
wechat-cli update
wechat-cli doctor --json
```

检查命令只报告版本，更新命令从本仓库最新正式 Release 获取并校验 ZIP，
通过安装自检后更新注册，保留旧版本。已有 MCP 进程继续使用启动时的版本，
需要重新连接。没有正式 Release、网络失败或验证失败时应停止并查看诊断结果。

## 可选目录与恢复

只有需要指定微信账号目录时才使用 `-DbDir`，不要提供密钥：

```powershell
.\install.ps1 -Archive .\release.zip -DbDir 'D:\微信数据\xwechat_files\账号\db_storage'
```

脚本也支持 `-InstallDir`、`-ConfigPath` 和 `-NoPath`；后续 `doctor`/`update`
应使用匹配的 `--install-dir`、`--config-path`。不要覆盖其他客户端的配置文件。
出现故障时先保存错误和 `doctor --json` 的脱敏结果；不要删除旧版本、手改
`current.json`、清理微信文件或反复重试。安装器禁止降级，保留旧版本不代表
支持一条命令回退；如需恢复，先根据实际故障制定并另行确认恢复步骤。
本提示词不自动执行回退。

## 微信使用边界

MCP 是由 Codex 启动的普通 stdio 子进程，不是 Windows 服务，不开放网络端口。
提供 10 个只读查询工具，密钥在该进程内存中使用，不生成默认密钥文件。
安装、`doctor` 和 `update --check` 不扫描微信；启动真实 MCP 会话会提取本机
已登录微信的数据库密钥。真实查询返回的聊天内容会进入客户端上下文。

Windows 微信 **4.2.1.56** 已在开发机验证，其他版本及未来布局不保证兼容。
不要运行 `wechat-cli init` 来验证安装，因为 CLI 初始化会保存密钥。
不需要全库解密到磁盘，也不要把数据库、进程内存、密钥或聊天内容上传。
更多工具说明见 [MCP 文档](https://github.com/gdolobg/wechat-cli/blob/main/docs/MCP_CN.md)。
