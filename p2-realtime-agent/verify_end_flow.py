"""端到端验证结束闭环的三条路径：
A 面试官主动结束 → 候选人轮询能感知（ended_by=interviewer）→ 后续答题被拒 → 仍可生成报告
B 候选人提前结束 → 状态 scoring → 生成报告标注结束方式
C 正常答完最后一题 → 自动 ended_by=candidate → 生成报告
"""
import glob
import json
import os
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:8302"


def cleanup_stale():
    """清掉上一次中断遗留的测试场次，保证脚本可重复运行。"""
    for p in glob.glob("sessions/*.json"):
        try:
            s = json.load(open(p, encoding="utf-8"))
            if s.get("position") != "结束流程测试":
                continue
            os.remove(p)
            rd = os.path.join("sessions", s["id"])
            if os.path.isdir(rd):
                for f in os.listdir(rd):
                    os.remove(os.path.join(rd, f))
                os.rmdir(rd)
            for f in glob.glob(os.path.join("uploads", s["id"] + "-q*")):
                os.remove(f)
        except OSError:
            pass


cleanup_stale()


def call(method, path, data=None, raw=None, headers=None):
    h = dict(headers or {})
    body = None
    if raw is not None:
        body = raw
    elif data is not None:
        body = json.dumps(data).encode()
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=body, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def new_session(qcount=2):
    st, d = call("POST", "/api/sessions",
                 {"position": "结束流程测试", "question_count": qcount})
    assert st == 200, d
    sid = d["session"]["id"]
    call("POST", "/api/sessions/" + sid + "/consent")
    return sid


def answer_fake(sid, text):
    b = "----wbend"
    parts = [
        ("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.mp3\"\r\n"
         "Content-Type: audio/mpeg\r\n\r\n" % b).encode(),
        b"x",
        ("\r\n--%s\r\nContent-Disposition: form-data; name=\"live_transcript\"\r\n\r\n" % b).encode(),
        text.encode("utf-8"),
        ("\r\n--%s--\r\n" % b).encode(),
    ]
    return call("POST", "/api/sessions/" + sid + "/answer",
                raw=b"".join(parts),
                headers={"Content-Type": "multipart/form-data; boundary=" + b})


created = []

# ---------- A 面试官主动结束 ----------
sid = new_session()
created.append(sid)
st, d = call("POST", "/api/sessions/" + sid + "/end?by=interviewer")
print("A1 面试官结束:", st, d)
assert st == 200 and d["ended_by"] == "interviewer" and d["state"] == "scoring"
st, s = call("GET", "/api/sessions/" + sid)
assert s["ended_by"] == "interviewer" and s["state"] == "scoring", "候选人页轮询拿不到结束标记"
print("A2 候选人轮询可感知: ended_by =", s["ended_by"], "| state =", s["state"])
st, d = answer_fake(sid, "结束后不应再能作答")
print("A3 结束后继续答题:", st, str(d.get("detail"))[:40])
assert st == 409, "结束后应拒绝继续作答"
st, d = call("POST", "/api/sessions/" + sid + "/finish")
assert st == 200, d
with urllib.request.urlopen(BASE + "/api/sessions/" + sid + "/report", timeout=30) as r:
    rpt_text = r.read().decode()
print("A4 报告标注:", "面试官主动结束" in rpt_text)
assert "面试官主动结束" in rpt_text, "报告未标注结束方式"
print("A 路径通过 ✅")

# ---------- B 候选人提前结束 ----------
sid = new_session()
created.append(sid)
st, d = answer_fake(sid, "第一题的回答：我在 mini-agent 项目里负责产品设计。")
assert st == 200, d
st, d = call("POST", "/api/sessions/" + sid + "/end?by=candidate")
print("B1 候选人提前结束:", st, d)
assert st == 200 and d["ended_by"] == "candidate" and d["answered"] == 1
st, d = call("POST", "/api/sessions/" + sid + "/finish")
assert st == 200, d
print("B2 提前结束后仍可生成报告，综合分:", d.get("total"))
print("B 路径通过 ✅")

# ---------- C 正常答完 ----------
sid = new_session(qcount=1)
created.append(sid)
# Agent 可能动态追问，循环作答直到 finished（最多 6 轮）
for i in range(6):
    st, d = answer_fake(sid, "正常作答第 %d 题：我负责上下文压缩策略的设计与评测。" % (i + 1))
    assert st == 200, d
    if d["finished"]:
        break
else:
    raise AssertionError("追问未收敛，6 轮后仍未 finished")
st, s = call("GET", "/api/sessions/" + sid)
print("C1 正常答完自动标记:", s.get("ended_by"), "| state =", s["state"])
assert s["ended_by"] == "candidate" and s["state"] == "scoring"
st, d = call("POST", "/api/sessions/" + sid + "/finish")
assert st == 200, d
print("C2 报告生成 OK")
print("C 路径通过 ✅")

# ---------- 清理 ----------
for sid in created:
    for p in ["sessions/" + sid + ".json", "sessions/" + sid + "/report.md"]:
        try:
            os.remove(p)
        except OSError:
            pass
    for f in os.listdir("uploads"):
        if f.startswith(sid + "-q"):
            try:
                os.remove("uploads/" + f)
            except OSError:
                pass
print("测试场次已清理:", created)
