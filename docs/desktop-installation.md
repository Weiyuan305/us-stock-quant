# Northstar for macOS 安装与升级

Northstar 桌面版当前只支持 Apple Silicon（M1 及更新芯片）和 macOS 13 或更新版本。分发包由项目固定提交构建，包含前端、Core 与 Agent，不要求接收者安装 Python、Node.js 或项目源码。

## 安装前核对

将 DMG、同名 `.sha256` 和 manifest 放在同一目录，先核对文件名和 SHA-256：

```bash
cd ~/Downloads
shasum -a 256 Northstar-0.2.0-arm64.dmg
cat Northstar-0.2.0-arm64.dmg.sha256
```

两个摘要必须完全相同，manifest 中的 `artifact`、`version`、`commit`、`target` 与 `sha256` 也必须对应当前文件。摘要不一致时不要打开安装包。

当前私人测试包没有 Apple Developer ID 公证。首次打开时若 macOS 阻止启动，请在 Finder 中按住 Control 点击 `Northstar.app`，选择“打开”，并确认只为这一个应用放行。不要关闭系统 Gatekeeper，也不要对主目录或 Applications 执行批量属性清理命令。

## 安装与首次启动

1. 打开 DMG，将 Northstar 拖入“应用程序”。
2. 在 Finder 的“应用程序”中首次打开 Northstar。
3. 按首次引导填写个人研究参数，阅读并确认数据条款，再填写自己的数据源与模型凭据。
4. Northstar 会真实测试各来源并显示具体能力。未配置或权限不足的来源不会被演示数据替代。
5. 只有历史数据、许可、点时因子与正式回测门槛真实成立时，决策才会提升为可人工执行；否则界面列出缺口。

数据源和模型密钥保存在当前 macOS 用户的钥匙串中。普通配置、任务游标、报告与研究证据留在本机。关闭主窗口只隐藏界面；菜单栏中的 Northstar 继续运行。要停止 Core、Agent 与后台刷新，请在设置或菜单栏选择“完全退出 Northstar”。

## 数据位置

- 数据库、报告、快照、任务状态与备份：`~/Library/Application Support/Northstar/`
- 安全诊断与滚动日志：`~/Library/Logs/Northstar/`
- 密钥：macOS 钥匙串中由 `com.northstar.desktop` 管理的固定项目

升级前程序会创建数据库备份。也可以在“设置 → 备份与诊断”手动创建并校验备份。安全诊断不包含数据库、持仓、报告正文、密钥或模型输入。

## 升级与卸载

升级时先完全退出 Northstar，校验新 DMG 摘要，再用新应用替换“应用程序”中的旧版本。不要删除 Application Support 或钥匙串项目；新版本启动时会先备份，再迁移数据库，失败会恢复原数据库并停止启动。

只删除 `Northstar.app` 不会删除个人研究数据。若要彻底移除，在仍可运行应用时进入“设置 → 删除这台 Mac 上的全部 Northstar 数据”，输入精确确认文本。该操作会停止服务，并只删除 Northstar 的固定数据目录、日志目录和钥匙串项目，无法撤销。

## 更新方式

“设置 → 关于 Northstar → 打开私有版本页”只会打开固定 GitHub Releases 页面。当前版本不会静默检查、下载或安装更新，也不会根据不受信任的远程地址替换应用。
