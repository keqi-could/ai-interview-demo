# -*- coding: utf-8 -*-
"""P1 Demo 服务端：全流程状态机 + 人工参数面板 + 加权评分报告。

流程：创建场次 → 知情同意 → 逐题作答（音/视频上传）→ 转写+视觉观察 → 评分 → 报告导出。
状态：created → answering → scoring → done；非法状态迁移返回 409，流程永不卡死。

启动：uvicorn app:app --host 0.0.0.0 --port 8301
"""
import json
import os
import time
import uuid

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse

import core
import scoring
from scoring import score_dimension
from transcribe import DASHSCOPE_KEY as ASR_KEY, transcribe

app = FastAPI(title="AI 智能面试 Demo - P1 全流程")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SESSIONS_DIR = os.path.join(BASE_DIR, "sessions")
UPLOADS_DIR = os.path.join(BASE_DIR, "uploads")
PARAMS_FILE = os.path.join(BASE_DIR, "params.json")
VIDEO_EXT = {".mp4", ".avi", ".mov", ".mkv", ".webm"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}

DEFAULT_PARAMS = [
    {"id": "communication", "name": "沟通表达", "weight": 20, "enabled": True, "builtin": True,
     "desc": "语速、流利度、回答结构是否清晰"},
    {"id": "understanding", "name": "理解能力", "weight": 15, "enabled": True, "builtin": True,
     "desc": "是否答非所问、能否准确理解问题意图"},
    {"id": "structure", "name": "条理执行", "weight": 15, "enabled": True, "builtin": True,
     "desc": "STAR 要素完整度：背景-任务-行动-结果"},
    {"id": "depth", "name": "内容深度", "weight": 20, "enabled": True, "builtin": True,
     "desc": "专业性与具体程度，有无数据与细节支撑"},
    {"id": "confidence", "name": "自信状态", "weight": 10, "enabled": True, "builtin": True,
     "desc": "迟疑、填充词、语气稳定性（单场信号有限，置信度低）"},
    {"id": "visual", "name": "视觉表现", "weight": 20, "enabled": True, "builtin": True,
     "desc": "姿态、视线、肢体动作（来自视频抽帧观察）"},
]

MOCK_QUESTIONS = [
    "请介绍一个你最有代表性的项目：背景是什么，你做了什么，结果如何？",
    "在这个项目中你遇到的最大困难是什么？你是怎么解决的？",
    "如果重新做这个项目，你会在哪些地方做出不同的决策？为什么？",
]


# ---------------- 参数管理（人工增删/加权入口） ----------------

