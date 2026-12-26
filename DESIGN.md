# CloudDeploy Pro — 设计文档 v3.0

## 项目概述

CloudDeploy Pro 是一个基于 `pywebview` + HTML/JS 的跨平台桌面工具，用于管理 OCI 多大区部署流程。  
所有业务逻辑均由 Python 后端（`main.py`）以真实 API 实现，前端（`index.html`）通过 `window.pywebview.api` 桥接调用。  
在浏览器直接打开时自动降级为模拟模式，方便开发调试。

---

## 目录结构

```
app/
├── main.py           # Python 后端入口（pywebview + 全部真实 API）
├── index.html        # 前端单文件（HTML + CSS + JS）
├── requirements.txt  # 依赖声明
├── build.bat         # Windows 打包脚本
├── DESIGN.md         # 本文档
└── bin/              # 运行时生成
    ├── conf/
    │   └── config.json   # 配置文件（首次运行自动创建，内容为 {}）
    └── log/
        └── cdp_*.log     # 日志文件（按大小自动滚动）
```

---

## 技术架构

| 层级 | 技术 | 说明 |
|------|------|------|
| 前端 UI | HTML5 / CSS3 / Vanilla JS | 单文件，零依赖，暗色主题 |
| 桌面容器 | `pywebview 5.x` | 原生窗口 + JS↔Python 双向通信 |
| SSH / 堡垒机 | `paramiko` | 通过 OCI Bastion ProxyJump 建立交互式 Shell |
| 对象存储 | `minio-py` | 真实 MinIO/S3 上传，带进度回调 |
| OCI SDK | `oci` | 创建/查询 Bastion Managed-SSH 会话 |
| 加密 | `cryptography` | 从私钥推导公钥 |
| 打包 | `PyInstaller` | 单文件 EXE，index.html 打包进资源 |

### 通信模式

```
JS (index.html)                Python (main.py / AppAPI)
─────────────────              ──────────────────────────
await pywebview.api.method()  → def method(self, ...): ...
                              ← window.evaluate_js('callback(data)')
```

长耗时操作（Bastion 申请、SSH 连接、上传）均在 Python 后台线程中运行，通过 `evaluate_js` 推送回调：

| 回调 | 触发场景 |
|------|---------|
| `window.onSSHOutput(connId, text)` | SSH 终端收到输出 |
| `window.onSSHDisconnect(connId)` | SSH 连接断开 |
| `window.onUploadProgress(id, fname, pct, idx, total)` | 上传进度更新 |
| `window.onUploadDone(id, results)` | 上传完成 |
| `window.onBastionProgress(reqId, msg)` | Bastion 申请进度 |
| `window.onBastionResult(reqId, result)` | Bastion 申请结果 |
| `window.onDeployEvent(deployId, type, data)` | 部署事件流 |

---

## 配置文件

- **路径**：EXE 同级 `bin/conf/config.json`（固定，不可更改）
- **首次运行**：文件不存在时加载 `{}` 空配置，所有字段留空
- **支持**：导入 JSON 文件、导出 JSON 文件、直接替换文件

### JSON 结构

```jsonc
{
  "regions": {
    "NA": {
      "name": "NA (圣何塞)",
      "bastion_ocid": "ocid1.bastion...",
      "bastion_host": "host.bastion.us-sanjose-1.oci.oraclecloud.com",
      "oci_region": "us-sanjose-1",
      "key_file": "/path/to/na.key",
      "ssh_user": "ubuntu",
      "minio": {
        "endpoint": "http://minio.example.com:9001",
        "access_key": "xxx",
        "secret_key": "xxx",
        "bucket": "na-deploy"
      },
      "machines": [
        {
          "role": "manager",
          "ip": "10.0.0.252",
          "machine_ocid": "ocid1.instance...",
          "deploy_role": "manager"   // "worker" | "manager" | ""
        }
      ]
    }
  },
  "users": [
    {
      "id": "u1",
      "name": "默认用户",
      "user_ocid": "ocid1.user...",
      "tenancy_ocid": "ocid1.tenancy...",
      "fingerprint": "xx:xx:...",
      "key_file": "/path/to/key.pem"
    }
  ],
  "global": {
    "bastion_ttl_hours": 3,
    "ssh_timeout": 30,
    "ssh_user": "ubuntu",
    "ssh_port": 22,
    "cache_dir": "",
    "log_path": "",           // 空 = bin/log（EXE 同级）
    "log_max_file_mb": 10,    // 单文件上限（MB），超出新建文件
    "log_max_total_mb": 100   // 所有日志文件总上限（MB）
  },
  "deploy": {
    "worker_script": "/opt/deploy/work_load_img.sh",
    "manager_script": "/opt/deploy/manager_deploy.sh",
    "swarm_path": "/cloud/docker/deploy",
    "pkg_suffix": "-prod",
    "img_suffix": "-prod",
    "services": ["cloud-boss", "cloud-app"],
    "service_configs": {
      "cloud-app": {
        "bootstrap_replaces": [
          { "path": "application.bootstrap.version", "value": "2.0" }
        ],
        "swarm_replaces": [
          { "path": "services.cloud-app.environment.- TZ", "value": "UTC" }
        ]
      }
    }
  },
  "theme": { "preset": "dark", "accent": "" }
}
```

