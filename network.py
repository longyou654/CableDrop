"""
网络管理模块 — 适配器检测、IP 配置、角色协商、管理员提权
所有 PowerShell/netsh 操作仅适用于 Windows。
"""
import subprocess
import re
import sys
import ctypes
import time
import random
import socket
import platform


def is_admin():
    """检查当前进程是否以管理员权限运行。"""
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except AttributeError:
        return False


def run_as_admin(cwd=None):
    """通过 UAC 提权重启当前脚本（仅 Windows）。
    cwd: 指定工作目录，默认使用当前目录。
    """
    if platform.system() != "Windows":
        return False
    if getattr(sys, "frozen", False):
        params = ""
    else:
        params = " ".join(sys.argv)
    ctypes.windll.shell32.ShellExecuteW(
        None, "runas", sys.executable, params, cwd, 1
    )
    sys.exit(0)


def _decode_output(data: bytes) -> str:
    """自动检测并解码子进程输出。"""
    # 优先 UTF-8
    try:
        return data.decode("utf-8").strip()
    except UnicodeDecodeError:
        pass
    # 回退 GBK（中文 Windows 默认编码）
    try:
        return data.decode("gbk").strip()
    except UnicodeDecodeError:
        pass
    # 最终回退
    return data.decode("utf-8", errors="replace").strip()


def _run_powershell(script):
    """执行 PowerShell 命令并返回 stdout。"""
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", script],
            capture_output=True, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        return _decode_output(result.stdout)
    except subprocess.TimeoutExpired:
        return ""
    except FileNotFoundError:
        return ""


