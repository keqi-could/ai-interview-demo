# -*- coding: utf-8 -*-
"""语音转写模块（多渠道）：
- DashScope：qwen3-asr-flash（OpenAI 兼容 audio 输入的 chat/completions）
- 硅基流动：FunAudioLLM/SenseVoiceSmall（OpenAI Whisper 风格 /audio/transcriptions）
- 其他渠道：默认按 DashScope 格式尝试
失败或未配置 Key 时降级 mock，保证流程不卡死。
"""
import base64
import os

import httpx

import ai_config
from ai_config import API_KEY, ASR_MODEL

# 通用兜底样例：仅在「无简历、无题目上下文」时使用；有简历的场次一律走按简历生成的演示回答
MOCK_ANSWERS = [
    "我这段经历主要是负责一个产品的需求梳理和方案设计。背景是原有流程比较分散，"
    "我们先把目标拆清楚，划定第一版要做的范围，再和研发对齐实现细节；上线后用数据看板跟踪关键指标，"
    "针对转化偏低的环节做了简化，最终指标有了明显改善，也把过程沉淀成了团队文档。",
    "嗯……那个，我觉得这个的话，可能大概也许应该是由团队一起做的吧，具体我记不太清了，"
    "反正是大家一起讨论出来的，然后效果好像还行，嗯，就这样。",
    "这个问题我不太了解，但是我觉得可以学习一下相关的知识，我学习能力还可以，给我时间我能很快上手，"
    "之前遇到不会的东西我都是自己查资料解决的。",
]
MOCK_FILLERS = ["嗯", "那个", "大概", "也许", "应该"]


def mock_transcribe(qidx: int):
    return MOCK_ANSWERS[qidx % len(MOCK_ANSWERS)], {"mode": "mock", "api_calls": 0}


def _call_asr_dashscope(path: str, question: str):
    """DashScope 格式：chat/completions + input_audio（base64）。"""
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
    with httpx.Client(timeout=120, trust_env=False) as client:
        resp = client.post(ai_config.chat_url(), json=payload, headers=ai_config.auth_header())
        resp.raise_for_status()
        text = resp.json()["choices"][0]["message"]["content"].strip()
        if not text:
            raise ValueError("转写结果为空")
        return text, {"mode": ASR_MODEL, "api_calls": 1}


def _call_asr_openai_style(path: str):
    """OpenAI Whisper 风格（硅基流动等）：multipart 上传到 /audio/transcriptions。"""
    mime = "audio/wav" if path.lower().endswith(".wav") else "audio/mpeg"
    with open(path, "rb") as f:
        files = {"file": (os.path.basename(path), f, mime)}
        data = {"model": ASR_MODEL}
        with httpx.Client(timeout=120, trust_env=False) as client:
            resp = client.post(f"{ai_config.API_BASE}/audio/transcriptions",
                               files=files, data=data,
                               headers={"Authorization": f"Bearer {API_KEY}"})
    resp.raise_for_status()
    text = (resp.json().get("text") or "").strip()
    if not text:
        raise ValueError("转写结果为空")
    return text, {"mode": ASR_MODEL, "api_calls": 1}


def call_asr(path: str, question: str):
    """按渠道调用文件转写。失败抛异常由上层降级。"""
    if ai_config.PROVIDER == "zhipu":
        raise RuntimeError("智谱渠道无语音转写能力（GLM 系列不含 ASR）")
    if ai_config.PROVIDER in ("siliconflow", "custom"):
        return _call_asr_openai_style(path)
    return _call_asr_dashscope(path, question)


def transcribe(path: str, qidx: int, question: str):
    """统一入口：Key 可用先走真实 ASR，任何失败降级 mock 并标注。"""
    if API_KEY:
        try:
            return call_asr(path, question)
        except Exception as e:  # noqa: BLE001
            text, meta = mock_transcribe(qidx)
            meta["降级说明"] = f"ASR 调用失败已降级 mock：{type(e).__name__}: {e}"
            return text, meta
    return mock_transcribe(qidx)
