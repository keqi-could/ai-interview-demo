# -*- coding: utf-8 -*-
"""P2 Demo 服务端：实时流式转写 + 追问 Agent，构建于 P1 全流程之上。

新增：
1. WS /ws/asr/{sid}?q=N —— 浏览器 PCM 16k 上行，桥接 Paraformer 实时识别
   （无 Key 走 mock 流式），partial/final 事件实时下发；结束后 /answer 直接取用
   实时转写文本（不再依赖"录完再转写"）。
2. 追问 Agent：每题答完自动决策 追问(follow_up)/换题(switch)/继续(next)，
   追问与换题作为动态题目追加进场次；Agent 不参与评分。

启动：uvicorn app:app --host 0.0.0.0 --port 8302
"""
import asyncio
import html
import json
import os
import re
import time
import uuid

import websockets
from fastapi import FastAPI, File, Form, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse

import agent
import ai_config
import core
import db
import realasr
import resume
import scoring
from ai_config import API_KEY as ASR_KEY
from scoring import score_dimension
from transcribe import mock_transcribe, transcribe

app = FastAPI(title="AI 智能面试 Demo - P2 实时转写 + 追问 Agent")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SESSIONS_DIR = os.path.join(BASE_DIR, "sessions")
UPLOADS_DIR = os.path.join(BASE_DIR, "uploads")
PARAMS_FILE = os.path.join(BASE_DIR, "params.json")
VIDEO_EXT = {".mp4", ".avi", ".mov", ".mkv", ".webm"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}
MAX_TOTAL_QUESTIONS = 10

DB_STATUS = db.init_db()  # MySQL 场次存储；不可用时自动降级 JSON 文件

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
    params.append({"id": f"custom-{uuid.uuid4().hex[:8]}", "name": name, "weight": weight,
                   "enabled": bool(body.get("enabled", True)), "builtin": False,
                   "desc": (body.get("desc") or "自定义参数").strip()})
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
            if "name" in body and not p["builtin"]:
                p["name"] = str(body["name"]).strip() or p["name"]
            if "desc" in body and not p["builtin"]:
                p["desc"] = str(body["desc"])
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
        raise HTTPException(409, "内置参数不可删除，只能停用或调权重")
    save_params([p for p in params if p["id"] != pid])
    return {"ok": True}


# ---------------- 场次状态机 ----------------

def _s_path(sid):
    return os.path.join(SESSIONS_DIR, f"{sid}.json")


def load_session(sid):
    """MySQL 优先；库中没有则查旧 JSON 文件并懒迁移入库。"""
    if db.db_ok:
        try:
            s = db.load_session(sid)
            if s is not None:
                return s
        except Exception:  # noqa: BLE001
            pass
    if os.path.isfile(_s_path(sid)):
        with open(_s_path(sid), "r", encoding="utf-8") as f:
            s = json.load(f)
        if db.db_ok:  # 旧文件数据懒迁移
            try:
                db.save_session(s)
            except Exception:  # noqa: BLE001
                pass
        return s
    raise HTTPException(404, "场次不存在")


