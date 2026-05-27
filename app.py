"""
USB-C 直连文件传输 — Flask 主应用
启动后自动弹出浏览器进入 Web UI，检测管理员权限。
"""
import os
import sys
import re
import threading
import time
import webbrowser
from pathlib import Path

import requests
from waitress import serve
from flask import (
    Flask, render_template, jsonify, request,
    send_from_directory, Response, stream_with_context
)

import network

# ── 路径 ──────────────────────────────────────────────
if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).parent.resolve()
else:
    BASE_DIR = Path(__file__).parent.resolve()
SHARED_DIR = BASE_DIR / "shared"
SHARED_DIR.mkdir(exist_ok=True)

# ── Flask 应用 ────────────────────────────────────────
app = Flask(__name__)

# ── 全局状态 ──────────────────────────────────────────
class AppState:
    def __init__(self):
        self.adapter_name = ""          # 检测到的适配器名称
        self.my_ip = ""                 # 本机 IP
        self.role = ""                  # "A" (.1) 或 "B" (.2)
        self.peer_ip = ""               # 对方 IP
        self.peer_hostname = ""         # 对方主机名
        self.peer_latency = 0.0         # 对方延迟 (ms)
        self.peer_online = False        # 对方是否在线
        self.speed = ""                 # 链路速度
        self.is_ready = False           # 是否已配置
        self.configuring = False        # 正在自动配置中
        self.logs = []                  # 操作日志

    def add_log(self, message):
        timestamp = time.strftime("%H:%M:%S")
        self.logs.append(f"[{timestamp}] {message}")

    def get_status_dict(self):
        return {
            "adapter": self.adapter_name,
            "my_ip": self.my_ip,
            "role": self.role,
            "peer_ip": self.peer_ip,
            "peer_hostname": self.peer_hostname,
            "peer_latency": self.peer_latency,
            "peer_online": self.peer_online,
            "speed": self.speed,
            "is_ready": self.is_ready,
            "configuring": self.configuring,
            "logs": self.logs[-50:],   # 保留最近 50 条日志
        }


state = AppState()


# ── 工具函数 ──────────────────────────────────────────

def peer_api_url(path=""):
    """构建对方 Flask 的 API URL。"""
    if not state.peer_ip:
        return None
    return f"http://{state.peer_ip}:5000{path}"


def safe_join(root, path):
    """防止路径穿越。"""
    full = (root / path).resolve()
    if not str(full).startswith(str(root.resolve())):
        return None
    return full


def list_files(directory):
    """列出目录中的文件和文件夹。"""
    entries = []
    try:
        for entry in sorted(directory.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower())):
            stat = entry.stat()
            entries.append({
                "name": entry.name,
                "is_dir": entry.is_dir(),
                "size": stat.st_size if not entry.is_dir() else 0,
                "mod_time": stat.st_mtime,
            })
    except PermissionError:
        pass
    return entries


def scan_peer_status():
    """后台扫描对方在线状态并更新。"""
    if not state.peer_ip:
        state.peer_online = False
        return

    online, latency = network.ping(state.peer_ip, timeout=2)
    if online:
        state.peer_online = True
        state.peer_latency = latency
        # 尝试获取对方主机名
        try:
            r = requests.get(peer_api_url("/api/status"), timeout=2)
            if r.ok:
                data = r.json()
                state.peer_hostname = data.get("hostname", "")
        except requests.RequestException:
            pass
    else:
        state.peer_online = False
        state.peer_latency = 0.0


# ── 后台线程 ──────────────────────────────────────────

def background_loop():
    """后台定期检测对方在线状态。"""
    while True:
        time.sleep(2)
        if state.is_ready:
            scan_peer_status()


# ── API 路由 ──────────────────────────────────────────

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/status")
def api_status():
    d = state.get_status_dict()
    d["hostname"] = os.environ.get("COMPUTERNAME", "Unknown")
    return jsonify(d)


