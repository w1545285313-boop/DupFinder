# 更新日志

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
