# -*- coding: utf-8 -*-
"""追问 Agent（P2 核心）。

职责边界（与方案文档一致）：Agent 只决定「追问 / 换题 / 继续」和问什么，
绝不参与评分；评分由固定 rubric 独立完成，保证可复现。

约束：每道主题最多追问 1 次；换题仅用于主题；总题数由 app 层封顶。
无 Key 时走规则决策（基于转写特征），有 Key 走 qwen-plus JSON 决策，失败降级规则。
"""
import json
import re

import httpx

from ai_config import API_KEY, LLM_MODEL, auth_header, chat_url

SPARE_QUESTIONS = [
    "如果让你一个月内为团队引入一个 AI 工具提升效率，你会怎么推进？",
    "请举一个你和团队意见不一致的经历，最后是怎么达成一致的？",
    "如果这个项目上线后数据远低于预期，你第一步会做什么？",
]

AGENT_PROMPT = """你是面试追问决策助手。基于问题和候选人当前回答，从三种动作中选一种：
1. follow_up —— 回答太笼统/太短/缺细节，给一个具体的追问题（请输出这个追问题）；
2. switch —— 候选人明显答不上来（表示不了解/不知道），换一道同类型的新题（请输出新题）；
3. next —— 回答充分，进入下一题。

规则：追问要具体、指向可观察的行为或细节，不要刁难；只能输出一个动作。
严格只输出 JSON：
{{"action": "follow_up|switch|next", "question": "（action 为 follow_up/switch 时必填）", "reason": "一句话理由"}}

当前问题：{question}
候选人回答转写：{transcript}
该主题已被追问次数：{followups}"""


def rule_decide(transcript: str, is_followup: bool) -> dict:
    """规则决策（mock 模式与 LLM 降级共用）：基于可统计特征。"""
    text = (transcript or "").strip()
    vague_hits = sum(1 for k in ["不了解", "不知道", "记不太清", "不太清楚", "可能大概"] if k in text)
    data_hits = sum(1 for k in ["提升", "下降", "转化", "%", "数据", "结果", "复盘"] if k in text)
    n = len(re.findall(r"[\u4e00-\u9fa5]", text))
    if vague_hits > 0 and not is_followup:
        return {"action": "switch", "question": SPARE_QUESTIONS[0], "reason": f"[规则决策] 回答含{vague_hits}处回避表述，换题考察"}
    if n < 60 and not is_followup:
        return {"action": "follow_up", "question": "请具体讲讲这个事情里你个人负责的部分，最好举一个可量化的例子。",
                "reason": f"[规则决策] 回答仅{n}字，信息量不足，追问细节"}
    if data_hits == 0 and not is_followup:
        return {"action": "follow_up", "question": "这件事的结果如何？有没有具体的数据或反馈可以说明？",
                "reason": "[规则决策] 回答缺少结果/数据支撑，追问结果"}
    return {"action": "next", "reason": f"[规则决策] 回答{n}字、数据要素{data_hits}个，信息充分"}


def llm_decide(transcript: str, question: str, followups: int):
    payload = {"model": LLM_MODEL, "temperature": 0.3, "messages": [{"role": "user",
        "content": AGENT_PROMPT.format(question=question, transcript=transcript[:1500], followups=followups)}]}
    headers = auth_header()
    with httpx.Client(timeout=30, trust_env=False) as client:
        resp = client.post(chat_url(), json=payload, headers=headers)
        resp.raise_for_status()
        text = resp.json()["choices"][0]["message"]["content"]
        m = re.search(r"\{[\s\S]*\}", text)
        if not m:
            raise ValueError("Agent 未返回合法 JSON")
        d = json.loads(m.group(0))
        action = d.get("action")
        if action not in ("follow_up", "switch", "next"):
            raise ValueError(f"非法动作 {action}")
        out = {"action": action, "reason": str(d.get("reason", ""))[:200]}
        if action in ("follow_up", "switch"):
            q = str(d.get("question", "")).strip()
            if not q:
                raise ValueError("follow_up/switch 缺少问题文本")
            out["question"] = q[:200]
        return out


def decide(transcript: str, question: str, is_followup: bool, followups: int, enabled: bool):
    """统一入口。enabled=False 直接 next；LLM 失败降级规则并标注。"""
    if not enabled:
        return {"action": "next", "reason": "追问 Agent 未启用"}
    if API_KEY:
        try:
            return llm_decide(transcript, question, followups)
        except Exception as e:  # noqa: BLE001
            d = rule_decide(transcript, is_followup)
            d["reason"] += f"（LLM 决策失败已降级：{type(e).__name__}）"
            return d
    return rule_decide(transcript, is_followup)