@app.route("/api/auto-setup", methods=["POST"])
def api_auto_setup():
    if state.configuring:
        return jsonify({"success": False, "message": "正在配置中，请稍候"})

    if not network.is_admin():
        return jsonify({
            "success": False,
            "message": "需要管理员权限",
            "need_admin": True
        })

    # 在后台线程执行配置
    thread = threading.Thread(target=do_auto_setup, daemon=True)
    thread.start()
    return jsonify({"success": True, "message": "自动配置已启动"})


def do_auto_setup():
    """在后台执行完整自动配置流程。"""
    state.configuring = True
    state.add_log("开始自动配置...")

    # 1. 检测适配器
    adapters = network.detect_adapter()
    if not adapters:
        state.add_log("[!] 未检测到 USB4/Thunderbolt 适配器")
        # 进入手动模式 — 允许用户输入 IP
        state.configuring = False
        return

    adapter = adapters[0]
    state.adapter_name = adapter["name"]
    state.speed = network.get_adapter_speed(adapter["name"])
    state.add_log(f"[v] 检测到适配器: {adapter['name']} ({state.speed})")

    # 2. 角色协商
    state.add_log("正在协商角色 (A=192.168.137.1 / B=192.168.137.2)...")
    role, ip = network.negotiate_role(adapter["name"])

    if not role:
        state.add_log("[x] 角色协商失败，请手动选择")
        state.configuring = False
        return

    state.role = role
    state.my_ip = ip
    state.peer_ip = "192.168.137.2" if role == "A" else "192.168.137.1"
    state.add_log(f"[v] 本机 IP: {ip}")

    # 3. 等待对方上线
    state.add_log("正在等待对方上线...")
    online, latency = network.wait_for_peer(state.peer_ip, timeout=30)
    if online:
        state.peer_online = True
        state.peer_latency = latency
        state.add_log(f"[v] 对方已上线 ({state.peer_ip}, {latency:.0f}ms)")
    else:
        state.add_log("[!] 对方未上线，文件传输功能将在对方上线后可用")

    state.is_ready = True
    state.configuring = False
    state.add_log("[v] 配置完成")


@app.route("/api/reset", methods=["POST"])
def api_reset():
    if state.adapter_name:
        success, msg = network.reset_ip(state.adapter_name)
        if success:
            state.add_log(f"已断开连接: {msg}")

    # 重置状态
    state.adapter_name = ""
    state.my_ip = ""
    state.role = ""
    state.peer_ip = ""
    state.peer_online = False
    state.peer_hostname = ""
    state.peer_latency = 0.0
    state.is_ready = False
    state.speed = ""

    return jsonify({"success": True, "message": "已重置"})


@app.route("/api/local-files")
def api_local_files():
    return jsonify(list_files(SHARED_DIR))


@app.route("/api/local-files/<path:filepath>")
def api_local_file(filepath):
    full_path = safe_join(SHARED_DIR, filepath)
    if full_path is None:
        return "非法路径", 400
    if not full_path.exists():
        return "文件不存在", 404
    if full_path.is_dir():
        return jsonify(list_files(full_path))

    return send_from_directory(
        str(full_path.parent), full_path.name,
        as_attachment=True
    )


@app.route("/api/upload", methods=["POST"])
def api_upload():
    if "file" not in request.files:
        return jsonify({"success": False, "message": "未选择文件"}), 400

    files = request.files.getlist("file")
    uploaded = []
    for f in files:
        if f.filename:
            safe_name = Path(f.filename).name  # 去除路径
            dest = SHARED_DIR / safe_name
            f.save(str(dest))
            uploaded.append(safe_name)

    for name in uploaded:
        state.add_log(f"[IN] 已接收文件: {name}")

    return jsonify({"success": True, "uploaded": uploaded})


