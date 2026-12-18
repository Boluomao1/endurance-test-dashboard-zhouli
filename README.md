# 耐久测试监控（endurance-test-dashboard）

> **修改记录库说明**：本仓库用于保存历次修改记录，不用于直接部署，不保证是完整可运行版本。修改索引见 [changes/](changes/README.md)。
把《耐久测试大块-测试项汇总.xlsx》的 43 个测试项（原 44 项，加水管到位并入对桩）做成一个按车看进度的监控页。
**所有次数和时长都来自机器人实际日志/任务报告，不按“每天 8 小时、每任务 50 区域”反推。**

## 1. 实测数据从哪来

| 事实 | 来源 | 性质 |
|---|---|---|
| 任务执行时长 | 62004 `/api/task/report` 的 `cleaned_time`（秒） | 实测 |
| 完成任务数 / 上下水次数 | 任务报告逐条累加；上下水取 `change_water_times` | 实测 |
| 实测里程 | 机器人 `StarLoc3D/OdoData_*.log` 位姿位移累加 | 实测 |
| 吸风 / 盘刷 / 滚刷 / 边刷 / 水泵 启停 | `mcmesg_*.log` 中 `VacMotor`、`DiscBr`、`RollBr/RollBrush`、`SideBr`、`SpPump` 的 0→非0 跳变 | 实测 |
| 刷盘升降 / 吸趴升降 | `mcmesg` 的 `PushRodDn_B/S` 0↔50 跳变（B=刷盘，S=吸趴） | 实测 |
| 充放电 | 看板历史库的充电事件；SOC 取充电期间最高电量 | 实测 |
| 对桩 | 62004 消息流 1046/1049 的实际次数 | 实测 |
| 自清洁（自吸泵/电磁阀） | 62004 消息流 1066→1067 的次数与时长 | 实测 |
| 运行天数 | 完成任务的自然日数 | 实测 |
| 负压传感器 | `mcmesg` 吸风开启时的 `VacPa`：均值、最低、最高、采样数 | 实测 |
| 清水/污水液位计 | 62004 液位 0/25/50/75/100 四格，每格上升触发次数 | 实测 |
| 磨损、异响、渗漏、卡滞 | 每天早晚的人工记录 + 水印照片 | 人工 |
| 拍照提醒 | 按实际任务执行时长每满 50h 生成一条，记录提醒时间 | 实测触发 |

日志路径（机器人本机，只读）：

```
/opt/agv/log/agv_shell/mcmesg_*.log        # T2Sweep / T2Chassis 等 IEC 日志
/opt/agv/log/StarLoc3D/OdoData_*.log       # 里程计位姿
http://<ip>:62004/api/task/report          # 任务报告（执行时长/面积/换水/充电）
http://<ip>:62004/api/msgs                 # 事件消息流（对桩/自清洁）
```

机器人日志只保留约 7 天，所以应用内置了**采集服务**：每小时增量读取一次，
把累计值写进自己的 `endurance.db`，这样 100 天的耐久测试不会因为日志轮转丢数据。

## 2. 采集服务

- 与页面在同一个进程内，后台线程每 3600 秒（1 小时）跑一次；启动时立即跑一次（回填）
- 凭据：`/etc/endurance-test/robot.env` 里的 `ROBOT_ROOT_PASSWORD`（640 root:agv）
- 增量游标：`task_ms`、`mc_ts`、`odo_ts`、`msg_ts`，以及执行机构上一状态和上一里程位姿
- 只读：只 SSH 读日志、只 GET 62004，不执行任何写操作
- 状态：`GET /api/collector`，手动触发 `POST /api/collect`

## 3. 快速启动（本机）

```bash
cd endurance-test-dashboard
export ENDURANCE_DATA_DIR=data
export ENDURANCE_COLLECT=0          # 本机没有机器人凭据，关掉采集
python3 app/server.py               # http://127.0.0.1:8770
```

本机只验证页面与人工记录；没有采集数据时页面显示「未采集」，不会用假数据填充。

重新生成测试项目目录（工作簿是唯一事实来源）：

```bash
python3 tools/build_catalog.py ~/Downloads/耐久测试大块-测试项汇总.xlsx
```

## 4. 登录

- 地址：`/login`；未登录访问页面会跳转登录，API 返回 401
- 账号：`ENDURANCE_USER`（默认 `admin`）
- 密码：只存 `ENDURANCE_PASSWORD_HASH`（PBKDF2），不存明文
- 会话：HMAC 签名的 HttpOnly Cookie，12 小时有效；连续失败 6 次锁定 120 秒
- 退出：侧边栏「退出登录」或 `/logout`

账号管理（服务器上执行，**初始密码默认等于用户名**）：

```bash
# 新增账号：xiahongtao 的初始密码就是 xiahongtao
sudo -u agv env ENDURANCE_DATA_DIR=/opt/endurance-test/data \
  /usr/bin/python3 /opt/endurance-test/app/tools/manage_users.py add xiahongtao

# 重置为“密码=用户名”
sudo -u agv env ENDURANCE_DATA_DIR=/opt/endurance-test/data \
  /usr/bin/python3 /opt/endurance-test/app/tools/manage_users.py reset xiahongtao

# 查看账号
sudo -u agv env ENDURANCE_DATA_DIR=/opt/endurance-test/data \
  /usr/bin/python3 /opt/endurance-test/app/tools/manage_users.py list
```

新增/重置后 `password_changed=0`，首次登录会提示建议修改。也可以指定密码：
`add xiahongtao --password Secret123`。

重置密码（服务器上执行，把输出写进 `/etc/endurance-test/app.env` 的 `ENDURANCE_PASSWORD_HASH=`，再重启服务）：

