# -*- coding: utf-8 -*-
"""本地验证智谱渠道：完整流程 + 确认评分走真实 LLM（非 mock）。"""
import json
import os
import subprocess
import time
import urllib.request

KEY = os.environ.get("ZHIPU_API_KEY", "")
if not KEY:
    raise SystemExit("请先设置 ZHIPU_API_KEY 环境变量（Windows: set ZHIPU_API_KEY=你的Key）")
BASE = "http://127.0.0.1:8303"
op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
py = r"C:/Users/20393/.workbuddy/binaries/python/envs/default/Scripts/python.exe"
CWD = r"D:/AI智能面试Demo/p2-realtime-agent"


def J(req):
    return json.loads(op.open(req, timeout=180).read().decode("utf-8"))


def main():
    env = dict(os.environ)
    env["ZHIPU_API_KEY"] = KEY
    env["LLM_API_KEY"] = ""  # 屏蔽失效的硅基流动 Key，验证 zhipu 优先
    p = subprocess.Popen(
        [py, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", "8303"],
        cwd=CWD, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(40):
            try:
                op.open(BASE + "/api/status", timeout=2)
                break
            except Exception:
                time.sleep(0.5)
        st = J(urllib.request.Request(BASE + "/api/status"))
        print("status:", st)

        body = json.dumps({"position": "智谱渠道验证", "question_count": 2,
                           "agent_enabled": True}, ensure_ascii=False).encode("utf-8")
        d = J(urllib.request.Request(BASE + "/api/sessions", data=body, method="POST",
                                     headers={"Content-Type": "application/json; charset=utf-8"}))
        sid = d["session"]["id"]
        print("场次:", sid)
        J(urllib.request.Request(BASE + "/api/sessions/" + sid + "/consent",
                                 data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json"}))
        video = r"D:/AI智能面试Demo/p0-frame-analysis/test_video.mp4"
        data = open(video, "rb").read()
        lives = [
            "我负责过校园二手交易小程序的产品设计，背景是闲置流转效率低，我拆解了发布流程从七步砍到三步，上线后转化率从40%提升到72%，并复盘沉淀成团队文档，后来被两个新项目复用",
            "遇到分歧我会先对齐目标和数据口径，然后设计两周的小范围试点，用每周节省的人工小时数等指标说服团队全量推广，全程留文档便于复盘",
        ]
        for i in range(6):
            B = "----Bx9"
            b = b""
            b += ('--' + B + '\r\nContent-Disposition: form-data; name="file"; filename="answer.webm"\r\nContent-Type: video/webm\r\n\r\n').encode() + data + b'\r\n'
            b += ('--' + B + '\r\nContent-Disposition: form-data; name="live_transcript"\r\n\r\n').encode() + lives[i % 2].encode("utf-8") + b'\r\n'
            b += ('--' + B + '--\r\n').encode()
            a = J(urllib.request.Request(BASE + "/api/sessions/" + sid + "/answer", data=b,
                                         method="POST",
                                         headers={"Content-Type": "multipart/form-data; boundary=" + B}))
            print("第%d题 agent=%s finished=%s" % (i + 1, a["agent"]["action"], a["finished"]))
            if a["finished"]:
                break
        f = J(urllib.request.Request(BASE + "/api/sessions/" + sid + "/finish", data=b"{}",
                                     method="POST", headers={"Content-Type": "application/json"}))
        print("总分:", f["total"], "| 跳过维度:", f["skipped_dims"], "| 报告:", f["report_url"])
        rep = op.open(BASE + f["report_url"], timeout=15).read().decode("utf-8")
        for line in rep.splitlines():
            ls = line.strip()
            if ("调用模式" in ls or "评分模式" in ls or "降级" in ls
                    or "LLM" in ls[:40] or "mock" in ls[:60]):
                print("报告行:", ls[:130])
        print("LOCAL_ZHIPU_OK sid=" + sid)
    finally:
        p.terminate()
        try:
            p.wait(timeout=5)
        except Exception:
            p.kill()


if __name__ == "__main__":
    main()
