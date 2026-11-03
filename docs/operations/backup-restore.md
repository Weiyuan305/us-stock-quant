# 备份与恢复演练

Northstar 使用 SQLite 在线 backup API 获取一致数据库视图，再复制白名单 artifact 根。不会直接复制正在写入的 `quant.sqlite3`，不会读取 `.env`，不会跟随 symlink，也拒绝 hardlink、特殊文件、路径穿越、额外成员和 checksum 不一致。

数据库上限为 32 GiB，单个普通成员上限仍为 2 GiB，整份上限 64 GiB。复制前先检查成员安全性、总容量及磁盘余量（至少保留 512 MiB 或预计大小的 5%，取较大者），空间不够时不开始复制。Finder 的常规 `.DS_Store` 和 `quant-research/.research-context-staging` 不属于已发布研究证据，校验文件类型后排除；不会删除它们，也不会放宽对其他隐藏文件或链接的拒绝。

保留策略是日备份 14 份、周备份 8 份、月备份 12 份。删除只发生在 exact `runtime/backups/<64-hex-id>` 且整个 manifest 复验成功之后；数据库审计记录保持追加不可变。

## 创建与校验

```bash
backend/.venv/bin/python -m us_stock_quant.cli --runtime runtime backup create --kind daily
backend/.venv/bin/python -m us_stock_quant.cli --runtime runtime backup list
backend/.venv/bin/python -m us_stock_quant.cli --runtime runtime backup verify BACKUP_ID
```

每次 operations 运行前后都会创建日备份。创建后的 `verified` 表示 manifest、每个成员和哈希通过，不表示供应商数据已齐全；SQLite integrity、foreign key 和目标 schema 检查在恢复演练中另行执行，不能只凭哈希状态冒充恢复验收。

同一批 catch-up 如果遇到共享的备份故障，会停止继续逐日尝试，一批最多汇总一次通知。通知状态写入本机 `runtime/operations-notifications`，同一失败连续 24 小时最多提醒一次；恢复成功后出现新故障可以再次提醒。成功通知按目标交易日去重。锁和原子写入覆盖新进程/重启重试，通知存储不可用时不会回退成反复弹窗。

## 本机暂停状态（2026-10-20）

用户明确选择保持 `com.northstar.operations` 暂停：该 launchd job 已 bootout 并 disable，重启或重新登录也不会自行恢复。`com.northstar.api` 保持运行，网页不受影响。没有关闭 macOS 的全局通知权限或删除旧备份。后续恢复必须先处理完整备份的磁盘容量，再由用户明确要求恢复定时任务；不要自动 enable/bootstrap。

随后经用户明确确认，一次性清理了 13 份更早的已注册备份，约 13.6 GB；保留 10 月 20 日的新备份及 9 月 4 日最近一份旧备份。删除前复验保留的旧备份及各清理目标的完整成员哈希，保留数据库审计记录、迁移前安全副本和所有业务原件。这是一次性清理，不改变上述日/周/月保留策略，也没有恢复定时任务。

本机故障实证：数据库 17,924,866,048 字节已超过原 16 GiB 上限；来源扫描另发现常规 `.DS_Store` 和程序自身的研究暂存目录。旧任务每 900 秒重试，同一交易日记录已有 47 次，其他积压日期更高，旧通知没有跨进程去重。此次没有修改历史失败记录来伪装恢复。

本轮在原 runtime 生成一份新的真实日备份：`c437b4f1d93fdce4ff5ba6013f12640901074af71f710c89c3e7eb88a3c9387a`，5,913 个成员、23,785,123,917 字节；创建时哈希检查及独立重读复验通过。API `/health`、设置页和 `/operations/status` 均返回 200，备份状态为 `healthy`。该状态不证明未完成的数据库深度校验：大库完整 `integrity_check` 因耗时主动停止，随后不可变只读 `quick_check` 达到 45 秒预算，也明确记为未完成；没有将它们记为通过，也没有进行整库真实恢复演练。检查过程产生的空 WAL/临时 SHM 已清理，未删除备份成员或既有业务数据。

相关回归 69 项通过（5 条现有弃用警告），Ruff 和 `git diff --check` 通过。另以三个真实新 Python 进程共享通知状态，只有一次投递尝试；投递边界被替换为终端记录，没有向用户额外弹出测试通知。常驻网页进程未重启，定时任务停用；修复代码将在今后明确恢复任务时由新进程载入。本轮未打 macOS 包、未推送代码。

## 恢复演练

目标必须是不存在的新目录，绝不覆盖活动 runtime：

```bash
backend/.venv/bin/python -m us_stock_quant.cli --runtime runtime \
  backup restore BACKUP_ID --target /private/tmp/northstar-restore-drill
```

验收输出必须同时是 `database_integrity=ok`、`foreign_keys=ok`，且 `schema_revision` 与当前代码的 `CURRENT_SCHEMA_REVISION` 一致（本次提交为 `20260905_0031`）。随后可对新目录执行只读检查：

```bash
sqlite3 /private/tmp/northstar-restore-drill/quant.sqlite3 \
  "PRAGMA integrity_check; PRAGMA foreign_key_check; SELECT version_num FROM alembic_version;"
```

恢复演练不切换活动 runtime。真正切换前先停止两个 launchd job，保留原 runtime 供审计，再把服务 plist 的 `--runtime` 改为已经完整验收的新目录。任何校验失败都不得手工删除 manifest 或跳过检查。
