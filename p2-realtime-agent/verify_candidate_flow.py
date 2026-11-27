# -*- coding: utf-8 -*-
"""候选人页完整链路回归：模拟 candidate.html start()/upload() 的前后端契约。

验证点：
1. GET /api/sessions/{sid}      -> 200 且含 state/questions/answers（start 第1步）
2. POST consent                 -> 响应本身含 state=='answering'（start 第2步）
3. 逐题 POST answer + GET 单场次 -> answers 递增、agent 决策、finished
4. finish + report              -> 200
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

BASE = os.environ.get("VBASE", "http://127.0.0.1:8303")
PY = r"C:/Users/20393/.workbuddy/binaries/python/envs/default/Scripts/python.exe"
CWD = r"D:/AI智能面试Demo/p2-realtime-agent"
VIDEO = r"D:/AI智能面试Demo/p0-frame-analysis/test_video.mp4"
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def J(req):
    return json.loads(opener.open(req, timeout=120).read().decode("utf-8"))


def main():
    print("测试视频存在:", os.path.isfile(VIDEO))
    spawn = os.environ.get("VSPAWN", "1") == "1"
    p = None
    if spawn:
        p = subprocess.Popen(
            [PY, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", "8303"],
            cwd=CWD, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        if spawn:
            for _ in range(40):
                try:
                    opener.open(BASE + "/api/status", timeout=2)
                    break
                except Exception:
                    time.sleep(0.5)

        body = json.dumps({"position": "候选人链路回归", "question_count": 2,
                           "agent_enabled": True}, ensure_ascii=False).encode("utf-8")
        d = J(urllib.request.Request(BASE + "/api/sessions", data=body, method="POST",
                headers={"Content-Type": "application/json; charset=utf-8"}))
        sid = d["session"]["id"]
        print("创建场次:", sid)

        s = J(urllib.request.Request(BASE + "/api/sessions/" + sid))
        print("start() 第1步 GET 单场次:", s["state"], "| 题数", len(s["questions"]))

        s2 = J(urllib.request.Request(BASE + "/api/sessions/" + sid + "/consent",
                data=b"{}", method="POST",
                headers={"Content-Type": "application/json"}))
        print("start() 第2步 consent 返回 state:", s2.get("state"),
              "| 题目数:", len(s2.get("questions", [])))
        assert s2.get("state") == "answering", "consent 契约不匹配（前端会读到 undefined）"

        def answer(live):
            B = "----Bx9"
            with open(VIDEO, "rb") as f:
                data = f.read()
            b = (("--" + B + '\r\nContent-Disposition: form-data; name="file"; '
                 'filename="answer.webm"\r\nContent-Type: video/webm\r\n\r\n')
                .encode() + data + b"\r\n")
            b += (("--" + B + '\r\nContent-Disposition: form-data; '
                  'name="live_transcript"\r\n\r\n').encode()
                  + live.encode("utf-8") + b"\r\n")
            b += ("--" + B + "--\r\n").encode()
            return J(urllib.request.Request(
                BASE + "/api/sessions/" + sid + "/answer", data=b, method="POST",
                headers={"Content-Type": "multipart/form-data; boundary=" + B}))

        lives = [
            "我负责过发布流程改版，背景是转化率低，我拆解七步表单砍到三步，"
            "上线后转化率从40%提升到72%，并复盘沉淀到团队文档",
            "遇到分歧时我先对齐目标和数据口径，再小范围试点两周，"
            "用每周节省的人工小时数说服团队全量推广，过程全部留文档",
        ]
        for i in range(8):
            a = answer(lives[i % 2])
            st = J(urllib.request.Request(BASE + "/api/sessions/" + sid))
            print("  第%d题 -> agent=%s finished=%s 已答=%d 状态=%s"
                  % (i + 1, a["agent"]["action"], a["finished"],
                     len(st["answers"]), st["state"]))
            if a["finished"]:
                break

        J(urllib.request.Request(BASE + "/api/sessions/" + sid + "/finish",
          data=b"{}", method="POST", headers={"Content-Type": "application/json"}))
        r = opener.open(BASE + "/api/sessions/" + sid + "/report", timeout=15)
        print("报告导出:", r.status, "| 字节", len(r.read()))
        print("CANDIDATE_FLOW_OK sid=" + sid)
    finally:
        if p:
            p.terminate()
            try:
                p.wait(timeout=5)
            except Exception:
                p.kill()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
