# -*- coding: utf-8 -*-
"""简历/报告上传解析 + AI 分析（基础版）。

定位：辅助面试官的前置材料分析——亮点 / 疑点 / 风险提示 / 建议追问；
**不做录用判断**，所有输出均为观察建议，需人工复核。

支持的文件类型：pdf / docx / txt / md。
模型渠道统一走 ai_config.py（当前智谱 glm-4-flash）；失败降级为启发式摘要并显著标注。
"""
import io
import json
import re

import httpx
from ai_config import API_KEY, LLM_MODEL, auth_header, chat_url

RESUME_EXTS = {".pdf", ".docx", ".txt", ".md"}
MAX_FILE_BYTES = 10 * 1024 * 1024  # 10MB
MIN_TEXT_LEN = 30                  # 提取出的有效文本下限，防垃圾文件


# ---------- 解析 ----------

def extract_text(filename: str, data: bytes) -> str:
    """按扩展名解析文件为纯文本。失败/垃圾文件抛 ValueError，由路由转 422。"""
    ext = (filename.rsplit(".", 1)[-1].lower() if "." in filename else "")
    if ext not in {e.lstrip(".") for e in RESUME_EXTS}:
        raise ValueError(f"不支持的文件类型 .{ext}（支持 pdf/docx/txt/md）")
    if not data:
        raise ValueError("文件为空")
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("文件超过 10MB 上限")

    if ext == "pdf":
        try:
            text = _extract_pdf(data)
        except ValueError:
            raise
        except Exception as e:  # noqa: BLE001
            raise ValueError("PDF 解析失败，文件可能已损坏或不是有效的 PDF") from e
    elif ext == "docx":
        try:
            text = _extract_docx(data)
        except ValueError:
            raise
        except Exception as e:  # noqa: BLE001
            raise ValueError("docx 解析失败，文件可能已损坏或不是有效的 Word 文档") from e
    else:  # txt / md
        text = _decode_bytes(data)

    text = re.sub(r"\n{3,}", "\n\n", (text or "").strip())
    if len(text) < MIN_TEXT_LEN:
        raise ValueError(f"未能从文件中提取到有效文本（仅 {len(text)} 字符），"
                         "可能是扫描版 PDF 或垃圾文件；扫描版请转图片或手动粘贴")
    return text