def save_session(s):
    s["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    if db.db_ok:
        try:
            db.save_session(s)
            return
        except Exception:  # noqa: BLE001
            pass  # 写库失败落文件兜底，demo 不中断
    os.makedirs(SESSIONS_DIR, exist_ok=True)
    with open(_s_path(s["id"]), "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=2)


# ---------------- 简历：先上传（拿 resume_id）→ 再创建场次出题 ----------------

def _pr_path(rid):
    return os.path.join(UPLOADS_DIR, f"pending-{rid}.json")


def _load_pending_resume(rid):
    if not rid or not os.path.isfile(_pr_path(rid)):
        raise HTTPException(404, f"简历记录 {rid} 不存在或已失效，请重新上传")
    with open(_pr_path(rid), "r", encoding="utf-8") as f:
        return json.load(f)


@app.post("/api/resume")
async def upload_resume_standalone(file: UploadFile = File(...)):
    """独立简历上传：解析 + AI 分析 → 返回 resume_id（创建场次时带上，用于按简历出题）。"""
    filename = file.filename or ""
    data = await file.read()
    try:
        text = resume.extract_text(filename, data)
    except ValueError as e:
        raise HTTPException(422, str(e))
    analysis = resume.analyze(text, "通用岗位")
    rid = uuid.uuid4().hex[:10]
    with open(_pr_path(rid), "w", encoding="utf-8") as f:
        json.dump({"id": rid, "filename": filename, "chars": len(text), "text": text,
                   "analysis": analysis,
                   "uploaded_at": time.strftime("%Y-%m-%d %H:%M:%S")},
                  f, ensure_ascii=False)
    return {"ok": True, "resume_id": rid, "resume": {"filename": filename, "chars": len(text),
                                                     "analysis": analysis}}


def _make_questions_from_resume(text: str, position: str, qcount: int, session: dict):
    """按简历生成题目 + 每题对应的模拟回答，写入场次（含降级标注）。"""
    gen = resume.generate_questions(text, position, qcount)
    session["questions"] = [{"idx": i, "text": q, "type": "main", "parent": None}
                            for i, q in enumerate(gen["questions"])]
    session["mock_answers"] = list(gen.get("mock_answers") or [])
    session["questions_source"] = f"resume-{gen['mode']}"
    if gen.get("note"):
        session["notes"].append(f"出题降级：{gen['note']}")


def _mock_answer_for(s: dict, qidx: int, question: str) -> str:
    """取本场第 qidx 题的演示回答：优先用创建场次时预生成的，
    动态追问/老场次则用简历文本现场规则生成，最后才回退通用样例。"""
    ma = s.get("mock_answers") or []
    if qidx < len(ma) and ma[qidx]:
        return ma[qidx]
    rtext = (s.get("resume") or {}).get("text", "")
    if rtext:
        return resume.rule_mock_answer(question, rtext)
    return mock_transcribe(qidx)[0]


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
        "agent_enabled": bool(body.get("agent_enabled", True)),
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "questions": [], "answers": [], "decisions": [], "params_snapshot": load_params(),
        "scores": None, "total": None, "cost": {"api_calls": 0, "modes": []}, "notes": [],
    }
    # 按简历出题（带 resume_id 时）；否则回退通用 mock 题
    rid = (body.get("resume_id") or "").strip()
    if rid:
        pending = _load_pending_resume(rid)
        _make_questions_from_resume(pending["text"], position, qcount, session)
        session["resume"] = {"filename": pending["filename"], "chars": pending["chars"],
                             "uploaded_at": pending["uploaded_at"],
                             "analysis": pending["analysis"], "text": pending["text"]}
        session["cost"]["api_calls"] += 1
        session["cost"]["modes"].append(f"questions-{session['questions_source']}")
    else:
        session["questions"] = [{"idx": i, "text": MOCK_QUESTIONS[i % len(MOCK_QUESTIONS)],
                                 "type": "main", "parent": None} for i in range(qcount)]
        session["questions_source"] = "default"
    save_session(session)
    return {"ok": True, "session": session}


@app.post("/api/sessions/{sid}/resume")
async def upload_resume(sid: str, file: UploadFile = File(...)):
    """上传简历/报告（pdf/docx/txt/md）→ 解析文本 → AI 分析（亮点/疑点/风险/建议追问）。

    定位：辅助面试官的前置材料分析，不做录用判断。重复上传覆盖上一次结果。
    """
    s = load_session(sid)
    filename = file.filename or ""
    data = await file.read()
    try:
        text = resume.extract_text(filename, data)
    except ValueError as e:
        raise HTTPException(422, str(e))
    analysis = resume.analyze(text, s.get("position", "通用岗位"))
    s["cost"]["api_calls"] += 1
    s["cost"]["modes"].append(f"resume-{analysis['mode']}")
    s["resume"] = {"filename": filename, "chars": len(text),
                   "uploaded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "analysis": analysis, "text": text}
    # 场次尚未开始作答时，用新简历重新出题（保证题目与简历一致）
    requestioned = False
    if s.get("state") == "created":
        qcount = len(s["questions"]) or 3
        _make_questions_from_resume(text, s.get("position", "通用岗位"), qcount, s)
        s["cost"]["api_calls"] += 1
        s["cost"]["modes"].append(f"questions-{s['questions_source']}")
        requestioned = True
    save_session(s)
    return {"ok": True, "resume": s["resume"], "requesitoned": requestioned,
            "questions": s["questions"] if requestioned else None}


@app.get("/api/sessions")
def list_sessions():
    if db.db_ok:
        try:
            return db.list_summaries()
        except Exception:  # noqa: BLE001
            pass  # 库不可用时走文件兜底
    if not os.path.isdir(SESSIONS_DIR):
        return []
    out = []
    for fn in sorted(os.listdir(SESSIONS_DIR)):
        if fn.endswith(".json"):
            try:
                with open(os.path.join(SESSIONS_DIR, fn), "r", encoding="utf-8") as f:
                    s = json.load(f)
                out.append({"id": s["id"], "position": s.get("position"), "state": s.get("state"),
                            "total": s.get("total"), "agent": s.get("agent_enabled"),
                            "questions_source": s.get("questions_source", "default"),
                            "resume": bool(s.get("resume")),
                            "ended_by": s.get("ended_by"), "ended_at": s.get("ended_at"),
                            "answered": len(s.get("answers") or []),
                            "question_count": len(s.get("questions") or []),
                            "created_at": s.get("created_at")})
            except Exception:  # noqa: BLE001
                pass
    return out


@app.get("/api/sessions/{sid}")
def get_session(sid: str):
    """候选人页初始化：返回场次状态（state / questions / answers 等）。

    前端 start() 依赖此接口加载题目；缺失会导致页面报「场次不存在」。
    """
    return load_session(sid)


@app.post("/api/sessions/{sid}/consent")
def consent(sid: str):
    s = load_session(sid)
    if s["state"] != "created":
        raise HTTPException(409, f"状态迁移非法：当前为 {s['state']}")
    s["state"] = "answering"
    save_session(s)
    # 候选人页 start() 会把响应直接当场次对象使用（读 state/questions/answers），
    # 因此返回结构与 GET /api/sessions/{sid} 保持一致。
    return s


@app.post("/api/sessions/{sid}/end")
def end_session(sid: str, by: str = "interviewer"):
    """结束本场面试。

    by=interviewer：面试官主动结束（候选人页轮询到后自动显示结束页，即"通知面试者结束"）。
    by=candidate：候选人提前交卷结束。
    两种情况都把状态推进到 scoring，面试官仍可点「生成报告」完成评分。
    """
    s = load_session(sid)
    if s["state"] == "done":
        raise HTTPException(409, "本场已生成报告，无需再结束")
    by = by if by in ("interviewer", "candidate") else "interviewer"
    s["ended_by"] = by
    s["ended_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    s["state"] = "scoring"
    who = "面试官" if by == "interviewer" else "候选人"
    s["notes"].append(f"本场由{who}主动结束（{s['ended_at']}），已作答 {len(s['answers'])}/{len(s['questions'])} 题")
    save_session(s)
    return {"ok": True, "state": s["state"], "ended_by": by, "ended_at": s["ended_at"],
            "answered": len(s["answers"]), "question_count": len(s["questions"])}


# ---------------- 实时转写 WebSocket 桥接 ----------------

@app.websocket("/ws/asr/{sid}")
async def ws_asr(ws: WebSocket, sid: str, q: int = 0):
    token = f"{sid}#{q}"
    await ws.accept()
    queue: asyncio.Queue = asyncio.Queue()

    async def on_event(ev):
        await queue.put(ev)

    # mock 流式使用本场「按简历+当前题生成的演示回答」，而非写死的通用样例
    mock_text = None
    try:
        s = load_session(sid)
        question = s["questions"][q]["text"] if q < len(s["questions"]) else s.get("position", "")
        mock_text = _mock_answer_for(s, q, question)
    except Exception:  # noqa: BLE001  场次不存在/题目越界时回退 realasr 默认样例
        pass

    session = realasr.make_session(token, q, on_event, mock_text=mock_text)
    mode = "paraformer-realtime" if isinstance(session, realasr.ParaformerSession) else "mock-stream"
    try:
        await session.start()
    except Exception as e:  # noqa: BLE001  Paraformer 连接失败 → mock 兜底
        session = realasr.MockRealtimeSession(token, q, on_event, mock_text=mock_text)
        mode = "mock-stream(降级)"
        await session.start()
    await ws.send_json({"type": "meta", "mode": mode})
    sender = asyncio.create_task(_pump(session, queue, ws))
    final_text = ""
    try:
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            data = msg.get("bytes")
            if data:
                await session.feed(data)
            elif msg.get("text"):
                ctrl = json.loads(msg["text"])
                if ctrl.get("type") == "stop":
                    await session.stop()
                    await queue.put({"type": "__flush__"})
                    while not queue.empty():
                        ev = queue.get_nowait()
                        if ev.get("type") == "final":
                            final_text = ev["text"]
                    if not final_text:
                        final_text = realasr.LIVE_FINAL.get(token, "")
                    await ws.send_json({"type": "final", "text": final_text})
                    break
    except WebSocketDisconnect:
        pass
    finally:
        sender.cancel()
        await session.close()
        if final_text:
            realasr.LIVE_FINAL[token] = final_text


async def _pump(session, queue: asyncio.Queue, ws: WebSocket):
    """把识别事件从队列推给前端；断线即终止。"""
    try:
        while True:
            ev = await queue.get()
            if ev.get("type") in ("partial", "final", "meta"):
                await ws.send_json(ev)
    except Exception:  # noqa: BLE001
        pass


# ---------------- 作答（实时转写优先，文件转写兜底） ----------------

@app.post("/api/sessions/{sid}/answer")
async def answer(sid: str, file: UploadFile = File(...), live_transcript: str = Form("")):
    s = load_session(sid)
    if s["state"] != "answering":
        raise HTTPException(409, f"状态迁移非法：当前为 {s['state']}，请先确认知情同意")
    qidx = len(s["answers"])
    if qidx >= len(s["questions"]):
        raise HTTPException(409, "所有题目已作答完毕，请调用 /finish 生成报告")
    q = s["questions"][qidx]
    question = q["text"]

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

    # ① 转写：实时流结果优先（P2 主链路），为空时退回"录完再转写"（P1 兜底链路）
    live = (live_transcript or "").strip()
    if live:
        transcript, t_meta = live, {"mode": "realtime-stream", "api_calls": 0}
    else:
        try:
            transcript, t_meta = transcribe(media_path, qidx, question)
        except Exception as e:  # noqa: BLE001
            transcript, t_meta = "", {"mode": "mock", "api_calls": 0,
                                      "降级说明": f"转写异常：{type(e).__name__}: {e}"}
    if not transcript.strip() or t_meta.get("mode") == "mock":
        # 无 ASR 能力（如智谱渠道）时，用本场按简历/题目预生成的演示回答替换写死样例
        transcript = _mock_answer_for(s, qidx, question)
    if not transcript.strip():
        raise HTTPException(422, "转写结果为空（异常兜底）：请检查设备后重答本题，本题不计入评分")

    # ② 视觉观察（视频才有）
    visual, v_meta, kind = None, {"mode": "no-visual", "api_calls": 0}, "audio"
    if ext in VIDEO_EXT:
        kind = "video"
        try:
            frames, duration = core.extract_frames_from_video(media_path, 10.0)
            if core.API_KEY:
                visual, v_meta = core.call_vlm(frames)
            else:
                visual, v_meta = core.mock_analysis(frames)
            v_meta["duration"] = duration
        except ValueError as e:
            if "无法打开" in str(e) or "时长为 0" in str(e):
                raise HTTPException(422, f"上传文件不是有效视频（异常兜底）：{e}；本题不计入，请重新录制")
            visual, v_meta = None, {"mode": "no-visual", "api_calls": 0, "降级说明": str(e)}

    # ③ 追问 Agent 决策（答完当前题后；对追问再追问一次即封顶）
    is_followup = q["type"] != "main"
    followups = sum(1 for x in s["questions"] if x["type"] == "followup" and x["parent"] == qidx)
    decision = agent.decide(transcript, question, is_followup, followups, s.get("agent_enabled", True))
    s["decisions"].append({"qidx": qidx, "action": decision["action"], "reason": decision["reason"]})
    s["cost"]["api_calls"] += 1  # Agent 决策调用计 1 次（LLM 或规则皆计入，规则不计费）

    # ④ 按 Agent 决策动态追加题目：紧跟当前题之后插入（保证追问先于后续主题），封顶保护
    appended = None
    if len(s["questions"]) < MAX_TOTAL_QUESTIONS:
        new_q = None
        if decision["action"] == "follow_up" and not is_followup and followups == 0:
            new_q = {"text": decision["question"], "type": "followup", "parent": qidx}
            appended = "followup"
        elif decision["action"] == "switch" and not is_followup:
            new_q = {"text": decision["question"], "type": "switch", "parent": qidx}
            appended = "switch"
        if new_q:
            s["questions"].insert(qidx + 1, dict(new_q))
            for i, qq in enumerate(s["questions"]):
                qq["idx"] = i  # 重新编号（qidx 以位置计）

    record = {"qidx": qidx, "question": question, "qtype": q["type"],
              "transcript": transcript, "transcript_source": t_meta.get("mode"),
              "transcribe_meta": t_meta, "visual": visual, "visual_meta": v_meta,
              "media_kind": kind, "media_file": os.path.basename(media_path),
              "agent_action": decision["action"]}
    s["answers"].append(record)
    s["cost"]["api_calls"] += t_meta.get("api_calls", 0) + v_meta.get("api_calls", 0)
    for m in (t_meta, v_meta):
        if m.get("mode") and m["mode"] != "no-visual":
            s["cost"]["modes"].append(m["mode"])
        if m.get("降级说明"):
            s["notes"].append(f"第{qidx+1}题 {m['降级说明']}")

    next_qidx = qidx + 1
    if next_qidx >= len(s["questions"]):
        s["state"] = "scoring"
        s.setdefault("ended_by", "candidate")   # 答完最后一题 = 候选人自然交卷
        s.setdefault("ended_at", time.strftime("%Y-%m-%d %H:%M:%S"))
    save_session(s)
    nq = s["questions"][next_qidx] if next_qidx < len(s["questions"]) else None
    return {"ok": True, "answered": qidx + 1,
            "total_questions": len(s["questions"]),
            "agent": {"action": decision["action"], "reason": decision["reason"], "appended": appended},
            "next_question": nq["text"] if nq else None,
            "next_type": nq["type"] if nq else None,
            "finished": next_qidx >= len(s["questions"]),
            "transcript_preview": transcript[:80],
            "transcript_source": t_meta.get("mode")}


@app.post("/api/sessions/{sid}/finish")
def finish(sid: str):
    s = load_session(sid)
    if s["state"] != "scoring":
        raise HTTPException(409, f"状态迁移非法：当前为 {s['state']}，需完成全部作答后才能生成报告")
    params = s["params_snapshot"]
    scores = {}
    for p in params:
        if not p.get("enabled", True):
            continue
        if p["id"] == "visual":
            if not any(a.get("visual") for a in s["answers"]):
                scores[p["id"]] = None
                continue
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
    s["scores"], s["total"], s["skipped_dims"] = scores, total, skipped
    s["state"] = "done"
    rpt_dir = os.path.join(SESSIONS_DIR, sid)
    os.makedirs(rpt_dir, exist_ok=True)
    with open(os.path.join(rpt_dir, "report.md"), "w", encoding="utf-8") as f:
        f.write(render_session_report(s))
    save_session(s)
    return {"ok": True, "total": total, "skipped_dims": skipped,
            "report_url": f"/api/sessions/{sid}/report"}


@app.get("/api/sessions/{sid}/report")
def get_report(sid: str):
    path = os.path.join(SESSIONS_DIR, sid, "report.md")
    if not os.path.isfile(path):
        raise HTTPException(404, "报告尚未生成")
    return FileResponse(path, media_type="text/markdown", filename=f"AI面试分析报告-{sid}.md")


def render_session_report(s) -> str:
    L = [f"# AI 面试分析报告（场次 {s['id']}）", ""]
    src_label = {"resume-llm": "按简历 AI 出题", "resume-rule": "按简历规则出题（降级）",
                 "default": "通用默认题"}.get(s.get("questions_source"), s.get("questions_source", ""))
    L.append(f"> 岗位：{s['position']} ｜ 题目数：{len(s['questions'])}（含动态追问/换题；来源：{src_label}） ｜ "
             f"有效作答：{len(s['answers'])} ｜ 追问 Agent：{'启用' if s.get('agent_enabled') else '关闭'}  ")
    L.append(f"> 生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}  |  API 调用：{s['cost']['api_calls']} 次  ")
    if s.get("ended_by"):
        end_who = {"interviewer": "面试官主动结束", "candidate": "候选人交卷结束"}.get(
            s["ended_by"], s["ended_by"])
        L.append(f"> 结束方式：{end_who}（{s.get('ended_at', '—')}）；"
                 f"作答 {len(s['answers'])}/{len(s['questions'])} 题  ")
    L.append("> 定位声明：本报告为辅助面试官的分析观察与建议，**不作为录用决策依据**；风险提示需人工复核。")
    L.append("")
    if s.get("resume"):
        ra = s["resume"]["analysis"]
        L.append(f"## 简历/材料分析（{s['resume']['filename']}，{s['resume']['chars']} 字符）")
        L.append("")
        if ra.get("summary"):
            L.append(f"**一句话画像**：{ra['summary']}")
        for title, key in (("亮点", "highlights"), ("疑点（建议当面核实）", "doubts"),
                           ("风险提示（需人工复核）", "risks"), ("建议追问", "followups")):
            items = ra.get(key) or []
            if not items:
                continue
            L.append("")
            L.append(f"**{title}**：")
            for it in items:
                L.append(f"- {it}")
        if ra.get("note"):
            L.append("")
            L.append(f"> ⚠️ {ra['note']}")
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
    if s.get("skipped_dims"):
        L.append("")
        L.append(f"> 未计入加权：{'、'.join(s['skipped_dims'])}（本场未采集到足够信号，宁缺毋滥）")
    L.append("")
    L.append("## 二、追问 Agent 决策记录")
    L.append("")
    L.append("| 题目序号 | 决策 | 理由 |")
    L.append("|---|---|---|")
    for d in s.get("decisions", []):
        L.append(f"| 第 {d['qidx']+1} 题 | {d['action']} | {d['reason']} |")
    L.append("")
    L.append("## 三、逐题作答与观察")
    for a in s["answers"]:
        L.append("")
        tag = {"main": "", "followup": "【Agent 追问】", "switch": "【Agent 换题】"}.get(a.get("qtype", "main"), "")
        L.append(f"### 第 {a['qidx']+1} 题 {tag}：{a['question']}")
        L.append("")
        L.append(f"**转写**（来源：{a.get('transcript_source','')}）：{a['transcript'][:300]}")
        if a.get("visual"):
            L.append("")
            L.append("**视觉观察**：")
            for r in a["visual"].get("观察记录", []):
                L.append(f"- {r.get('时间点','')}｜{r.get('类别','')}｜{r.get('描述','')}（置信度 {r.get('置信度','')}）")
            if a["visual"].get("风险提示"):
                L.append("")
                L.append("**风险提示（仅提示，需人工复核）**：" + "；".join(a["visual"]["风险提示"]))
    L.append("")
    L.append("## 四、分析建议（给面试官）")
    L.append("")
    for p in s["params_snapshot"]:
        sc = (s.get("scores") or {}).get(p["id"])
        if p.get("enabled", True) and sc:
            bar = "重点关注" if sc["score"] < 55 else ("表现较好" if sc["score"] >= 75 else "正常范围")
            L.append(f"- **{p['name']}（{sc['score']} 分，{bar}）**：{sc.get('comment','')[:120]}")
    if s.get("notes"):
        L.append("")
        L.append("## 五、降级与异常记录")
        for n in s["notes"]:
            L.append(f"- {n}")
    L.append("")
    L.append("## 成本核算")
    L.append("")
    L.append(f"- API 调用总次数：{s['cost']['api_calls']} 次")
    L.append(f"- 调用模式记录：{'、'.join(dict.fromkeys(s['cost']['modes'])) or '无'}")
    return "\n".join(L)


def _md_inline(text: str) -> str:
    """行内 Markdown：转义 → 加粗/行内代码。报告内容含候选人文本，必须先转义防 XSS。"""
    t = html.escape(text)
    t = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)
    t = re.sub(r"`(.+?)`", r"<code>\1</code>", t)
    return t


def md_to_html(md: str) -> str:
    """极简 Markdown→HTML，只覆盖报告实际用到的语法，避免引入第三方依赖。"""
    out, lines, i = [], md.split("\n"), 0
    while i < len(lines):
        line = lines[i].rstrip()
        if not line.strip():
            i += 1
            continue
        if line.startswith("|") and i + 1 < len(lines) and re.match(r"^\|[\s\-:|]+\|$", lines[i + 1].strip()):
            head = [c.strip() for c in line.strip().strip("|").split("|")]
            i += 2
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            out.append("<table><thead><tr>" + "".join(f"<th>{_md_inline(c)}</th>" for c in head) + "</tr></thead><tbody>")
            for r in rows:
                out.append("<tr>" + "".join(f"<td>{_md_inline(c)}</td>" for c in r) + "</tr>")
            out.append("</tbody></table>")
            continue
        m = re.match(r"^(#{1,4})\s+(.*)$", line)
        if m:
            level = len(m.group(1))
            out.append(f"<h{level}>{_md_inline(m.group(2))}</h{level}>")
            i += 1
            continue
        if line.lstrip().startswith("> "):
            quote = []
            while i < len(lines) and lines[i].lstrip().startswith(">"):
                quote.append(lines[i].lstrip().lstrip(">").strip())
                i += 1
            out.append("<blockquote>" + "<br>".join(_md_inline(q) for q in quote if q) + "</blockquote>")
            continue
        if line.lstrip().startswith("- "):
            items = []
            while i < len(lines) and lines[i].lstrip().startswith("- "):
                items.append(lines[i].lstrip()[2:])
                i += 1
            out.append("<ul>" + "".join(f"<li>{_md_inline(x)}</li>" for x in items) + "</ul>")
            continue
        para = [line]
        i += 1
        while i < len(lines) and lines[i].strip() and not re.match(r"^(#{1,4}\s|\||>|-\s)", lines[i].lstrip()):
            para.append(lines[i].strip())
            i += 1
        out.append("<p>" + " ".join(_md_inline(p) for p in para) + "</p>")
    return "\n".join(out)


@app.get("/view/{sid}", response_class=HTMLResponse)
def view_report(sid: str):
    """浏览器直接预览报告（不下载）。下载仍走 /api/sessions/{sid}/report。"""
    path = os.path.join(SESSIONS_DIR, sid, "report.md")
    if not os.path.isfile(path):
        raise HTTPException(404, "报告尚未生成")
    with open(path, "r", encoding="utf-8") as f:
        body = md_to_html(f.read())
    return HTMLResponse(f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>AI 面试分析报告 · {html.escape(sid)}</title>
<style>
body{{font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;max-width:900px;margin:32px auto;padding:0 20px;color:#2c2c2a;line-height:1.7}}
h1{{font-size:26px;border-bottom:2px solid #e5e5e5;padding-bottom:10px}}
h2{{font-size:20px;margin-top:32px;border-bottom:1px solid #eee;padding-bottom:6px}}
h3{{font-size:16px;margin-top:24px}}
table{{border-collapse:collapse;width:100%;margin:14px 0;font-size:14px}}
th,td{{border:1px solid #ddd;padding:8px 10px;text-align:left;vertical-align:top}}
th{{background:#f5f5f3}}
blockquote{{background:#faf9f5;border-left:3px solid #888780;padding:10px 14px;margin:12px 0;color:#5f5e5a;font-size:14px}}
code{{background:#f1efe8;padding:1px 5px;border-radius:4px;font-size:13px}}
.toolbar{{margin-bottom:18px}} .toolbar a{{display:inline-block;background:#185fa5;color:#fff;text-decoration:none;padding:8px 16px;border-radius:6px;font-size:14px}}
.muted{{color:#888780;font-size:13px}}
</style></head><body>
<div class="toolbar"><a href="/api/sessions/{html.escape(sid)}/report">下载 .md 报告</a>　<a href="/">返回面试官台</a></div>
{body}
<p class="muted">本报告为辅助面试官的分析观察与建议，不作为录用决策依据。</p>
</body></html>""")


@app.get("/", response_class=HTMLResponse)
def index():
    return HTMLResponse(open(os.path.join(BASE_DIR, "static", "index.html"), "rb").read().decode("utf-8"))


@app.get("/candidate", response_class=HTMLResponse)
def candidate():
    return HTMLResponse(open(os.path.join(BASE_DIR, "static", "candidate.html"), "rb").read().decode("utf-8"))


@app.get("/api/status")
def status():
    return {"realtime_asr": bool(ai_config.DASHSCOPE_KEY), "vlm_ready": bool(core.API_KEY),
            "scoring_ready": bool(scoring.API_KEY), "agent_ready": bool(agent.API_KEY),
            "provider": ai_config.PROVIDER, "model": ai_config.LLM_MODEL,
            "vlm_model": ai_config.VLM_MODEL, "asr_model": ai_config.ASR_MODEL,
            "db": ("mysql" if db.db_ok else "file"),
            "db_detail": DB_STATUS}


# ---------------- P3：成本统计 ----------------

def _est_unit_price(mode: str) -> float:
    """按调用模式估算单价（元/次）。粗略口径，仅用于 demo 成本感知，非账单。"""
    m = mode.lower()
    if m.startswith("mock") or m == "paraformer-realtime":
        return 0.0  # mock / 本地兜底不计费
    if "vl" in m or "vision" in m:
        return 0.02  # 视觉模型单次（多图输入）估算
    if "asr" in m or "sensevoice" in m or "whisper" in m:
        return 0.005  # 语音转写单次估算
    return 0.01  # 文本 LLM 单次估算


@app.get("/api/costs")
def cost_stats():
    """汇总全部场次的 API 调用与成本估算（P3 验收项）。"""
    if not os.path.isdir(SESSIONS_DIR):
        return {"sessions_total": 0, "finished": 0, "api_calls_total": 0,
                "paid_calls": 0, "estimated_cost_yuan": 0, "mode_counts": {}, "per_session": []}
    per, mode_counts = [], {}
    calls_total, finished = 0, 0
    for fn in sorted(os.listdir(SESSIONS_DIR)):
        if not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(SESSIONS_DIR, fn), "r", encoding="utf-8") as f:
                s = json.load(f)
        except Exception:  # noqa: BLE001
            continue
        cost = s.get("cost", {})
        calls = cost.get("api_calls", 0)
        modes = cost.get("modes", [])
        calls_total += calls
        for m in modes:
            mode_counts[m] = mode_counts.get(m, 0) + 1
        if s.get("state") == "done":
            finished += 1
        per.append({"id": s.get("id"), "position": s.get("position"), "state": s.get("state"),
                    "created_at": s.get("created_at"), "agent": s.get("agent_enabled"),
                    "api_calls": calls, "modes": sorted(set(modes))})
    paid_calls = sum(n for m, n in mode_counts.items() if _est_unit_price(m) > 0)
    estimated = round(sum(n * _est_unit_price(m) for m, n in mode_counts.items()), 4)
    return {"sessions_total": len(per), "finished": finished, "api_calls_total": calls_total,
            "paid_calls": paid_calls, "estimated_cost_yuan": estimated,
            "unit_price_note": "估算口径：文本LLM ¥0.01/次、视觉 ¥0.02/次、转写 ¥0.005/次；mock 不计费。非官方账单，仅作成本感知。",
            "mode_counts": mode_counts, "per_session": per}


@app.get("/costs", response_class=HTMLResponse)
def costs_page():
    return HTMLResponse(open(os.path.join(BASE_DIR, "static", "costs.html"), "rb").read().decode("utf-8"))
