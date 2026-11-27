# -*- coding: utf-8 -*-
"""语音转写模块：配置 Key 时走 DashScope（qwen3-asr-flash，OpenAI 兼容 audio 输入），
失败或未配置 Key 时降级 mock，保证流程不卡死。P2 会升级为实时流式转写。"""
import base64
import os

import httpx

DASHSCOPE_KEY = os.environ.get("DASHSCOPE_API_KEY", "").strip()
ASR_MODEL = "qwen3-asr-flash"
ASR_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"

# mock 转写样例：三种典型回答风格，让 mock 报告有区分度
MOCK_ANSWERS = [
    "我上一段项目是一个校园二手交易小程序，我负责产品设计和需求梳理。背景是学校里闲置物品流转效率低，"
    "我们的目标是一周内上线 MVP。我拆了三个核心流程：发布、撮合、线下交易，通过数据看板发现发布转化率只有 40%，"
    "于是简化了发布表单从 7 项减到 3 项，最终转化率提升到 72%。这个项目让我学会了用数据验证产品决策。",
    "嗯……那个，我觉得这个的话，可能大概也许应该是由团队一起做的吧，具体我记不太清了，"
    "反正是大家一起讨论出来的，然后效果好像还行，嗯，就这样。",
    "这个问题我不太了解，但是我觉得可以学习一下相关的知识，我学习能力还可以，给我时间我能很快上手，"
    "之前遇到不会的东西我都是自己查资料解决的。",
]
MOCK_FILLERS = ["嗯", "那个", "大概", "也许", "应该"]


def mock_transcribe(qidx: int):
    return MOCK_ANSWERS[qidx % len(MOCK_ANSWERS)], {"mode": "mock", "api_calls": 0}


def call_asr(path: str, question: str):
    """调用 DashScope ASR（文件转写）。失败抛异常由上层降级。"""
    ext = os.path.splitext(path)[1].lstrip(".").lower() or "mp3"
    fmt = "mp4" if ext in ("mp4", "mov", "m4a") else ("wav" if ext == "wav" else "mp3")
    with open(path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode()
    payload = {
        "model": ASR_MODEL,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": f"请逐字转写这段面试回答音频，只输出转写文本。\n问题：{question}"},
                {"type": "input_audio", "input_audio": {"data": f"data:audio/{fmt};base64,{b64}", "format": fmt}},
            ],
        }],
    }
    headers = {"Authorization": f"Bearer {DASHSCOPE_KEY}", "Content-Type": "application/json"}
    with httpx.Client(timeout=120) as client:
        resp = client.post(ASR_URL, json=payload, headers=headers)
        resp.raise_for_status()
        text = resp.json()["choices"][0]["message"]["content"].strip()
        if not text:
            raise ValueError("转写结果为空")
        return text, {"mode": ASR_MODEL, "api_calls": 1}


def transcribe(path: str, qidx: int, question: str):
    """统一入口：Key 可用先走真实 ASR，任何失败降级 mock 并标注。"""
    if DASHSCOPE_KEY:
        try:
            return call_asr(path, question)
        except Exception as e:  # noqa: BLE001
            text, meta = mock_transcribe(qidx)
            meta["降级说明"] = f"ASR 调用失败已降级 mock：{type(e).__name__}: {e}"
            return text, meta
    return mock_transcribe(qidx)
