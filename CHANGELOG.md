# 更新日志

## v2.3 — 2027-01-02

（对应内部构建 dist_v90）

> 发布附件改为 `.7z`（LZMA2，178 MB）：`.zip` 为 297 MB，慢速网络下传输会超过 GitHub 的约 20 分钟上限。用 7-Zip / WinRAR 解压，Win11 新版资源管理器可直接打开。

### 新增 / 改进

- **大图预览重做**：1:1 / 滚轮以光标为中心缩放 / 拖动平移 / 双击在「适配 ↔ 1:1」切换 / 双图并排同步对比（可分别选图）/ 系统默认程序打开 / 后台全分辨率解码 + 最近 4 张缓存
- **元数据对比统一差异口径**：同值组圆点着色，存在多数值时突出少数派；快速对比新增「仅显示不同项」「含缺失」「突出少数值」；详细对比新增复制选中字段行、拖拽追加文件（最多 5 个）
- **媒体详情对话框**：搜索属性名或值、复制可见字段、双击复制完整值、长值居中省略、随窗口宽度重算
- **不可读文件对话框**：按失败原因分类筛选（权限 / 缺失 / 格式 / 依赖 / 解码…）、搜索、复制路径、导出清单、双击定位
- **选择策略对话框**：8 条规则一行一项，阈值 / 第 N 个输入框内联在对应规则右侧；仅在当前结果里预勾选，不立即删除
- **彩色应用图标**：多尺寸 .ico + 高清 PNG（替换原先被统一染灰的单色图标）；预览区单击改为双击打开大图、返回顶部按钮悬停变实、后台线程 token 防错位等细节
- **对话框关闭清理**：多处 `exec()` 的对话框在关闭后 `deleteLater()`，避免析构顺序异常（0xC0000005）

## v2.2 — 2026-12-26

（对应内部构建 dist_v85）

### 修复（影响查重结果）

- **文件数 > 100 时，相似类查重会静默丢掉大小不同的相似图**
  `SIZE_FILTER_MODES` 原来包含 pHash / dHash / 直方图 / ORB / SIFT / deep / `image_hash` 等相似模式，`run()` 在文件数 >100 时按"存在同大小文件"预过滤 —— 压缩过、缩放过的相似图大小不同，会被直接筛掉、根本不进判重。现在只对字节精确模式（`image_md5`、`video_md5`）做大小预过滤。

- **`image_hash`（aHash）被当成字节精确模式，aHash 相同的图会被拆散**
  `EXACT_CONTENT_MODES` 误包含 `image_hash`（感知哈希），组内头尾 4KB 字节校验把 aHash 相同但字节不同的图判成"缓存错误命中"，拆组并删缓存行。现在只对 `image_md5`、`video_md5` 做组内校验。

- **`SKIP_PATHS` 裸前缀匹配误跳过同前缀目录**
  `C:\Windows.old`、`C:\Windows10备份`、`C:\Program Files备份` 会被当成 `C:\Windows` / `C:\Program Files` 整目录静默跳过。改为按目录边界匹配（`_under_any`）。

- **外部命令输出按 GBK 解码崩溃**
  ffprobe 输出含非 GBK 字节时，subprocess 读线程抛 `UnicodeDecodeError: 'gbk' codec can't decode byte...`。所有 `text=True` 调用（`core/ffmpeg.py` 4 处、`core/media_features.py` 3 处）改为 `encoding="utf-8", errors="replace"`。

### 行为变更

- **关闭软件即清空查重缓存**
  `closeEvent` 先停扫描线程并等它退出，再清空 `file_cache` 表并 `VACUUM`（缓存库 21,206 行 / 18.5 MB → 0.03 MB，实测 24 ms）；`settings` 表保留（上次文件夹 / 模式 / 页面）。同一会话内二次扫描仍命中缓存；关闭后下次启动重新计算。`main.py` 在 `app.exec()` 返回后再兜底清一次。

### 其它（v2.1 → v2.2 累计）

- 界面重做：青系主色 + WCAG 对比度修正、新图标体系、折叠分组、按钮按压反馈、渐变进度条、侧栏自适应收窄、Toast；设置页搜索 + 自动保存 + 折叠记忆；会话恢复（上次文件夹 / 模式 / 页面）
- 扫描：硬链接去重（同 `st_dev` + `st_ino` 只算一个）、视频模式线程数封顶逻辑核数、暂停更及时、增量缓存 WAL + `mtime_ns` + 单事务迁移 + 批量读写、只读文件删除重试、历史与配置原子写入
- 稳定性：单实例互斥、faulthandler 崩溃日志、GPU 探测改惰性、FFmpeg 超时可配置、缩略图 / 聚类 / 对比线程退出时正确停止
- 界面左下角版本号改为 `v2.2 · PyQt6`

## v2.1 — 2026-12-13

