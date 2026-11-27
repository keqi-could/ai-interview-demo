# AI 智能面试 Demo — 生产部署镜像
FROM python:3.12-slim

# opencv-headless 仍需要 libglib；安装后清理缓存控制镜像体积
RUN apt-get update && apt-get install -y --no-install-recommends libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/

COPY app.py ai_config.py core.py scoring.py transcribe.py agent.py realasr.py ./
COPY static/ static/

# 数据目录挂载点（场次/上传文件持久化）
RUN mkdir -p sessions uploads
VOLUME ["/app/sessions", "/app/uploads"]

EXPOSE 8302
# Key 通过环境变量注入：LLM_API_KEY（硅基流动/OpenAI兼容）或 DASHSCOPE_API_KEY
CMD ["python", "-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8302", "--workers", "1"]
