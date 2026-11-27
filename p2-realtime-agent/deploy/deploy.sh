#!/usr/bin/env bash
# AI 智能面试 Demo — 无 Docker 的手动部署脚本（Ubuntu/Debian 云服务器）
# 用法：把整个 p2-realtime-agent 目录上传到服务器后，在本目录执行 bash deploy/deploy.sh
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="$APP_DIR/.venv"
SERVICE=ai-interview

echo "==> 1/5 安装系统依赖（python3-venv）"
sudo apt-get update -qq && sudo apt-get install -y -qq python3-venv curl

echo "==> 2/5 创建虚拟环境并安装依赖"
python3 -m venv "$VENV"
"$VENV/bin/pip" install -q -r "$APP_DIR/requirements.txt" -i https://mirrors.aliyun.com/pypi/simple/

echo "==> 3/5 写入环境变量提示（请把 Key 填进 $APP_DIR/.env 后再继续）"
if [ ! -f "$APP_DIR/.env" ]; then
  cat > "$APP_DIR/.env" <<'EOF'
# 填入你的模型 Key（二选一即可；LLM_API_KEY 优先）
LLM_API_KEY=
DASHSCOPE_API_KEY=
EOF
  echo "已生成 $APP_DIR/.env —— 请编辑填入 Key 后重新执行本脚本"
  exit 0
fi

echo "==> 4/5 注册 systemd 服务"
sudo tee /etc/systemd/system/$SERVICE.service >/dev/null <<EOF
[Unit]
Description=AI Interview Demo (FastAPI + WebSocket)
After=network.target

[Service]
WorkingDirectory=$APP_DIR
EnvironmentFile=$APP_DIR/.env
ExecStart=$VENV/bin/python -m uvicorn app:app --host 0.0.0.0 --port 8302 --workers 1
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now $SERVICE

echo "==> 5/5 健康检查"
sleep 3
curl -s http://127.0.0.1:8302/api/status && echo && echo "部署完成。公网访问：http://<服务器公网IP>:8302 （需在安全组放行 8302 或配置 Nginx 走 80）"
