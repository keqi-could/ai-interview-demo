# -*- coding: utf-8 -*-
"""简历/报告上传分析功能回归脚本。

覆盖：
1. 创建场次 → 上传真实 docx/pdf/txt → AI 分析返回亮点/疑点/追问，mode=llm 或 rule
2. 垃圾文件（伪装 .docx 的图片字节）→ 422
3. 不支持的扩展名 → 422
4. 报告包含"简历/材料分析"章节
"""
import io
import json
import os
import sys

import httpx

BASE = "http://127.0.0.1:8302"
sys.stdout.reconfigure(encoding="utf-8")


def make_docx_bytes(lines):
    import docx
    d = docx.Document()
    for ln in lines:
        d.add_paragraph(ln)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def make_pdf_bytes(lines):
    try:
        from reportlab.pdfgen import canvas
    except ImportError:
        return None
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    y = 780
    for ln in lines:
        try:
            c.drawString(50, y, ln)
        except Exception:
            c.drawString(50, y, ln.encode("latin-1", "ignore").decode("latin-1"))
        y -= 16
    c.save()
    return buf.getvalue()


RESUME_LINES = [
    "王宏欢，中北大学软件工程 2028 届本科，求职方向 AI 产品经理实习。",
    "负责 mini-agent 轻量化 AI 智能体的产品设计，完成 3 个核心模块的原型与 PRD。",
    "在字节跳动 Trea 项目参与大模型数据测试，标注准确率提升 25%。",
    "掌握 Java/Python/FastAPI/MySQL，曾独立部署 OpenClaw 演示环境。",
]


def main():
    ok = True
    c = httpx.Client(timeout=90)

    # 1. 创建场次
    r = c.post(f"{BASE}/api/sessions", json={"position": "AI 产品经理实习生", "question_count": 2})
    sid = r.json()["session"]["id"]
    print(f"[1] 场次 {sid} 创建 OK")

    # 2. 上传 docx
    r = c.post(f"{BASE}/api/sessions/{sid}/resume",
               files={"file": ("test_resume.docx", make_docx_bytes(RESUME_LINES),
                              "application/vnd.openxmlformats-officedocument.wordprocessingml.document")})
    assert r.status_code == 200, f"docx 上传失败: {r.status_code} {r.text[:200]}"
    ra = r.json()["resume"]["analysis"]
    assert ra["highlights"] and ra["followups"], f"分析字段缺失: {list(ra)}"
    print(f"[2] docx 上传+AI 分析 OK（mode={ra['mode']}）")
    print(f"    画像: {ra['summary'][:60]}")
    print(f"    亮点{len(ra['highlights'])}条 疑点{len(ra['doubts'])}条 追问{len(ra['followups'])}条")
    if ra["note"]:
        print(f"    note: {ra['note']}")

    # 3. 上传 txt（覆盖上传）
    r = c.post(f"{BASE}/api/sessions/{sid}/resume",
               files={"file": ("test_resume.txt", "\n".join(RESUME_LINES).encode("utf-8"), "text/plain")})
    assert r.status_code == 200 and r.json()["resume"]["filename"] == "test_resume.txt"
    print(f"[3] txt 上传（覆盖）OK，mode={r.json()['resume']['analysis']['mode']}")

    # 4. PDF（reportlab 可用才测）
    pdf = make_pdf_bytes(RESUME_LINES)
    if pdf:
        r = c.post(f"{BASE}/api/sessions/{sid}/resume",
                   files={"file": ("test_resume.pdf", pdf, "application/pdf")})
        assert r.status_code == 200, f"pdf 解析失败: {r.text[:200]}"
        print(f"[4] pdf 上传+解析 OK（{r.json()['resume']['chars']} 字符）")
    else:
        print("[4] 跳过 pdf（本机无 reportlab）")

    # 5. 垃圾文件伪装 docx → 422
    r = c.post(f"{BASE}/api/sessions/{sid}/resume",
               files={"file": ("junk.docx", b"\x89PNG\r\n\x1a\n" + b"\x00" * 500, "application/octet-stream")})
    assert r.status_code == 422, f"垃圾文件未拦截: {r.status_code}"
    print("[5] 垃圾文件 → 422 OK:", r.json()["detail"][:40])

    # 6. 不支持类型 → 422
    r = c.post(f"{BASE}/api/sessions/{sid}/resume", files={"file": ("a.exe", b"MZ" + b"\x00" * 100, "application/x-msdownload")})
    assert r.status_code == 422
    print("[6] 不支持类型 → 422 OK:", r.json()["detail"][:40])

    # 7. 完成作答（consent → 逐题 answer，带 live_transcript 免转写）→ finish → 报告含简历章节
    r = c.post(f"{BASE}/api/sessions/{sid}/consent")
    assert r.status_code == 200, f"consent 失败: {r.status_code}"
    for i in range(2):
        r = c.post(f"{BASE}/api/sessions/{sid}/answer",
                   files={"file": ("fake.wav", b"RIFF" + b"\x00" * 64, "audio/wav")},
                   data={"live_transcript": f"第{i+1}题回答：我主导了 mini-agent 的产品设计，"
                         "完成了 3 个模块的 PRD，上线后用户留存提升 25%。",
                         })
        assert r.status_code == 200, f"answer 失败: {r.status_code} {r.text[:200]}"
    r = c.post(f"{BASE}/api/sessions/{sid}/finish")
    assert r.status_code == 200, f"finish 失败: {r.text[:200]}"
    r = c.get(f"{BASE}/api/sessions/{sid}/report")
    assert "简历/材料分析" in r.text, "报告缺少简历章节"
    assert "建议追问" in r.text, "报告缺少建议追问"
    print("[7] 作答→finish→报告含'简历/材料分析'与'建议追问' OK")

    c.close()
    print("\n全部通过 ✅  场次：", sid)
    return sid


if __name__ == "__main__":
    main()
