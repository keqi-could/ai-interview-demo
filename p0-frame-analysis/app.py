# -*- coding: utf-8 -*-
"""P0 Demo 服务端：上传视频/图片 -> 抽帧 -> Qwen-VL 观察 -> 观察记录报告。
启动：uvicorn app:app --host 0.0.0.0 --port 8300
"""
import json
import os
import time

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse

import core
from core import DASHSCOPE_KEY, VLM_MODEL, analyze, render_report

app = FastAPI(title="AI 智能面试 Demo - P0 视觉观察链路")
RUNS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "runs")
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
VIDEO_EXT = {".mp4", ".avi", ".mov", ".mkv", ".webm"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}


@app.get("/", response_class=HTMLResponse)
def index():
    with open(os.path.join(STATIC_DIR, "index.html"), "rb") as f:
        return HTMLResponse(f.read().decode("utf-8"))


@app.get("/api/status")
def status():
    return {
        "mock_mode": not bool(DASHSCOPE_KEY),
        "model": VLM_MODEL if DASHSCOPE_KEY else "mock（未配置 DASHSCOPE_API_KEY）",
        "max_frames": core.MAX_FRAMES,
    }


@app.post("/api/analyze")
async def api_analyze(
    file: UploadFile = File(...),
    interval: float = Form(10.0),
    context: str = Form(""),
):
    # ---- 异常兜底：入参校验 ----
    if interval <= 0 or interval > 60:
        raise HTTPException(400, "抽帧间隔必须在 0~60 秒之间")
    ext = os.path.splitext(file.filename or "")[1].lower()
    if not ext:
        raise HTTPException(400, "无法识别文件类型：请上传视频或图片文件")
    if ext in VIDEO_EXT:
        kind = "video"
    elif ext in IMAGE_EXT:
        kind = "image"
    else:
        raise HTTPException(400, f"不支持的文件类型 {ext}：请上传视频({'/'.join(sorted(VIDEO_EXT))})或图片")

    data = await file.read()
    if len(data) == 0:
        raise HTTPException(400, "上传内容为空（异常兜底：请重新选择文件）")
    if len(data) > 200 * 1024 * 1024:
        raise HTTPException(400, "文件超过 200MB 上限，请压缩后重试")

    run_id = time.strftime("%Y%m%d-%H%M%S")
    run_dir = os.path.join(RUNS_DIR, run_id)
    os.makedirs(run_dir, exist_ok=True)
    src_path = os.path.join(run_dir, f"source{ext}")
    with open(src_path, "wb") as f:
        f.write(data)

    try:
        result, meta = analyze(src_path, kind, interval, context)
    except ValueError as e:
        # 时长为0 / 抽不到帧 / 文件损坏：明确报错，不生成报告，流程不死锁
        raise HTTPException(422, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"分析失败（异常兜底已捕获，服务未崩溃）：{type(e).__name__}: {e}")

    # ---- 保存运行记录与报告 ----
    obs_path = os.path.join(run_dir, "observation.json")
    with open(obs_path, "w", encoding="utf-8") as f:
        json.dump({"run_id": run_id, "meta": meta, "result": result}, f, ensure_ascii=False, indent=2)
    report_md = render_report(result, meta)
    report_path = os.path.join(run_dir, "report.md")
    with open(report_path, "w", encoding="utf-8") as f:
        f.write(report_md)

    return JSONResponse({
        "run_id": run_id,
        "meta": meta,
        "result": result,
        "report_url": f"/api/report/{run_id}",
    })


@app.get("/api/report/{run_id}", response_class=PlainTextResponse)
def api_report(run_id: str):
    path = os.path.join(RUNS_DIR, run_id, "report.md")
    if not os.path.isfile(path):
        raise HTTPException(404, "报告不存在")
    return FileResponse(path, media_type="text/markdown", filename=f"AI面试观察报告-{run_id}.md")