```bash
sudo /usr/bin/python3 -c "import sys;sys.path.insert(0,'/opt/endurance-test/app');from app.auth import hash_password;print(hash_password(input('new password: ')))"
```

9444 前缀入口在 nginx 里带 `X-Forwarded-Prefix /endurance`，登录跳转会保持 `/endurance/` 前缀。

## 5. 页面

| 路径 | 内容 |
|---|---|
| `/` | 车队总览：整体进度、任务执行时长、实测里程、充放电、上下水、对桩 |
| `/vehicle?sn=866` | 43 项分组进度；每个指标标「任务 / 日志 / 里程 / 消息 / 历史 / 待确认」来源 |
| `/records` | 每天早晚的人工记录、照片查看；删除需填写原因，并保留删除审计 |
| `/manage` | 登记车辆（车号、车型、设备 IP、开始日期） |
| `/catalog` | 43 个测试项的目标、监测口径、测试条件 |

照片在浏览器端加「车号 · 测试项 · 时间」水印后上传。

删除人工记录不再直接生效：弹窗必须填写删除原因，原因、操作人、删除时间会写入
`record_deletions` 审计表；记录页底部「删除记录（含原因）」可查看。

需要人工拍照的项目按**实际任务执行时长**每 50 小时提醒一次（50h、100h、150h…），
提醒会记录生成时间和确认时间；在车辆详情页看到提醒后，拍完点「标记已拍」即可。

## 6. 接口

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/api/summary` | 总览 |
| GET | `/api/vehicles/{sn}` | 单台车详情（含采集状态） |
| GET | `/api/collector` | 采集器状态 |
| POST | `/api/collect` | 立即触发一轮采集（202） |
| POST/GET | `/api/vehicles` | 登记 / 列表 |
| POST/GET | `/api/records` | 人工记录 |
| GET | `/api/export.csv?sn=` | 导出 CSV |
| GET | `/health` | 健康检查 |

## 7. 每日清洁（吸水胶条 CL-08）

- 只针对 `CL-08 吸水胶条`：每台车每天一条记录，当天可修改，跨天不能补录。
- 照片必填、执行人必填、备注选填；照片在浏览器端加「车号 · 每日清洁 · 时间」水印后上传。
- 每台车可单独启用/关闭（在「每日清洁」页操作，默认启用）。
- 每天 17:00（北京时间）后仍有启用车辆未上传当日照片时，所有页面顶部显示黄色提醒条（样式同初始密码提示，并覆盖它）。
- 独立 `daily_clean` 表与 `daily_clean_settings` 表；不计入 43 项耐久进度；`/records` 人工记录不变。
- 接口：`GET/POST /api/daily-clean`、`GET /api/daily-clean/status`、`GET /api/daily-clean/history`、`POST /api/daily-clean/settings`。

## 8. 工单管理（软件问题上报，研发平台）

- 车辆详情页顶部「上报软件问题」：来源固定「测试反馈」，绑定版本测试默认当前生效的正式版本，当前版本自动带入所选版本号；填表人姓名会以「耐久测试-<姓名>」写入来源报告人；创建成功显示工单号。
- 机器人编号（平台 `vehicle_id`）通过车辆 IP 调 62004 `/api/vehicle/info` 获取并缓存；取不到时提示机器人离线，可手动填写完整 `vehicle_id`。
- 独立「工单管理」页：按车辆筛选本看板创建过的工单，查看详情与时间线；工单还没有接收人时可派单给任意统一账号（全部人员，可搜索）。
- 令牌只放环境变量，不写进仓库：
  - `PLATFORM_BASE` 默认 `https://platform.winnerobot.com:9441`
  - `PLATFORM_TOKEN` 个人访问令牌（Bearer）
- 接口：`GET /api/work-orders`、`GET /api/work-orders/options?sn=`、`POST /api/work-orders`、`GET /api/work-orders/{id}`、`POST /api/work-orders/{id}/dispatch`、`GET /api/work-orders/assignees`。

## 9. 部署（阿里云）

```bash
tar czf - --exclude data --exclude __pycache__ --exclude .git . \
  | ssh fqc-via 'sudo tar xzf - -C /opt/endurance-test/app && sudo chown -R agv:agv /opt/endurance-test'
```

- systemd：`/etc/systemd/system/endurance-test.service`（用户 `agv`）
- 配置：`/etc/endurance-test/app.env`、`/etc/endurance-test/robot.env`
- nginx：9445 直连；9444 下 `/endurance/` 反代
- 数据：`/opt/endurance-test/data/endurance.db`（车辆、人工记录、task_runs、telemetry）

## 10. 测试

```bash
python3 -m unittest discover -s tests -q
```

覆盖：目录 43 项、日志聚合、任务去重、进度取最慢指标、待确认口径排除、
人工记录、HTTP API、每日清洁、工单管理（平台用本地假服务模拟）。

## 11. 已知边界

- 自清洁（自吸泵/电磁阀）按 62004 消息流 1066→1067 统计，仅在自清洁流程中计数。
- 液位计按 5 分钟采样，统计每个格子的上升触发次数；液位下降只更新基准，不计触发。
- 把手拉杆/按钮无传感器，只能人工记录；外观类项目同理。
- 不同车型字段不同：目前 T2 的 `T2Sweep` 已适配；T3P/T5 需要现场取一份日志再补字段。
- 机器人日志只保留约 7 天；采集服务停超过 7 天会丢那段时间的数据。
- 登录鉴权已启用（多账号 + 12 小时会话）；9444 前缀入口同样需要登录。