---

## 功能模块

### 1. 仪表板
- 统计：活跃会话数、部署次数、上传数、已配置机器数
- 快速入口：会话列表（含剩余时间）、最近操作日志

### 2. 堡垒机申请

**真实流程**（EXE 模式）：
1. JS 调用 `pywebview.api.request_bastion(region, role)` → 立即返回 `req_id`
2. Python 后台线程调用 `oci.bastion.BastionClient.create_session()`
3. 轮询至 `ACTIVE`，耗时 1-5 分钟
4. 通过 `window.onBastionResult(reqId, result)` 推送结果
5. 会话存入前端 `SESS[]`，含 `bastion_session_id`、`expire_time`、`ssh_cmd`

**生成的 SSH 命令格式**：
```bash
ssh -i <key_file> -o StrictHostKeyChecking=no \
  -o ProxyCommand='ssh -i <key_file> -W %h:%p -p 22 <session_id>@<bastion_host>' \
  -p 22 ubuntu@<ip>
```

### 3. 文件上传（MinIO）

**真实流程**：
1. EXE 模式：点击区域调用 `pick_files()` 打开原生文件对话框，返回本地路径列表
2. 浏览器模式：`<input type="file">` 获取 File 对象
3. 调用 `minio_upload(region, paths, remote_dir)` → 后台线程上传
4. 通过 `window.onUploadProgress / onUploadDone` 更新 UI
5. 上传完成自动识别文件名中的版本号（用于部署页）

### 4. 一键部署

**真实流程**（EXE 模式）：
1. 选择大区、服务（多选）、填写每个服务的版本号
2. 点击「开始部署」→ 弹出**部署终端 Overlay**
3. 调用 `deploy(region, svcVersions, machineRoles, sessionId?)`
4. Python 后台为每台机器 × 每个服务建立 SSH 连接（`dep__` 前缀 conn_id）
5. 若服务配置了 Bootstrap 规则，Manager 解压成果物 → 修改 bootstrap.yml → 删除旧包 → 重新生成唯一同名包 → 传给 Worker，再执行镜像构建
6. Swarm 的 Stack 规则仍在部署阶段作用于复制的 swarm.yml，不回写原始包
7. 配置确认时可切换到左右对比；部署任务卡片的「配置对比」独立展示新增、删除和修改，可切换服务和文件。对比基准是部署包原文件，不代表线上现有配置；对比数据保留在当前窗口的任务中
8. 用户可在部署过程中向 SSH 会话发送额外指令

**Worker 命令**：
```bash
sudo /opt/deploy/work_load_img.sh http://{minio_endpoint}/{bucket}/{svc}{pkg_suffix}_{ver}.tar.gz
```

**Manager 命令**：
```bash
sudo /opt/deploy/manager_deploy.sh {swarm_path}/{svc}-swarm.yml {svc}{img_suffix}:{ver}
```

### 5. 终端 & 监控

- 左侧机器列表，点击「连接」建立真实 SSH 连接
- 支持多 Tab 同时保持连接
- 切换机器时自动保持其他连接
- 真实 SSH 输出流式渲染（ANSI 转义码原样展示）
- 支持 ↑↓ 方向键查看命令历史
- 快捷命令下拉：`docker service ls`、`df -h`、`free -h`、`top` 等
- 单独的「断开」按钮 + 关闭 Tab 时自动断开

### 6. 操作日志

