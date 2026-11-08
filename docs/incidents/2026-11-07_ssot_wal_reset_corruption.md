# 2026-11-07 SSOT 坏页：SQLite WAL 重置竞态

熊先生 11-08「先查根因」→「按方案修」。

## 现象

11-07 20:47Z 系统健康页：P0 供给编译拒绝 `DatabaseError: database disk image is malformed` ×128，看板渲染同错。
逐表 `PRAGMA quick_check("<表>")`：165 张表里 6 张坏，全是 `native_ensemble_oos` 一次持久化写的表：

- `calibration_native_ensemble_activation`
- `calibration_cross_native_ensemble_artifact`
- `calibration_cross_native_ensemble_selection_evidence`
- `calibration_cross_native_ensemble_oos_prediction`
- `calibration_cross_native_ensemble_oos_evaluation`
- `calibration_seat_weight_rule_journal`

## 根因

python.org 3.13.3 框架版 Python 把 SQLite **3.49.1** 静态链进 `lib-dynload/_sqlite3`，项目 `.venv` 与全部作业都用它。3.51.3 之前的版本有 WAL 重置 bug（[wal.html#walresetbug](https://sqlite.org/wal.html)）：多个连接同时 checkpoint、同时另一连接的提交重置 WAL 时，某次 checkpoint 可能漏掉一个事务的部分页，库文件损坏，无需断电或崩溃。

## 证据链（取证日志 `data/runtime/ssot_wal_forensics.jsonl`，原始页直读）

1. 14:33–16:16Z，`refit_center_width.py --commit`（pid 71801）占读槽 0、标记停在第 0 帧，其间 checkpoint 全部 0 帧回填，WAL 412 MB → 883 MB。
2. 15:29–15:31Z，维护进程向上述 6 张表写入最后一批行。15:34Z 起 WAL 过 512 MiB，所有写者被护栏拒写，库此时完好。
3. 16:18–16:20Z，钉子松开，21.4 万帧全部回填后 WAL 重置（16:20Z 新一代只有 381 帧）。当时 checkpoint 的有三方：常驻进程 TRUNCATE、每个受保护连接的 `wal_autocheckpoint=1000`、取证探针每分钟一次 PASSIVE，正是触发条件。
4. 坏页形态就是"漏掉事务的一部分"：15:29–15:31Z 的行完整躺在文件末尾的页上（例如 `calibration_seat_weight_rule_journal` rowid 2,571,790–2,572,024）。但第 1 页记录的库大小停在 25,929,215，WAL 与 shm 记的是 25,930,342（与文件一致），少了 1,127 页。checkpoint 拷了数据页，漏了第 1 页（以及 ptrmap、空闲链）的最新版本，WAL 重置后这些版本永久丢失。此后写者按旧大小和旧空闲链分配页，一页两用（例：第 25,929,194 页既是日志表子页又存着另一索引内容），坏的范围扩大。

已排除：

- 冷搬 `incremental_vacuum`：最后一次在 12:12Z。
- 磁盘满：当时余约 25 GB。
- 硬件：坏页格式完好，不是乱码。
- shm 分裂：所有持有者 inode 相同。
- 危险编译选项或 pragma：没有。

10-27 那次坏页可能同源，取证不足未确认。

## 修复（11-08）

1. **SQLite 3.54.1**：`scripts/sqlite_override/install.sh` 用 CPython 3.13.3 自带的 `Modules/_sqlite` 源码加官方 amalgamation，按 python.org 安装器原有选项（FTS3/4/5、RTREE、math、serialize）重编 `_sqlite3`，跑 CPython `test_sqlite3`（487 项全过）后装进 `.venv/lib/sqlite_override`，由 `.pth` 放在 lib-dynload 前面。框架安装本身不动；重建 `.venv` 后须重跑此脚本。
2. **版本护栏**：`resource_bounds.assert_sqlite_library_safe`（< 3.51.3 即 `target_sqlite_library_unsafe`）。在 `assert_connection_target_capacity` 里检查，常驻进程启动时也检查，旧库进程打不开 SSOT。
3. **取证探针不再 checkpoint**：帧数改从 `-shm` 读。其余 checkpoint 方保留：修复后的 SQLite 并发 checkpoint 安全；若只留常驻一家，WAL 会在常驻空闲 TRUNCATE 之间涨过 512 MiB 护栏。
4. **长读者限时**：`refit_center_width.py` 装 `install_wal_yield`，WAL 过 384 MiB 读者线即中断，正在拟合的阶段回滚到保存点，报 `DEFERRED` 保留上一版，次日再拟。
5. **整库重建**：见下节。

## 重建

（重建完成后补记：源指纹、6 张表保留与丢弃的行、校验结果、停机时长。）
