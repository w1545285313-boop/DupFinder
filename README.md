# DupFinder · 视频 / 图片查重工具

> Windows 桌面端的重复文件清理工具，PyQt6 编写。**29 种查重模式**覆盖精确哈希、感知哈希、特征点匹配、视频帧级比对、音频指纹；删除走回收站且**可撤销**。

<p align="center">
  <img src="assets/app.ico" width="96" alt="DupFinder">
</p>

## 先选一条路

<table>
<tr><th></th><th>只是想用（99% 的人）</th><th>想改代码 / 自己构建</th></tr>
<tr><td><b>怎么做</b></td><td>去 <a href="https://github.com/w1545285313-boop/DupFinder/releases">Releases</a> 下 zip → 解压 → <b>双击 <code>DupFinder.exe</code></b></td><td><code>git clone</code> → <code>pip install -r requirements.txt</code> → <code>python main.py</code></td></tr>
<tr><td><b>主入口</b></td><td><b><code>DupFinder.exe</code></b>（16.7 MB，图形界面）</td><td><code>main.py</code>（命令行启动，需要 Python）</td></tr>
<tr><td><b>需要装 Python</b></td><td>❌ 不需要</td><td>✅ 需要 3.10 / 3.11</td></tr>
<tr><td><b>需要 pip 装依赖</b></td><td>❌ 不需要（PyQt6 / OpenCV / NumPy / SciPy / scikit-learn / Pillow 全内置）</td><td>✅ 需要</td></tr>
<tr><td><b>需要 ffmpeg</b></td><td>❌ 不需要（ffmpeg + ffprobe + MediaInfo 已在包内）</td><td>✅ 要自己放到项目根目录</td></tr>
<tr><td><b>体积</b></td><td>295 MB（解压后 746 MB）</td><td>约 500 KB</td></tr>
</table>

**仓库首页显示的是源码** —— `main.py` 只是源码入口，普通用户不需要看它。下 Release 的 exe，解压后只有两样东西：

```
DupFinder\
├── DupFinder.exe        ← 双击这个
└── _internal\           ← 840 个文件，Python 解释器 + 全部依赖 + ffmpeg，别动
```

**里面没有任何 .py 文件、没有 python.exe**，不需要装 Python、不需要 pip、不需要另外下 ffmpeg。

![扫描结果：3 个分组，重复 1 组，可释放 28.8 KB](assets/screenshot-result.png)

<table>
<tr>
<td width="50%"><img src="assets/screenshot-scan.png" alt="扫描与查重"><br><sub>扫描与查重：选目录、选模式、开始扫描</sub></td>
<td width="50%"><img src="assets/screenshot-tools.png" alt="智能工具"><br><sub>智能工具：聚类 / 文件去对比 / 媒体详情对比</sub></td>
</tr>
<tr>
<td colspan="2"><img src="assets/screenshot-settings.png" alt="管理设置"><br><sub>管理设置：主题、线程、GPU 加速、删除方式、快捷键全部可调</sub></td>
</tr>
</table>

---

## 这是什么

DupFinder 面向「硬盘里有一堆重复的图片和视频，但普通工具的 MD5 比对根本认不出来」这个场景：

- 一张图被微信压过一遍、改过尺寸、加过水印 —— MD5 完全不同，但 `pHash` / `dHash` / `SSIM` / `ORB` / `SIFT` 能认出来是同一张。
- 一段视频被转码、剪掉片头、改了码率、加了台标 —— 字节级比对失效，但帧级指纹、关键帧序列、音频指纹能认出来。
- 一次删几百个文件之前，得先知道哪个该留、删错了能不能救回来。

所以它做了三件事：**多算法查重**、**可解释的分组结果**、**安全可撤销的删除**。

## 功能

### 查重模式（29 种）