- **日志写入**：所有操作（堡垒机申请/连接/断开、上传、部署、SSH 交互、配置保存）均调用 Python `write_log()` 写入 `.log` 文件
- **日志格式**：`[YYYY-MM-DD HH:MM:SS] [LEVEL   ] [MODULE] message | detail`
- **日志类型**：INFO / SUCCESS / WARNING / ERROR / SSH
- **日志滚动**：单文件超 `log_max_file_mb` 后新建文件（命名：`cdp_YYYYMMDD_HHMMSS_µs.log`）
- **总量控制**：所有日志总大小超 `log_max_total_mb` 后删除最旧文件
- **清空显示**：仅清空界面内存缓冲区，磁盘文件不受影响
- **清除历史**：调用 `clear_logs()` 删除所有 `.log` 文件
- **导出**：导出最近 5000 行日志为 `.log` 文本文件
- **打开目录**：调用系统文件管理器打开日志目录

### 7. 配置管理

- **读取**：启动时调用 `get_config()`，空配置则所有字段留空
- **保存**：调用 `save_config(json)` 写入 `bin/conf/config.json`
- **导入**：浏览器上传 JSON → `save_config()`
- **导出**：`export_config()` 返回 JSON 字符串 → 下载
- **大区管理**：增删改大区，含 Bastion OCID、密钥、MinIO、机器列表（含 deploy_role）
- **用户管理**：管理 OCI 用户 OCID / Fingerprint / 密钥
- **部署命令**：配置 worker/manager 脚本路径、swarm 路径、服务列表
- **服务级部署配置**：每个服务可维护多条 Bootstrap 与 Stack（Swarm）替换规则；Bootstrap 随成果物分发，Stack 随部署生效
- **日志配置**：路径、单文件上限（MB）、总大小上限（MB）
- **主题**：预设暗色/亮色/蓝色，支持自定义 Accent 颜色

---

## 日志系统详情

### 文件命名
`cdp_YYYYMMDD_HHMMSS_µs.log`，按创建时间排序

### 滚动策略
```python
当前文件大小 ≥ log_max_file_mb
  → 新建文件，继续写入

所有文件总大小 ≥ log_max_total_mb
  → 删除最旧的文件，直到总大小 < 限制
```

### 记录内容
| 类型 | 模块 | 触发时机 |
|------|------|---------|
| 操作日志 | 堡垒机/上传/部署/配置 | 每次用户操作完成 |
| SSH 交互日志 | SSH | 收到服务器输出（取前 120 字符）|
| 申请成功/失败 | 堡垒机 | OCI API 返回 |
| 上传成功/失败 | 上传 | MinIO 上传完成 |
| 部署事件 | 部署 | 每个阶段（连接/命令/完成）|
| 配置变更 | 配置 | 每次保存 |

---

## EXE 打包指南

### 依赖安装
```bash
pip install -r requirements.txt
```

### 打包命令（含 index.html）
```bash
pyinstaller --onefile --windowed --name CloudDeployPro \
  --add-data "index.html;." \
  --hidden-import "webview.platforms.winforms" \
  --hidden-import "clr" \
  main.py
```

### 一键打包
```cmd
build.bat
```

### 运行时目录结构
```
CloudDeployPro.exe
bin/
  conf/
    config.json      ← 可随意替换/导入导出
  log/
    cdp_*.log        ← 自动管理，不要手动删除
```

### 常见问题

| 问题 | 解决方案 |
|------|---------|
| `pywebview` 无法启动 | 确保系统安装 .NET Framework 4.6.2+（Windows）|
| OCI SDK 未安装 | `pip install oci`，或忽略（仅影响真实 Bastion 申请）|
| paramiko 未安装 | `pip install paramiko cryptography`，仅影响真实 SSH |
| 堡垒机会话建立慢 | OCI API 约需 1-5 分钟激活，属正常 |
| MinIO 上传失败 | 检查 endpoint、access_key、secret_key、bucket 配置 |
| 日志目录权限 | 确保 EXE 所在目录有写权限 |

### AI 辅助生成 EXE

使用 AI（Claude / GPT）生成 EXE 时，提供以下上下文：

1. `main.py` 完整内容（Python pywebview 后端）
2. `requirements.txt`
3. `build.bat`
4. 指令：「使用 PyInstaller 将 main.py 打包为单文件 Windows EXE，需要包含 index.html 作为资源文件，请生成完整的 build 脚本和 spec 文件」

---

## 浏览器降级模式

在浏览器直接打开 `index.html` 时（`window.pywebview` 不存在），自动启用模拟模式：
- 配置存入 `localStorage`
- 日志存入 `localStorage`（最多 500 条）
- 堡垒机申请：模拟延迟 + 生成假 OCID
- SSH 连接：模拟命令响应（`df -h`、`free -h`、`docker service ls` 等）
- MinIO 上传：模拟进度条
- 侧边栏显示「浏览器模式（模拟）」提示

---

*文档版本：v3.0 | 最后更新：2026-06-27*
