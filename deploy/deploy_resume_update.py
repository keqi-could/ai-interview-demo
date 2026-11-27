# -*- coding: utf-8 -*-
"""同步简历分析功能到公网服务器：上传改动文件 → 装依赖 → 重启服务 → 健康检查。"""
import os
import sys

import paramiko

HOST = os.environ.get("DEPLOY_HOST", "115.159.59.212")
USER = os.environ.get("DEPLOY_USER", "ubuntu")
PWD = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("DEPLOY_PASSWORD", "")
if not PWD:
    raise SystemExit("请通过命令行参数或 DEPLOY_PASSWORD 环境变量提供 SSH 密码")
LOCAL = os.environ.get("DEPLOY_LOCAL_DIR", "D:/AI智能面试Demo/p2-realtime-agent/")
FILES = ["app.py", "resume.py", "static/index.html", "requirements.txt", "verify_resume.py"]

client = paramiko.SSHClient()
client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
client.connect(HOST, username=USER, password=PWD, timeout=15, banner_timeout=15)
print("SSH 连接 OK")

sftp = client.open_sftp()
base = "/home/ubuntu/ai-interview"
for f in FILES:
    remote = f"{base}/{f}"
    sftp.put(LOCAL + f, remote)
    print(f"上传 {f} -> {remote}")
sftp.close()

def run(cmd, title):
    _, out, err = client.exec_command(cmd, timeout=600)
    code = out.channel.recv_exit_status()
    print(f"== {title} (exit={code})")
    o = out.read().decode("utf-8", "replace").strip()
    e = err.read().decode("utf-8", "replace").strip()
    if o:
        print(o[:2000])
    if e:
        print("[STDERR]", e[:1500])
    return code

run(f"echo '{PWD}' | sudo -S -H /home/ubuntu/venv_aiinterview/bin/pip install -q pypdf python-docx -i https://mirrors.aliyun.com/pypi/simple/ && /home/ubuntu/venv_aiinterview/bin/python -c 'import pypdf, docx; print(\"deps OK\")'",
    "安装 pypdf / python-docx")
run(f"sudo systemctl restart ai-interview && sleep 3 && systemctl is-active ai-interview", "重启服务")
run("curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8302/ && echo '' && curl -s http://127.0.0.1:8302/api/status", "本机健康检查")
client.close()
print("部署完成")
