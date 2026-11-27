# -*- coding: utf-8 -*-
"""AI 服务渠道统一配置：支持 DashScope / 硅基流动 SiliconFlow / 智谱 Zhipu / 任意 OpenAI 兼容渠道。

切换规则（优先级从高到低）：
1. 设置 LLM_API_BASE     → 使用指定渠道（Key 取 LLM_API_KEY，缺省回退 DASHSCOPE_API_KEY）
2. 设置 ZHIPU_API_KEY    → 智谱 BigModel（https://open.bigmodel.cn/api/paas/v4，GLM-4-Flash 等免费模型）
3. 只设置 LLM_API_KEY    → 自动判定为硅基流动（https://api.siliconflow.cn/v1）
4. 都不设置              → DashScope + DASHSCOPE_API_KEY（保持原行为）

智谱免费档推荐环境变量（Windows PowerShell: $env:ZHIPU_API_KEY="xxx.yyy"）：
  ZHIPU_API_KEY=你的智谱Key
  （模型名自动选免费档：glm-4-flash / glm-4v-flash；智谱无 ASR，转写走 mock）

硅基流动免费档推荐环境变量（Windows PowerShell: $env:LLM_API_KEY="sk-xxx"）：
  LLM_API_KEY=sk-你的硅基流动Key
  （模型名自动选免费档；也可手动覆盖）
  LLM_MODEL=Qwen/Qwen2.5-7B-Instruct        # 文本（免费）
  VLM_MODEL=Qwen/Qwen2.5-VL-32B-Instruct    # 视觉（按量计费，很便宜）
  ASR_MODEL=FunAudioLLM/SenseVoiceSmall     # 语音转写（免费）
"""
import os


def _env(*names: str) -> str:
    for n in names:
        v = os.environ.get(n, "").strip()
        if v:
            return v
    return ""


DASHSCOPE_KEY = _env("DASHSCOPE_API_KEY")          # 仅供 Paraformer WSS 实时转写使用
LLM_API_KEY = _env("LLM_API_KEY")
LLM_API_BASE = _env("LLM_API_BASE")
ZHIPU_KEY = _env("ZHIPU_API_KEY")

if LLM_API_BASE:
    API_BASE = LLM_API_BASE.rstrip("/")
    PROVIDER = ("siliconflow" if "siliconflow" in API_BASE
                else "dashscope" if "dashscope" in API_BASE
                else "zhipu" if "bigmodel" in API_BASE else "custom")
    API_KEY = _env("LLM_API_KEY", "DASHSCOPE_API_KEY")
elif ZHIPU_KEY:
    API_BASE = "https://open.bigmodel.cn/api/paas/v4"
    PROVIDER = "zhipu"
    API_KEY = ZHIPU_KEY
elif LLM_API_KEY:
    API_BASE = "https://api.siliconflow.cn/v1"
    PROVIDER = "siliconflow"
    API_KEY = LLM_API_KEY
else:
    API_BASE = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    PROVIDER = "dashscope"
    API_KEY = DASHSCOPE_KEY

_DEFAULTS = {
    "zhipu": ("glm-4-flash", "glm-4v-flash", ""),   # 智谱无 ASR，转写降级 mock
    "siliconflow": ("Qwen/Qwen2.5-7B-Instruct", "Qwen/Qwen3-VL-8B-Instruct", "FunAudioLLM/SenseVoiceSmall"),
    "dashscope": ("qwen-plus", "qwen-vl-plus", "qwen3-asr-flash"),
}
_llm, _vlm, _asr = _DEFAULTS.get(PROVIDER, ("qwen-plus", "qwen-vl-plus", "qwen3-asr-flash"))

LLM_MODEL = _env("LLM_MODEL") or _llm
VLM_MODEL = _env("VLM_MODEL") or _vlm
ASR_MODEL = _env("ASR_MODEL") or _asr


def chat_url() -> str:
    """OpenAI 兼容的 chat/completions 地址。"""
    return f"{API_BASE}/chat/completions"


def auth_header() -> dict:
    return {"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"}


def status_line() -> str:
    return f"{PROVIDER} / {LLM_MODEL}"
