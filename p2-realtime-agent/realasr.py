# -*- coding: utf-8 -*-
"""实时流式转写（P2 核心）。

两条通路：
1. 配置 DASHSCOPE_API_KEY → 桥接 DashScope Paraformer 实时识别（WSS 双向流：
   run-task 指令 → 二进制 PCM 帧 → 服务端回 partial/final 事件 → finish-task）。
2. 无 Key / 连接失败 → mock 流式：按时间推进样例转写文本，保证前端实时体验可演示。

统一对外接口：RealtimeASRSession，事件回调统一为 {"type":"partial|final", "text": ...}。
"""
import asyncio
import json
import os
import uuid

import websockets

import ai_config
from ai_config import DASHSCOPE_KEY
from transcribe import MOCK_ANSWERS

PARAFORMER_URL = "wss://dashscope.aliyuncs.com/api-ws/v1/inference"
PARAFORMER_MODEL = "paraformer-realtime-v2"

# 进行中的会话最终文本暂存：token -> str（候选人结束录制后由 /answer 取走）
LIVE_FINAL: dict = {}


class MockRealtimeSession:
    """mock 流式：不解析音频内容，按时间把样例回答逐段推给前端（演示实时体验）。"""

    def __init__(self, token: str, qidx: int, on_event, mock_text: str = None):
        self.token = token
        self.on_event = on_event
        # 优先使用场次按简历+题目生成的演示回答；未提供时才回退内置通用样例
        text = (mock_text or "").strip() or MOCK_ANSWERS[qidx % len(MOCK_ANSWERS)]
        # 按 ~14 字切段，模拟"边说边出字"
        self.segments = [text[i:i + 14] for i in range(0, len(text), 14)]
        self._task = None

    async def start(self):
        self._task = asyncio.create_task(self._stream())

    async def _stream(self):
        buf = ""
        try:
            for seg in self.segments:
                await asyncio.sleep(1.2)
                buf += seg
                await self.on_event({"type": "partial", "text": buf})
            await self.on_event({"type": "final", "text": buf})
        except Exception:  # noqa: BLE001  连接断开即终止
            pass

    async def feed(self, data: bytes):
        pass  # mock 不消费音频

    async def stop(self):
        if self._task:
            self._task.cancel()
        # 无论推进到哪，结束都给完整文本（兜底：不让流程卡在半句）
        full = "".join(self.segments)
        await self.on_event({"type": "final", "text": full})

    async def close(self):
        pass


class ParaformerSession:
    """桥接 DashScope Paraformer 实时识别（现行 /api-ws/v1/inference 协议）。

    客户端：run-task(duplex) → 二进制 PCM16 16k 帧 → finish-task(duplex)
    服务端：task-started / result-generated(含 sentence.text、sentence_end) / task-finished / task-failed
    统一转成 {"type":"partial"|"final", "text": ...} 推给前端。
    """

    def __init__(self, token: str, on_event):
        self.token = token
        self.on_event = on_event
        self.ws = None
        self._down_task = None
        self.task_id = uuid.uuid4().hex
        self._finished_sentences: list = []   # 已定稿句子
        self._current = ""                    # 当前句子的实时中间结果
        self._started = asyncio.Event()       # 收到 task-started 才算任务真正开启
        self._finished = asyncio.Event()
        self._fail_reason = ""
        self._abandoned = False               # 启动失败被弃用后，不再向后端推事件

    def _compose(self) -> str:
        return "".join(self._finished_sentences) + self._current

    async def start(self):
        headers = {"Authorization": f"Bearer {DASHSCOPE_KEY}",
                   "user-agent": "ai-interview-demo"}
        # proxy=None：绕开本机系统代理（代理客户端没开时握手会超时），国内 API 直连即可
        self.ws = await websockets.connect(
            PARAFORMER_URL, additional_headers=headers, max_size=None, proxy=None)
        await self.ws.send(json.dumps({
            "header": {"action": "run-task", "task_id": self.task_id, "streaming": "duplex"},
            "payload": {
                "model": PARAFORMER_MODEL,
                "task_group": "audio", "task": "asr", "function": "recognition",
                "parameters": {"format": "pcm", "sample_rate": 16000,
                               "language_hints": ["zh"], "heartbeat": True},
                "input": {},
            },
        }))
        self._down_task = asyncio.create_task(self._downstream())
        # 官方流程：必须等到 task-started 才算开启成功；失败/超时抛错 → 上层降级 mock
        try:
            await asyncio.wait_for(self._started.wait(), timeout=10.0)
        except asyncio.TimeoutError:
            self._abandoned = True
            await self.close()
            raise RuntimeError("Paraformer run-task 未在 10s 内收到 task-started")
        if self._fail_reason:
            self._abandoned = True
            await self.close()
            raise RuntimeError(f"Paraformer 任务失败: {self._fail_reason}")

    async def _downstream(self):
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                event = msg.get("header", {}).get("event")
                if event == "task-started":
                    self._started.set()
                    continue
                if event == "task-failed":
                    # 记录失败原因（如未开通服务 AccessDenied.Unpurchased），让 start() 抛错降级
                    self._fail_reason = "{} {}".format(
                        msg["header"].get("error_code", ""),
                        msg["header"].get("error_message", "")).strip()
                    self._finished.set()
                    break
                if event == "task-finished":
                    self._finished.set()
                    break
                if event != "result-generated":
                    continue
                sentence = (msg.get("payload", {}).get("output", {}) or {}).get("sentence")
                if not sentence or sentence.get("heartbeat"):
                    continue
                text = sentence.get("text") or ""
                if sentence.get("sentence_end") is True:
                    # 一句定稿：并入已完成列表，清掉当前中间态
                    if text:
                        self._finished_sentences.append(text)
                    self._current = ""
                else:
                    self._current = text
                partial = self._compose()
                LIVE_FINAL[self.token] = partial
                await self.on_event({"type": "partial", "text": partial})
        except Exception:  # noqa: BLE001  连接断开即终止
            pass
        finally:
            self._final_text = self._compose()
            LIVE_FINAL[self.token] = self._final_text
            if not self._abandoned:
                await self.on_event({"type": "final", "text": self._final_text})

    async def feed(self, data: bytes):
        if self.ws:
            await self.ws.send(data)

    async def stop(self):
        try:
            if self.ws:
                await self.ws.send(json.dumps({
                    "header": {"action": "finish-task", "task_id": self.task_id,
                               "streaming": "duplex"},
                    "payload": {"input": {}},
                }))
            # 等服务端回 task-finished（内含最后一句定稿），最多 3 秒
            try:
                await asyncio.wait_for(self._finished.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                pass
        except Exception:  # noqa: BLE001
            pass
        finally:
            # 无论是否收到 task-finished，都给出最终文本兜底，避免流程卡在半句
            self._final_text = self._compose()
            LIVE_FINAL[self.token] = self._final_text
            await self.on_event({"type": "final", "text": self._final_text})

    async def close(self):
        try:
            if self.ws:
                await self.ws.close()
        except Exception:  # noqa: BLE001
            pass


def make_session(token: str, qidx: int, on_event, mock_text: str = None):
    """工厂：有 Key 用 Paraformer，创建失败自动降级 mock。
    mock_text 为场次按简历+题目生成的演示回答（无 ASR 能力时使用）。"""
    if DASHSCOPE_KEY:
        try:
            return ParaformerSession(token, on_event)
        except Exception:  # noqa: BLE001
            pass
    return MockRealtimeSession(token, qidx, on_event, mock_text=mock_text)
