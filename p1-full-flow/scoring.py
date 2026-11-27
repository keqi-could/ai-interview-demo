# -*- coding: utf-8 -*-
"""评分模块：固定 rubric 的维度评分 + 加权综合分。
设计原则（与方案文档一致）：Agent/模型只提供证据与单维度分，
综合分由本地按参数权重计算，保证可复现、可解释。
无 Key 时走启发式 mock 评分（基于转写文本特征），结果仅供流程演示。
"""
import json
import os
import re

import httpx

DASHSCOPE_KEY = os.environ.get("DASHSCOPE_API_KEY", "").strip()
LLM_MODEL = "qwen-plus"
LLM_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"

STAR_WORDS = ["背景", "目标", "负责", "拆解", "方案", "执行", "结果", "数据", "提升", "复盘"]
FILLERS = ["嗯", "那个", "大概", "也许", "应该", "可能", "好像", "记不太清"]

RUBRIC_PROMPT = """你是面试评估助手。基于以下材料对候选人的「{name}」维度打分（0~100）。
只依据材料中的证据，证据不足时给 50 分并降低 confidence。

维度定义：{desc}
评分锚点：0-40 明显不足；40-60 一般；60-80 良好；80-100 优秀。

材料：
问题：{question}
回答转写：{transcript}
视觉观察记录：{visual}

严格只输出 JSON：
{{"score": 0, "confidence": 0.8, "evidence": "引用材料中的具体证据", "comment": "一句话点评"}}"""


def heuristic_score(name: str, transcript: str, visual: dict) -> dict:
    """无 Key 时的启发式 mock 评分：基于可统计的文本/观察特征。"""
    text = (transcript or "").strip()
    words = len(re.findall(r"[\u4e00-\u9fa5]", text))
    fillers = sum(text.count(w) for w in FILLERS)
    star_hits = sum(1 for w in STAR_WORDS if w in text)
    if name == "沟通表达":
        score = min(90, 40 + words // 8 - fillers * 6)
    elif name == "理解能力":
        score = 85 if words > 60 else (65 if words > 25 else 45)
    elif name == "条理执行":
        score = min(90, 45 + star_hits * 9)
    elif name == "内容深度":
        score = min(88, 40 + star_hits * 11 + words // 20)
    elif name == "自信状态":
        score = max(40, 85 - fillers * 9)
    elif name == "视觉表现":
        recs = visual.get("观察记录", []) if isinstance(visual, dict) else []
        n = len(recs)
        neg = sum(1 for r in recs if any(k in str(r.get("描述", "")) for k in ["低头", "偏移", "频繁转头"]))
        score = max(40, min(90, 75 - neg * 8 + (4 if n >= 3 else 0)))
    else:
        score = 55  # 自定义参数无启发式规则，给中性分并注明
    score = int(max(0, min(100, score)))
    return {"score": score, "confidence": 0.5 if name in ("自信状态",) else 0.6,
            "evidence": f"[MOCK启发式] 字数{words}、填充词{fillers}次、STAR要素{star_hits}个",
            "comment": "mock 评分，仅供流程演示；配置 DASHSCOPE_API_KEY 后切换为 LLM rubric 评分"}


def call_llm_score(dim: dict, question: str, transcript: str, visual: dict):
    payload = {
        "model": LLM_MODEL, "temperature": 0.2,
        "messages": [{"role": "user", "content": RUBRIC_PROMPT.format(
            name=dim["name"], desc=dim.get("desc", ""), question=question,
            transcript=(transcript or "")[:2000],
            visual=json.dumps(visual, ensure_ascii=False)[:1500])}],
    }
    headers = {"Authorization": f"Bearer {DASHSCOPE_KEY}", "Content-Type": "application/json"}
    with httpx.Client(timeout=60) as client:
        resp = client.post(LLM_URL, json=payload, headers=headers)
        resp.raise_for_status()
        text = resp.json()["choices"][0]["message"]["content"]
        m = re.search(r"\{[\s\S]*\}", text)
        if not m:
            raise ValueError("评分模型未返回合法 JSON")
        d = json.loads(m.group(0))
        return {"score": int(max(0, min(100, d["score"]))),
                "confidence": float(d.get("confidence", 0.6)),
                "evidence": str(d.get("evidence", ""))[:300],
                "comment": str(d.get("comment", ""))[:200]}


def score_dimension(dim: dict, question: str, transcript: str, visual: dict):
    """单维度评分：Key 可用走 LLM rubric，失败降级启发式并标注。"""
    if DASHSCOPE_KEY:
        try:
            return call_llm_score(dim, question, transcript, visual)
        except Exception as e:  # noqa: BLE001
            d = heuristic_score(dim["name"], transcript, visual)
            d["comment"] = f"LLM 评分失败降级启发式：{type(e).__name__}；{d['comment']}"
            return d
    return heuristic_score(dim["name"], transcript, visual)


def weighted_total(scores: dict, params: list):
    """按启用参数权重归一化加权。证据不足(score=None)的维度剔除并记录。"""
    used, total_w, skipped = 0.0, 0.0, []
    for p in params:
        s = scores.get(p["id"])
        if not p.get("enabled", True) or s is None or s.get("score") is None:
            if p.get("enabled", True):
                skipped.append(p["name"])
            continue
        used += s["score"] * p["weight"]
        total_w += p["weight"]
    if total_w == 0:
        return None, skipped
    return round(used / total_w, 1), skipped