def _extract_pdf(data: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as e:  # pragma: no cover
        raise ValueError("服务端缺少 pypdf，无法解析 PDF") from e
    reader = PdfReader(io.BytesIO(data))
    pages = []
    for page in reader.pages:
        try:
            pages.append(page.extract_text() or "")
        except Exception:  # noqa: BLE001
            pages.append("")
    return "\n".join(pages)


def _extract_docx(data: bytes) -> str:
    try:
        import docx
    except ImportError as e:  # pragma: no cover
        raise ValueError("服务端缺少 python-docx，无法解析 docx") from e
    d = docx.Document(io.BytesIO(data))
    parts = [p.text for p in d.paragraphs if p.text.strip()]
    for t in d.tables:  # 简历常见表格布局
        for row in t.rows:
            parts.append(" ".join(c.text.strip() for c in row.cells if c.text.strip()))
    return "\n".join(parts)


def _decode_bytes(data: bytes) -> str:
    for enc in ("utf-8", "gbk", "utf-16"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, UnicodeError):
            continue
    raise ValueError("文本编码无法识别（尝试过 utf-8/gbk/utf-16）")


# ---------- 按简历生成面试题 ----------

GEN_QUESTIONS_PROMPT = """你是面试出题与演示数据助手。根据下面的候选人简历和目标岗位，完成两件事：
A. 出 {qcount} 道面试题；
B. 为每道题配一段「候选人模拟回答」（本 demo 无语音识别能力时用它演示实时转写，不是真实候选人回答）。

题目（questions）要求：
1. 必须紧扣简历中的具体内容：真实项目、技术/业务细节、数据成果、时间线疑点等，杜绝泛泛的通用题；
2. 覆盖不同维度：至少 1 道深挖代表性项目的题、1 道针对疑点/需当面核实之处的题、其余围绕岗位相关经历；
3. 口语化、可直接念出来提问，每题一句话。

模拟回答（mock_answers）要求：
1. 第一人称、口语化，像真人在面试现场作答，120~220 字；
2. 必须具体回应对应题目，且只使用简历中真实存在的项目、技术、数据与经历，不得编造新项目或新数字；
3. 尽量包含 STAR 结构（背景-任务-动作-结果）和可量化细节；
4. 不要出现「示例」「演示」「模拟」「作为 AI」等字样，也不要加标题或序号。

只输出 JSON，不要任何解释文字或 markdown 代码块：
{{"questions": ["题目1", ...], "mock_answers": ["回答1", ...]}}
两个数组各 {qcount} 条，顺序一一对应。

目标岗位：{position}

候选人简历：
---
{text}
---"""


def generate_questions(text: str, position: str, qcount: int) -> dict:
    """根据简历出题 + 配模拟回答。返回
    {"questions": [...], "mock_answers": [...], "mode": "llm"|"rule", "note": str}。
    LLM 失败时先重试 1 次（glm-4-flash 偶发返回非法 JSON），仍失败才降级规则生成。"""
    if API_KEY:
        last_err = None
        for _ in range(2):
            try:
                qs, answers = _llm_gen_questions(text, position, qcount)
                return {"questions": qs, "mock_answers": answers, "mode": "llm", "note": ""}
            except Exception as e:  # noqa: BLE001
                last_err = e
        qs, answers = _rule_gen_questions(text, position, qcount)
        return {"questions": qs, "mock_answers": answers, "mode": "rule",
                "note": f"AI 出题失败已重试 1 次后降级为规则出题（{type(last_err).__name__}），题目基于简历关键词挑选，可重新创建场次以获得 AI 出题"}
    qs, answers = _rule_gen_questions(text, position, qcount)
    return {"questions": qs, "mock_answers": answers, "mode": "rule",
            "note": "未配置模型 API Key，当前为规则出题（mock 演示模式）；配置后自动切换真实 AI 出题"}


def _parse_json_loose(content: str) -> dict:
    """宽容解析模型返回的 JSON：容忍 ```json 代码块、尾逗号。"""
    m = re.search(r"\{[\s\S]*\}", content)
    if not m:
        raise ValueError("AI 未返回合法 JSON")
    raw = m.group(0)
    for candidate in (raw, re.sub(r",\s*([}\]])", r"\1", raw)):
        try:
            return json.loads(candidate)
        except Exception:  # noqa: BLE001
            continue
    raise ValueError("JSON 解析失败（已尝试容错）")


def _llm_gen_questions(text: str, position: str, qcount: int) -> tuple:
    """返回 (questions, mock_answers)。"""
    payload = {"model": LLM_MODEL, "temperature": 0.4, "messages": [{"role": "user",
        "content": GEN_QUESTIONS_PROMPT.format(position=position, qcount=qcount, text=text[:6000])}]}
    with httpx.Client(timeout=60, trust_env=False) as client:
        resp = client.post(chat_url(), json=payload, headers=auth_header())
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
    d = _parse_json_loose(content)
    qs = [str(x).strip()[:200] for x in (d.get("questions") or []) if str(x).strip()]
    ans = [str(x).strip()[:400] for x in (d.get("mock_answers") or []) if str(x).strip()]
    if len(qs) < qcount:
        raise ValueError(f"AI 出题数量不足（{len(qs)}/{qcount}）")
    qs = qs[:qcount]
    # 模拟回答缺失时按规则补齐，保证与题目一一对应
    while len(ans) < qcount:
        ans.append(rule_mock_answer(qs[len(ans)], text))
    return qs, ans[:qcount]


def rule_mock_answer(question: str, text: str) -> str:
    """规则生成一段模拟回答：挑简历中与题目重合度最高的行拼成第一人称作答。
    仅用于 AI 失败/无 Key 的兜底，内容全部来自简历，不编造项目与数字。"""
    lines = [ln.strip() for ln in text.splitlines() if 12 < len(ln.strip()) < 110]
    lines = [ln for ln in lines if not re.match(r"^[\u4e00-\u9fa5]{2,4}\s*[·•]\s*", ln)]
    words = set(re.findall(r"[\u4e00-\u9fa5]{2}|[A-Za-z@.][A-Za-z0-9@.]{2,}", question))
    ranked = sorted(lines, key=lambda ln: sum(1 for w in words if w in ln), reverse=True)
    picked = [re.sub(r"^[•\-\s]+", "", ln).strip("•- ") for ln in ranked[:3]]
    body = "；".join(picked) if picked else "（简历中未匹配到相关描述）"
    return (f"关于这个问题，结合我简历里的经历来说：{body}。"
            f"当时我主要负责其中的方案梳理和落地推进，需要和研发对齐细节，"
            f"最后按计划完成交付，也做了复盘沉淀。")[:400]


def _rule_gen_questions(text: str, position: str, qcount: int) -> tuple:
    """无 Key / LLM 失败时的规则出题：挑简历中含项目/数据要素的行，套进提问模板。
    返回 (questions, mock_answers)。"""
    lines = [ln.strip() for ln in text.splitlines() if 10 < len(ln.strip()) < 120]
    # 跳过姓名/头衔行（如「王宏欢 · Agent 开发实习生」），避免把它当项目来问
    lines = [ln for ln in lines if not re.match(r"^[\u4e00-\u9fa5]{2,4}\s*[·•]\s*", ln)]
    kw_proj = re.compile(r"负责|主导|参与|设计|实现|搭建|优化|项目|开发|产品|运营")
    proj_lines = [ln for ln in lines if kw_proj.search(ln)]
    data_lines = [ln for ln in lines if re.search(r"\d+%|\d+倍|\d+万|Q[1-4]|增长|提升|降低", ln)]
    qs = []
    if proj_lines:
        qs.append(f"简历里提到「{proj_lines[0][:60]}」，请具体讲讲这个项目的背景、你个人的动作和最终结果。")
    if data_lines:
        qs.append(f"你简历中写道「{data_lines[0][:60]}」，这个数据是怎么统计出来的？你在其中起了什么作用？")
    if len(proj_lines) > 1:
        qs.append(f"「{proj_lines[1][:60]}」这件事遇到过最大的困难是什么？你是怎么解决的？")
    # 通用兜底题补足数量（围绕岗位，但明确标注是通用题）
    generic = [
        f"如果重新做你简历中最有代表性的项目，你会在哪些地方做出不同的决策？为什么？",
        f"针对{position}这个岗位，你觉得自己简历中哪段经历最匹配？为什么？",
        "简历中有没有你需要当面澄清或补充说明的地方？请展开讲讲。",
    ]
    for g in generic:
        if len(qs) >= qcount:
            break
        qs.append(g)
    # 数量仍不足时循环已有题目补位
    while len(qs) < qcount and qs:
        qs.append(qs[len(qs) % len(qs)])
    qs = qs[:qcount]
    return qs, [rule_mock_answer(q, text) for q in qs]


# ---------- AI 分析 ----------

ANALYZE_PROMPT = """你是面试官的简历分析助手。下面是一份候选人材料（简历/报告），目标岗位：{position}。

请只输出一个 JSON 对象（不要多余文字），字段：
- highlights: 亮点，2~4 条，每条一句话，指出材料中具体可信的内容（有数据/细节支撑的优先）
- doubts: 疑点，2~4 条，每条一句话，指出表述模糊、无数据支撑、时间线存疑等值得当面核实的地方
- risks: 风险提示，0~3 条，仅提示需人工复核的事项（如经历断层、表述前后矛盾），不要做能力定性
- followups: 建议追问，3~5 个具体问题，围绕疑点和亮点设计，面试官可直接使用
- summary: 一句话总结材料画像

原则：只基于材料本身，不臆造；语气客观；不做"是否录用/是否胜任"的判断。

候选人材料（可截断）：
---
{text}
---"""


def analyze(text: str, position: str = "通用岗位") -> dict:
    """LLM 分析；失败降级为启发式摘要并标注 mode=rule。"""
    if API_KEY:
        try:
            return _llm_analyze(text, position)
        except Exception as e:  # noqa: BLE001
            out = _rule_analyze(text)
            out["mode"] = "rule"
            out["note"] = f"LLM 分析失败已降级为规则摘要（{type(e).__name__}），结果仅供参考，建议重试"
            return out
    out = _rule_analyze(text)
    out["mode"] = "rule"
    out["note"] = "未配置模型 API Key，当前为规则摘要（mock 演示模式）；配置后自动切换真实 AI 分析"
    return out


def _llm_analyze(text: str, position: str) -> dict:
    payload = {"model": LLM_MODEL, "temperature": 0.3, "messages": [{"role": "user",
        "content": ANALYZE_PROMPT.format(position=position, text=text[:6000])}]}
    with httpx.Client(timeout=60, trust_env=False) as client:
        resp = client.post(chat_url(), json=payload, headers=auth_header())
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
    m = re.search(r"\{[\s\S]*\}", content)
    if not m:
        raise ValueError("AI 未返回合法 JSON")
    d = json.loads(m.group(0))
    out = {
        "highlights": [str(x)[:150] for x in (d.get("highlights") or [])][:4],
        "doubts": [str(x)[:150] for x in (d.get("doubts") or [])][:4],
        "risks": [str(x)[:150] for x in (d.get("risks") or [])][:3],
        "followups": [str(x)[:150] for x in (d.get("followups") or [])][:5],
        "summary": str(d.get("summary", ""))[:200],
    }
    if not (out["highlights"] or out["doubts"] or out["followups"]):
        raise ValueError("AI 返回内容为空")
    out["mode"] = "llm"
    out["note"] = ""
    return out


def _rule_analyze(text: str) -> dict:
    """无 Key / LLM 失败时的启发式摘要：挑含关键动词/数据的行，不做任何能力判断。"""
    lines = [ln.strip() for ln in text.splitlines() if 8 < len(ln.strip()) < 120]
    kw_h = re.compile(r"负责|主导|参与|设计|实现|搭建|优化|项目|成果")
    kw_d = re.compile(r"\d+%|\d+倍|\d+万|Q[1-4]|增长|提升|降低")
    high = [ln for ln in lines if kw_h.search(ln)]
    with_data = [ln for ln in lines if kw_d.search(ln)]
    return {
        "highlights": high[:4] or ["（规则模式）未能从文本中识别出明显的项目/职责描述"],
        "doubts": ["（规则模式）以上条目仅按关键词挑选，疑点需面试官人工阅读材料判断"],
        "risks": [],
        "followups": ["请具体讲讲你最代表性的一个项目：背景、你个人的动作、可量化的结果？"],
        "summary": f"（规则摘要）材料共 {len(text)} 字符，含数据要素的描述 {len(with_data)} 处",
    }