@app.route("/api/peer-files")
def api_peer_files():
    """获取对方文件列表（后端代理）。"""
    url = peer_api_url("/api/local-files")
    if not url:
        return jsonify({"error": "未连接"}), 400
    try:
        r = requests.get(url, timeout=5)
        return jsonify(r.json())
    except requests.RequestException as e:
        return jsonify({"error": str(e)}), 502


@app.route("/api/peer-files/<path:filepath>")
def api_peer_file(filepath):
    """从对方下载文件（流式代理）。"""
    url = peer_api_url(f"/api/local-files/{filepath}")
    if not url:
        return "未连接", 400

    try:
        # 先 HEAD 验证文件存在
        requests.head(url, timeout=3)
        filename = filepath.split("/")[-1]

        # 流式转发
        r = requests.get(url, stream=True, timeout=10)
        r.raise_for_status()

        def generate():
            for chunk in r.iter_content(chunk_size=65536):
                if chunk:
                    yield chunk

        return Response(
            stream_with_context(generate()),
            content_type=r.headers.get("Content-Type", "application/octet-stream"),
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Content-Length": r.headers.get("Content-Length", ""),
            }
        )
    except requests.RequestException as e:
        return f"代理请求失败: {e}", 502


@app.route("/api/peer/status")
def api_peer_status():
    """检测对方是否在线。"""
    if state.peer_ip:
        online, latency = network.ping(state.peer_ip, timeout=2)
        result = {"online": online, "latency": latency}
        if online:
            # 获取对方主机信息
            try:
                r = requests.get(peer_api_url("/api/status"), timeout=3)
                if r.ok:
                    result["peer_status"] = r.json()
            except requests.RequestException:
                pass
        return jsonify(result)
    return jsonify({"online": False})


@app.route("/api/adapters")
def api_adapters():
    """列出所有可用网卡，供用户手动选择。"""
    adapters = network.detect_all_adapters()
    if not adapters:
        adapters = network.detect_adapter()
    return jsonify(adapters)


@app.route("/api/select-adapter", methods=["POST"])
def api_select_adapter():
    """手动选择适配器。"""
    data = request.get_json()
    name = data.get("name", "")
    if not name:
        return jsonify({"success": False, "message": "未选择适配器"}), 400
    state.adapter_name = name
    state.speed = network.get_adapter_speed(name)
    # 检查是否已有 IP
    current_ip = network.get_adapter_ip(name)
    if current_ip:
        state.my_ip = current_ip
    state.add_log(f"已选择适配器: {name}")
    return jsonify({"success": True, "adapter": name})


@app.route("/api/manual-set-role", methods=["POST"])
def api_manual_set_role():
    """手动设置角色（当自动协商失败时使用）。"""
    data = request.get_json()
    role = data.get("role", "")  # "A" 或 "B"

    if role not in ("A", "B"):
        return jsonify({"success": False, "message": "角色无效"}), 400

    # 支持在请求中直接指定适配器名称
    adapter_name = data.get("adapter") or state.adapter_name
    if not adapter_name:
        return jsonify({"success": False, "message": "未检测到适配器"}), 400
    state.adapter_name = adapter_name

    ip = "192.168.137.1" if role == "A" else "192.168.137.2"
    success, msg = network.configure_ip(state.adapter_name, ip)
    if not success:
        return jsonify({"success": False, "message": msg}), 500

    state.role = role
    state.my_ip = ip
    state.peer_ip = "192.168.137.2" if role == "A" else "192.168.137.1"
    state.is_ready = True

    state.add_log(f"[v] 手动设置角色 {role}，IP {ip}")

    # 扫描对方
    scan_peer_status()

    return jsonify({"success": True, "message": f"已设为角色 {role} ({ip})"})


