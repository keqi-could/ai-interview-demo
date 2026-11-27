# AI 智能面试 Demo — P0：视觉观察链路

一条链路打通：**上传视频/截图 → 自动抽帧 → Qwen-VL 视觉观察 → 结构化观察记录 + 风险提示 + 建议 → Markdown 报告导出**。

## 运行

```bash
cd D:/AI智能面试Demo/p0-frame-analysis
C:/Users/20393/.workbuddy/binaries/python/envs/default/python.exe -m uvicorn app:app --host 0.0.0.0 --port 8300
```

浏览器打开 http://localhost:8300

## 接入真实模型

在阿里云百炼（DashScope）开通后拿到 API Key，启动前设置环境变量即可：

```bash
export DASHSCOPE_API_KEY=sk-xxxx
```

- 不配置 Key → 自动进入 **MOCK 模式**（页面有黄色角标，报告会标注），流程照样能演示。
- 配置 Key → 自动切换为 `qwen-vl-plus` 真实分析（OpenAI 兼容接口，重试 2 次，失败自动降级 mock 并在报告中标注）。

## 异常兜底（本期已实现）

| 异常 | 处理 |
|---|---|
| 视频时长为 0 / 文件损坏 | 明确报错 422，不生成报告，流程不卡死 |
| 抽不到任何帧 | 明确报错 422 |
| 上传内容为空 / 超大文件 | 400 明确提示 |
| 模型调用超时/失败 | 重试 2 次 → 降级 mock 并在报告中标注降级原因 |
| JSON 解析失败 | 正则稳健提取，提取失败走降级 |

## 下一步（P1 规划）

- 全流程状态机（出题→作答→评分→报告）+ 参数面板（增删/加权）
- 语音链路：先"录完再转写"，P2 换 Paraformer WebSocket 实时转写
- 追问 Agent（只决定"问什么"，评分由固定 rubric 独立完成）
- 成本统计页（记录每次调用的 token 与金额）
