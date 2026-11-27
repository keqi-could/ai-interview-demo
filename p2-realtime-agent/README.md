# AI 智能面试 Demo — P2：实时流式转写 + 追问 Agent

在 P1 全流程之上新增两条核心能力：

## 1. 实时流式转写（WS 双向流）

- 候选人作答时浏览器经 Web Audio 采集 PCM（降采样到 16kHz）→ WebSocket 上行 `/ws/asr/{sid}?q=N`；
- 配置 `DASHSCOPE_API_KEY` → 桥接 **DashScope Paraformer 实时识别**（run-task → PCM 帧 → partial/final 事件 → finish-task）；
- 无 Key / 连接失败 → **mock 流式**（按时间逐段推进样例转写），前端实时体验照样可演示；
- 实时结果直接作为本题转写（`transcript_source=realtime-stream`）；实时链路失败自动退回 P1 的"录完再转写"兜底链路；
- 前端有实时字幕面板（打字机效果）+ "跳过实时转写"按钮（仅录制）。

## 2. 追问 Agent（只决定问什么，不参与评分）

每题答完自动决策，动态追加题目：
- **follow_up**：回答太短/缺数据 → 追问一个具体问题（每道主题最多追问 1 次）；
- **switch**：候选人明显答不上来 → 换一道同类型新题；
- **next**：回答充分 → 下一题。
- 有 Key 走 qwen-plus JSON 决策，无 Key / 失败走规则决策（回避词/字数/数据要素），决策记录写入报告"追问 Agent 决策记录"章节；
- 总题数封顶 10，防止 Agent 无限追问。

## 3. 简历/报告上传分析（前置材料分析）

- 面试官台创建场次后（或点场次列表"传简历"）可上传 **pdf / docx / txt / md**（≤10MB）；
- 服务端解析为文本 → AI 输出 **亮点 / 疑点 / 风险提示 / 建议追问 / 一句话画像**（只做辅助建议，不做录用判断）；
- 模型渠道同 ai_config（当前智谱 glm-4-flash）；失败降级为规则摘要并显著标注（`mode=rule`）；
- 结果在面试官台直接展示，并写入最终报告"简历/材料分析"章节；接口 `POST /api/sessions/{sid}/resume`；
- 异常兜底：空文件/垃圾文件/损坏文件/不支持类型 → 422 明确报错；重复上传覆盖上一次结果。

## 启动

```bash
cd D:/AI智能面试Demo/p2-realtime-agent
C:/Users/20393/.workbuddy/binaries/python/envs/default/Scripts/python.exe -m uvicorn app:app --host 0.0.0.0 --port 8302
```

> 本地也可直接双击 `启动.bat`（内置 Key + 自动开浏览器）。回归脚本：`verify_resume.py`。

- 面试官台：http://localhost:8302 （创建场次时可勾选/取消"启用追问 Agent"）
- 候选人作答：http://localhost:8302/candidate?sid=<场次ID>

## 模型渠道切换（多渠道支持）

所有模型调用统一走 `ai_config.py`，支持 DashScope / 硅基流动 SiliconFlow / 智谱 Zhipu / 任意 OpenAI 兼容渠道，**改环境变量即可切换，无需改代码**：

| 场景 | 环境变量 | 自动判定 |
|---|---|---|
| **智谱 BigModel（当前使用，全免费）** | `ZHIPU_API_KEY=你的Key` | 自动指向 `https://open.bigmodel.cn/api/paas/v4` |
| 硅基流动（有免费档） | `LLM_API_KEY=sk-你的SF Key` | 自动指向 `https://api.siliconflow.cn/v1` |
| 指定任意渠道 | `LLM_API_BASE` + `LLM_API_KEY` | 按 base 地址识别 |
| DashScope（默认） | `DASHSCOPE_API_KEY` | 原行为 |

智谱免费档模型（可再用 `LLM_MODEL` / `VLM_MODEL` 覆盖）：
- 文本（评分/追问 Agent）：`glm-4-flash`（永久免费）
- 视觉观察：`glm-4v-flash`（永久免费）
- 语音转写：智谱无 ASR 能力，转写自动降级 mock（真实实时转写需 DashScope 或接入腾讯云 ASR）

硅基流动推荐模型（可再用 `LLM_MODEL` / `VLM_MODEL` / `ASR_MODEL` 覆盖）：
- 文本（评分/追问 Agent）：`Qwen/Qwen2.5-7B-Instruct`（免费）
- 视觉观察：`Qwen/Qwen3-VL-8B-Instruct`（轻量档，效果不够时可换 32B）
- 文件转写：`FunAudioLLM/SenseVoiceSmall`（免费，走 OpenAI Whisper 风格 `/audio/transcriptions`）

> 注意：**实时流式转写（Paraformer WSS）仅 DashScope 支持**；用硅基流动时实时链路走 mock 流式兜底，文件转写仍可用真实模型。`/api/status` 会返回当前 `provider` 与所用模型。

## 与 P1 的兼容性

参数面板、加权评分、mock 兜底、异常处理逻辑全部沿用 P1；`live_transcript` 为空时 `/answer` 自动走文件转写，保证实时链路任何故障都不阻塞流程。

## P3（已就绪，待部署）

- **成本统计页**：`/costs`（面试官台有入口）——汇总全部场次 API 调用次数、模式分布、按单价估算的成本（mock 不计费），接口 `/api/costs`；
- **云部署包**：`requirements.txt` + `Dockerfile` + `docker-compose.yml`（含 Nginx 80 反代 + WebSocket 升级配置）+ `deploy/deploy.sh`（无 Docker 的 systemd 方案）+ `deploy/DEPLOY.md`（安全组/验收清单/HTTPS 摄像头限制说明）；
- 全异常场景演练已在 P1/P2 验证脚本中覆盖（空文件/坏文件/非法状态迁移/模型失败降级）；
- Qwen-Omni Realtime 音频链路作为可选实验分支（远期）。