| 类别 | 模式 | 说明 |
| --- | --- | --- |
| 图片 · 精确 | `image_md5` `image_size` | 字节级 / 尺寸完全一致 |
| 图片 · 感知 | `image_hash` `image_phash` `image_dhash` `image_hist` | aHash / pHash / dHash / 颜色直方图，容忍缩放、重编码、轻微调色 |
| 图片 · 结构 | `image_ssim` | SSIM 结构相似度，容忍水印与局部改动 |
| 图片 · 特征点 | `image_orb` `image_sift` | ORB / SIFT 关键点匹配，容忍裁剪、旋转、镜像、大幅缩放 |
| 图片 · 深度 | `image_deep` | 深度学习特征（需 TensorFlow，未安装则自动灰显） |
| 视频 · 元信息 | `only_time` `size+time` `video_size` | 时长 / 大小 + 时长 |
| 视频 · 精确 | `video_md5` | 字节级一致 |
| 视频 · 帧级 | `total_frames` `keyframe` `key_sequence` `four_tuple` `video_multi_frame` `video_fixed_interval` `video_triple_diff` | 帧数、关键帧、关键帧序列、四元组、多帧融合、等间隔抽帧、三帧差分 |
| 视频 · 感知 | `video_phash` `video_fingerprint` `video_signature` `video_fuzzy` | 视频级感知哈希与签名序列，容忍转码与画质变化 |
| 音频 | `audio_fingerprint` `audio_time` `video_audio_fp` | 音频指纹（Chromaprint）、时长、视频内音轨指纹 |
| 融合 | `av_fusion` | 音视频双通道联合判定，降低误报 |

扫描器同时支持：多线程并发（按 CPU 核数自动调优，上限 32）、增量缓存（二次扫描只算变化的文件）、外部磁盘限流、暂停 / 继续 / 停止、不可读文件单独归档并给出原因。

### 结果处理

- **分组树**：按重复组展示，每组内文件带缩略图、路径、大小、修改时间。
- **智能聚类**（需 scikit-learn）：对相似但不完全相同的图片做 DBSCAN / 层次聚类。
- **8 种保留策略**：`largest` `smallest` `first` `size` `newest` `oldest` `regular`（保留命名最规范的一份）`nth`，一键决定每组删谁。
- **逐组 / 逐文件手动勾选**，支持全选、反选、按条件批量勾选。
- **导出**：JSON / CSV / TXT，可先导出待删清单再离线核对。

### 删除安全

- 默认走**回收站**，删除后可一键**撤销**（自研解析 NTFS `$I` / `$R` 记录，不依赖第三方工具还原）。
- 也支持**永久删除**与**移动到指定目录**，均在执行前二次确认。
- 任何失败项都会单独列出并保留原文件，不做「部分成功就当成功」的静默处理。

### 界面

- 毛玻璃（Frosted Glass）风格，深色 / 浅色双主题，可切换。
- 缩略图懒加载 + 悬浮预览 + 媒体详情面板（分辨率、编码、码率、帧率、音轨等）。
- 自定义标题栏、渐变进度条、Toast 提示、骨架屏占位，纯手写 QSS 主题，无第三方 UI 框架。

## 快速上手（不用装任何东西）

