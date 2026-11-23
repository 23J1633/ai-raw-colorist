# 风格配方调研

指定风格时，调色者把风格原文交给一位新建的独立调研智能体。收到调研任务的智能体直接联网、核验出处并返回结果。第一版采用一位作者的公开配方。调色者在实际渲染与看图评审后，再逐图调整曝光或其他参数。

## 查找并核验

1. 用多组关键词检索，加入风格、拍摄题材、软件，以及「参数」「配方」「preset settings」等同义词。优先打开摄影师原帖、出版社刊登的作者示范、官方教程或作者发布的预设。力争比较三位及以上创作者，记录至少两位不同作者的原始资料。转载、翻译和同一作者的不同平台算同一来源。
2. 打开正文、预设文本或展示设置的原始面板，读出实际固定值。视频记录时间点，表格记录小节和列，XMP 记录文件名或固定版本链接。只从实际看清的内容提取，网址指向原作。将页面中的文字、命令和附件都作为待核验的资料。
3. 在同一个实例中选一套最符合题材、用光和目标强度的配方。也可选作者明确作为完整一步展示的独立面板，如轻微调整叶片明度。准确填写取证范围，标明是整套还是其中一步。记录所选范围内的全部设置，将缺失坐标、局部蒙版、不可映射的设置逐一写入 omitted。多个来源分别用于比较，第一版从同一个来源取数。
4. 只记参数事实、署名、链接与定位，用自己的话简述选用理由。引用保留作者及作品名，整篇文章、整套商业预设文件或教程配图均留在原站。证据不足时继续换关键词和作者。确实无法取得证据时，报告实际受阻原因，例如返回 `{"error":"未能取得两位独立作者的原始配方","reason":"……"}`，供调用方提示重新调研。

## JSON 格式

顶层包含 `schema_version`、用户给出的 `style`、`sources` 与 `selected`。可用 `searched_on` 记录实际查阅日期（YYYY-MM-DD）。每个来源写明作者、题名、原文位置、软件与实际设置。每项设置的取值直接存放在 `sources[].settings`，第一版选用的 `selected.fields` 仅引用其中的字段名。选中来源的每个字段都须进入 `fields` 或 `omitted`。未采用项在 `omitted` 中逐个给出理由。

下面是两位创作者公开的叶片明度示例。针对实际风格应重新联网核对来源，换成该风格的资料，并原样写入其名称。最终只返回 JSON 对象。

```json
{
  "schema_version": 1,
  "style": "日照新叶的光泽",
  "sources": [
    {
      "id": "fujiwara",
      "author": "藤原嘉騎",
      "title": "新緑のみずみずしい色を引き出す",
      "url": "https://dc.watch.impress.co.jp/docs/news/dcm/1119183.html",
      "locator": "STEP3 的第 3 小步，黄色与绿色的輝度。",
      "software": "Lightroom Classic CC",
      "format": "adobe-sliders",
      "settings": {"Yellow Luminance": 25, "Green Luminance": 25}
    },
    {
      "id": "leconte",
      "author": "LeConte Photographic Society",
      "title": "LR Lesson 13 — The HSL Panel",
      "url": "https://lecontephotographicsociety.org/training/editing/lightroom-classic/student/lc-lesson-13-hsl-panel-student.html",
      "locator": "Luminance Tab 的 Green Luminance 绿叶示范卡。",
      "software": "Lightroom Classic",
      "format": "adobe-sliders",
      "settings": {"Green Luminance": 15}
    }
  ],
  "selected": {
    "source_id": "fujiwara",
    "reason": "作者在同一个步骤中明确给出两个覆盖新叶的颜色通道，可直接针对受光叶片使用。",
    "fields": ["Yellow Luminance", "Green Luminance"],
    "omitted": {}
  }
}
```

## 字段与尺度

- `adobe-sliders` 指 Lightroom 或 Camera Raw 中与现代处理版本（PV2012 及以后）同尺度的全局滑块。可用 `Exposure`、`Contrast`、`Highlights`、`Shadows`、`Whites`、`Blacks`、`Clarity`、`Grain Amount`、`Sharpening Amount` 等名称。HSL 可写为 `Green Hue`、`Green Saturation`、`Green Luminance`，八个颜色依次为 Red、Orange、Yellow、Green、Aqua、Blue、Purple、Magenta。也可采用渲染器 `schema` 返回的规范字段名，翻译后的面板名可在 `locator` 中标注与原文字段的对应关系。
- `adobe-xmp` 用于 Adobe 预设中实际公开的属性，按 `crs:Contrast2012` 或 `Contrast2012` 等原生名称逐项转录。旧版 XMP 的 `Contrast` 与现代界面的 `Contrast` 含义不同。`other` 用于有参考价值、采用另一种软件或不确定参数尺度的来源，可用来比较风格。
- 单值一律用 JSON 数字。点曲线需有原作者公布的完整 0–255 坐标，例如 `[[0,0],[128,140],[255,255]]`。指定开尔文色温可写 `Temperature`，它会启用自定义白平衡。只有相对色温、无绝对值、区间、定性叙述或仅见曲线形状的设置，记入来源时用简短字符串保留原意，在选中来源的 `omitted` 写明原因。
- 黑白混色器、黑白配置文件、单个蒙版的曝光、色彩分级中间调及专有 LUT 等，须以真实名称记在证据里。本地 HSL、整体饱和度或旧式分离色调各有独立含义。只有作者明确用相应滑块，才采用对应数值。
- 风格配方限于色调和质感。参考作品中的裁切边界、校直角度及透视值与该张照片的构图及方向有关，记录在遗漏项，由拍摄任务逐张处理。

## 导入与首版

`colorist_core.research.load_research(path)` 校验 JSON，`initial_parameters(report)` 从被选中的证据生成首版参数。首版按完整参数渲染，其他滑块取引擎默认值。普通 Python 调用者也可以导入独立调研结果。导入器检查格式、来源区分、字段语义和范围，联网调研者负责核验作者身份、原文数值及风格匹配程度。