def _run_netsh(args):
    """执行 netsh 命令。"""
    try:
        result = subprocess.run(
            ["netsh"] + args,
            capture_output=True, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        raw = (result.stdout or b"") + (result.stderr or b"")
        return _decode_output(raw)
    except subprocess.TimeoutExpired:
        return "netsh 命令超时"
    except FileNotFoundError:
        return "netsh 命令未找到"


def detect_adapter():
    """
    扫描系统中名称含 USB4 / Thunderbolt / P2P 的网络适配器。
    返回列表 [{'name': str, 'status': str, 'interface_index': int}, ...]
    """
    script = """
    Get-NetAdapter | Where-Object {
        $_.Name -match 'USB4|Thunderbolt|P2P|USB' -and $_.Status -in 'Up','Disabled','Not Present'
    } | Select-Object Name, Status, InterfaceIndex, InterfaceDescription
    | ConvertTo-Json -Compress
    """
    raw = _run_powershell(script)
    if not raw or raw == "[]" or raw == "":
        # 放宽条件：找所有非虚拟网卡中有 'USB' 或 'P2P' 或 'Thunderbolt' 字样
        script2 = """
        Get-NetAdapter | Where-Object {
            $_.Name -match 'USB|P2P|Thunderbolt|本地连接|以太网'
        } | Select-Object Name, Status, InterfaceIndex, InterfaceDescription
        | ConvertTo-Json -Compress
        """
        raw = _run_powershell(script2)

    if not raw or raw == "[]" or raw == "":
        # 最终兜底：列出所有状态为 Up 的网卡
        return detect_all_adapters()

    # 解析 JSON 输出
    import json
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            data = [data]
        adapters = []
        for item in data:
            adapters.append({
                "name": item.get("Name", ""),
                "status": item.get("Status", ""),
                "interface_index": item.get("InterfaceIndex", 0),
                "description": item.get("InterfaceDescription", ""),
            })
        return adapters
    except json.JSONDecodeError:
        return []


def detect_all_adapters():
    """列出所有状态为 Up 的物理网卡（不限名称）。"""
    script = """
    Get-NetAdapter -Physical | Where-Object { $_.Status -eq 'Up' }
    | Select-Object Name, Status, InterfaceIndex, InterfaceDescription
    | ConvertTo-Json -Compress
    """
    raw = _run_powershell(script)
    if not raw or raw == "[]" or raw == "":
        # 最后尝试：不限制 Physical
        script = """
        Get-NetAdapter | Where-Object { $_.Status -eq 'Up' }
        | Select-Object Name, Status, InterfaceIndex, InterfaceDescription
        | ConvertTo-Json -Compress
        """
        raw = _run_powershell(script)
    if not raw or raw == "[]" or raw == "":
        return []
    import json
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            data = [data]
        return [{
            "name": item.get("Name", ""),
            "status": item.get("Status", ""),
            "interface_index": item.get("InterfaceIndex", 0),
            "description": item.get("InterfaceDescription", ""),
        } for item in data]
    except json.JSONDecodeError:
        return []


def get_adapter_ip(adapter_name):
    """查询指定适配器的当前 IPv4 地址，返回 IP 字符串或空字符串。"""
    script = f"""
    (Get-NetIPAddress -InterfaceAlias '{adapter_name}' -AddressFamily IPv4 -ErrorAction SilentlyContinue).IPAddress
    """
    ip = _run_powershell(script)
    if ip and re.match(r"^\d+\.\d+\.\d+\.\d+$", ip):
        return ip
    return ""


def get_adapter_speed(adapter_name):
    """查询链路速度，返回可读字符串如 '20 Gbps'。"""
    script = f"""
    (Get-NetAdapter -Name '{adapter_name}').LinkSpeed
    """
    speed = _run_powershell(script)
    return speed if speed else "未知"


def configure_ip(adapter_name, ip_address, subnet_mask="255.255.255.0"):
    """
    配置静态 IP，禁用 IPv6。
    返回 (success: bool, message: str)
    """
    # 设置静态 IP
    out = _run_netsh([
        "interface", "ip", "set", "address",
        f"name={adapter_name}",
        f"source=static",
        f"addr={ip_address}",
        f"mask={subnet_mask}"
    ])
    if "确定" not in out and "OK" not in out and out != "":
        return False, f"设置 IP 失败: {out[:100]}"

    # 禁用 IPv6
    _run_netsh([
        "interface", "ipv6", "set", "disabled",
        f"interface={adapter_name}"
    ])

    return True, f"IP 已设为 {ip_address}"


def reset_ip(adapter_name):
    """
    恢复 DHCP。
    返回 (success: bool, message: str)
    """
    # 启用 DHCP
    out = _run_netsh([
        "interface", "ip", "set", "address",
        f"name={adapter_name}",
        "source=dhcp"
    ])
    # 重新启用 IPv6
    _run_netsh([
        "interface", "ipv6", "set", "enabled",
        f"interface={adapter_name}"
    ])
    if "确定" not in out and "OK" not in out and out != "":
        return False, f"恢复 DHCP 失败: {out[:100]}"
    return True, "已恢复 DHCP"


def ping(ip_address, timeout=2):
    """ping 一个 IP 地址，返回 (success: bool, latency_ms: float)。"""
    try:
        result = subprocess.run(
            ["ping", "-n", "1", "-w", str(int(timeout * 1000)), ip_address],
            capture_output=True, text=True, timeout=timeout + 1,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        output = result.stdout
        if "TTL=" in output or "时间=" in output or "来自" in output:
            # 尝试提取延迟
            match = re.search(r"时间[<＝=]\s*(\d+)ms", output)
            if not match:
                match = re.search(r"time[=≈]<(\d+)ms", output)
            if not match:
                match = re.search(r"time[=≈](\d+)ms", output)
            latency = float(match.group(1)) if match else 0.0
            return True, latency
        return False, 0.0
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False, 0.0


def negotiate_role(adapter_name):
    """
    角色协商：决定本机是 .1 还是 .2。
    返回 (role: str, ip: str) 其中 role 为 'A'(.1) 或 'B'(.2) 或 None。
    """
    # 检查当前是否已有 IP
    current_ip = get_adapter_ip(adapter_name)

    if current_ip == "192.168.137.1":
        # 检查 .2 是否存在
        online, _ = ping("192.168.137.2")
        if online:
            return "A", "192.168.137.1"
    elif current_ip == "192.168.137.2":
        online, _ = ping("192.168.137.1")
        if online:
            return "B", "192.168.137.2"

    # 尝试 ping .2
    online_2, _ = ping("192.168.137.2")
    if online_2:
        # .2 已被占用，本机为 .1
        success, msg = configure_ip(adapter_name, "192.168.137.1")
        if success:
            return "A", "192.168.137.1"

    # 尝试 ping .1
    online_1, _ = ping("192.168.137.1")
    if online_1:
        success, msg = configure_ip(adapter_name, "192.168.137.2")
        if success:
            return "B", "192.168.137.2"

    # 都不通 — 加随机延迟后设为 .1
    delay = random.uniform(1, 3)
    time.sleep(delay)
    success, msg = configure_ip(adapter_name, "192.168.137.1")
    if success:
        time.sleep(1)
        online_2, _ = ping("192.168.137.2")
        if online_2:
            return "A", "192.168.137.1"

    # 全失败
    return None, ""


def wait_for_peer(peer_ip="192.168.137.2", timeout=30):
    """等待对方上线，最多等待 timeout 秒。返回 (online: bool, latency: float)。"""
    start = time.time()
    while time.time() - start < timeout:
        online, latency = ping(peer_ip)
        if online:
            return True, latency
        time.sleep(1)
    return False, 0.0


def check_firewall_rule(rule_name="USB-C 文件传输"):
    """
    检查防火墙规则是否存在。
    返回 (exists: bool, enabled: bool)
    """
    # 使用 netsh 检查，更稳定
    out = _run_netsh([
        "advfirewall", "firewall", "show", "rule",
        f"name={rule_name}"
    ])
    if "没有匹配" in out or "No matching" in out:
        return False, False

    # 规则存在，判断是否启用
    if "Enabled" in out or "启用" in out:
        if "Yes" in out or "是" in out:
            return True, True
    return True, False


def add_firewall_rule(rule_name="USB-C 文件传输", port=5000):
    """
    添加防火墙入站规则，允许指定端口通信。
    返回 (success: bool, message: str)
    """
    # 先检查是否已有规则
    exists, enabled = check_firewall_rule(rule_name)
    if exists and enabled:
        return True, "防火墙规则已存在"

    # 如果存在但禁用，启用它
    if exists and not enabled:
        out = _run_powershell(f"Enable-NetFirewallRule -DisplayName '{rule_name}'")
        return True, "已启用防火墙规则"

    # 创建新规则（允许所有程序访问端口 5000）
    script = (
        f'New-NetFirewallRule -DisplayName "{rule_name}" '
        f'-Direction Inbound -Protocol TCP -LocalPort {port} '
        f'-Action Allow -Profile Any '
        f'-Description "USB-C 直连文件传输，允许端口 {port} 入站"'
    )
    out = _run_powershell(script)
    if out and "Name" in out:
        return True, f"已添加防火墙规则（端口 {port}）"
    # 降级方案
    out2 = _run_netsh([
        "advfirewall", "firewall", "add", "rule",
        f"name={rule_name}",
        f"dir=in",
        f"action=allow",
        f"protocol=TCP",
        f"localport={port}"
    ])
    if "OK" in out2.upper():
        return True, f"已添加防火墙规则（端口 {port}）"
    return False, f"添加防火墙规则失败: {(out + out2)[:100]}"


def remove_firewall_rule(rule_name="USB-C 文件传输"):
    """
    移除防火墙规则。
    返回 (success: bool, message: str)
    """
    exists, _ = check_firewall_rule(rule_name)
    if not exists:
        return True, "防火墙规则不存在，无需移除"

    out = _run_netsh([
        "advfirewall", "firewall", "delete", "rule",
        f"name={rule_name}"
    ])
    if "没有匹配" in out or "No matching" in out:
        return True, "防火墙规则已不存在"
    if "确定" in out or "OK" in out.upper() or "Deleted" in out:
        return True, "已移除防火墙规则"
    return False, f"移除失败: {out[:100]}"


def get_all_ips():
    """获取本机所有非回环、非链路本地 IPv4 地址（含适配器名称）。
    返回 [{"name": str, "ip": str}, ...]
    """
    script = (
        "Get-NetIPAddress -AddressFamily IPv4 | "
        "Where-Object { $_.IPAddress -notmatch '^127\\.' -and $_.IPAddress -notmatch '^169\\.254\\.' } | "
        "Select-Object InterfaceAlias, IPAddress | "
        "ConvertTo-Json -Compress"
    )
    raw = _run_powershell(script)
    if not raw:
        return []
    import json
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            data = [data]
        return [{
            "name": item.get("InterfaceAlias", ""),
            "ip": item.get("IPAddress", "")
        } for item in data]
    except (json.JSONDecodeError, KeyError):
        return []
