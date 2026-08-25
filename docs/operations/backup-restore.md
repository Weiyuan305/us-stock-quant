# 备份与恢复演练

Northstar 使用 SQLite 在线 backup API 获取一致数据库视图，再复制白名单 artifact 根。不会直接复制正在写入的 `quant.sqlite3`，不会读取 `.env`，不会跟随 symlink，也拒绝 hardlink、特殊文件、路径穿越、额外成员和 checksum 不一致。

保留策略是日备份 14 份、周备份 8 份、月备份 12 份。删除只发生在 exact `runtime/backups/<64-hex-id>` 且整个 manifest 复验成功之后；数据库审计记录保持追加不可变。

## 创建与校验

```bash
backend/.venv/bin/python -m us_stock_quant.cli --runtime runtime backup create --kind daily
backend/.venv/bin/python -m us_stock_quant.cli --runtime runtime backup list
backend/.venv/bin/python -m us_stock_quant.cli --runtime runtime backup verify BACKUP_ID
```

每次 operations 运行前后都会创建日备份。`verified` 只表示 manifest、每个成员、SQLite integrity、foreign key 和冻结 schema 都通过，不表示供应商数据本身已齐全。

## 恢复演练

目标必须是不存在的新目录，绝不覆盖活动 runtime：

```bash
backend/.venv/bin/python -m us_stock_quant.cli --runtime runtime \
  backup restore BACKUP_ID --target /private/tmp/northstar-restore-drill
```

验收输出必须同时是 `database_integrity=ok`、`foreign_keys=ok`、`schema_revision=20260824_0017`。随后可对新目录执行只读检查：

```bash
sqlite3 /private/tmp/northstar-restore-drill/quant.sqlite3 \
  "PRAGMA integrity_check; PRAGMA foreign_key_check; SELECT version_num FROM alembic_version;"
```

恢复演练不切换活动 runtime。真正切换前先停止两个 launchd job，保留原 runtime 供审计，再把服务 plist 的 `--runtime` 改为已经完整验收的新目录。任何校验失败都不得手工删除 manifest 或跳过检查。
