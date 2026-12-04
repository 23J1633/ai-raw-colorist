# 渲染与兼容性

## 为什么默认使用 LibRaw

原项目 `main.py` 输出 Adobe Camera Raw 命名空间 XMP。darktable 有自己的历史栈和参数体系，不能将任意 Adobe XMP 当作 darktable 原生 XMP 使用。
[darktable 官方文档](https://docs.darktable.org/usermanual/development/en/overview/sidecar-files/sidecar-import/) 明确说明导入只是迁移部分操作，效果不会与其他软件一致。

本 skill 默认自动安装 `rawpy` 的 LibRaw 二进制轮子，以及本地处理所需的 NumPy、Pillow。
脚本先写 Adobe XMP，再**从磁盘重新解析该 XMP**，由 LibRaw 对真实 RAW 去马赛克，在线性 RGB 中应用曝光和明暗，随后处理 sRGB 曲线、颜色、清晰度和效果，输出带 sRGB ICC 的 JPG。
这是可复现的近似预览管线，不是 Adobe Camera Raw 的逆向复刻。不承诺 XMP 导入 LRC 后逐像素相同，也不使用原始缩略图假装应用了 XMP。

## 实际支持

`schema` 命令为权威清单，覆盖：

- 拍摄时/自动/自定义白平衡、曝光、对比度、高光/阴影/黑白场。
- 纹理、清晰度、去雾、自然饱和度、饱和度。
- RGB 总曲线、R/G/B 单通道点曲线、四段参数曲线。
- 8 色 HSL、阴影/高光分离色调及平衡。
- 明亮度降噪、颜色降噪、锐化与半径、暗角、固定随机种子的颗粒。
- 每张照片独立的裁切框、校直角和水平／垂直手动透视。
- 可移动、可删除的羽化径向蒙版，支持局部曝光、高光、饱和度和清晰度。用负清晰度柔化花瓣等受光边缘，可控制白柔扩散的范围。

曲线使用分段线性插值；自定义色温基于相机日光白平衡与近似色温增益，HSL、局部对比、去雾、明暗蒙版权重是本渲染器的实现，和 Adobe 算法不同。
其他 Adobe 显影操作，如镜头配置文件、AI 选区、画笔、复合蒙版、自动或引导式 Upright、相机校准、专有配置文件，超出本地渲染范围。
不直接导入任意外部 XMP：额外 Camera Raw 字段会报错，需先明确转换为本渲染器支持的参数。

默认预览长边 1800。锐化、颗粒等受分辨率影响，需按全尺寸细节判断时，创建任务用 `--edge 0`。
RAW 中性显影使用拍摄时白平衡、不自动提亮；“原图”不是没有解码的 RAW 数据，也不一定等于相机 JPEG。

JPG/JPEG 与静态 PNG 使用同一套调色、裁切、蒙版和评审参数。解码时应用 EXIF 方向，读取有配置文件的图片时转换到 sRGB。PNG 支持最高 8 位并在写回时保留透明度，透明预览使用深灰底。交付按原格式和完整尺寸渲染，裁切按定稿执行，JPG 用高质量重新编码。工作参数保存在任务目录。

## 镜头暗角

四角比同色天空的中央暗时，可用“镜头校正”中的暗角量和中点。正值提亮边角，中点控制作用范围。本地预览在完整线性 RAW 上计算径向增益，再裁切。XMP 写入 Adobe 的 `VignetteAmount` 和 `VignetteMidpoint`。效果面板的 `PostCropVignetteAmount` 单独控制裁切后的艺术暗角。[Adobe 镜头校正说明](https://helpx.adobe.com/lightroom-classic/desktop/process-and-develop-photos/retouch-photos.html)

## 降噪与纹理

“细节”里的 `LuminanceSmoothing` 控制明暗颗粒，`ColorNoiseReduction` 控制天空、暗部等区域的彩色斑点。两项都使用 0 至 100 的整数，默认 0。读取旧旁车时缺少的字段按 0 处理。参数写入标准 Adobe XMP 标签，可在 Lightroom Classic 的“细节”面板继续调整。[Adobe Camera Raw 字段与范围](https://developer.adobe.com/xmp/docs/xmp-namespaces/crs/)

本地在曲线、HSL 和锐化前分离亮度和色度，按邻近像素的明暗、颜色差异限制平滑强度。单独处理色噪时，保留细节的亮度轮廓。评审指出彩斑时先调整颜色降噪，再视颗粒情况调整明亮度；使用 1:1 查看皮肤、砖纹、树叶和建筑边线，确认去噪幅度保留了原有质感。Adobe 专有算法会产生不同的细节效果。[Lightroom Classic 降噪与细节预览](https://helpx.adobe.com/lightroom-classic/desktop/process-and-develop-photos/retouch-photos.html)

## 可恢复的裁切、校直与透视

AI 和网页使用观看照片时的方向。先调整透视和校直，再按修正后去除空白边的画面选取裁切框。四条边按 0 至 1 表示，原点位于左上。需要保留完整构图时使用默认值，几何参数按单张照片保存。

| 参数 | 默认值 | 取值与效果 |
| --- | --- | --- |
| `CropLeft`、`CropTop` | 0、0 | 相对左边和上边，必须分别小于右边和下边 |
| `CropRight`、`CropBottom` | 1、1 | 相对右边和下边 |
| `CropAngle` | 0 | −45 至 +45 度。正值使预览中的照片逆时针旋转 |
| `PerspectiveVertical`、`PerspectiveHorizontal` | 0、0 | −100 至 +100 的整数，对应“变换”面板的垂直与水平滑块 |

例如，画面顶部的线条向内收拢，左边还有一条无关的亮边时，可以从下列增量开始，查看新渲染的 JPG 后再决定是否保留。

```json
{"PerspectiveVertical": -8, "CropAngle": 1.5, "CropLeft": 0.06}
```

旁车 XMP 记录 Adobe Camera Raw 的 `HasCrop`、两角坐标、`CropAngle` 和手动透视值。写入时将正向裁切框换算到原始传感器坐标，包含 EXIF 旋转、镜像与原始宽高。读回后，在正向的线性 RAW 数据上实施几何变换，再进行调色与裁切后暗角处理。本地手动透视采用中心投影近似，Adobe 的镜头模型和自动去边算法会影响两者在画面边缘的吻合程度。[Adobe Camera Raw 命名空间](https://developer.adobe.com/xmp/docs/xmp-namespaces/crs/) · [Lightroom SDK 裁切坐标实测](https://community.adobe.com/questions-675/sdk-computing-the-corners-of-a-crop-rectangle-962108) · [Adobe 手动透视与限制裁剪](https://helpx.adobe.com/lightroom-classic/desktop/process-and-develop-photos/guided-upright-perspective-correction.html)

NEF、CR3、ARW 等专有 RAW 可在同目录使用同名 XMP。在 Lightroom Classic 新导入照片，或选中已有照片后执行“元数据 → 从文件读取元数据”，即可加载此次显影值。重新读取会把旁车里的显影设置载入当前照片。在“修改照片”模块按 R 打开裁剪工具可拖动边界、改变角度或使用工具内的“重置”。如还使用了透视，可在“变换”面板将“垂直”和“水平”归零，并取消“限制裁剪”以恢复边缘。原始 RAW 像素始终保留。DNG 的 Lightroom 元数据存储在文件内部，本工具为 DNG 提供独立 XMP 和 JPG 预览，单独放置 XMP 无法保证被 Lightroom 自动采用。[Adobe 裁切与校直](https://helpx.adobe.com/lightroom-classic/desktop/help/crop-rotate-straighten.html) · [Adobe 各 RAW 格式的元数据存储方式](https://helpx.adobe.com/lightroom-classic/desktop/organize-photos-in-lightroom-classic/metadata-basics-actions.html)

## 羽化径向蒙版

当评审具体指出猫脸太暗、墙上亮斑抢眼或某片绿叶过饱和，可在当前裁切后的 JPG 上定位该区域。将 `LocalMasks` 传入调色参数。数组内每项是一块独立、可命名的椭圆选区。再次传入数组会替换这张照片的蒙版；移除全部时使用 `[]`。保存滤镜仅保存适合跨照片复用的参数。

```json
{
  "LocalMasks": [
    {"type": "radial", "name": "提亮猫脸", "center": [0.45, 0.62], "radius": [0.13, 0.10], "feather": 75, "exposure": 0.35},
    {"type": "radial", "name": "收住右墙反光", "center": [0.86, 0.36], "radius": [0.14, 0.21], "feather": 65, "highlights": -25, "saturation": -12}
  ]
}
```

`center` 的两轴按当前预览宽高归一化，左上为零、右下为一。`radius` 同样按两轴表示半径。`angle` 以度表示椭圆顺时针旋转，默认 0。`feather` 范围 0 至 100，默认 50。`exposure` 范围 −4 至 +4 EV。`highlights`、`saturation` 和 `clarity` 范围 −100 至 +100，局部调整的默认值均为零。

XMP 使用原生 `MaskGroupBasedCorrections` 下的 `Mask/CircularGradient` 并保存名称、羽化和局部调节，Lightroom Classic 的“蒙版”面板可单独选取、移动或删除。输出照片的裁切、EXIF 旋转、镜像和透视用于将椭圆换算回原始传感器坐标；倾斜椭圆保存旋转后的两个对角点。本地羽化曲线、亮部权重和手动透视采用近似模型，Adobe 显影的过渡宽度和边缘位置可能有细微差别。[Lightroom 15.4.1 实际旁车](https://community.adobe.com/questions-675/lightroom-classic-renders-local-radial-gradient-masks-differently-in-develop-vs-library-export-1633649) · [蒙版坐标与曝光单位实测](https://github.com/LrGenius/LrGeniusAI/wiki/Dev-AI-Edit-XMP-Findings) · [径向渐变旋转角点测量](https://github.com/skymanbp/autoshade/blob/main/src/xmp/geometry.rs)

## 依赖维护

```text
<python> <skill>/scripts/bootstrap.py --upgrade
<python> <skill>/scripts/bootstrap.py --asr
```

依赖安装在本 skill `.runtime/venv`，不会修改全局 Python。首次视频语音转写会额外下载 Whisper base 模型，保存在 `.runtime/asr-models`。
FFmpeg 优先使用系统已有版本，否则使用自动安装的 `imageio-ffmpeg` 自带二进制文件。
RAW 支持随 LibRaw 版本变化；无法解码时报告具体文件，不能把失败图片跳过后宣布全部完成。

技术依据：[rawpy Params 文档](https://letmaik.github.io/rawpy/api/rawpy.Params.html)、[rawpy 项目](https://github.com/letmaik/rawpy)、[imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg)。
