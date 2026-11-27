# -*- coding: utf-8 -*-
"""端到端验证修复后的 Paraformer 实时转写：
用 edge-tts 合成一句中文 → PyAV 解码为 PCM16 16k 单声道 → 模拟前端分帧喂给
realasr.ParaformerSession → 断言能识别出语音内容，且链路全程无 task-failed。
"""
import asyncio
import sys

import av
import numpy as np

import realasr
from ai_config import DASHSCOPE_KEY

MP3 = "uploads/_tts_test.mp3"
EXPECT = "迷你智能体"


def mp3_to_pcm16k(path: str) -> bytes:
    """mp3 → mono 16k s16 PCM。"""
    container = av.open(path)
    stream = container.streams.audio[0]
    resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
    chunks = []
    for frame in container.decode(stream):
        for rf in resampler.resample(frame):
            chunks.append(rf.to_ndarray().tobytes())
    container.close()
    return b"".join(chunks)


async def main() -> int:
    if not DASHSCOPE_KEY:
        print("未配置 DASHSCOPE_API_KEY"); return 1
    pcm = mp3_to_pcm16k(MP3)
    print(f"PCM 就绪：{len(pcm)} 字节 ≈ {len(pcm)/32000:.1f}s")

    events = []

    async def on_event(ev):
        events.append(ev)
        if ev["type"] == "partial":
            print(f"  [partial] {ev['text']}")

    sess = realasr.ParaformerSession("verify#0", on_event)
    mode = "paraformer-realtime"
    try:
        await sess.start()
    except Exception as e:  # noqa: BLE001
        print(f"start 失败：{type(e).__name__} {e}"); return 1
    print("WSS 握手 + run-task 成功（task_id=%s…）" % sess.task_id[:8])

    # 模拟前端：每帧 4096 样本 ≈ 256ms，实时节奏推进
    frame = 4096 * 2
    for i in range(0, len(pcm), frame):
        if not sess._finished.is_set():
            await sess.feed(pcm[i:i + frame])
        await asyncio.sleep(0.12)

    await sess.stop()
    await sess.close()

    partials = [e for e in events if e["type"] == "partial"]
    finals = [e for e in events if e["type"] == "final"]
    final_text = finals[-1]["text"] if finals else realasr.LIVE_FINAL.get("verify#0", "")
    print(f"\npartial 事件数: {len(partials)} | final 事件数: {len(finals)}")
    print(f"最终转写: {final_text}")
    print(f"LIVE_FINAL: {realasr.LIVE_FINAL.get('verify#0','')}")

    ok = bool(final_text.strip()) and EXPECT in final_text
    print("\n结果:", "✅ 真实识别成功" if ok else "❌ 未识别出预期内容")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