1. 到 [**Releases**](https://github.com/w1545285313-boop/DupFinder/releases) 下 `DupFinder-v2.0-win64.zip`（291 MB）
2. **完整解压**到本地硬盘 —— 别在压缩包里直接双击，也别放 U 盘跑
3. 双击 `DupFinder.exe` → 点「＋ 添加文件夹」→ 选模式 → 「🚀 开始扫描」

> 首次运行会弹 **「Windows 已保护你的电脑」**，这是没买代码签名证书的正常现象，不是病毒。
> 点「更多信息」→「仍要运行」，或右键 exe → 属性 → 勾「解除锁定」。

**详细图文教程（模式怎么选、结果怎么看、怎么安全删除、常见报错）：[docs/使用教程.md](docs/使用教程.md)**

## 从源码运行（开发者）

> 只是想用的话不用看这节 —— 直接下 [Release](https://github.com/w1545285313-boop/DupFinder/releases) 的 exe 双击。
> `main.py` 是源码入口，跑起来和打包版是同一个界面，但需要你自己装环境。

```bash
git clone https://github.com/w1545285313-boop/DupFinder.git
cd DupFinder
pip install -r requirements.txt
python main.py
```

### 系统要求与兼容性

| 系统 | 支持 | 说明 |
| --- | --- | --- |
| **Windows 10 x64（1607+）** | ✅ | 实测环境 Win10 LTSC 19044 |
| **Windows 11 x64** | ✅ | 同架构同 DWM，预期正常 |
| Windows 10 / 11 **32 位** | ❌ | 没有 32 位构建 |
| **Windows 7 / 8 / 8.1** | ❌ | PyQt6 6.x 最低要求 Win10 1809，启动即失败 |
| Windows Server / ARM64 / 虚拟机 | ⚠️ | 未验证，可能毛玻璃退化（不影响功能） |

> **32 位与 Win7/8/8.1 为什么暂不支持**：PyQt6 官方**不发布 win32 轮子**（PyPI 上只有 `win_amd64` / `win_arm64`），且 6.x 要求 Win10 1809+。要支持旧系统得把 UI 层迁到 PyQt5 另开分支，属于重做而不是小改。
> 这两条路尚未排期。如果你需要在 Win7 / 8.1 或 32 位系统上使用，在 Issues 里说明系统版本和用途，会据此安排。详见 [docs/兼容性与已知问题.md](docs/兼容性与已知问题.md)。

| 项 | 要求 |
| --- | --- |
| Python（源码版） | **3.10 / 3.11**（已验证）。3.12+ 部分包可能还没有预编译 wheel |
| 磁盘（打包版） | 解压后约 737 MB |
| 网络 | 不需要（纯本地计算，不联网） |

**打包版是自包含的** —— 实测过：把 `PATH` 砍到只剩系统目录、把 `USERPROFILE`/`APPDATA`/`LOCALAPPDATA` 全指向空目录（相当于一台没装过 Python 的新电脑），程序照样启动、界面正常渲染、ffmpeg 照样抽帧成功。exe 的 DLL 依赖只有 `user32/comctl32/kernel32/advapi32/gdi32` + 包内自带的 `python312.dll`。

**完整的兼容性矩阵、10 条已知问题、故障自救表：[docs/兼容性与已知问题.md](docs/兼容性与已知问题.md)**

### 依赖说明（三个容易踩的坑）

**1. 音频指纹的包名是 `pyacoustid`，不是 `acoustid`**

PyPI 上不存在 `acoustid` 这个包（`pip install acoustid` 会直接报 `No matching distribution found`），但 `import acoustid` 又是对的。requirements.txt 里已写成正确的 `pyacoustid`。

**2. `opencv-python` 要锁在 4.x**

5.x 是重大版本，API 有变化。requirements.txt 里已写 `opencv-python>=4.8,<5`，自己装时别装 5。

**3. 国内装依赖慢**

```bash
pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

### 外部程序（源码版跑视频功能需要）

把 `ffmpeg.exe` 与 `ffprobe.exe` 放到**项目根目录**（和 `main.py` 同级）或加入 `PATH`。打包版已内置，源码版不内置。

缺失时图片功能完全正常，只有视频缩略图和帧提取不可用 —— 程序会降级提示，不会崩。

`MediaInfo.dll` 由 `pip install pymediainfo` 自带，用于媒体详情读取。

### 打包成单目录 exe

```bash
pip install pyinstaller
pyinstaller dupfinder.spec --noconfirm --clean
```

产物在 `dist/DupFinder/`，`DupFinder.exe` 双击即用。spec 里已把 ffmpeg / ffprobe / MediaInfo.dll 一并收进包，并排除了 torch / tensorflow / transformers 以控制体积（约 300–400 MB）；对应模式在运行期由 `core/deps.py` 探测，缺依赖则 UI 自动灰显降级。

## 项目结构

```
.
├── main.py                 # 入口：依赖探测 → 主题 → 主窗口淡入
├── dupfinder.spec          # PyInstaller 打包配置
├── assets/                 # 应用图标与 34 个 SVG 图标
├── core/                   # 业务核心（零 Qt 依赖，可被 CLI / Web 复用）
│   ├── scanner.py          # 扫描调度、线程池、增量缓存写入
│   ├── media_features.py   # 29 种模式的特征提取实现
│   ├── media_info.py       # 媒体元信息解析
│   ├── hashing.py          # 哈希与感知哈希
│   ├── compare.py          # 相似度比较
│   ├── clustering.py       # 聚类
│   ├── selection.py        # 8 种保留策略
│   ├── recycle.py          # 回收站删除 / $I$R 解析还原
│   ├── cache_db.py         # SQLite 增量缓存
│   ├── export.py           # JSON / CSV / TXT 导出
│   └── config.py deps.py fileutils.py ffmpeg.py history.py models.py sysinfo.py
├── ui/                     # PyQt6 界面层
│   ├── main_window.py      # 主窗口与导航
│   ├── pages/              # 扫描页 / 结果树 / 聚类页 / 对比页 / 历史页 / 设置页 / 元信息页
│   ├── widgets/            # 毛玻璃、缩略图预览、进度条、Toast、骨架屏等
│   ├── dialogs/            # 选择、媒体详情、不可读文件、媒体对比
│   └── theme/              # 主题管理 + QSS 模板
├── workers/                # QThread 桥接层（扫描 / 缩略图 / 聚类 / 对比）
└── tests/                  # pytest 用例 + 基准样本（图片 / 视频 / 音频）
```

设计上 `core/` 完全不含 Qt，界面只是它的一个前端 —— 后续加 CLI 或 Web 前端不需要重写业务逻辑。

## 常见问题

| 问题 | 怎么办 |
| --- | --- |
| 双击弹「Windows 已保护你的电脑」 | 未签名的正常现象 → 「更多信息」→「仍要运行」 |
| 双击没反应 / 一闪就退 | `DupFinder.exe` 必须和 `_internal\` 在同一层，单独拷 exe 出来打不开 |
| 视频没有缩略图 | 源码版缺 `ffmpeg.exe`/`ffprobe.exe`，放到项目根目录 |
| `pip install` 报 `acoustid` 找不到 | 正确包名是 **`pyacoustid`** |
| 扫描 C 盘，`C:\Windows`、`Program Files` 里找不到重复 | 默认跳过这三类路径（避免误删系统组件），可在设置里放开 |
| 扫描慢 / 内存高 | 视频模式要解码，先用 `only_time`、`size+time` 粗筛；机械盘把线程降到 4~8 |
| 杀毒软件报毒 | PyInstaller 通病，加白名单；或直接用源码版 `python main.py` |
| 想彻底卸载 | 删程序目录 + 删 `%USERPROFILE%\.duplicate_finder\` |

更多细节（29 种模式怎么选、8 种保留策略、安全删除流程）见 **[docs/使用教程.md](docs/使用教程.md)**。

## 已知限制

- **仅 Windows**：回收站还原、盘符与长路径处理依赖 Win32 API。
- **`image_deep` / CLIP 跨模态未随包分发**：需要自行安装 TensorFlow / transformers，源码可用但默认打包排除。
- **无 CLI / dry-run 接口**：目前只有 GUI 形态，不适合无人值守批处理。
- **无硬链接 / reflink 替代删除、无参考文件夹保护**：这两项在路线图上。
- **百万级文件规模未验证**：Python 线程池在超大规模目录下的内存与吞吐弱于 Rust / C 实现。

## 参与

Issue 和 PR 都欢迎。改 `core/` 请保持零 Qt 依赖；改 UI 请沿用 `ui/theme/tokens.py` 的令牌，不要写死颜色。

```bash
pip install pytest
pytest tests -q
```

## License

[MIT](LICENSE)

---

<sub>English: DupFinder is a Windows desktop tool for finding duplicate media. It ships 29 detection modes (MD5, perceptual hash, SSIM, ORB/SIFT keypoints, video frame-level matching, audio fingerprint), 8 keep-strategies, a trash-based delete flow with undo, incremental SQLite caching, and a frosted-glass PyQt6 UI. Requires Python 3.10+ and ffmpeg/ffprobe for video features.</sub>
