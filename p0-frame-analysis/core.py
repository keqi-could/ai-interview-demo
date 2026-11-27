# -*- coding: utf-8 -*-
"""P0 核心模块：视频抽帧 + Qwen-VL 视觉分析 + 结构化观察记录。
无 DASHSCOPE_API_KEY 时自动进入 mock 模式，保证流程闭环可演示。
"""
import base64
import json
import os
import re

import cv2
import httpx

DASHSCOPE_KEY = os.environ.get("DASHSCOPE_API_KEY", "").strip()
VLM_MODEL = "qwen-vl-plus"
VLM_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
MAX_FRAMES = 8  # 控制单次调用成本

OBSERVER_PROMPT = """你是 AI 面试观察助手。你会看到一场面试视频中按时间顺序抽取的若干帧画面。
你的任务是【只做客观观察，不做能力评价、不打分】。面试官会依据你的观察记录自行判断。

规则：
1. 只描述画面中可见的事实：肢体动作、头部姿态、视线方向、整体状态。
2. 不得臆测画面外的信息；画面看不清就降低该条置信度。
3. 风险提示只描述"需人工复核的可能性"，绝不定性（如不说"作弊"，只说"存在读稿倾向的可能"）。
4. 严格只输出如下 JSON，不要任何解释性文字或 markdown 代码块：
{
  "观察记录": [
    {"时间点": "第1帧(约0.0s)", "类别": "肢体动作|头部姿态|视线|整体状态", "描述": "客观描述", "置信度": 0.8}
  ],
  "总体印象": "一句话概括全程观察",
  "风险提示": ["仅提示需人工复核的可能风险，可为空数组"],
  "观察建议": ["给面试官的1~3条观察建议"]
}"""


