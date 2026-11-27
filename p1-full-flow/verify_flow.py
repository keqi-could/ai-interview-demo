# -*- coding: utf-8 -*-
"""P1 端到端验证：创建场次→同意→逐题上传视频作答→评分→报告；再验证参数增删与异常兜底。"""
import io
import json
import shutil
import urllib.request

BASE = "http://127.0.0.1:8301"
BOUNDARY = "----wbtest123"


def api(method, path, body=None, raw=False):
    req = urllib.request.Request(BASE + path, method=method)
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        req.add_header("Content-Type", "application/json")
    req.data = data
    try:
        r = urllib.request.urlopen(req, timeout=120)
        return r.status, (r.read() if raw else json.loads(r.read().decode("utf-8")))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def upload(path, file_path, filename="answer.webm"):
    body = (f"--{BOUNDARY}\r\nContent-Disposition: form-data; name=\"file\"; "
            f"filename=\"{filename}\"\r\nContent-Type: video/webm\r\n\r\n").encode()
    with open(file_path, "rb") as f:
        body += f.read()
    body += f"\r\n--{BOUNDARY}--\r\n".encode()
    req = urllib.request.Request(BASE + path, data=body, method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={BOUNDARY}"})
    try:
        r = urllib.request.urlopen(req, timeout=180)
        return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


print("== 1. 清空旧场次 ==")
shutil.rmtree(r"D:\AI智能面试Demo\p1-full-flow\sessions", ignore_errors=True)
os_mkdir = __import__("os").makedirs(r"D:\AI智能面试Demo\p1-full-flow\sessions", exist_ok=True)

print("== 2. 参数面板：新增 / 调权 / 删除内置(应409) ==")
c, d = api("POST", "/api/params", {"name": "现场学习迁移", "weight": 10, "desc": "现场给新概念看能否即时运用"})
print("新增自定义参数:", c, d["ok"])
cid = d["params"][-1]["id"]
c, d = api("PUT", f"/api/params/{cid}", {"weight": 5})
print("调权重为5:", c, d["ok"])
c, d = api("DELETE", "/api/params/communication")
print("删除内置参数(期望409):", c, d.get("detail"))
c, d = api("DELETE", f"/api/params/{cid}")
print("删除自定义参数:", c, d["ok"])

print("== 3. 创建场次并走完整流程 ==")
c, d = api("POST", "/api/sessions", {"position": "AI 产品经理实习生", "question_count": 3})
sid = d["session"]["id"]
print("创建场次:", c, sid, "| 状态:", d["session"]["state"])
c, d = api("POST", "/api/sessions/" + sid + "/finish")
print("未作答就评分(期望409):", c, d.get("detail"))
c, d = api("POST", f"/api/sessions/{sid}/consent")
print("知情同意:", c, "| 状态:", d["session"]["state"])

video = r"D:\AI智能面试Demo\p0-frame-analysis\test_video.mp4"
for i in range(3):
    c, d = upload(f"/api/sessions/{sid}/answer", video)
    print(f"第{i+1}题作答:", c, "| 转写预览:", d.get("transcript_preview", d.get("detail", ""))[:30])
c, d = upload(f"/api/sessions/{sid}/answer", video)
print("超额作答(期望409):", c, d.get("detail"))

print("== 4. 评分与报告 ==")
c, d = api("POST", f"/api/sessions/{sid}/finish")
print("评分:", c, "| 综合分:", d.get("total"), "| 未计入维度:", d.get("skipped_dims"))
c, d = api("GET", f"/api/sessions/{sid}/report", raw=True)
report = d.decode("utf-8", errors="replace")
print("报告状态:", c, "| 长度:", len(report))
for kw in ["综合得分", "维度评分", "逐题作答与观察", "分析建议", "成本核算"]:
    print("  报告含章节「" + kw + "」:", kw in report)
print("  报告开头:", report[:150].replace("\n", " "))

print("== 5. 异常兜底：空文件作答 ==")
c, d2 = api("POST", "/api/sessions", {"position": "兜底测试", "question_count": 1})
sid2 = d2["session"]["id"]
api("POST", f"/api/sessions/{sid2}/consent", {})
c, d = upload(f"/api/sessions/{sid2}/answer", r"D:\AI智能面试Demo\p1-full-flow\README.md", "empty.webm")
print("空内容作答(期望422):", c, d.get("detail"))
c, d = upload(f"/api/sessions/{sid2}/answer", r"D:\AI智能面试Demo\p0-frame-analysis\make_test_video.py", "bad.txt")
print("非法类型(期望400):", c, d.get("detail"))
