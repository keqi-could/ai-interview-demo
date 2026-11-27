# -*- coding: utf-8 -*-
"""端到端验证：调用 /api/analyze 上传测试视频，检查观察记录与报告；再测异常兜底。"""
import json
import urllib.request

BASE = "http://127.0.0.1:8300"

def post_file(path, fields):
    boundary = "----wbtest1234567890"
    body = b""
    for k, v in fields.items():
        body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n").encode()
    with open(path, "rb") as f:
        data = f.read()
    body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"test.mp4\"\r\n"
             "Content-Type: video/mp4\r\n\r\n").encode() + data + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(BASE + "/api/analyze", data=body, method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        r = urllib.request.urlopen(req, timeout=60)
        return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))

# 用小文件触发"视频损坏/时长为0"兜底
with open(r"D:\AI智能面试Demo\p0-frame-analysis\make_test_video.py", "rb") as f:
    bad = f.read()
with open(r"D:\AI智能面试Demo\p0-frame-analysis\runs\bad.mp4", "wb") as f:
    f.write(bad[:2048])

print("== 正常链路 ==")
code, d = post_file(r"D:\AI智能面试Demo\p0-frame-analysis\test_video.mp4", {"interval": "10", "context": ""})
print("status:", code, "| mode:", d.get("meta", {}).get("mode"), "| frames:", d.get("meta", {}).get("frames"),
      "| 观察条数:", len(d.get("result", {}).get("观察记录", [])))
print("报告URL:", d.get("report_url"))
r = urllib.request.urlopen(BASE + d["report_url"], timeout=10)
body = r.read().decode("utf-8", errors="replace")
print("报告状态:", r.status, "开头:", body[:120].replace("\n", " "), "...")

print("\n== 异常兜底：损坏视频（时长为0） ==")
code, d = post_file(r"D:\AI智能面试Demo\p0-frame-analysis\runs\bad.mp4", {"interval": "10", "context": ""})
print("status:", code, "| detail:", d.get("detail"))

print("\n== 异常兜底：抽帧间隔非法 ==")
code, d = post_file(r"D:\AI智能面试Demo\p0-frame-analysis\test_video.mp4", {"interval": "-5", "context": ""})
print("status:", code, "| detail:", d.get("detail"))
