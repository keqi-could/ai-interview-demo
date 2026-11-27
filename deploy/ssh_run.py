# 在云服务器上执行命令的小工具（密码走参数，不落日志明文）
# 用法: python ssh_run.py <user> <password> "<command>"
import sys
import paramiko

HOST = "115.159.59.212"


def main():
    user, pwd = sys.argv[1], sys.argv[2]
    cmd = sys.argv[3] if len(sys.argv) > 3 else "uname -a"
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(HOST, username=user, password=pwd, timeout=15, banner_timeout=15)
    _, out, err = client.exec_command(cmd, timeout=600)
    stdout = out.read().decode("utf-8", "replace")
    stderr = err.read().decode("utf-8", "replace")
    code = out.channel.recv_exit_status()
    if stdout:
        print(stdout.rstrip())
    if stderr:
        print("[STDERR]", stderr.rstrip()[:3000])
    print(f"[exit={code}]")
    client.close()
    sys.exit(0 if code == 0 else 1)


if __name__ == "__main__":
    main()
