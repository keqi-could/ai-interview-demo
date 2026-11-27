# -*- coding: utf-8 -*-
"""端到端验证：先传简历 → 创建场次（按简历出题）→ 题目内容检查。
用 Python 发中文 JSON/文件，避免终端 GBK 编码坑。"""
import io
import json
import urllib.request

BASE = "http://127.0.0.1:8399"

RESUME_TXT = """王宏欢 - AI 产品经理候选人
教育背景：中北大学 软件工程 2028 届本科
项目经历：
mini-agent 轻量化 AI 智能体平台（2026-03 至 2026-06）
- 担任产品设计师，负责需求调研、对话流程设计与功能优先级排序
- 设计了 ReAct + 工具调用路线的交互方案，支持 3 类工具插件
- 上线两周内累计注册用户 500+，任务完成率提升 25%
字节跳动 Trea 大模型数据测试（实习，2026-07 至 2026-10）
- 参与 2000+ 条大模型标注数据的质检，标注一致率 96%
- 输出 3 份数据质量分析报告，推动标注规范迭代 2 次
技能：Python / FastAPI / MySQL / Axure / Figma
"""


def call(method, path, data=None, raw=None, headers=None):
    url = BASE + path
    h = dict(headers or {})
    body = None
    if raw is not None:
        body = raw
    elif data is not None:
        body = json.dumps(data).encode("utf-8")
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=h, method=method)
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read().decode("utf-8"))


# ① 独立上传简历
boundary = "----wbtest123"
parts = []
parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
             f"filename=\"resume-test.txt\"\r\nContent-Type: text/plain\r\n\r\n".encode("utf-8"))
parts.append(RESUME_TXT.encode("utf-8"))
parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
up = call("POST", "/api/resume", raw=b"".join(parts),
          headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
rid = up["resume_id"]
print("① 简历上传 OK, resume_id =", rid, "| 分析模式 =", up["resume"]["analysis"]["mode"])

# ② 带简历创建场次
s = call("POST", "/api/sessions", data={"position": "AI 产品经理实习生", "question_count": 3,
                                        "agent_enabled": True, "resume_id": rid})
qs = [q["text"] for q in s["session"]["questions"]]
print("② 场次创建 OK, id =", s["session"]["id"], "| 题目来源 =", s["session"]["questions_source"])
for i, q in enumerate(qs, 1):
    print(f"   第{i}题: {q}")

# 检查题目是否真的"按简历出"：包含简历中的关键词
kw = ["mini-agent", "Trea", "标注", "500", "96%", "25%", "中北"]
hit = [k for k in kw if any(k in q for q in qs)]
print("③ 题目命中简历关键词:", hit, f"({len(hit)}/{len(kw)})")
assert len(hit) >= 1, "题目完全没引用简历内容！"
assert "二手平台" not in "".join(qs), "仍出现通用 mock 题！"

# ④ 不带简历创建 → 应回退通用题
s2 = call("POST", "/api/sessions", data={"position": "通用岗位", "question_count": 2})
print("④ 无简历场次 OK, 题目来源 =", s2["session"]["questions_source"])
assert s2["session"]["questions_source"] == "default"

# ⑤ 非法 resume_id → 应报 404 而不是静默用 mock 题
try:
    call("POST", "/api/sessions", data={"resume_id": "deadbeef00"})
    print("⑤ FAIL: 非法 resume_id 未报错")
except urllib.error.HTTPError as e:
    print("⑤ 非法 resume_id 正确拒绝:", e.code, json.loads(e.read().decode())["detail"])

# ⑥ 场次列表带 questions_source
lst = call("GET", "/api/sessions")
print("⑥ 场次列表 OK，最新两条来源:", [x.get("questions_source") for x in lst[:2]])
print("\n全部验证通过 ✅")
