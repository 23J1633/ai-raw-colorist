# 工作流与恢复

## 任务文件

`prepare` 会打印任务目录和照片 ID。Windows 默认工作位置为 `%LOCALAPPDATA%/ai-raw-colorist/jobs/`，其他系统使用 `XDG_STATE_HOME` 或 `~/.local/state`。也可以指定 skill 与源照片目录以外的 `--output`。默认发现 RAW 的位置仍是调用时的当前目录。

`job.json` 保存 RAW 哈希、要求、逐片风格、评审配置、版本和交付记录。`research/` 保存独立调研者返回的完整来源与选用步骤。`photos/<id>/original.jpg` 为中性显影。每一版的 `vNNN/` 包含工作 JPG 和 `settings.xmp`，已评审版本还含 `critique.md`。源照片目录只接收最终同名 XMP。遇到已有旁车且内容不同时，旧旁车可从任务内 `previous-sidecars/` 恢复。

## 参数与混合题材

以 `schema` 输出为准。再次调整时加 `--patch`，表示在当前版本上改给定字段的**绝对值**。省略该选项会从默认设置出发。只给色温会启用自定义白平衡。第一次使用作者配方时，程序会核对引用的数值。混合题材可这样建立任务并指定某一组照片。

```text
<python> <skill>/scripts/colorist.py prepare <RAW目录> --prompt "按光线分别处理" --threshold 85 --review-model gpt-6.2-astra --review-effort high
<python> <skill>/scripts/colorist.py seed-style --job <job> --style "人文电影感，保留光影" --id <id1> --id <id2>
<python> <skill>/scripts/colorist.py seed-style --job <job> --research <另一种风格的调研.json> --id <id3>
```

每个确定的风格只调研一次。已有版本的照片不能补记一个并未实际生成该首版的来源。弱光、逆光和不同白平衡的差异由独立评审后的逐片调整处理。

## 独立评审与批处理

```text
<python> <skill>/scripts/colorist.py run --job <job> --local --workers 3
<python> <skill>/scripts/colorist.py run --job <job> --config <调色API配置> --critic-config <评审API配置>
<python> <skill>/scripts/colorist.py target --job <job> --threshold 90
```

本机模式使用已登录、支持 `codex exec --ephemeral` 的 Codex CLI。调研会话打开联网搜索。每轮摄影评审新建会话，依次附同色全幅遮罩图和干净成片，两张都匿名。通过 `prepare`、`target` 或 `run` 指定模型与推理强度。宿主支持独立子智能体时，也可以使用主说明中的匿名评审包。

API 模式兼容原软件的 `models` 和 `current_model_index`，以及单对象 `base_url`、`api_key`、`model`。调色支持 `COLORIST_BASE_URL`、`COLORIST_API_KEY`、`COLORIST_MODEL` 或对应的 `OPENAI_*` 环境变量。每轮独立评审重新创建视觉客户端，只附本轮两张匿名图。省略 `--critic-config` 时可复用 API 配置，消息上下文始终独立。网络调研由独立联网子智能体或本机 Codex 完成，可用 `--research` 导入。密钥不写入任务、滤镜、网页或命令行示例。

批处理仅为未达标照片安排调色和独立评审。某张首次达到目标，当即定稿，等于目标分也算通过。未达标时依据实际建议调整，遇到退步可从已评的较佳候选继续。若已无可行调整，保留真实分数与原因。`--max-rounds N` 限制本批每张评审次数，`--id` 限定照片。中断后用同一命令恢复。视频教程每 8 帧分组分析，优先遵守用户给出的时间或费用预算。

## 恢复、交付与网页

```text
<python> <skill>/scripts/colorist.py status --job <job>
<python> <skill>/scripts/colorist.py best-report --job <job> --id <id>
<python> <skill>/scripts/colorist.py select --job <job> --id <id> --version 0
<python> <skill>/scripts/colorist.py assess --job <job> --id <id>
<python> <skill>/scripts/colorist.py finalize --job <job>
<python> <skill>/scripts/colorist.py preview --job <job> [--stop]
```

JPG 与 XMP 都要匹配送评版本的 SHA256。百分制报告会校验加减分明细。旧任务的十分制评价可查看；若使用新版交付，需要重新独立评审。改变目标分会按原有有效百分制报告重判。改变指定评审模型或推理强度，需要匹配新要求的报告。同一目录的不同 RAW 若共用同一主文件名，交付时会提示解决旁车冲突。

每份新评审包含两张匿名 JPG。第一张在同色全幅上按实际透视投回成片，框外保留 68% 亮度，第二张是带哈希校验的干净成片。遮罩参考缓存位于任务的 `framing/`。未达标时，按评审建议放回相应边缘或撤回整组几何调整，保留调色并使局部蒙版对准原主体。升级旧任务会从有效历史中找回首次达标版。提示词、遮罩或软件升级不会让已经达标的照片重新送审。

如需在整批迭代期间先取得达标照片的 XMP，可用 `finalize --job <job> --ready`。未达标的照片仍留在同一任务中继续修改。

用户只重调某张时，用 `finalize --job <job> --id <id>` 单独交付。在已交付的同一版本上，重复交付会保留其他软件后来写入的 XMP。Lightroom Classic 把手调历史保存在目录中。核对同步时先比对导入步骤与当时交付的旁车，再检查之后的手动修改。从磁盘重新读取元数据会替换所选原片的当前设置，可用虚拟副本保留不同处理。[Adobe 元数据同步说明](https://helpx.adobe.com/lightroom-classic/desktop/organize-photos-in-lightroom-classic/photos.html)

预览仅监听本机，默认自动打开，`--no-browser` 可抑制打开浏览器。每张照片的评分轨迹显示实评和目标线。评分区的「最高分详评」和命令 `best-report` 都打开历次完整独立报告中得分最高的一份，同分取最后一次。可看来源版本、照片名称及简介、逐项加减分、风格判断和改进建议。历史记录可单看其他轮次，查看不会生成新版本。命令行版本索引从 0 开始，网页版本从 V01 开始。滑块拖动时显示快速帧。对已定稿单张确需再改时，在网页点「开始手动调整」，或在该张 `render` / `filters apply --id` 命令中加 `--reopen`。实际参数变化才开启新周期。

`G` 显示图库，`D` 单张修改照片，`Y` 切换对比，`Z` 缩放，`Tab` 切换侧栏，方向键换片，`Ctrl+Z` 恢复上一版本。点曲线支持点击添加控制点或双击删除内部点。正式输出以当前达标版本为准。

滑动对比时，滑轨两端对应当前可见照片的左右边缘。可拖动图上的分界线或下方滑块，在适合视图中也可以直接拖动照片。交换左右只交换两侧内容。使用滑块上的方向键微调，Home 和 End 查看整张原图或成片。已裁切、校直或做透视矫正的照片会用同一取景对齐前后两层。左右并排视图仍提供完整原始取景。

## 滤镜

`filters list` 获取可用滤镜和 ID。使用 `filters save --job <job> --id <id> --name <名称>` 保存达标版本的颜色设置。`filters apply --job <job> --filter <名称或ID> [--id <id>]` 在原有构图上套用颜色，不给其他照片覆盖裁切和透视。应用后生成新版本并再次评审。备份或迁移 skill 时保留 `filters/` 与 `references/filter-catalog.md`。