def load_params():
    if not os.path.isfile(PARAMS_FILE):
        save_params(DEFAULT_PARAMS)
        return json.loads(json.dumps(DEFAULT_PARAMS))
    with open(PARAMS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_params(params):
    with open(PARAMS_FILE, "w", encoding="utf-8") as f:
        json.dump(params, f, ensure_ascii=False, indent=2)


@app.get("/api/params")
def get_params():
    return load_params()


@app.post("/api/params")
def add_param(body: dict):
    params = load_params()
    name = (body.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "参数名称不能为空")
    if any(p["name"] == name for p in params):
        raise HTTPException(409, f"参数「{name}」已存在")
    weight = body.get("weight", 10)
    if not isinstance(weight, (int, float)) or not 0 <= weight <= 100:
        raise HTTPException(400, "权重必须是 0~100 的数字")
    params.append({"id": f"custom-{uuid.uuid4().hex[:8]}", "name": name,
                   "weight": weight, "enabled": bool(body.get("enabled", True)),
                   "builtin": False, "desc": (body.get("desc") or "自定义参数，无启发式规则，mock 模式下给中性分").strip()})
    save_params(params)
    return {"ok": True, "params": params}


@app.put("/api/params/{pid}")
def update_param(pid: str, body: dict):
    params = load_params()
    for p in params:
        if p["id"] == pid:
            if "weight" in body:
                w = body["weight"]
                if not isinstance(w, (int, float)) or not 0 <= w <= 100:
                    raise HTTPException(400, "权重必须是 0~100 的数字")
                p["weight"] = w
            if "enabled" in body:
                p["enabled"] = bool(body["enabled"])
            if "desc" in body and not p["builtin"]:
                p["desc"] = str(body["desc"])
            if "name" in body and not p["builtin"]:
                p["name"] = str(body["name"]).strip() or p["name"]
            save_params(params)
            return {"ok": True, "params": params}
    raise HTTPException(404, "参数不存在")


@app.delete("/api/params/{pid}")
def delete_param(pid: str):
    params = load_params()
    target = next((p for p in params if p["id"] == pid), None)
    if target is None:
        raise HTTPException(404, "参数不存在")
    if target["builtin"]:
        raise HTTPException(409, "内置参数不可删除，只能停用或调权重（保证评分维度基准一致）")
    params = [p for p in params if p["id"] != pid]
    save_params(params)
    return {"ok": True, "params": params}


# ---------------- 场次状态机 ----------------

def _s_path(sid):
    return os.path.join(SESSIONS_DIR, f"{sid}.json")


def load_session(sid):
    if not os.path.isfile(_s_path(sid)):
        raise HTTPException(404, "场次不存在")
    with open(_s_path(sid), "r", encoding="utf-8") as f:
        return json.load(f)


def save_session(s):
    s["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(_s_path(s["id"]), "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=2)


@app.post("/api/sessions")
def create_session(body: dict):
    position = (body.get("position") or "").strip() or "通用岗位"
    try:
        qcount = int(body.get("question_count", 3))
    except (TypeError, ValueError):
        raise HTTPException(400, "question_count 必须是数字")
    if not 1 <= qcount <= 10:
        raise HTTPException(400, "题目数须在 1~10 之间")
    sid = uuid.uuid4().hex[:10]
    session = {
        "id": sid, "position": position, "state": "created",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "questions": [{"idx": i, "text": MOCK_QUESTIONS[i % len(MOCK_QUESTIONS)]} for i in range(qcount)],
        "answers": [], "params_snapshot": load_params(),
        "scores": None, "total": None, "cost": {"api_calls": 0, "modes": []}, "notes": [],
    }
    save_session(session)
    return {"ok": True, "session": session}


@app.get("/api/sessions")
def list_sessions():
    if not os.path.isdir(SESSIONS_DIR):
        return []
    out = []
    for fn in sorted(os.listdir(SESSIONS_DIR)):
        if fn.endswith(".json"):
            try:
                with open(os.path.join(SESSIONS_DIR, fn), "r", encoding="utf-8") as f:
                    s = json.load(f)
                out.append({"id": s["id"], "position": s.get("position"), "state": s.get("state"),
                            "total": s.get("total"), "created_at": s.get("created_at")})
            except Exception:  # noqa: BLE001
                pass  # 损坏的场次文件跳过，不影响列表
    return out


@app.post("/api/sessions/{sid}/consent")
def consent(sid: str):
    s = load_session(sid)
    if s["state"] != "created":
        raise HTTPException(409, f"状态迁移非法：当前为 {s['state']}，只有 created 可确认知情同意")
    s["state"] = "answering"
    save_session(s)
    return {"ok": True, "session": s}


@app.post("/api/sessions/{sid}/answer")
async def answer(sid: str, file: UploadFile = File(...)):
    s = load_session(sid)
    if s["state"] != "answering":
        raise HTTPException(409, f"状态迁移非法：当前为 {s['state']}，请先确认知情同意")
    qidx = len(s["answers"])
    if qidx >= len(s["questions"]):
        raise HTTPException(409, "所有题目已作答完毕，请调用 /finish 生成报告")
    question = s["questions"][qidx]["text"]

    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in VIDEO_EXT and ext not in AUDIO_EXT:
        raise HTTPException(400, f"不支持的文件类型 {ext}：请上传音/视频文件")
    data = await file.read()
    if len(data) == 0:
        raise HTTPException(422, "上传内容为空（异常兜底）：请重新录制后上传，本题不计入")
    if len(data) > 200 * 1024 * 1024:
        raise HTTPException(400, "文件超过 200MB 上限")

    media_path = os.path.join(UPLOADS_DIR, f"{sid}-q{qidx+1}{ext}")
    with open(media_path, "wb") as f:
        f.write(data)

    # ① 语音转写（Key 可用走真实 ASR，否则 mock）
    try:
        transcript, t_meta = transcribe(media_path, qidx, question)
    except Exception as e:  # noqa: BLE001
        transcript, t_meta = "", {"mode": "mock", "api_calls": 0,
                                  "降级说明": f"转写异常：{type(e).__name__}: {e}"}
    if not (transcript or "").strip():
        # 录音/转写为空兜底：该题允许重答，不计入
        raise HTTPException(422, "转写结果为空（异常兜底）：请检查设备后重答本题，本题不计入评分")

    # ② 视觉观察（视频才有；纯音频时视觉表现维度将不评分）
    visual, v_meta, kind = None, {"mode": "no-visual", "api_calls": 0}, "audio"
    if ext in VIDEO_EXT:
        kind = "video"
        try:
            frames, duration = core.extract_frames_from_video(media_path, 10.0)
            if core.DASHSCOPE_KEY:
                visual, v_meta = core.call_vlm(frames)
            else:
                visual, v_meta = core.mock_analysis(frames)
            v_meta["duration"] = duration
        except ValueError as e:
            if "无法打开" in str(e) or "时长为 0" in str(e):
                # 文件根本不是有效媒体：明确报错、本题不计入，防止垃圾数据混入评分
                raise HTTPException(422, f"上传文件不是有效视频（异常兜底）：{e}；本题不计入，请重新录制")
            # 视频有效但抽不出帧（如全黑画面）：降级为纯音频通道，继续流程
            visual, v_meta = None, {"mode": "no-visual", "api_calls": 0, "降级说明": str(e)}

    record = {"qidx": qidx, "question": question, "transcript": transcript,
              "transcribe_meta": t_meta, "visual": visual, "visual_meta": v_meta,
              "media_kind": kind, "media_file": os.path.basename(media_path)}
    s["answers"].append(record)
    s["cost"]["api_calls"] += t_meta.get("api_calls", 0) + v_meta.get("api_calls", 0)
    for m in (t_meta, v_meta):
        if m.get("mode") and m["mode"] not in ("no-visual",):
            s["cost"]["modes"].append(m["mode"])
    for m in (t_meta, v_meta):
        if m.get("降级说明"):
            s["notes"].append(f"第{qidx+1}题 {m['降级说明']}")
    next_qidx = qidx + 1
    if next_qidx >= len(s["questions"]):
        s["state"] = "scoring"
    save_session(s)
    return {"ok": True,
            "answered": qidx + 1, "total_questions": len(s["questions"]),
            "next_question": s["questions"][next_qidx]["text"] if next_qidx < len(s["questions"]) else None,
            "finished": next_qidx >= len(s["questions"]),
            "transcript_preview": transcript[:80]}


@app.post("/api/sessions/{sid}/finish")
def finish(sid: str):
    s = load_session(sid)
    if s["state"] != "scoring":
        raise HTTPException(409, f"状态迁移非法：当前为 {s['state']}，需完成全部作答后才能生成报告")
    params = [p for p in s["params_snapshot"]]
    scores, per_dim = {}, {}
    for p in params:
        if not p.get("enabled", True):
            continue
        # 视觉维度：聚合全部视频观察；其他维度：聚合全部转写
        if p["id"] == "visual":
            has_visual = any(a.get("visual") for a in s["answers"])
            if not has_visual:
                scores[p["id"]] = None  # 未采集到足够信号 → 不评分
                continue
            # 用首题观察做代表（demo 简化：P1 不做多帧聚合评分）
            vis = next(a["visual"] for a in s["answers"] if a.get("visual"))
            per_q = [score_dimension(p, a["question"], "", vis) for a in s["answers"] if a.get("visual")]
        else:
            if not any((a.get("transcript") or "").strip() for a in s["answers"]):
                scores[p["id"]] = None
                continue
            per_q = [score_dimension(p, a["question"], a.get("transcript", ""), a.get("visual") or {})
                     for a in s["answers"]]
        scores[p["id"]] = {
            "score": round(sum(x["score"] for x in per_q) / len(per_q), 1),
            "confidence": round(sum(x["confidence"] for x in per_q) / len(per_q), 2),
            "evidence": "；".join(x["evidence"] for x in per_q)[:500],
            "comment": "；".join(x["comment"] for x in per_q)[:400],
        }
    total, skipped = scoring.weighted_total(scores, params)
    s["scores"] = scores
    s["total"] = total
    s["skipped_dims"] = skipped
    s["state"] = "done"

    report = render_session_report(s)
    rpt_dir = os.path.join(SESSIONS_DIR, sid)
    os.makedirs(rpt_dir, exist_ok=True)
    with open(os.path.join(rpt_dir, "report.md"), "w", encoding="utf-8") as f:
        f.write(report)
    save_session(s)
    return {"ok": True, "total": total, "skipped_dims": skipped, "report_url": f"/api/sessions/{sid}/report"}


@app.get("/api/sessions/{sid}/report")
def get_report(sid: str):
    path = os.path.join(SESSIONS_DIR, sid, "report.md")
    if not os.path.isfile(path):
        raise HTTPException(404, "报告尚未生成")
    return FileResponse(path, media_type="text/markdown", filename=f"AI面试分析报告-{sid}.md")


def render_session_report(s) -> str:
    L = [f"# AI 面试分析报告（场次 {s['id']}）", ""]
    L.append(f"> 岗位：{s['position']} ｜ 题目数：{len(s['questions'])} ｜ 有效作答：{len(s['answers'])}  ")
    L.append(f"> 生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}  |  API 调用：{s['cost']['api_calls']} 次  ")
    L.append("> 定位声明：本报告为辅助面试官的分析观察与建议，**不作为录用决策依据**；风险提示需人工复核。")
    L.append("")
    if s.get("total") is not None:
        L.append(f"## 综合得分：**{s['total']} / 100**（按面试官配置的参数加权）")
    else:
        L.append("## 综合得分：无法计算（有效维度为 0，本场不给出分数）")
    L.append("")
    L.append("## 一、维度评分")
    L.append("")
    L.append("| 维度 | 权重 | 得分 | 置信度 | 证据与点评 |")
    L.append("|---|---|---|---|---|")
    for p in s["params_snapshot"]:
        if not p.get("enabled", True):
            L.append(f"| {p['name']} | {p['weight']} | 已停用 | — | — |")
            continue
        sc = (s.get("scores") or {}).get(p["id"])
        if sc is None:
            L.append(f"| {p['name']} | {p['weight']} | 不予评分 | — | 本场未采集到足够信号 |")
        else:
            ev = (sc.get("evidence", "") + " " + sc.get("comment", "")).strip()
            L.append(f"| {p['name']} | {p['weight']} | {sc['score']} | {sc['confidence']} | {ev[:200]} |")
    skipped = s.get("skipped_dims") or []
    if skipped:
        L.append("")
        L.append(f"> 未计入加权：{('、'.join(skipped))}（本场未采集到足够信号，宁缺毋滥）")
    L.append("")
    L.append("## 二、逐题作答与观察")
    for a in s["answers"]:
        L.append("")
        L.append(f"### 第 {a['qidx']+1} 题：{a['question']}")
        L.append("")
        L.append(f"**转写**（{a['transcribe_meta'].get('mode')}）：{a['transcript'][:300]}")
        if a.get("visual"):
            L.append("")
            L.append("**视觉观察**：")
            for r in a["visual"].get("观察记录", []):
                L.append(f"- {r.get('时间点','')}｜{r.get('类别','')}｜{r.get('描述','')}（置信度 {r.get('置信度','')}）")
            if a["visual"].get("风险提示"):
                L.append("")
                L.append("**风险提示（仅提示，需人工复核）**：" + "；".join(a["visual"]["风险提示"]))
    L.append("")
    L.append("## 三、分析建议（给面试官）")
    L.append("")
    for p in s["params_snapshot"]:
        sc = (s.get("scores") or {}).get(p["id"])
        if p.get("enabled", True) and sc:
            bar = "重点关注" if sc["score"] < 55 else ("表现较好" if sc["score"] >= 75 else "正常范围")
            L.append(f"- **{p['name']}（{sc['score']} 分，{bar}）**：{sc.get('comment','')[:120]}")
    if s.get("notes"):
        L.append("")
        L.append("## 四、降级与异常记录")
        for n in s["notes"]:
            L.append(f"- {n}")
    L.append("")
    L.append("## 五、成本核算")
    L.append("")
    L.append(f"- API 调用总次数：{s['cost']['api_calls']} 次")
    L.append(f"- 调用模式记录：{'、'.join(dict.fromkeys(s['cost']['modes'])) or '无'}")
    L.append("- 计价方式：按各模型官方价目折算 token 费用（P3 上线成本统计页）")
    return "\n".join(L)


# ---------------- 页面 ----------------

@app.get("/", response_class=HTMLResponse)
def index():
    return HTMLResponse(open(os.path.join(BASE_DIR, "static", "index.html"), "rb").read().decode("utf-8"))


@app.get("/candidate", response_class=HTMLResponse)
def candidate():
    return HTMLResponse(open(os.path.join(BASE_DIR, "static", "candidate.html"), "rb").read().decode("utf-8"))


@app.get("/api/status")
def status():
    return {"asr_ready": bool(ASR_KEY), "vlm_ready": bool(core.DASHSCOPE_KEY),
            "scoring_ready": bool(scoring.DASHSCOPE_KEY)}