### 修复（影响功能）

- **中文路径下的感知哈希类查重全部失效**（最严重的一个）
  Windows 上 `cv2.imread()` 走的是 ANSI 文件 API，遇到非 ASCII 路径**直接返回 `None` 且不抛异常**。而原代码 8 处都是：
  ```python
  img = deps.cv2.imread(path)
  if img is None:
      return None          # ← 连 PIL/imagehash 的兜底都被这句挡掉了
  ```
  结果：8 种依赖 OpenCV 读图的模式（pHash / aHash / dHash / 直方图 / SSIM / ORB / SIFT / 深度特征）在中文目录下**静默失效**；`image_md5` 与 `image_size` 不走 cv2，不受影响。

  实测对照（中文目录，3 个文件其中 2 个内容完全相同）：

  | 模式 | v2.0 | v2.1 |
  | --- | --- | --- |
  | `image_phash` | **0 组** | 1 组 |
  | `image_hash` | **0 组** | 1 组 |
  | `image_md5` | 1 组 | 1 组 |
  | `image_size` | 1 组 | 1 组 |

  实测证据（同一台机器、同一张图）：
  ```
  原生 cv2.imread('...\py脚本\...\img_dup_a1.png') → None   （失败，无报错）
  修复后 _imread(...)                              → (48, 64, 3)  ✅
  ```
  修法：新增 `_imread()`，用 `np.fromfile()` 读字节 + `cv2.imdecode()` 解码，绕开 ANSI 限制；8 处调用全部替换。

  > 附：`cv2.VideoCapture()` 在 opencv 4.13 上**已经支持** Unicode 路径（实测中文路径 `isOpened=True` 且能读帧），所以视频那 12 处不用改。

- **扫描跳过系统目录时的前缀误伤**
  `core/scanner.py` 用裸前缀匹配判断排除路径，导致 `C:\Windows.old`、`C:\Windows10备份`、`C:\Program Files备份` 这类目录被当成 `C:\Windows` / `C:\Program Files` **整目录跳过**，而且没有任何提示 —— 用户会认为"程序扫不到文件"。
  改为按目录边界匹配（`_under_any()`），9 个用例全部通过。

- **依赖清单里的包名是错的**
  `requirements.txt` 写的是 `acoustid`，但 PyPI 上**没有这个包**（`pypi.org/pypi/acoustid/json` 返回 404），正确包名是 `pyacoustid`（`import acoustid` 才是对的）。
  这意味着任何人 `pip install -r requirements.txt` 都会在第十行直接失败。已修正。

- 补上漏列的 `scipy`（`core/media_features.py` 直接 import 它，之前只靠 scikit-learn 的依赖链间接带进来）

- `opencv-python` 加 `<5` 上限 —— 5.x 是重大版本，API 不兼容

### 打包变更

| 项 | v2.0 | v2.1 |
| --- | --- | --- |
| 打包 Python | 3.10 | **3.12**（本机环境升级了） |
| opencv | 4.13 | **4.13**（重新固定，见下） |
| pandas | 不包含 | **显式排除**（scikit-learn 的可选依赖，16 MB，项目零调用） |
| 体积 | 737 MB | 约 770 MB |

**打包时踩到的坑**（记录一下，免得下次重犯）：
本机同时装了 `opencv-python 4.13.0.92` 和 `opencv-python-headless 5.1.0.95`，`import cv2` 实际加载的是 **headless 5.1**。第一次打出来的包里 `cv2.pyd` 有 85.9 MB，还同时带了 `opencv_videoio_ffmpeg510_64.dll`（39.3 MB）和 `...4130_64.dll`（27.3 MB）两份 ffmpeg 后端 —— 既浪费 66 MB，又让程序跑在未经验证的 opencv 5.x 上。
**处理**：卸掉 headless、重装 `opencv-python==4.13.0.92`，确认 `cv2.__version__ == 4.13.0` 且 `SIFT_create` / `ORB_create` 都在，再打包。

### 文档

- 新增 **`docs/使用教程.md`** —— 三分钟上手、29 种模式决策表、8 种保留策略、安全删除流程、9 条 FAQ、界面导航、推荐清理流程
- 新增 **`docs/兼容性与已知问题.md`** —— 支持矩阵、9 条已知问题及解决方式、故障排查表、报 bug 所需信息
- README 加：快速上手三步、系统要求与兼容性矩阵、三个依赖坑、常见问题表、4 张界面截图

---

## v2.0 — 2026-11-26

首次发布。

- 29 种查重模式（图片 10 + 视频 19）
- 8 种保留策略
- 回收站删除 + `$I`/`$R` 解析撤销
- SQLite 增量缓存、按 CPU 自动调优线程池
- 毛玻璃深色/浅色双主题
- 打包为 Windows x64 便携版（内置 ffmpeg / ffprobe / MediaInfo）
