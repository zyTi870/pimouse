# PiMouse：树莓派光流定位 + 轨迹网页可视化 + DHT11 温湿度

本项目使用树莓派 + 向上 USB 摄像头采集天花板画面，在树莓派端用 OpenCV 光流实时计算小车位姿 `(x, y, theta)`，并通过 UDP 回传到 PC。PC 端以网页方式实时展示轨迹，并在轨迹上叠加 DHT11(Gpio4) 温湿度数据（可悬停查看历史点温湿度）。

## 架构

- 树莓派端（计算 + 回传）
  - 摄像头采集
  - Shi-Tomasi 角点 + LK 光流追踪
  - 像素位移 → 物理位移（网格 Hough 标定或 FOV 兜底）
  - DHT11 读取温湿度（后台线程缓存，不阻塞定位）
  - UDP(JSON) 广播回传
- PC 端（展示）
  - 监听 UDP 5005
  - 启动 HTTP 8000
  - 浏览器 Canvas 绘制轨迹，温湿度着色与悬停查看

## 目录

- `pimouse_core/`：核心算法（光流里程计、尺度估计、位姿积分）
- `pi/pose_server.py`：树莓派端定位 + 温湿度采集 + UDP 回传
- `pc/web_viz_server.py`：PC 端网页可视化服务（HTTP + SSE）
- `pimouse.service`：树莓派 systemd 开机自启服务
- `deploy_pi.ps1`：PC(Windows) 一键部署到树莓派（推送代码 + 安装依赖 + 重启服务）
- `start_web_viz.cmd`：Windows 双击启动网页可视化

## 硬件连接（DHT11）

- 传感器：DHT11
- 树莓派 GPIO：GPIO4（BCM 编号 4）
- 建议接线
  - VCC → 3.3V
  - GND → GND
  - DATA → GPIO4
  - DATA 与 3.3V 之间加 10k 上拉（很多 DHT11 模块板已自带上拉）

## 运行与部署（Windows + Raspberry Pi）

### 1) 部署到树莓派（推荐）

在 Windows 项目根目录执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\deploy_pi.ps1 -PiIp 192.168.1.104
```

该脚本会：
- 下载 PuTTY 工具（plink/pscp）用于免交互拷贝与执行
- 将本地文件推送到树莓派 `/home/pi/pimouse`
- 在树莓派上安装依赖并配置/重启 `pimouse.service`

### 2) 查看树莓派服务状态

```bash
systemctl status pimouse.service --no-pager
journalctl -u pimouse.service -n 50 --no-pager
```

### 3) 在 PC 上打开网页看轨迹 + 温湿度

双击运行：
- `start_web_viz.cmd`

然后浏览器打开：

- http://localhost:8000/

页面能力：
- 实时轨迹
- 顶部显示当前温湿度
- 鼠标悬停轨迹点显示该点对应温湿度
- 轨迹按温度/湿度进行颜色变化（无温度则退化用湿度）

## 通讯协议（UDP JSON）

树莓派端通过 UDP 持续发送 JSON，每条包含：

- `x, y, theta`：累计位姿（米/弧度）
- `quality, n_tracked, n_inliers`：追踪质量
- `temp_c, humidity_pct`：温度/湿度（可能为 null，直到读到有效值）
- `dht_backend, dht_age_s`：DHT 读取后端与数据“新鲜度”

## 备注

- 树莓派端摄像头索引支持自动扫描，避免 `/dev/video0` 变化导致服务失败。
- 如果天花板网格可见，会尝试用 Hough 自动估算比例尺；否则使用 FOV 参数进行兜底换算。

