# -*- coding: utf-8 -*-
"""端到端验证：实时转写 mock 内容 = 本场按简历+题目生成的演示回答，不再是写死的二手平台。"""
import asyncio
import json
import urllib.request

import websockets

BASE = "http://127.0.0.1:8302"
WS_BASE = "ws://127.0.0.1:8302"
RESUME_ID = "9cb877b856"   # 已在 uploads 的真实简历 pending 记录


def call(method, path, data=None, raw=None, headers=None):
    h = dict(headers or {})
    body = None
    if raw is not None:
        body = raw
    elif data is not None:
        body = json.dumps(data).encode("utf-8")
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=body, headers=h, method=method)
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read().decode("utf-8"))


def banned(text):
    return any(k in text for k in ["二手", "闲置物品", "校园二手", "拆了三个核"])


async def ws_probe(sid, q):
    """连 WS，收集前几段 partial + meta，返回 (mode, 文本)。"""
    url = f"{WS_BASE}/ws/asr/{sid}?q={q}"
    mode, texts = "", []
    async with websockets.connect(url) as ws:
        try:
            for _ in range(4):
                d = json.loads(await asyncio.wait_for(ws.recv(), timeout=6))
                if d["type"] == "meta":
                    mode = d.get("mode", "")
                elif d["type"] in ("partial", "final"):
                    texts.append(d["text"])
        except asyncio.TimeoutError:
            pass
        await ws.send(json.dumps({"type": "stop"}))
        try:
            d = json.loads(await asyncio.wait_for(ws.recv(), timeout=4))
            if d["type"] == "final":
                texts.append(d["text"])
        except asyncio.TimeoutError:
            pass
    return mode, "\n".join(texts)


def main():
    # ① 带简历创建场次
    s = call("POST", "/api/sessions", data={"position": "AI 产品经理实习生",
             "question_count": 3, "resume_id": RESUME_ID})["session"]
    sid = s["id"]
    print("① 场次:", sid, "| 来源:", s["questions_source"])
    print("   题目1:", s["questions"][0]["text"])
    ma = s.get("mock_answers") or []
    print("   预生成演示回答数:", len(ma), "| 回答1:", ma[0][:70] if ma else "无")
    assert len(ma) == 3, "场次未存演示回答"
    assert not banned("".join(ma)), "演示回答仍含二手平台"
    assert any(k in "".join(ma) for k in ["mini-agent", "Trea", "OpenClaw"]), "演示回答未引用简历"

    # ② 实时转写 WS：q=0 / q=1 拿到的文本应与预生成回答一致
    for q in (0, 1):
        mode, text = asyncio.run(ws_probe(sid, q))
        print(f"② WS q={q} mode={mode} | 片段: {text[:60]!r}")
        assert "mock" in mode, f"q={q} 未走 mock 流式"
        assert not banned(text), f"q={q} 实时转写仍出现二手平台！"
        assert ma[q][:12] in text, f"q={q} 实时转写不是本场预生成的回答！"

    # ③ 兜底文件转写（无 live_transcript）：应同样被替换为动态回答
    call("POST", f"/api/sessions/{sid}/consent")
    boundary = "----wbtest456"
    parts = [
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"answer.mp3\"\r\nContent-Type: audio/mpeg\r\n\r\n".encode(),
        b"FAKE-AUDIO-FOR-MOCK-TEST",
        f"\r\n--{boundary}--\r\n".encode(),
    ]
    ans = call("POST", f"/api/sessions/{sid}/answer", raw=b"".join(parts),
               headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    full = call("GET", f"/api/sessions/{sid}")
    tr = full["answers"][0]["transcript"]
    print("③ 文件转写兜底 text:", tr[:70])
    assert not banned(tr), "兜底转写仍出现二手平台！"
    assert ma[0][:12] in tr, "兜底转写不是本场预生成的回答！"
    print("④ /answer 返回:", ans.get("transcript_source"), "| 下一题:", (ans.get("next_question") or "")[:40])
    print("\n全部验证通过 ✅  测试场次:", sid)


if __name__ == "__main__":
    main()
