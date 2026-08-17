# ADR-01 · Doris 与数据面部署形态

日期：2026-08-17 · 状态：**已定案（用户拍板）** · 上游：`docs/phase3/plan.md` P3-D1 / `docs/phase2/decisions/topology.md`（T-BIZ4）

## 决策

**三期数据面（Doris + Kafka + Flink + MinIO + 数据管道）以本机 Docker Compose 部署，全栈本地验证；云服务器不承载数据面；现网交易面（VPS 单体）不动。**

用户原话定案（2026-08-17）：「云服务器无法支持，本地 docker 验证」「本地可以直接验证项目，直接部署项目测试，本地 64G 内存」。

## 背景

- T-BIZ4（2026-08-12）定案交易面长期 VPS 单体、不上 K8s；其重估触发条件会被数据面资源诉求命中——本 ADR 即该重估的结论：**T-BIZ4 对交易面继续有效，数据面另立形态，两面分离**。
- 云侧（现 VPS）资源无法支持 Doris FE+BE + 既有全家桶。
- 本机 64GB 内存，足以承载完整 compose 栈（现有 20+ 服务 + Doris 单节点 FE/BE 预估 +4~6GB）。

## 形态

| 面 | 部署 | 说明 |
|---|---|---|
| 交易面（现网） | VPS `/opt/map` compose 单体 | 原状不动，T-BIZ4 有效 |
| 数据面 + 全栈验证 | **本机 Docker Compose**（仓库 `docker-compose.yml` 扩展） | Doris FE+BE 单节点；复用既有 kafka/flink/minio/pg；三期全部集成验证在此进行 |

**本机实况（2026-08-17 实测，验证期发现）**：这台机器同时承载着另一套完整项目栈——
IoT/EasyAIoT（`iot-*` 12 个）、流媒体（srs/zlmediakit/fuxa/nodered）、以及一批与 MAP
同名同端口的中间件（`kafka-server`/`nacos-server`/`minio-server`/`postgres-server`/
`redis-server`），共约 30 个容器，占住了 9000/9092/5432/6379/8848/80/8080 等全部默认端口。

- **处置（用户授权 2026-08-17）**：非 MAP 容器已全部 `docker stop`（未删除，可恢复）；
  恢复清单见会话 scratchpad 的 `stopped-containers.txt`，`docker start <名字...>` 即可回滚。
- **MAP compose 端口已重映射**（因冲突期定下，端口释放后不回改以免 churn）：
  postgres `5433`、redis `6380`、minio `29000/29001`、nacos `18848/19848`；
  Doris 端口以 3A2 最终 compose 为准，落定后回填本文件。
- **教训**：本机不是干净宿主，任何「起不来」先查是不是撞了别的项目的容器/端口，
  再怀疑配置。

约束与已知坑（来自本机运维史）：
- 端口避开 80/8080（wslrelay 遮 80 的旧坑）；Doris 用默认 8030(FE http)/9030(FE query)/8040(BE)，冲突时在 compose 显式改映射并记录于本文件。
- kubectl context 抢占坑与本方案无关（纯 compose，不碰 K8s）。
- Doris BE 需要 `vm.max_map_count` 类内核参数时，按 Docker Desktop/WSL2 实际情况在 compose 或 wsl.conf 处理并回写本文件。

## 后果与边界

- **分析可用性绑定本机开机状态**——三期验收口径按此理解（「事件进 Doris ≤5min」等 SLA 在本机栈内度量）。
- **prod 数据面（消费 VPS 现网真实事件）本 ADR 显式后置**：现网事件如何上行到数据面（frps 隧道 / 迁移交易面 / 云侧扩容）是独立决策，留待真实商家流量产生分析需求时重开。在此之前，prod 侧真实数据的分析空窗是**已知且接受的**。
- 3H 的 HA/备份/压测按单机形态取可达上限，如实记录残余风险。

## 重估触发条件

真实商家流量需要 7×24 分析服务；本机内存水位持续 >80%；数据面需要被交易面在线依赖（如实验分流查 Doris）——任一命中，重开云侧/独立主机评估。