def extract_frames_from_video(path: str, interval: float = 10.0):
    """按时间间隔抽帧；视频无法打开/时长为0/抽不到帧时抛出带明确信息的异常（兜底设计）。"""
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        raise ValueError("无法打开视频文件：格式不受支持或文件损坏")
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    duration = total / fps if fps > 0 else 0.0
    if duration <= 0:
        cap.release()
        raise ValueError("视频时长为 0：文件可能不完整（异常兜底：不生成观察记录）")
    n = min(MAX_FRAMES, max(1, int(duration // interval) + 1))
    frames = []
    for i in range(n):
        t = duration * i / n
        cap.set(cv2.CAP_PROP_POS_FRAMES, min(int(t * fps), total - 1))
        ok, frame = cap.read()
        if not ok:
            continue
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
        if ok:
            frames.append({"timestamp": round(t, 1), "b64": base64.b64encode(buf.tobytes()).decode()})
    cap.release()
    if not frames:
        raise ValueError("未能从视频中提取到任何有效帧（异常兜底）")
    return frames, round(duration, 1)


import numpy as np


def decode_single_image(data: bytes):
    """单张图片输入（jpg/png/webp），失败时抛出明确异常。"""
    arr = np.frombuffer(data, dtype=np.uint8)
    frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if frame is None:
        raise ValueError("无法解析图片文件：格式不受支持或文件损坏")
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
    if not ok:
        raise ValueError("图片编码失败（异常兜底）")
    return [{"timestamp": 0.0, "b64": base64.b64encode(buf.tobytes()).decode()}], None


def _extract_json(text: str):
    """从模型输出中稳健地提取 JSON（容忍代码块包裹）。"""
    m = re.search(r"\{[\s\S]*\}", text)
    if not m:
        raise ValueError("模型未返回合法 JSON")
    return json.loads(m.group(0))


def call_vlm(frames, context: str = ""):
    """调用 Qwen-VL。带重试与异常兜底；失败时降级为 mock 结果并在结果中标注。"""
    content = [{"type": "text", "text": OBSERVER_PROMPT + (
        "\n\n补充背景（岗位/问题，仅作参照，不得据此臆测）：\n" + context if context.strip() else "")}]
    for f in frames:
        content.append({
            "type": "image_url",
            "image_url": {"url": f"data:image/jpeg;base64,{f['b64']}"},
        })
    payload = {"model": VLM_MODEL, "temperature": 0.2,
               "messages": [{"role": "user", "content": content}]}
    headers = {"Authorization": f"Bearer {DASHSCOPE_KEY}",
               "Content-Type": "application/json"}
    last_err = None
    for _ in range(2):  # 重试 2 次
        try:
            with httpx.Client(timeout=60) as client:
                resp = client.post(VLM_URL, json=payload, headers=headers)
                resp.raise_for_status()
                text = resp.json()["choices"][0]["message"]["content"]
                return _extract_json(text), {"mode": VLM_MODEL, "api_calls": 1, "frames": len(frames)}
        except Exception as e:  # noqa: BLE001
            last_err = e
    mock, meta = mock_analysis(frames)
    mock["风险提示"].insert(0, f"模型调用失败已降级为 mock 模式：{type(last_err).__name__}: {last_err}")
    mock["_降级说明"] = f"模型调用失败（已重试 2 次），本次结果为 mock 兜底，不可用于验收演示：{last_err}"
    return mock, meta


def mock_analysis(frames):
    """无 API Key 或调用失败时的 mock 兜底：基于帧时间戳生成示例观察记录。"""
    recs = []
    gestures = ["坐姿端正，双手自然放在桌面", "手部有小幅度比划动作",
                "头部微低，视线朝向下方", "身体后仰，姿态放松",
                "频繁转头，视线偏向侧面"]
    for i, f in enumerate(frames):
        recs.append({"时间点": f"第{i+1}帧(约{f['timestamp']}s)",
                     "类别": ["肢体动作", "头部姿态", "视线", "整体状态"][i % 4],
                     "描述": f"[MOCK示例] {gestures[i % len(gestures)]}",
                     "置信度": 0.7})
    result = {
        "观察记录": recs,
        "总体印象": "[MOCK示例] 全程姿态整体稳定，局部时段存在低头与视线偏移。",
        "风险提示": ["[MOCK示例] 存在视线长时间偏移屏幕的可能（仅提示，需人工复核）"],
        "观察建议": ["[MOCK示例] 建议面试官在后续追问环节关注候选人视线回归情况"],
        "_mock": True,
    }
    return result, {"mode": "mock", "api_calls": 0, "frames": len(frames)}


def analyze(path_or_bytes, kind: str, interval: float, context: str = ""):
    """统一入口：kind = 'video' | 'image'。返回 (观察结果, 元信息)。"""
    if kind == "video":
        frames, duration = extract_frames_from_video(path_or_bytes, interval)
    else:
        frames, duration = decode_single_image(path_or_bytes)
    if DASHSCOPE_KEY:
        result, meta = call_vlm(frames, context)
        meta["duration"] = duration
        return result, meta
    result, meta = mock_analysis(frames)
    result["_mock"] = True
    result["_mock说明"] = "未配置 DASHSCOPE_API_KEY，当前为 mock 演示模式；配置后自动切换为 Qwen-VL 真实分析"
    meta["duration"] = duration
    return result, meta


def render_report(result: dict, meta: dict) -> str:
    """把观察结果渲染为 Markdown 报告。"""
    lines = ["# AI 面试观察记录报告（P0：视觉观察链路）", ""]
    mode = meta.get("mode", "unknown")
    lines.append(f"> 分析模式：{'⚠️ MOCK 演示模式（未调用真实模型）' if 'mock' in mode else f'Qwen-VL（{mode}）'}  ")
    lines.append(f"> 视频时长：{meta.get('duration', '—')} 秒  ")
    lines.append(f"> 抽帧数量：{meta.get('frames')} 帧  ")
    lines.append(f"> API 调用次数：{meta.get('api_calls')} 次  ")
    lines.append("> 定位声明：本报告仅为辅助面试官的观察记录与建议，不作为录用决策依据。")
    lines.append("")
    lines.append("## 一、逐帧观察记录")
    lines.append("")
    lines.append("| 时间点 | 类别 | 描述 | 置信度 |")
    lines.append("|---|---|---|---|")
    for r in result.get("观察记录", []):
        lines.append(f"| {r.get('时间点','')} | {r.get('类别','')} | {r.get('描述','')} | {r.get('置信度','')} |")
    lines.append("")
    lines.append("## 二、总体印象")
    lines.append("")
    lines.append(result.get("总体印象", "无"))
    lines.append("")
    lines.append("## 三、风险提示（仅提示，需人工复核）")
    lines.append("")
    for r in result.get("风险提示", []) or ["无"]:
        lines.append(f"- {r}")
    lines.append("")
    lines.append("## 四、观察建议")
    lines.append("")
    for r in result.get("观察建议", []) or ["无"]:
        lines.append(f"- {r}")
    if result.get("_降级说明"):
        lines.append("")
        lines.append(f"## ⚠️ 降级说明\n\n{result['_降级说明']}")
    return "\n".join(lines)
