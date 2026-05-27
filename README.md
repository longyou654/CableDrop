# CableDrop

**USB-C 直连文件传输工具** — 用一根 USB-C 数据线在两台 Windows 电脑之间高速互传文件，无需网络、无需服务器、无需互联网。

![CableDrop](https://img.shields.io/badge/Platform-Windows-blue)

## 功能

- 即插即用：USB-C 线连接两台电脑，一键自动配置
- Web UI 操作：浏览器打开界面即可上传/下载文件
- 支持 USB4 / Thunderbolt / P2P 适配器自动检测
- 防火墙规则自动管理（无需手动关闭防火墙）
- 手动模式：自动配置失败时可手动设置 IP

## 系统要求

- Windows 10 / Windows 11
- 全功能 USB-C 数据线（支持数据传输）
- 两台电脑均运行本程序
- 首次使用需右击 → **以管理员身份运行**（配置网络需要）

## 快速使用

1. 用 USB-C 线连接两台电脑
2. 双方都双击 `CableDrop.exe`
3. 浏览器自动打开，点击 **⚡ 自动配置**
4. 连接成功后即可互传文件

文件保存在 exe 同目录下的 `shared/` 文件夹中。

### 如果自动配置失败

点 **⋯ 手动** → 选择网卡 → 设置角色（A 为 .1，B 为 .2）。

### 防火墙问题

连接成功但看不到对方文件列表时，点击 **🛡️ 防火墙** → **添加入站规则**。

## 从源码构建

```bash
# 安装依赖
pip install flask requests waitress pyinstaller

# 打包为单个 exe
pyinstaller --clean --onefile --name "CableDrop" --noconsole app.py
```

生成的可执行文件在 `dist/CableDrop.exe`，可直接分发使用。

### 目录结构

```
CableDrop/
├── app.py              # Flask Web 服务主程序
├── network.py          # 网络适配器检测 / IP 配置 / 防火墙管理
├── requirements.txt    # Python 依赖
├── templates/
│   └── index.html      # Web UI 界面
├── shared/             # 文件共享目录（运行时创建）
├── release/            # 预编译的 exe 发布包
└── README.md
```

## 工作原理

两台电脑通过 USB-C 线连接后，系统会识别出一个新的网络适配器。CableDrop 自动为其分配静态 IP（192.168.137.1/2），然后通过 HTTP 协议在浏览器中实现文件上传、下载和管理。

## 许可证

MIT