@app.route("/api/my-ips")
def api_my_ips():
    """获取本机所有非回环 IPv4 地址（含适配器名称）。"""
    ips = network.get_all_ips()
    if ips:
        return jsonify(ips)
    # 降级：用 socket
    import socket
    hostname = socket.gethostname()
    result = set()
    try:
        for info in socket.getaddrinfo(hostname, None):
            ip = info[4][0]
            if ":" not in ip and not ip.startswith("127."):
                result.add(ip)
    except Exception:
        pass
    return jsonify([{"name": "", "ip": ip} for ip in sorted(result)])


@app.route("/api/firewall/status")
def api_firewall_status():
    """检查防火墙规则状态。"""
    exists, enabled = network.check_firewall_rule()
    return jsonify({"exists": exists, "enabled": enabled})


@app.route("/api/firewall/add", methods=["POST"])
def api_firewall_add():
    """添加防火墙入站规则。"""
    success, msg = network.add_firewall_rule()
    if success:
        state.add_log(f"[v] {msg}")
    else:
        state.add_log(f"[!] {msg}")
    return jsonify({"success": success, "message": msg})


@app.route("/api/firewall/remove", methods=["POST"])
def api_firewall_remove():
    """移除防火墙规则。"""
    success, msg = network.remove_firewall_rule()
    if success:
        state.add_log(f"[v] {msg}")
    return jsonify({"success": success, "message": msg})


@app.route("/api/manual-peer-ip", methods=["POST"])
def api_manual_peer_ip():
    """手动设置对方 IP（跳过自动配置，仅使用文件传输）。"""
    data = request.get_json()
    peer_ip = data.get("peer_ip", "").strip()

    if not re.match(r"^\d+\.\d+\.\d+\.\d+$", peer_ip):
        return jsonify({"success": False, "message": "IP 格式无效"}), 400

    state.peer_ip = peer_ip
    state.my_ip = "手动模式"
    state.is_ready = True
    state.add_log(f"[Link] 手动模式：对方 IP = {peer_ip}")
    scan_peer_status()

    return jsonify({"success": True, "message": f"对方 IP 已设为 {peer_ip}"})


# ── 启动 ──────────────────────────────────────────────

def open_browser():
    """延迟打开浏览器。"""
    time.sleep(1.5)
    webbrowser.open("http://127.0.0.1:5000")


def _log(msg=""):
    """安全打印（兼容 --noconsole 模式）。"""
    try:
        print(msg)
    except (OSError, AttributeError, ValueError):
        pass


def main():
    _log("=" * 50)
    _log("  USB-C 直连文件传输")
    _log("=" * 50)

    # 管理员权限检查 — 如果不是管理员则自动提权
    if not network.is_admin():
        _log("[!] 正在请求管理员权限...")
        network.run_as_admin(cwd=str(BASE_DIR))
        # run_as_admin 会退出当前进程，下面不会执行

    # 扫描适配器（不阻塞启动）
    adapters = network.detect_adapter()
    if adapters:
        state.adapter_name = adapters[0]["name"]
        state.speed = network.get_adapter_speed(adapters[0]["name"])
        state.add_log(f"检测到适配器: {state.adapter_name}")

        # 检查是否已有有效 IP
        current_ip = network.get_adapter_ip(adapters[0]["name"])
        if current_ip:
            state.my_ip = current_ip
            state.add_log(f"当前 IP: {current_ip}")

    # 启动后台检测线程
    t = threading.Thread(target=background_loop, daemon=True)
    t.start()

    # 弹出浏览器
    threading.Thread(target=open_browser, daemon=True).start()

    _log(f"  共享文件夹: {SHARED_DIR}")
    _log(f"  启动地址: http://127.0.0.1:5000")
    _log("=" * 50)

    serve(app, host="0.0.0.0", port=5000, threads=8)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        # 将启动错误写入文件（对 --noconsole 模式尤其重要）
        import traceback
        try:
            with open(str(BASE_DIR / "crash.log"), "w", encoding="utf-8") as f:
                f.write(f"启动失败: {e}\n")
                traceback.print_exc(file=f)
        except Exception:
            pass
        raise
