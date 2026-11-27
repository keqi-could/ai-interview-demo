# P3 云部署清单（公网 IP 直访，无域名）

目标：把 P2 demo 部署到腾讯云/阿里云免费试用的云服务器上，公网可访问，WebSocket 实时转写可用，全异常兜底不卡死。

## 0. 服务器要求

- 配置：2 核 2G 起即可（demo 级负载）；系统 Ubuntu 22.04 / Debian 12
- 免费试用入口：腾讯云「轻量应用服务器免费试用」或阿里云「ECS 免费试用」（新用户 1~3 个月）
- 用途就一个：跑 `uvicorn`（单进程足够；模型算力都在云端 API，服务器只做调度和文件中转）

## 1. 防火墙 / 安全组（最容易卡住新人的一步）

| 端口 | 用途 | 是否必须 |
|---|---|---|
| 22 | SSH 上传与运维 | 必须 |
| 8302 | uvicorn 直连（演示用） | 二选一 |
| 80 | Nginx 反代（推荐对外入口） | 二选一 |

- 腾讯云轻量：控制台 → 防火墙 → 添加规则（TCP 8302 / 80）
- 阿里云 ECS：控制台 → 安全组 → 配置规则 → 入方向添加

## 2. 方案 A：Docker Compose（推荐）

```bash
# 本地上传整个 p2-realtime-agent 目录（scp / 宝塔 / git 均可）
scp -r p2-realtime-agent user@<公网IP>:/opt/

# 服务器上
cd /opt/p2-realtime-agent
# 服务器没装 docker 的话：curl -fsSL https://get.docker.com | bash
echo "LLM_API_KEY=sk-你的Key" > .env          # 或 DASHSCOPE_API_KEY
docker compose up -d --build
docker compose logs -f interview              # 看到 "Uvicorn running" 即成功
```

访问：`http://<公网IP>/`（走 Nginx 80）或 `http://<公网IP>:8302/`

> 注意：国内服务器拉 Docker Hub 镜像可能超时，配置镜像加速器（腾讯云/阿里云控制台都有官方加速地址）。

## 3. 方案 B：无 Docker 手动部署

```bash
cd /opt/p2-realtime-agent
bash deploy/deploy.sh     # 首次会生成 .env，填入 Key 后再执行一次
```

脚本自动完成：venv + 依赖（阿里云 PyPI 镜像）→ systemd 服务（开机自启、崩溃自动重启）→ 健康检查。

## 4. 部署后验收清单（导师检查用）

- [ ] `http://<公网IP>/api/status` 返回 JSON（provider/model 字段正常）
- [ ] 创建场次 → 手机浏览器打开候选人链接 → 授权摄像头 → 录制作答成功
- [ ] 实时字幕面板有文字滚动（配 DashScope Key 是真转写；否则 mock 流式演示）
- [ ] 追问 Agent 触发：故意回答很短 → 出现追问；回答"不了解" → 换题
- [ ] `/costs` 成本统计页有数据
- [ ] 报告导出：场次完成后 `/api/sessions/<id>/report` 可下载
- [ ] 异常兜底抽查：上传空文件 / 非媒体文件 → 422 明确报错且流程不卡死
- [ ] 断网兜底：服务器出网故障时报告会标注"降级原因"而不是报错白屏

## 5. 安全与运维注意（demo 级，写进文档说明边界）

- **知情同意**：候选人页面内置摄像头/麦克风采集告知；正式商用需补充隐私协议与数据留存策略
- **HTTPS**：浏览器对 `getUserMedia` 要求安全上下文——`localhost` 或 `https://` 才能开摄像头。公网 IP + HTTP 时**手机浏览器可能无法调摄像头**（Chrome/Edge 政策）。demo 允许的解法：① 电脑浏览器打开 `chrome://flags/#unsafely-treat-insecure-origin-as-secure` 加入 `http://<公网IP>`；② 或配置域名+HTTPS（远期）。这一点务必在演示前测试！
- **数据持久化**：sessions/ 与 uploads/ 已挂载 volume（Docker）或留在应用目录（手动部署）；服务器释放前先备份这两个目录
- **成本控制**：`/costs` 页可随时看调用量；免费额度用尽自动降级 mock，不会产生欠费
- **单 worker**：实时转写会话状态在进程内存（LIVE_FINAL），保持 `--workers 1`，多进程会丢状态
