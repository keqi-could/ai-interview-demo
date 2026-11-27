# -*- coding: utf-8 -*-
"""P2 端到端验证：WS mock 流式转写 → 短回答触发追问 → 追问后换题/继续 → 评分报告。"""
import asyncio
import json
import shutil
import urllib.request

from websockets.sync.client import connect

BASE = "http://115.159.59.212:8302"
WS = "ws://115.159.59.212:8302"
BOUNDARY = "----wbtest123"


def api(method, path, body=None, raw=False):
    req = urllib.request.Request(BASE + path, method=method)
    if body is not None:
        req.data = json.dumps(body).encode()
        req.add_header("Content-Type", "application/json")
    try:
        r = urllib.request.urlopen(req, timeout=120)
        return r.status, (r.read() if raw else json.loads(r.read().decode("utf-8")))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def upload(path, file_path, filename="answer.webm", live=""):
    body = (f"--{BOUNDARY}\r\nContent-Disposition: form-data; name=\"file\"; "
            f"filename=\"{filename}\"\r\nContent-Type: video/webm\r\n\r\n").encode()
    with open(file_path, "rb") as f:
        body += f.read()
    body += b"\r\n"
    body += (f"--{BOUNDARY}\r\nContent-Disposition: form-data; name=\"live_transcript\"\r\n\r\n{live}\r\n").encode()
    body += f"--{BOUNDARY}--\r\n".encode()
    req = urllib.request.Request(BASE + path, data=body, method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={BOUNDARY}"})
    try:
        r = urllib.request.urlopen(req, timeout=180)
        return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def test_ws(sid, qidx, pcm_bytes):
    """模拟浏览器：上行 PCM → 收 partial → 发 stop → 收 final。"""
    finals, partials, mode = [], [], ""
    with connect(f"{WS}/ws/asr/{sid}?q={qidx}") as ws:
        meta = json.loads(ws.recv(timeout=10))
        mode = meta.get("mode")
        for _ in range(5):
            ws.send(pcm_bytes)
            try:
                ev = json.loads(ws.recv(timeout=6))
                (partials if ev["type"] == "partial" else finals).append(ev.get("text", ""))
            except Exception:
                break
        ws.send(json.dumps({"type": "stop"}))
        try:
            ev = json.loads(ws.recv(timeout=10))
            if ev["type"] == "final":
                finals.append(ev["text"])
        except Exception:
            pass
    return mode, len(partials), (finals[-1] if finals else "")


print("== 1. 清空旧场次 ==")
shutil.rmtree(r"D:\AI智能面试Demo\p2-realtime-agent\sessions", ignore_errors=True)
__import__("os").makedirs(r"D:\AI智能面试Demo\p2-realtime-agent\sessions", exist_ok=True)

print("== 2. 创建场次（Agent 开启）并知情同意 ==")
c, d = api("POST", "/api/sessions", {"position": "AI 产品实习生", "question_count": 2, "agent_enabled": True})
sid = d["session"]["id"]
print("创建:", c, sid)
api("POST", f"/api/sessions/{sid}/consent", {})

print("== 3. WS 实时转写（mock 流式） ==")
pcm = b"\x00\x00" * 3200  # 模拟 PCM 帧（mock 模式不消费内容）
mode, npart, final = test_ws(sid, 0, pcm)
print(f"模式: {mode} | 收到 partial {npart} 条 | final 长度: {len(final)}")

print("== 4. 第1题作答：短回答 → 期望触发追问 ==")
c, d = upload(f"/api/sessions/{sid}/answer", r"D:\AI智能面试Demo\p0-frame-analysis\test_video.mp4",
              live="我说了很多但都很笼统没有数据没有细节就是大概做了一下")
print("提交:", c, "| 来源:", d.get("transcript_source"), "| Agent:", d["agent"]["action"], "| 追加题目:", d["agent"]["appended"])
print("Agent 理由:", d["agent"]["reason"][:60])
print("下一题:", d["next_question"][:40], "| 类型:", d["next_type"])

print("== 5. 第2题（追问）作答：充分回答 → 期望 next，下一题回到主题2 ==")
c, d = upload(f"/api/sessions/{sid}/answer", r"D:\AI智能面试Demo\p0-frame-analysis\test_video.mp4",
              live="我具体负责了发布流程的改版：背景是转化率低，我拆解了七步表单，砍到三步，上线后转化率从40%提升到72%，并做了复盘沉淀到团队文档，结果被后续两个项目复用")
print("提交:", c, "| Agent:", d["agent"]["action"], "| 下一题:", (d["next_question"] or "")[:40], "| 类型:", d.get("next_type"))

print("== 6. 第3题（主题2）作答：含'不了解' → 期望换题(switch) ==")
c, d = upload(f"/api/sessions/{sid}/answer", r"D:\AI智能面试Demo\p0-frame-analysis\test_video.mp4",
              live="这个困难我不太了解，可能大概是团队一起解决的吧，我记不太清了")
print("提交:", c, "| Agent:", d["agent"]["action"], "| 追加:", d["agent"]["appended"], "| 下一题类型:", d.get("next_type"))

print("== 7. 第4题（换题）作答 → 结束 ==")
c, d = upload(f"/api/sessions/{sid}/answer", r"D:\AI智能面试Demo\p0-frame-analysis\test_video.mp4",
              live="我会先做调研选型，定义衡量指标比如每周节省的人工小时数，小范围试点两周，用数据说服团队再全量推广，过程中每一步都记录文档方便复盘")
print("提交:", c, "| finished:", d.get("finished"), "| 总题数:", d.get("total_questions"))

print("== 8. 评分与报告 ==")
c, d = api("POST", f"/api/sessions/{sid}/finish")
print("评分:", c, "| 综合分:", d.get("total"))
c, d = api("GET", f"/api/sessions/{sid}/report", raw=True)
report = d.decode("utf-8", errors="replace")
for kw in ["综合得分", "追问 Agent 决策记录", "Agent 追问", "Agent 换题", "realtime-stream", "维度评分", "成本核算"]:
    print("  报告含「" + kw + "」:", kw in report)
print("  决策记录行:", report.count("| follow_up |") + report.count("| switch |") + report.count("| next |"))

print("== 9. Agent 关闭的场次：不应追加题目 ==")
c, d = api("POST", "/api/sessions", {"position": "对照组", "question_count": 1, "agent_enabled": False})
sid2 = d["session"]["id"]
api("POST", f"/api/sessions/{sid2}/consent", {})
c, d = upload(f"/api/sessions/{sid2}/answer", r"D:\AI智能面试Demo\p0-frame-analysis\test_video.mp4", live="我不知道")
print("提交:", c, "| Agent 动作:", d["agent"]["action"], "| 追加:", d["agent"]["appended"], "| finished:", d.get("finished"))
