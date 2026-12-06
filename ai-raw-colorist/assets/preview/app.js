const $ = id => document.getElementById(id);
const token = document.querySelector('meta[name="colorist-token"]').content;
let state, currentId, layout = 'side', swapped = false, busy = false, revision = '', refreshing = false;
let inspectedIndex = null, trendOwner = null, manualAnchor = null;
let liveFraming = null, wipeBounds = null, wipePointer = null;
let changes = {}, sequence = 0, committedSequence = 0, displayedSequence = 0, lastEdit = 0;
let previewTimer, commitTimer, previewBusy = false, commitPromise = null, liveFailed = false, previewURL;
let zoom = 'fit', pan = {x: 0, y: 0}, activeCurve = 'ToneCurvePV2012', hslKind = 'Hue';
const invalidInputs = new Set();
const labels = {Exposure2012:'曝光度',Contrast2012:'对比度',Highlights2012:'高光',Shadows2012:'阴影',Whites2012:'白色色阶',Blacks2012:'黑色色阶',Temperature:'色温',Tint:'色调',WhiteBalance:'白平衡',Texture:'纹理',Clarity2012:'清晰度',Dehaze:'去朦胧',Vibrance:'自然饱和度',Saturation:'饱和度',Sharpness:'数量',SharpenRadius:'半径',PostCropVignetteAmount:'晕影',GrainAmount:'颗粒',SplitToningBalance:'平衡',ParametricShadows:'阴影',ParametricDarks:'暗色调',ParametricLights:'亮色调',ParametricHighlights:'高光',SplitToningShadowHue:'阴影 · 色相',SplitToningShadowSaturation:'阴影 · 饱和度',SplitToningHighlightHue:'高光 · 色相',SplitToningHighlightSaturation:'高光 · 饱和度'};
const colors = {Red:['红色','#be5a57'],Orange:['橙色','#bc8a54'],Yellow:['黄色','#b9af53'],Green:['绿色','#65925e'],Aqua:['浅绿色','#5ca0a2'],Blue:['蓝色','#5277a9'],Purple:['紫色','#8a69a4'],Magenta:['洋红色','#a36694']};
Object.assign(labels, {CropLeft:'左边界 %', CropTop:'上边界 %', CropRight:'右边界 %', CropBottom:'下边界 %',
  CropAngle:'校直角度 °', PerspectiveVertical:'垂直透视', PerspectiveHorizontal:'水平透视',
  LuminanceSmoothing:'明亮度降噪', ColorNoiseReduction:'颜色降噪',
  VignetteAmount:'镜头暗角量', VignetteMidpoint:'暗角中点'});
const cropEdges = new Set(['CropLeft', 'CropRight', 'CropTop', 'CropBottom']);
const framingLabels = {keep:'保留当前取景', widen:'放宽裁切', full:'恢复全幅'};
for (const [color,[label]] of Object.entries(colors)) for (const kind of ['Hue','Saturation','Luminance']) labels[kind+'Adjustment'+color] = label;
function element(tag, text, className) { const el = document.createElement(tag); if (text !== undefined) el.textContent = text; if (className) el.className = className; return el; }
function toast(text) { $('toast').textContent = text; $('toast').hidden = false; clearTimeout(toast.timer); toast.timer = setTimeout(() => $('toast').hidden = true, 4000); }
function file(path) { return '/file/' + path.split('/').map(encodeURIComponent).join('/'); }
function thumbnail(path) { return file(path) + '?thumb=1'; }
function item() { return state?.job.items.find(photo => photo.id === currentId) || state?.job.items[0]; }
function version() { const photo = item(); return photo?.current == null ? null : photo.versions[photo.current]; }
function displayVersion() { return inspectedIndex == null ? version() : item()?.versions.find(v => v.index === inspectedIndex) || version(); }
function viewOnly() { return state?.read_only || inspectedIndex != null; }
function frozenVersion(photo) {
  if (photo?.status !== 'accepted' || !Number.isInteger(photo.accepted_version) || photo.accepted_version !== photo.current) return null;
  return photo.versions[photo.accepted_version] || null;
}
function manualEditing() {
  const frozen = frozenVersion(item());
  return Boolean(frozen && manualAnchor?.id === currentId && manualAnchor.index === frozen.index && manualAnchor.hash === frozen.image_sha256);
}
function manualRequest() {
  const current = version();
  return {manual:manualEditing(), expected_version:current?.index, expected_hash:current?.image_sha256};
}
function editingLocked() {
  const photo = item();
  return viewOnly() || (frozenVersion(photo) ? !manualEditing() : Boolean(photo?.iteration_stop || photo?.status === 'needs_review' && version()));
}
function trajectory(photo) {
  const frozen = frozenVersion(photo);
  const start = Number.isInteger(photo.edit_start) ? photo.edit_start : 0;
  return photo.versions.filter(v => v.index >= start && (!frozen || v.index <= frozen.index));
}
function effectiveParams() { return {...state.defaults, ...displayVersion()?.parameters, ...(inspectedIndex == null ? changes : {})}; }
function dirty() { return Object.keys(changes).length > 0; }
function targetScore() { return state.job.target_score ?? 85; }
function reviewTask() {
  const task = state.reviews?.items?.[currentId];
  const v = version();
  return v && task?.version === v.index && task.image_sha256 === v.image_sha256 ? task : null;
}
function approved(photo) {
  const v = photo.current == null ? null : photo.versions[photo.current];
  return Boolean(frozenVersion(photo)) || (photo.status === 'accepted' && currentAssessment(v,photo) && v.review.score >= targetScore());
}
function framingChange(v) {
  const action = v?.review?.report?.framing?.action;
  return action === 'widen' || action === 'full' ? framingLabels[action] : '';
}
function needsFramingReview(v) {
  const policy = state.job.crop_review_protocol;
  if (!policy || !v) return false;
  const review = v.review;
  return !review?.framing_sha256 || review.protocol !== policy || v.framing_sha256 !== review.framing_sha256;
}
function currentAssessment(v = version(), photo = item()) {
  if (v && v === frozenVersion(photo)) return true;
  if (v && photo?.status === 'needs_review' && v.index === photo.current) return false;
  const review = v?.review;
  return review?.kind === 'independent' && review.scale === 100 &&
    v.image_sha256 && review.image_sha256 === v.image_sha256 && v.xmp_sha256 && review.xmp_sha256 === v.xmp_sha256 &&
    !needsFramingReview(v) &&
    (!state.job.review_model || state.job.review_model === review.model) &&
    (!state.job.review_effort || state.job.review_effort === review.effort);
}
function scoreText(review) {
  return review.scale === 100 ? review.score + '/100' : '旧版 ' + review.score + '/10';
}
function bestReview(photo) {
  if (Object.hasOwn(photo, 'best_review_version')) {
    return Number.isInteger(photo.best_review_version) ? photo.versions.find(v => v.index === photo.best_review_version && v.review?.report) || null : null;
  }
  let best = null;
  const fields = ['title','introduction','one_line','strengths','weaknesses','style','post_processing','shooting'];
  for (const v of photo.versions) {
    const review = v.review, report = review?.report;
    if (review?.kind !== 'independent' || review.scale !== 100 || !Number.isInteger(review.score) || review.score < 0 || review.score > 100 ||
        (state.job.review_model && review.model !== state.job.review_model) || (state.job.review_effort && review.effort !== state.job.review_effort) ||
        !v.image_sha256 || review.image_sha256 !== v.image_sha256 || !v.xmp_sha256 || review.xmp_sha256 !== v.xmp_sha256 ||
        !report || report.score !== review.score || !fields.every(key => typeof report[key] === 'string' && report[key].trim())) continue;
    const validPoints = (entries, sign) => Array.isArray(entries) && entries.every(entry =>
      entry && typeof entry.reason === 'string' && entry.reason.trim() && Number.isInteger(entry.points) && sign * entry.points > 0);
    if (!validPoints(report.additions, 1) || !validPoints(report.deductions, -1)) continue;
    const total = [...report.additions,...report.deductions].reduce((sum, entry) => sum + entry.points, 100);
    if (total !== report.score) continue;
    if (!best || review.score > best.review.score || (review.score === best.review.score && v.index > best.index)) best = v;
  }
  return best;
}
function versionLabel(v) { return v ? 'V' + String(v.index + 1).padStart(2, '0') : '原始照片'; }
function scoreFor(photo) {
  const current = photo.current == null ? null : photo.versions[photo.current];
  const review = current?.review;
  if (approved(photo)) {
    const delivery = (state.job.deliveries || []).find(entry => entry.id === photo.id && entry.version === current.index && entry.score === review?.score);
    const detail = delivery?.external_changes_preserved ? '已保留外部修改' : delivery?.kind === 'image' ? '已写回原图' : delivery ? '已写入 XMP' : '已达标';
    return {v:current, score:review?.score, scale:100, kind:'final', label:'定稿评分', detail};
  }
  if (!Number.isFinite(review?.score)) {
    const previous = current && photo.versions.findLast(v => v.index >= (photo.edit_start ?? 0) && v.index < current.index && Number.isFinite(v.review?.score));
    if (previous) return {v:current, scored:previous, score:previous.review.score, scale:previous.review.scale === 100 ? 100 : 10,
                          kind:'awaiting', label:'上轮评分', detail:'当前待评'};
    return {v:current, kind:'pending', label:'当前评分', detail:'待评审'};
  }
  if (photo.iteration_stop)
    return {v:current, score:review.score, scale:100, kind:'in-progress', label:'本周期最高分', detail:'迭代已停止'};
  if (review.scale !== 100) return {v:current, score:review.score, scale:10, kind:'legacy', label:'旧版评分', detail:'旧十分制'};
  if (!currentAssessment(current,photo))
    return {v:current, score:review.score, scale:100, kind:'outdated', label:'旧评得分', detail:needsFramingReview(current) ? '待取景复评' : '待重新评审'};
  const required = framingChange(current);
  return {v:current, score:review.score, scale:100, kind:'in-progress', label:'阶段评分', change:required,
          detail:required ? '需' + required : review.score < targetScore() ? '未达标' : '待调整'};
}
function scoreSeries(photo, includeAfterFinal = false) {
  const result = scoreFor(photo), frozen = frozenVersion(photo);
  const start = Number.isInteger(photo.edit_start) ? photo.edit_start : 0;
  let edits = 0;
  const rounds = (includeAfterFinal ? photo.versions : trajectory(photo)).map((v, i) => {
    const review = v.review, numeric = Number.isFinite(review?.score);
    const recheck = v.reason?.startsWith('独立复评');
    const afterFinal = Boolean(frozen && v.index > frozen.index);
    const label = afterFinal ? recheck ? '定稿后复评' : '定稿后旧记录' : v.index < start ? recheck ? '以往周期复评' : '以往周期' :
                  v.index === start ? start ? (v.recipe ? '新风格首评' : '手动首评') : '首评' : recheck ? '复评' : '返修 ' + (++edits);
    return {v, score:numeric ? review.score : null, kind:!numeric ? 'pending' : review.scale === 100 ? 'valid' : 'legacy',
            label, recheck, afterFinal, outdated:v !== frozen && numeric && review.scale === 100 && needsFramingReview(v),
            framing:framingChange(v), current:v.index === photo.current,
            final:result.kind === 'final' && v.index === result.v.index};
  });
  const numbers = [targetScore(), ...rounds.filter(round => round.kind === 'valid').map(round => round.score)];
  const min = Math.min(...numbers), max = Math.max(...numbers);
  const margin = Math.max(1, (max-min)*.15);
  const low = Math.max(0, min-margin), high = Math.min(100, max+margin);
  const y = value => 18 + (high-value)/(high-low)*38;
  rounds.forEach((round, i) => {
    round.x = 100 * (i + .5) / rounds.length;
    round.y = round.kind === 'valid' ? y(round.score) : 61;
    const previous = rounds[i-1];
    round.change = round.kind === 'valid' && previous?.kind === 'valid' ? round.score-previous.score : null;
    round.value = round.kind === 'valid' ? String(round.score) : round.kind === 'legacy' ? round.score + '/10' : '待评';
    round.description = [round.label, versionLabel(round.v), round.kind === 'valid' ? round.score + '/100' : round.kind === 'legacy' ? '旧版 ' + round.value : '待评审',
                         round.outdated ? '取景旧评' : round.framing ? '建议' + round.framing : '',
                         round.recheck ? '更新评审条件' : '',
                         round.change == null ? '' : round.change > 0 ? '上升 ' + round.change + ' 分' : round.change < 0 ? '下降 ' + Math.abs(round.change) + ' 分' : '持平',
                         round.final ? '定稿' : round.current ? '当前版本' : ''].filter(Boolean).join(' · ');
  });
  return {rounds, threshold:y(targetScore())};
}
function svgElement(tag, attributes = {}) {
  const el = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [name,value] of Object.entries(attributes)) el.setAttribute(name, value);
  return el;
}
function chartLines(series, miniature) {
  const svg = svgElement('svg', {viewBox:'0 0 1000 76', preserveAspectRatio:'none', 'aria-hidden':'true', 'class':'chart-lines'});
  const line = (y, className) => svg.append(svgElement('line', {x1:0, x2:1000, y1:y, y2:y, 'class':className}));
  if (!miniature) line(62, 'chart-grid');
  line(series.threshold, 'chart-target');
  let segment = [];
  function flush() {
    if (segment.length > 1) {
      const points = segment.map(p => (p.x*10) + ',' + p.y).join(' ');
      svg.append(svgElement('polygon', {points: (segment[0].x*10) + ',64 ' + points + ' ' + (segment.at(-1).x*10) + ',64', 'class':'chart-area'}));
      svg.append(svgElement('polyline', {points, 'class':'chart-path'}));
    }
    segment = [];
  }
  for (const round of series.rounds) {
    if (round.kind === 'valid') segment.push(round); else flush();
  }
  flush();
  return svg;
}
function scoreChart(photo, miniature = false) {
  const series = scoreSeries(photo);
  const plot = element('div', undefined, miniature ? 'spark-plot' : 'round-plot');
  if (!series.rounds.length) {
    plot.classList.add('empty-plot');
    plot.append(element('span', '等待首评'));
    return plot;
  }
  plot.append(chartLines(series, miniature));
  if (!miniature) plot.style.minWidth = Math.max(1, series.rounds.length) * 67 + 'px';
  const positions = element('div', undefined, 'plot-columns');
  positions.style.gridTemplateColumns = 'repeat(' + series.rounds.length + ', minmax(0,1fr))';
  for (const r of series.rounds) {
    const kind = r.kind === 'valid' ? r.final ? 'pass' : r.outdated ? 'outdated' : r.framing ? 'framing-change' : r.score >= targetScore() ? 'pass' : 'below' : r.kind;
    const node = element(miniature ? 'span' : 'button', undefined, 'round-node ' + kind + (r.final ? ' final' : '') + (r.current ? ' current' : ''));
    node.style.setProperty('--position', r.y / 76 * 100 + '%');
    node.title = r.description;
    node.append(element('i', undefined, 'round-dot'));
    if (miniature && (series.rounds.length <= 8 || r.current || r.final || r.kind !== 'valid' || r === series.rounds[0] || r === series.rounds.at(-1)))
      node.append(element('b', r.value, 'round-value'));
    if (!miniature) {
      node.dataset.version = r.v.index;
      node.setAttribute('aria-label', r.description + '，预览此版本');
      const shown = r.v.index === displayVersion()?.index;
      node.setAttribute('aria-pressed', String(shown));
      node.append(element('b', r.value, 'round-value'), element('span', r.label, 'round-label'));
      node.onmouseenter = node.onfocus = () => { $('review').textContent = r.description; };
      node.onmouseleave = node.onblur = () => { $('review').textContent = $('review').dataset.message || ''; };
      node.onclick = () => inspectVersion(r.v.index);
      node.onkeydown = event => {
        const step = event.key === 'ArrowLeft' ? -1 : event.key === 'ArrowRight' ? 1 : 0;
        if (!step) return;
        event.preventDefault(); event.stopPropagation();
        (step < 0 ? node.previousElementSibling : node.nextElementSibling)?.focus();
      };
    }
    positions.append(node);
  }
  plot.append(positions);
  if (miniature) {
    plot.setAttribute('role', 'img');
    plot.setAttribute('aria-label', '评分轨迹 ' + series.rounds.map(r => r.description).join('，') + '，目标 ' + targetScore());
  }
  return plot;
}
function inspectVersion(index) {
  if (busy || dirty() || commitPromise || invalidInputs.size) return toast('请等待当前调整保存后再查看版本。');
  if (!item().versions.some(v => v.index === index)) return;
  manualAnchor = null;
  inspectedIndex = index === item().current ? null : index;
  draw();
}
function serverRevision(next) { return next.revision ?? next.job.updated_at + '/' + (next.reviews?.revision ?? 0); }
async function api(path, data) {
  const response = await fetch('/api/' + path, {method: data ? 'POST' : 'GET', headers: {'X-Colorist-Token': token, 'Content-Type': 'application/json'}, body: data ? JSON.stringify(data) : undefined,
    signal: data ? undefined : AbortSignal.timeout(8000)});
  if (response.status === 204) return null;
  const value = await response.json();
  if (!response.ok) throw Error(value.error || '操作失败');
  return value;
}
function liveStatus(message, mode = '') {
  $('live-status').textContent = message;
  $('live-status').parentElement.className = 'editing-status ' + mode;
}
function updateActions() {
  if (!state) return;
  const pending = dirty() || !!commitPromise || invalidInputs.size > 0 || busy || !$('after').complete || !$('after').naturalWidth;
  const task = reviewTask();
  const locked = editingLocked() || Boolean(commitPromise);
  $('parameters').querySelectorAll('input, select, textarea, #reset-geometry').forEach(control => control.disabled = locked);
  $('parameters').querySelectorAll('.curve-preview').forEach(control => control.style.pointerEvents = locked ? 'none' : '');
  $('request-review').disabled = viewOnly() || pending || !version() || item().iteration_stop || currentAssessment() || ['queued','running'].includes(task?.status);
  $('open-report').disabled = !displayVersion()?.review;
  const best = bestReview(item());
  $('open-best').disabled = !best;
  $('open-best').title = best ? versionLabel(best) + ' · ' + scoreText(best.review) : '尚无完整独立评审';
  $('manual-adjust').hidden = viewOnly() || !frozenVersion(item());
  $('manual-adjust').textContent = manualEditing() ? '取消手动调整' : '开始手动调整';
  $('manual-adjust').disabled = pending;
  $('save-filter').disabled = viewOnly() || pending || !approved(item());
  $('save-filter-wide').disabled = $('save-filter').disabled;
  $('export-all').disabled = viewOnly() || pending || state.job.items.some(photo => !approved(photo));
  $('export-compact').disabled = $('export-all').disabled;
  $('undo').disabled = locked || pending || Boolean(frozenVersion(item())) || item().current == null || item().current <= (item().edit_start ?? 0);
  for (const id of ['presets','apply-all','apply-filter','reset']) $(id).disabled = locked;
  if (manualEditing()) $('apply-all').disabled = true;
  $('preset-list').querySelectorAll('button').forEach(control => control.disabled = locked);
  $('view-photo').setAttribute('aria-disabled', String(pending));
}
function queueEdit(key, value) {
  if (editingLocked()) return;
  changes[key] = value;
  if (manualEditing()) {
    const base = {...state.defaults, ...version().parameters};
    for (const [name, candidate] of Object.entries(changes))
      if (JSON.stringify(candidate) === JSON.stringify(base[name])) delete changes[name];
  }
  sequence++;
  lastEdit = performance.now();
  liveFailed = false;
  invalidInputs.delete(key);
  if (!dirty()) {
    clearTimeout(commitTimer);
    committedSequence = sequence;
    draw(true);
    return;
  }
  liveStatus('正在更新预览…', 'working');
  $('status').textContent = '调整中';
  updateActions();
  clearTimeout(commitTimer);
  if (!previewTimer && !previewBusy) previewTimer = setTimeout(() => {
    previewTimer = null;
    requestPreview().catch(reportLiveError);
  }, 80);
  commitTimer = setTimeout(() => commitEdits().catch(reportLiveError), 700);
}
function reportLiveError(error) {
  liveFailed = true;
  liveStatus('未能更新 · 请检查参数', 'error');
  toast(error.message);
}
async function requestPreview() {
  if (previewBusy || !dirty() || invalidInputs.size || busy) return;
  previewBusy = true;
  const requestedSequence = sequence, photoId = currentId, parameters = {...changes};
  try {
    const response = await fetch('/api/preview', {method: 'POST', headers: {'X-Colorist-Token': token, 'Content-Type': 'application/json'}, body: JSON.stringify({id: photoId, parameters}), signal: AbortSignal.timeout(12000)});
    if (!response.ok) throw Error((await response.json()).error || '实时预览失败');
    const blob = await response.blob();
    if (photoId === currentId && requestedSequence > committedSequence && requestedSequence > displayedSequence) {
      displayedSequence = requestedSequence;
      const previous = previewURL;
      previewURL = URL.createObjectURL(blob);
      liveFraming = {...version()?.parameters, ...parameters};
      $('stage').classList.remove('wipe-ready');
      $('after').src = previewURL;
      updateBeforeSource();
      $('version-text').textContent = '实时预览';
      $('status').textContent = '调整中';
      liveStatus(requestedSequence === sequence ? '预览已更新 · 正在保存…' : '正在更新预览…', 'working');
      if (previous) URL.revokeObjectURL(previous);
    }
  } catch (error) {
    if (photoId === currentId && requestedSequence === sequence && dirty())
      liveStatus('实时预览暂不可用，正在保存参数…', 'working');
  } finally {
    previewBusy = false;
    if (requestedSequence !== sequence && dirty() && !liveFailed) requestPreview().catch(reportLiveError);
  }
}
async function commitEdits(force = false) {
  if (commitPromise) return commitPromise;
  if (!dirty() || invalidInputs.size || liveFailed) return;
  if (!force && performance.now() - lastEdit < 680) {
    clearTimeout(commitTimer);
    commitTimer = setTimeout(() => commitEdits().catch(reportLiveError), 700 - (performance.now() - lastEdit));
    return;
  }
  const requestedSequence = sequence, photoId = currentId, parameters = {...changes};
  commitPromise = (async () => {
    await api('render', {id: photoId, parameters, ...manualRequest()});
    const next = await api('job');
    state = next;
    revision = serverRevision(next);
    if (photoId === currentId && requestedSequence === sequence) {
      changes = {};
      committedSequence = requestedSequence;
      draw(true);
      if (item().status !== 'needs_review') liveStatus('已自动保存');
    }
  })();
  updateActions();
  try { await commitPromise; }
  catch (error) { liveFailed = true; throw error; }
  finally {
    commitPromise = null;
    updateActions();
    if (dirty() && !liveFailed && !invalidInputs.size) {
      clearTimeout(commitTimer);
      commitTimer = setTimeout(() => commitEdits().catch(reportLiveError), Math.max(50, 700 - (performance.now() - lastEdit)));
    }
  }
}
async function flushEdits() {
  clearTimeout(commitTimer);
  clearTimeout(previewTimer);
  previewTimer = null;
  if (invalidInputs.size) throw Error('请先完成当前参数输入。');
  if (liveFailed && dirty()) throw Error('当前参数尚未保存，请修正参数后再切换照片或执行操作。');
  if (commitPromise) await commitPromise;
  if (dirty()) await commitEdits(true);
  if (dirty()) throw Error('参数尚未保存，请稍候再试。');
}
async function refresh(force = false) {
  if (!force && (refreshing || document.hidden || busy || dirty() || commitPromise || invalidInputs.size)) return;
  refreshing = true;
  let next;
  try { next = await api(!force && revision ? 'job?since=' + encodeURIComponent(revision) : 'job'); }
  finally { refreshing = false; }
  if (!next) return;
  if (!force && (busy || dirty() || commitPromise || invalidInputs.size || serverRevision(next) === revision)) return;
  const sameVersion = state && state.job.items.find(photo => photo.id === currentId)?.current ===
                               next.job.items.find(photo => photo.id === currentId)?.current;
  state = next;
  revision = serverRevision(next);
  if (!currentId) {
    const entry = new URLSearchParams(location.hash.slice(1));
    const named = entry.get('photo');
    currentId = state.job.items.find(photo => photo.id === named || photo.name === named)?.id || state.job.items[0]?.id;
    showEntryView(entry.get('view'));
  }
  draw(!force && sameVersion);
}
async function action(task, message) {
  if (busy || viewOnly()) return;
  try {
    await flushEdits();
    busy = true;
    $('parameters').inert = true;
    updateActions();
    liveStatus('正在处理照片…', 'working');
    await task();
    changes = {};
    invalidInputs.clear();
    await refresh(true);
    if (message) toast(message);
    liveStatus('实时预览已开启');
  } catch (error) { toast(error.message); liveStatus('操作未完成', 'error'); }
  finally { busy = false; $('parameters').inert = false; updateActions(); }
}
async function selectPhoto(id) {
  if (busy || id === currentId) return;
  try {
    await flushEdits();
    currentId = id;
    inspectedIndex = null;
    manualAnchor = null;
    changes = {};
    pan = {x: 0, y: 0};
    draw();
  } catch (error) { toast(error.message); }
}
function showEntryView(view) {
  if (view === 'library') setModule('library');
  if (view === 'wipe') {
    setModule('develop');
    setLayout('wipe');
  }
}
window.addEventListener('hashchange', async () => {
  if (!state || busy) return;
  const entry = new URLSearchParams(location.hash.slice(1));
  const selected = state.job.items.find(photo => photo.id === entry.get('photo') || photo.name === entry.get('photo'));
  if (selected) {
    await selectPhoto(selected.id);
    if (currentId !== selected.id) return;
  }
  showEntryView(entry.get('view'));
});
function draw(preserveControls = false) {
  const photo = item();
  if (!photo) return;
  if (manualAnchor && !manualEditing()) manualAnchor = null;
  if (inspectedIndex === photo.current) inspectedIndex = null;
  const v = displayVersion(), count = state.job.items.length;
  const finalCount = state.job.items.filter(p => scoreFor(p).kind === 'final').length;
  const rawParts = (photo.raw || '').replaceAll('\\','/').split('/');
  $('title').textContent = rawParts.at(-2) || '当前照片集';
  $('project-count').textContent = finalCount + ' / ' + count + ' 已定稿';
  $('project-progress').max = Math.max(count, 1);
  $('project-progress').value = finalCount;
  $('gallery-count').textContent = count + ' 张照片 · ' + finalCount + ' 张已定稿';
  $('intent').textContent = state.job.prompt || '按照片内容进行自然调色。';
  $('work-title').textContent = v?.review?.report?.title?.trim().replace(/^《(.*)》$/, '$1') || photo.name.replace(/\.[^.]+$/, '');
  $('photo-name').textContent = photo.name;
  $('subtitle').textContent = (photo.metadata?.size || []).join(' × ');
  liveFraming = null;
  updateBeforeSource();
  const after = file(v ? v.image : photo.original);
  if ($('after').getAttribute('src') !== after) {
    $('stage').classList.remove('wipe-ready');
    $('after').src = after;
  }
  $('version-text').textContent = v ? versionLabel(v) : '';
  $('back-current').hidden = inspectedIndex == null;
  if (inspectedIndex != null) liveStatus('正在查看历史版本');
  else if (frozenVersion(photo)) liveStatus(manualEditing() ? '手动调整已开启' : '定稿版本已锁定');
  else if (state.read_only) liveStatus('只读预览');
  else if (photo.iteration_stop) liveStatus(photo.iteration_stop);
  else if (photo.status === 'needs_review' && version()) liveStatus('本版评审完成后可继续调整');
  else if (!dirty() && !commitPromise) liveStatus('实时预览已开启');
  if (previewURL) { URL.revokeObjectURL(previewURL); previewURL = null; }
  drawReview();
  $('view-photo').hidden = !v;
  if (v) $('view-photo').href = file(v.image);
  $('photo-count').textContent = state.job.items.length + ' 张照片';
  const rasterCount = state.job.items.filter(photo => photo.source_backup).length;
  const exportLabel = rasterCount === count ? '写回原图' : rasterCount ? '交付照片与 XMP' : '写入源目录 XMP';
  $('export-all').textContent = $('export-compact').textContent = exportLabel;
  $('selection-info').textContent = String(state.job.items.indexOf(photo) + 1).padStart(2,'0') + ' / ' + count + ' 张';
  drawFilmstrip();
  drawHistory();
  drawPresets();
  drawLibrary();
  if (!preserveControls) drawParameters();
  updateActions();
}
function drawReview() {
  const photo = item(), result = scoreFor(photo), v = displayVersion(), review = v?.review, task = reviewTask();
  const target = '目标 ' + targetScore() + '/100';
  let label = '待评审', message = '', tone = 'pending';
  if (inspectedIndex != null) {
    const frozen = frozenVersion(photo);
    label = frozen && v.index > frozen.index ? v.reason?.startsWith('独立复评') ? '定稿后复评' : '定稿后旧记录' : '历史预览';
    tone = 'history';
    message = [versionLabel(v), review ? scoreText(review) : '待评审',
               framingChange(v) || (review && needsFramingReview(v) ? '取景旧评' : '')].filter(Boolean).join(' · ');
  } else if (photo.iteration_stop) {
    label = '迭代已停止';
    message = photo.iteration_stop;
    tone = 'in-progress';
  } else if (currentAssessment()) {
    label = approved(photo) ? '评审达标' : result.change ? '需' + result.change : review.score < targetScore() ? '待达标' : '待调整';
    tone = approved(photo) ? 'final' : 'in-progress';
    message = versionLabel(v) + ' · ' + (approved(photo) ? '当前定稿' : result.change ? '取景建议：' + result.change : '当前版本');
  } else if (task?.status === 'failed') {
    label = '评审未完成';
    message = task.error;
  } else if (task?.status === 'running' || task?.status === 'queued') {
    label = task.status === 'running' ? '独立评审中' : '已排队送审';
    message = label;
  } else if (review) {
    label = needsFramingReview(v) ? '待取景复评' : '待重新评审';
    message = scoreText(review) + (needsFramingReview(v) ? ' · 待全幅取景图与成片双图复评' : review.scale === 100 ? ' · 请按当前评审设置送审' : ' · 可送百分制盲评');
  } else if (v) {
    message = '当前版本尚待独立评审';
  }
  const chart = $('score-plot');
  const focused = document.activeElement?.closest('#score-plot .round-node')?.dataset.version;
  const scroll = trendOwner === currentId ? $('trend-scroll').scrollLeft : null;
  $('score-label').textContent = result.label;
  $('score-number').textContent = result.score ?? '—';
  $('score-scale').textContent = result.scale ? '/' + result.scale : '';
  $('score-summary').className = 'score-summary ' + result.kind;
  $('score-state').textContent = (result.v ? versionLabel(result.v) + ' · ' : '') + result.detail;
  $('target-label').textContent = '目标 ' + targetScore();
  $('round-count').textContent = (photo.reviewed_rounds ?? trajectory(photo).length) + ' 轮已评';
  chart.replaceChildren(scoreChart(photo));
  trendOwner = currentId;
  if (scroll != null) $('trend-scroll').scrollLeft = scroll;
  else if (v) {
    const node = chart.querySelector('[data-version="' + v.index + '"]');
    if (node) $('trend-scroll').scrollLeft = node.offsetLeft - $('trend-scroll').clientWidth/2 + node.offsetWidth/2;
  }
  if (focused != null) chart.querySelector('[data-version="' + focused + '"]')?.focus({preventScroll:true});
  $('status').textContent = label;
  $('status').className = 'status-badge ' + tone;
  $('review').dataset.message = message;
  $('review').textContent = message;
  $('review').title = target + ' · ' + message;
  $('open-report').hidden = !review;
  $('request-review').hidden = Boolean(currentAssessment() || photo.iteration_stop) || viewOnly();
  $('request-review').textContent = task?.status === 'failed' ? '重试独立评审' : '送独立评审';
}
function framingReport(v) {
  const review = v.review, decision = review.report?.framing;
  const knownDecision = decision && Object.hasOwn(framingLabels, decision.action);
  const boundImage = v.framing_image && review.framing_sha256 && (v.framing_sha256 === review.framing_sha256 ||
                     (!v.framing_sha256 && v.framing_image.endsWith('-' + review.framing_sha256 + '.jpg')));
  if (!knownDecision && !boundImage) return null;
  const section = element('section', undefined, 'framing-report');
  section.setAttribute('aria-label', '取景审查');
  const heading = element('div', undefined, 'framing-heading');
  heading.append(element('h4', '取景审查'));
  if (knownDecision) heading.append(element('span', framingLabels[decision.action], 'framing-decision ' + decision.action));
  section.append(heading);
  if (knownDecision) section.append(element('p', decision.reason));
  if (decision?.action === 'widen' && Array.isArray(decision.restore)) {
    const edges = ['左','上','右','下'];
    const restored = decision.restore.flatMap((n,i) => n > 0 && edges[i] ? [edges[i] + '侧 ' + Number((n*100).toFixed(1)) + '%'] : []);
    if (restored.length) section.append(element('p', '恢复已裁去的画面：' + restored.join('、'), 'framing-restore'));
  }
  if (boundImage) {
    const pair = element('div', undefined, 'framing-pair');
    function addImage(path, title, description) {
      const figure = element('figure'), link = element('a'), image = element('img');
      link.href = file(path); link.target = '_blank'; link.rel = 'noopener noreferrer';
      link.setAttribute('aria-label', '打开本轮' + title + '大图');
      const caption = element('figcaption');
      caption.append(element('strong',title), element('span','打开大图 ↗','framing-open'));
      image.alt = description;
      const note = element('small', description);
      image.onerror = () => { note.textContent = title + '暂时无法读取'; };
      image.src = link.href;
      link.append(image, caption);
      figure.append(link, note);
      pair.append(figure);
    }
    const activeGeometry = (state.schema.geometry_keys || []).some(key => (v.parameters?.[key] ?? state.defaults[key]) !== state.defaults[key]);
    const outside = review.protocol === 'framing-pair-68-v2' ? '框外保留 68% 亮度' : '框外压暗保留';
    addImage(v.framing_image, '全幅取景图', activeGeometry ? '框内正常，' + outside : '全幅取景，边框沿画面四边');
    if (v.image && v.image_sha256 && review.image_sha256 === v.image_sha256)
      addImage(v.image, '调色成片', '本轮实际显影的成片');
    section.append(pair);
  }
  return section;
}
function openReport(v, mode = 'version', photo = item()) {
  const review = v?.review;
  if (!review) return;
  const content = $('report-content');
  content.replaceChildren();
  const heading = mode === 'best' ? '最高分详评' : review.scale === 100 ? '本轮评语' : '旧版评审记录';
  $('report-heading').textContent = heading + ' · ' + versionLabel(v) + ' · ' + scoreText(review);
  const reviewer = [review.model, review.effort].filter(Boolean).join(' ');
  content.append(element('p', [photo.name, v.style || photo.style, reviewer].filter(Boolean).join(' · '), 'report-source'));
  const section = (heading, body) => {
    content.append(element('h3', heading));
    if (body) content.append(element('p', body));
  };
  const report = review.report;
  if (review.scale === 100 && report) {
    section('照片名称', report.title);
    section('照片简介', report.introduction);
    section('1. 总体评分：' + scoreText(review), '一句话短评：' + report.one_line);
    const framing = framingReport(v);
    if (framing) content.append(framing);
    section('2. 深度赏析');
    const sum = list => list.reduce((total, entry) => total + entry.points, 0);
    for (const [label, list] of [['加分项 (Points Added)', report.additions], ['扣分项 (Points Deducted)', report.deductions]]) {
      content.append(element('h4', label));
      const reasons = element('ul');
      for (const entry of list) reasons.append(element('li', entry.reason + '（' + (entry.points > 0 ? '+' : '') + entry.points + ' 分）'));
      if (!list.length) reasons.append(element('li', '无（0 分）'));
      content.append(reasons);
    }
    content.append(element('p', '核算：100 + ' + sum(report.additions) + ' + (' + sum(report.deductions) + ') = ' + review.score));
    section('3. 详细评价 (Pros & Cons)');
    for (const [label, key] of [['优点','strengths'],['不足','weaknesses'],['风格判定','style']]) content.append(element('p', label + '：' + report[key]));
    section('4. 改进建议 (Improvement)');
    content.append(element('p', '后期思路：' + report.post_processing), element('p', '拍摄建议：' + report.shooting));
  } else {
    section(scoreText(review), review.notes);
  }
  $('report-dialog').showModal();
  $('report-dialog').scrollTop = 0;
}
function drawFilmstrip() {
  const scroll = $('filmstrip').scrollLeft;
  const selected = $('filmstrip').dataset.selection;
  if ($('filmstrip').dataset.revision !== revision) {
    $('filmstrip').replaceChildren();
    state.job.items.forEach((photo, index) => {
      const button = element('button', undefined, 'thumb' + (photo.id === currentId ? ' active' : ''));
      const result = scoreFor(photo);
      button.title = photo.name + ' · ' + versionLabel(result.scored || result.v) + ' · ' + result.label + ' ' + (result.score == null ? '待评审' : result.score + '/' + result.scale) + ' · ' + result.detail;
      button.dataset.photo = photo.id;
      button.setAttribute('aria-label', button.title);
      button.setAttribute('aria-current', photo.id === currentId ? 'true' : 'false');
      const image = element('img');
      image.loading = 'lazy';
      image.src = thumbnail(result.v?.image || photo.original);
      image.alt = '';
      const score = element('span', undefined, 'thumb-score ' + result.kind);
      const qualifier = result.kind === 'awaiting' ? '上轮 ' : result.kind === 'outdated' ? '旧评 ' : result.change ? '待调 ' : '';
      const scoreTag = result.score == null ? '待评' : qualifier + result.score + (result.scale === 10 ? '/10' : '');
      score.append(element('i'), element('b', scoreTag));
      button.append(image, element('span', photo.name.replace(/\.[^.]+$/,''), 'thumb-name'), element('span', String(index + 1).padStart(2,'0'), 'thumb-number'), score);
      button.onclick = () => selectPhoto(photo.id);
      $('filmstrip').append(button);
    });
    $('filmstrip').dataset.revision = revision;
    $('filmstrip').scrollLeft = scroll;
  } else {
    for (const button of $('filmstrip').children) {
      button.classList.toggle('active',button.dataset.photo === currentId);
      button.setAttribute('aria-current', String(button.dataset.photo === currentId));
    }
  }
  if (selected !== currentId) keepSelectedInStrip();
  $('filmstrip').dataset.selection = currentId;
}
function keepSelectedInStrip() {
  const strip = $('filmstrip'), thumb = strip.querySelector('.active');
  if (!thumb) return;
  const delta = thumb.getBoundingClientRect().left - strip.getBoundingClientRect().left;
  if (delta < 0 || delta + thumb.offsetWidth > strip.clientWidth)
    strip.scrollLeft += delta + thumb.offsetWidth/2 - strip.clientWidth/2;
}
function drawHistory() {
  $('history-list').replaceChildren();
  const photo = item();
  $('history-count').textContent = photo.versions.length + ' 个版本';
  for (const round of scoreSeries(photo, true).rounds.reverse()) {
    const v = round.v;
    const button = element('button', undefined, 'history-item' + (displayVersion()?.index === v.index ? ' active' : ''));
    button.append(element('span', versionLabel(v), 'history-version'), element('span', round.label),
                  element('small', v.review ? scoreText(v.review) : '待评'));
    button.title = [round.description, v.reason].filter(Boolean).join(' · ');
    button.classList.toggle('after-final', round.afterFinal);
    button.dataset.version = v.index;
    button.onclick = () => inspectVersion(v.index);
    $('history-list').append(button);
  }
  if (!photo.versions.length) $('history-list').append(element('p', '导入原始照片', 'empty-note'));
}
function drawPresets() {
  const selected = $('presets').value;
  $('presets').replaceChildren(element('option', '选择预设'));
  $('presets').firstChild.value = '';
  $('preset-list').replaceChildren();
  $('preset-count').textContent = state.filters.length;
  $('preset-empty').hidden = state.filters.length > 0;
  for (const preset of state.filters) {
    const option = element('option', preset.name);
    option.value = preset.id;
    $('presets').append(option);
    const button = element('button', preset.name, 'preset-item');
    button.title = preset.description || preset.name;
    button.onclick = () => applyFilter(preset.id);
    $('preset-list').append(button);
  }
  $('presets').value = selected;
}
function applyFilter(identifier) {
  if (editingLocked()) return;
  if (!identifier) return toast('请选择预设。');
  const all = $('apply-all').checked;
  action(async () => {
    const result = await api('filter/apply', {id: currentId, filter: identifier, all, ...(all ? {} : manualRequest())});
    toast(`已应用 ${result.applied} 张${result.skipped.length ? '，待评或已停止 ' + result.skipped.length + ' 张' : ''}`);
  });
}
function drawLibrary() {
  if ($('library-grid').hidden) return;
  if ($('library-grid').dataset.revision === revision) {
    for (const card of $('library-grid').querySelectorAll('.library-card')) card.classList.toggle('active', card.dataset.photo === currentId);
    return;
  }
  const scroll = $('library-grid').scrollTop;
  $('library-grid').replaceChildren();
  for (const photo of state.job.items) {
    const button = element('button', undefined, 'library-card' + (photo.id === currentId ? ' active' : ''));
    const result = scoreFor(photo), v = result.v;
    button.dataset.photo = photo.id;
    button.title = photo.name + ' · 单击选择，双击进入修改照片';
    const image = element('img');
    image.alt = ''; image.loading = 'lazy';
    image.src = thumbnail(v?.image || photo.original);
    const summary = element('div', undefined, 'card-summary'), description = element('span', undefined, 'card-info');
    const title = (v?.review?.report?.title || result.scored?.review?.report?.title)?.replace(/^《(.*)》$/, '$1');
    description.append(element('strong', title || photo.name.replace(/\.[^.]+$/,'')), element('small', photo.name));
    const score = element('span', undefined, 'card-score ' + result.kind);
    const tag = {legacy:'旧 /10', final:'定稿', pending:'待评', outdated:'待复评', awaiting:result.scale === 10 ? '上轮 /10' : '上轮', 'in-progress':photo.status === 'iteration_stopped' ? '本轮最高' : result.change || '阶段'};
    const restored = result.score == null && photo.archived_score != null;
    score.append(element('b', String(result.score ?? photo.archived_score ?? '—')),
                 element('small', restored ? '归档评分' : tag[result.kind]));
    summary.append(description,score);
    const spark = scoreChart(photo, true), foot = element('span', undefined, 'card-foot');
    foot.append(element('span', '首评'), element('span', trajectory(photo).length + ' 轮'));
    button.append(image, summary, spark, foot);
    button.onclick = () => selectPhoto(photo.id);
    button.ondblclick = async () => { await selectPhoto(photo.id); setModule('develop'); };
    const tile = element('article', undefined, 'library-tile'), best = bestReview(photo);
    const details = element('button', '最高分详评', 'library-best');
    details.disabled = !best;
    details.title = best ? versionLabel(best) + ' · ' + scoreText(best.review) : '尚无完整独立评审';
    if (best) details.onclick = () => openReport(best,'best',photo);
    tile.append(button, details);
    $('library-grid').append(tile);
  }
  $('library-grid').dataset.revision = revision;
  $('library-grid').scrollTop = scroll;
}
function createControl(key, value) {
  const control = element('div', undefined, 'control');
  control.dataset.key = key;
  if (key === 'WhiteBalance') {
    control.classList.add('white-balance');
    control.append(element('label', '白平衡'));
    const select = element('select');
    select.setAttribute('aria-label', '白平衡');
    for (const [val,name] of [['As Shot','原照设置'],['Auto','自动'],['Custom','自定']]) {
      const option = element('option', name); option.value = val; option.selected = value === val; select.append(option);
    }
    select.onchange = () => queueEdit(key, select.value);
    control.append(select);
    return control;
  }
  const range = state.schema.numeric_ranges[key];
  const units = cropEdges.has(key) ? 100 : 1;
  const row = element('div', undefined, 'control-row');
  const label = element('label', labels[key] || key);
  label.title = '双击恢复默认值';
  const number = element('input');
  number.type = 'number'; number.min = range[0] * units; number.max = range[1] * units;
  number.step = key === 'Exposure2012' ? 0.05 : key === 'SharpenRadius' || key === 'CropAngle' || cropEdges.has(key) ? 0.1 : 1;
  number.value = Number((value * units).toFixed(5));
  number.setAttribute('aria-label', (labels[key] || key) + (key.includes('Adjustment') ? ' ' + key.replace('Adjustment',' ') : ''));
  const slider = element('input');
  slider.type = 'range'; slider.min = number.min; slider.max = number.max; slider.step = number.step; slider.value = number.value;
  slider.setAttribute('aria-label', (labels[key] || key) + '滑块');
  const update = (input, origin) => {
    if (editingLocked()) return;
    const val = Number(input) / units;
    if (origin !== number) number.value = input;
    if (input === '' || !Number.isFinite(val) || val < range[0] || val > range[1] ||
        (key.startsWith('Perspective') && !Number.isInteger(val))) {
      invalidInputs.add(key);
      liveStatus('请输入范围内的数值', 'error');
      updateActions();
      return;
    }
    if (cropEdges.has(key)) {
      const bounds = {};
      for (const edge of cropEdges) {
        const field = $('parameters').querySelector('[data-key="' + edge + '"] input[type="number"]');
        bounds[edge] = field.valueAsNumber / units;
      }
      if (Object.values(bounds).some(value => !Number.isFinite(value) || value < 0 || value > 1) ||
          bounds.CropLeft >= bounds.CropRight || bounds.CropTop >= bounds.CropBottom) {
        invalidInputs.add(key);
        liveStatus('裁切框必须保留正的宽度和高度', 'error');
        updateActions();
        return;
      }
      const previous = effectiveParams();
      for (const edge of cropEdges) {
        invalidInputs.delete(edge);
        if (bounds[edge] !== previous[edge]) changes[edge] = bounds[edge];
        $('parameters').querySelector('[data-key="' + edge + '"] input[type="range"]').value = bounds[edge] * units;
      }
    }
    if (origin !== slider) slider.value = input;
    if (key === 'Temperature' || key === 'Tint') {
      changes.WhiteBalance = 'Custom';
      const whiteBalance = $('parameters').querySelector('[aria-label="白平衡"]');
      if (whiteBalance) whiteBalance.value = 'Custom';
    }
    queueEdit(key, val);
  };
  number.oninput = () => update(number.value, number);
  slider.oninput = () => update(slider.value, slider);
  label.ondblclick = () => update(String(state.defaults[key] * units));
  row.append(label, number);
  control.append(row, slider);
  if (key.includes('Adjustment')) {
    const color = key.split('Adjustment')[1];
    control.style.setProperty('--channel', colors[color][1]);
  }
  return control;
}
function drawParameters() {
  const previousOpen = new Set([...$('parameters').querySelectorAll('details[open]')].map(el => el.dataset.group));
  const initial = !$('parameters').children.length;
  const params = effectiveParams();
  $('parameters').replaceChildren();
  $('param-count').textContent = Object.keys(params).length + ' 项';
  const basic = ['WhiteBalance','Temperature','Tint','Exposure2012','Contrast2012','Highlights2012','Shadows2012','Whites2012','Blacks2012','Texture','Clarity2012','Dehaze','Vibrance','Saturation'];
  const groups = [
    ['基本', basic], ['裁切与变换', state.schema.geometry_keys], ['色调曲线', ['ParametricHighlights','ParametricLights','ParametricDarks','ParametricShadows']],
    ['HSL / 颜色', Object.keys(params).filter(key => key.includes('Adjustment'))],
    ['颜色分级', Object.keys(params).filter(key => key.startsWith('SplitToning'))],
    ['细节', ['Sharpness','SharpenRadius','LuminanceSmoothing','ColorNoiseReduction'].filter(key => key in state.schema.numeric_ranges)],
    ['镜头校正', ['VignetteAmount','VignetteMidpoint'].filter(key => key in state.schema.numeric_ranges)],
    ['效果', ['PostCropVignetteAmount','GrainAmount']]
  ];
  for (const [name, keys] of groups) {
    if (!keys?.length) continue;
    const details = element('details', undefined, 'panel parameter-group');
    details.dataset.group = name;
    details.open = initial ? name === '基本' : previousOpen.has(name);
    details.append(element('summary', name));
    const content = element('div', undefined, 'panel-content' + (name === 'HSL / 颜色' ? ' hsl-controls' : ''));
    if (name === '色调曲线') createCurveEditor(content);
    if (name === 'HSL / 颜色') {
      const tabs = element('div', undefined, 'navigator-controls hsl-tabs');
      for (const [key,label] of [['Hue','色相'],['Saturation','饱和度'],['Luminance','明亮度']]) {
        const button = element('button', label, key === hslKind ? 'active' : '');
        button.onclick = () => {
          hslKind = key;
          tabs.querySelectorAll('button').forEach(el => el.classList.toggle('active', el === button));
          content.querySelectorAll('.control').forEach(el => el.hidden = !el.dataset.key.startsWith(key));
        };
        tabs.append(button);
      }
      content.append(tabs);
    }
    for (const key of keys) {
      if (name === '基本' && ['Exposure2012','Texture','Vibrance'].includes(key)) {
        const caption = element('div', undefined, 'parameter-subtitle');
        caption.append(element('span', key === 'Exposure2012' ? '色调' : key === 'Texture' ? '偏好' : '颜色'));
        content.append(caption);
      }
      const control = createControl(key, params[key]);
      if (name === 'HSL / 颜色') control.hidden = !key.startsWith(hslKind);
      content.append(control);
    }
    if (name === '裁切与变换') {
      const reset = element('button', '仅重置裁切与变换', 'quiet-button');
      reset.id = 'reset-geometry';
      reset.onclick = () => {
        for (const key of keys) {
          invalidInputs.delete(key);
          changes[key] = state.defaults[key];
        }
        queueEdit(keys[0], state.defaults[keys[0]]);
        drawParameters();
      };
      content.append(reset);
    }
    details.append(content);
    $('parameters').append(details);
  }
  if (Array.isArray(params.LocalMasks) && params.LocalMasks.length) {
    const masks = element('details', undefined, 'panel parameter-group');
    masks.dataset.group = '局部蒙版';
    masks.open = previousOpen.has('局部蒙版');
    const summary = element('summary', '局部蒙版');
    summary.append(element('span', params.LocalMasks.length + ' 个', 'summary-meta'));
    masks.append(summary);
    const list = element('div', undefined, 'panel-content mask-list');
    for (const mask of params.LocalMasks) {
      const row = element('div');
      row.append(element('strong', mask.name || '径向蒙版'), element('span', '曝光 ' + (mask.exposure || 0) + ' EV · 高光 ' + (mask.highlights || 0) + ' · 饱和度 ' + (mask.saturation || 0)));
      list.append(row);
    }
    masks.append(list);
    $('parameters').append(masks);
  }
}
function createCurveEditor(content) {
  const tabs = element('div', undefined, 'navigator-controls curve-tabs');
  const canvas = element('canvas', undefined, 'curve-preview');
  canvas.width = 270; canvas.height = 160;
  canvas.setAttribute('aria-label', '点曲线编辑器');
  canvas.title = '拖动控制点调曲线；单击添加，双击删除内部控制点';
  let points = structuredClone(effectiveParams()[activeCurve]);
  let selectedPoint = null;
  const paint = () => {
    const ctx = canvas.getContext('2d'), width = canvas.width, height = canvas.height;
    ctx.clearRect(0, 0, width, height);
    ctx.strokeStyle = '#3e3e3e'; ctx.lineWidth = 1;
    for (let n = 1; n < 4; n++) {
      ctx.beginPath(); ctx.moveTo(n*width/4,0);ctx.lineTo(n*width/4,height);ctx.stroke();
      ctx.beginPath(); ctx.moveTo(0,n*height/4);ctx.lineTo(width,n*height/4);ctx.stroke();
    }
    ctx.strokeStyle = '#555';ctx.beginPath();ctx.moveTo(0,height);ctx.lineTo(width,0);ctx.stroke();
    ctx.strokeStyle = activeCurve.endsWith('Red') ? '#d2827e' : activeCurve.endsWith('Green') ? '#86ba88' : activeCurve.endsWith('Blue') ? '#88a6d4' : '#c3c3c3';
    ctx.lineWidth = 1.5;ctx.beginPath();
    points.forEach(([x,y],i) => i ? ctx.lineTo(x/255*width,height-y/255*height) : ctx.moveTo(x/255*width,height-y/255*height));
    ctx.stroke();
    for (const [x,y] of points) { ctx.beginPath();ctx.arc(x/255*width,height-y/255*height,3,0,Math.PI*2);ctx.fillStyle='#bbb';ctx.fill(); }
  };
  for (const [key,label] of [['ToneCurvePV2012','RGB'],['ToneCurvePV2012Red','红'],['ToneCurvePV2012Green','绿'],['ToneCurvePV2012Blue','蓝']]) {
    const button = element('button', label, key === activeCurve ? 'active' : '');
    button.onclick = () => { activeCurve = key; points = structuredClone(effectiveParams()[key]); tabs.querySelectorAll('button').forEach(el => el.classList.toggle('active', el === button)); paint(); };
    tabs.append(button);
  }
  const location = event => { const rect = canvas.getBoundingClientRect();return [Math.round(Math.max(0,Math.min(255,(event.clientX-rect.left)/rect.width*255))),Math.round(Math.max(0,Math.min(255,(1-(event.clientY-rect.top)/rect.height)*255)))]; };
  canvas.onpointerdown = event => {
    const [x,y] = location(event);
    selectedPoint = points.findIndex(([px,py]) => Math.hypot(px-x,py-y) < 16);
    if (selectedPoint < 0) {
      if (points.length >= 32 || x <= 0 || x >= 255 || points.some(([px]) => px === x)) return;
      points.push([x,y]);points.sort((a,b)=>a[0]-b[0]);selectedPoint=points.findIndex(([px])=>px===x);
      queueEdit(activeCurve, structuredClone(points));
    }
    canvas.setPointerCapture(event.pointerId);paint();
  };
  canvas.onpointermove = event => {
    if (selectedPoint === null || selectedPoint < 0) return;
    let [x,y] = location(event);
    x = selectedPoint === 0 ? 0 : selectedPoint === points.length-1 ? 255 : Math.max(points[selectedPoint-1][0]+1,Math.min(points[selectedPoint+1][0]-1,x));
    points[selectedPoint] = [x,y];paint();queueEdit(activeCurve, structuredClone(points));
  };
  canvas.onpointerup = canvas.onpointercancel = () => selectedPoint = null;
  canvas.ondblclick = event => {const [x,y]=location(event);const index=points.findIndex(([px,py])=>Math.hypot(px-x,py-y)<16);if(index>0&&index<points.length-1){points.splice(index,1);paint();queueEdit(activeCurve,structuredClone(points));}};
  content.append(tabs, canvas);
  paint();
}
function histogram() {
  const image = $('after');
  if (!image.naturalWidth) return;
  const sample = document.createElement('canvas');
  sample.width = 240;sample.height = Math.max(1,Math.round(240*image.naturalHeight/image.naturalWidth));
  const ctx = sample.getContext('2d',{willReadFrequently:true});
  ctx.drawImage(image,0,0,sample.width,sample.height);
  const pixels = ctx.getImageData(0,0,sample.width,sample.height).data;
  const bins = Array.from({length:3},()=>new Array(256).fill(0));
  let shadows=0, highlights=0;
  for(let i=0;i<pixels.length;i+=4){for(let c=0;c<3;c++)bins[c][pixels[i+c]]++;const y=.2126*pixels[i]+.7152*pixels[i+1]+.0722*pixels[i+2];if(y<=1)shadows++;if(y>=254)highlights++;}
  const canvas=$('histogram'), plot=canvas.getContext('2d'), width=canvas.width,height=canvas.height;
  plot.clearRect(0,0,width,height);plot.globalCompositeOperation='source-over';plot.strokeStyle='#353535';plot.lineWidth=1;
  for(let n=1;n<4;n++){plot.beginPath();plot.moveTo(n*width/4,0);plot.lineTo(n*width/4,height);plot.stroke();}
  const maximum=Math.max(...bins.flat().map(value=>Math.sqrt(value)),1);
  plot.globalCompositeOperation='screen';
  bins.forEach((bin,c)=>{plot.beginPath();plot.moveTo(0,height);bin.forEach((value,i)=>plot.lineTo(i/255*width,height-Math.sqrt(value)/maximum*(height-6)));plot.lineTo(width,height);plot.closePath();plot.fillStyle=['#8d3636','#41844a','#3c518e'][c];plot.fill();});
  plot.globalCompositeOperation='source-over';
  const count=pixels.length/4;
  $('shadow-stat').textContent='阴影剪切 '+(shadows/count*100).toFixed(1)+'%';
  $('highlight-stat').textContent='高光剪切 '+(highlights/count*100).toFixed(1)+'%';
}
function setLayout(value) {
  layout=value;
  $('stage').className='stage '+layout+(swapped?' swapped':'')+(zoom!=='fit'?' zoomed':'');
  document.querySelectorAll('[data-layout]').forEach(button=>button.classList.toggle('active',button.dataset.layout===layout));
  updateBeforeSource();
  applyZoom();
}
function updateBeforeSource() {
  if (!state || !item()) return;
  const photo = item(), v = displayVersion(), before = $('before');
  let source = file(photo.original);
  if (layout === 'wipe') {
    const settings = liveFraming || v?.parameters || {};
    const geometry = Object.fromEntries(state.schema.geometry_keys.map(key => [key, settings[key] ?? state.defaults[key]]));
    if (Object.keys(geometry).some(key => geometry[key] !== state.defaults[key])) {
      source = '/comparison/' + encodeURIComponent(photo.id) + '/' + (v?.index ?? 'original') + '.jpg';
      const differentFraming = liveFraming && Object.keys(geometry).some(key => geometry[key] !== (v?.parameters?.[key] ?? state.defaults[key]));
      if (differentFraming) source += '?geometry=' + encodeURIComponent(JSON.stringify(geometry));
    }
  }
  if (before.getAttribute('src') !== source) {
    $('stage').classList.remove('wipe-ready');
    before.src = source;
  }
}
function setModule(module) {
  document.body.classList.toggle('library-mode',module==='library');
  $('library-grid').hidden=module!=='library';
  $('library-mode').classList.toggle('active',module==='library');
  $('develop-mode').classList.toggle('active',module!=='library');
  $('library-mode').setAttribute('aria-pressed', String(module==='library'));
  $('develop-mode').setAttribute('aria-pressed', String(module!=='library'));
  if(module==='library')drawLibrary();else requestAnimationFrame(applyZoom);
}
function setZoom(value) {
  zoom=value;pan={x:0,y:0};
  $('zoom-select').value=value;
  $('zoom-label').textContent=value==='fit'?'适合':Number(value)*100+'%';
  document.querySelectorAll('[data-zoom]').forEach(button=>button.classList.toggle('active',button.dataset.zoom===value));
  $('stage').classList.toggle('zoomed',value!=='fit');applyZoom();
}
function applyZoom() {
  if (!state || !item()) return;
  const originalWidth = item().metadata.width || $('before').naturalWidth;
  const after = $('after'), stage = $('stage'), viewport = after.parentElement;
  const wipe = layout === 'wipe' && viewport.clientWidth && viewport.clientHeight && after.complete && after.naturalWidth;
  let fitWidth;
  if (wipe) {
    const aspect = after.naturalWidth / after.naturalHeight;
    fitWidth = Math.min(viewport.clientWidth, viewport.clientHeight * aspect);
    const fitHeight = fitWidth / aspect;
    stage.style.setProperty('--wipe-fit-width', fitWidth + 'px');
    stage.style.setProperty('--wipe-fit-height', fitHeight + 'px');
    const scale = zoom === 'fit' ? 1 : Number(zoom) * (displayVersion()?.metrics?.width || originalWidth) / fitWidth;
    const limitX = Math.max(0, (fitWidth * scale - viewport.clientWidth) / 2);
    const limitY = Math.max(0, (fitHeight * scale - viewport.clientHeight) / 2);
    pan.x = Math.max(-limitX, Math.min(limitX, pan.x));
    pan.y = Math.max(-limitY, Math.min(limitY, pan.y));
  }
  for(const id of ['before','after']) {
    const fullWidth = id === 'before' && !wipe ? originalWidth : (displayVersion()?.metrics?.width || originalWidth);
    const image=$(id), scale=zoom==='fit'?1:Number(zoom)*(fullWidth/Math.max(1,fitWidth || image.clientWidth));
    image.style.setProperty('--zoom',scale);image.style.setProperty('--pan-x',pan.x+'px');image.style.setProperty('--pan-y',pan.y+'px');
  }
  wipeBounds = null;
  const before = $('before');
  if (wipe && before.complete && before.naturalWidth) {
    const s = stage.getBoundingClientRect(), view = viewport.getBoundingClientRect(), image = after.getBoundingClientRect();
    const left = Math.max(view.left, image.left), right = Math.min(view.right, image.right);
    const top = Math.max(view.top, image.top), bottom = Math.min(view.bottom, image.bottom);
    if (right > left && bottom > top) {
      wipeBounds = {left, right, top, bottom, stageLeft:s.left, viewLeft:view.left};
      stage.style.setProperty('--wipe-left', (left - s.left) + 'px');
      stage.style.setProperty('--wipe-width', (right - left) + 'px');
      stage.style.setProperty('--wipe-top', (top - s.top) + 'px');
      stage.style.setProperty('--wipe-height', (bottom - top) + 'px');
      stage.style.setProperty('--wipe-track-top', Math.min(s.height - 24, bottom - s.top + 3) + 'px');
      positionWipe();
    }
  }
  stage.classList.toggle('wipe-ready', Boolean(wipeBounds));
}
function positionWipe() {
  if (!wipeBounds) return;
  const stage = $('stage'), slider = $('wipe'), percent = Number(slider.value);
  const {left, right, stageLeft, viewLeft} = wipeBounds;
  const x = left + (right - left) * percent / 100;
  stage.style.setProperty('--wipe-cut', (x - viewLeft) + 'px');
  stage.style.setProperty('--wipe-position', (x - stageLeft) + 'px');
  stage.style.setProperty('--wipe-percent', percent + '%');
  stage.classList.toggle('wipe-end', percent === 0 || percent === 100);
  slider.setAttribute('aria-valuetext', (swapped ? '调色后 ' : '原图 ') + percent + '%，' + (swapped ? '原图 ' : '调色后 ') + (100 - percent) + '%');
}
function dragWipe(event) {
  if (!wipeBounds || wipePointer !== event.pointerId) return;
  const {left, right} = wipeBounds;
  $('wipe').value = Math.round(Math.max(0, Math.min(1, (event.clientX - left) / (right - left))) * 100);
  positionWipe();
}
function startWipe(event, onImage = false) {
  if (!event.isPrimary || event.button !== 0) return;
  applyZoom();
  if (!wipeBounds || (onImage && (event.clientX < wipeBounds.left || event.clientX > wipeBounds.right ||
      event.clientY < wipeBounds.top || event.clientY > wipeBounds.bottom))) return;
  event.preventDefault();
  wipePointer = event.pointerId;
  $('stage').classList.add('wipe-dragging');
  event.currentTarget.setPointerCapture(event.pointerId);
  dragWipe(event);
}
function finishWipe(event) {
  if (wipePointer !== event.pointerId) return;
  if (event.type === 'pointerup') dragWipe(event);
  wipePointer = null;
  $('stage').classList.remove('wipe-dragging');
}
function nextPhoto(delta) { const index=state.job.items.findIndex(photo=>photo.id===currentId);return selectPhoto(state.job.items[(index+delta+state.job.items.length)%state.job.items.length].id); }
$('after').onload=()=>{$('navigator').src=$('after').src;histogram();applyZoom();updateActions();};
$('before').onload=applyZoom;
document.querySelectorAll('[data-layout]').forEach(button=>button.onclick=()=>{setModule('develop');setLayout(button.dataset.layout);});
document.querySelectorAll('[data-zoom]').forEach(button=>button.onclick=()=>setZoom(button.dataset.zoom));
$('zoom-select').onchange=()=>setZoom($('zoom-select').value);
$('swap').onclick=()=>{swapped=!swapped;setLayout(layout);};
$('wipe').oninput=positionWipe;
$('wipe-divider').onpointerdown=startWipe;
$('wipe-divider').onpointermove=dragWipe;
for (const name of ['pointerup','pointercancel','lostpointercapture']) $('wipe-divider').addEventListener(name, finishWipe);
$('library-mode').onclick=()=>setModule('library');
$('develop-mode').onclick=()=>setModule('develop');
$('toggle-panels').onclick=()=>{document.body.classList.toggle('panels-hidden');requestAnimationFrame(applyZoom);};
$('previous').onclick=()=>nextPhoto(-1);$('next').onclick=()=>nextPhoto(1);
$('request-review').onclick=()=>{
  const v = version();
  if (v) action(()=>api('review', {id: currentId, version: v.index, image_sha256: v.image_sha256}), '当前版本已送独立评审');
};
$('open-report').onclick=()=>openReport(displayVersion());
$('open-best').onclick=()=>{const best=bestReview(item());if(best)openReport(best,'best');};
$('manual-adjust').onclick=()=>{
  const frozen = frozenVersion(item());
  if (viewOnly() || !frozen || dirty() || busy || commitPromise) return;
  manualAnchor = manualEditing() ? null : {id:currentId,index:frozen.index,hash:frozen.image_sha256};
  $('apply-all').checked=false;
  draw(true);
};
$('back-current').onclick=()=>{inspectedIndex=null;draw();};
$('close-report').onclick=()=>$('report-dialog').close();
$('export-all').onclick=$('export-compact').onclick=()=>action(async () => {
  const deliveries = await api('finalize', {});
  const preserved = deliveries.filter(entry => entry.external_changes_preserved).length;
  toast(preserved ? `交付完成，保留了 ${preserved} 张照片的外部修改` : '已交付 ' + deliveries.length + ' 张照片');
});
$('view-photo').onclick=event=>{if($('view-photo').getAttribute('aria-disabled')==='true')event.preventDefault();};
function saveDialog(event) {event?.preventDefault();event?.stopPropagation();if(!$('save-filter').disabled)$('filter-dialog').showModal();}
$('save-filter').onclick=saveDialog;$('save-filter-wide').onclick=saveDialog;
$('filter-dialog').addEventListener('close',()=>{if($('filter-dialog').returnValue==='save'){const name=$('filter-name').value,description=$('filter-description').value;action(()=>api('filter/save',{id:currentId,name,description}),'预设已永久保存');}});
$('apply-filter').onclick=()=>applyFilter($('presets').value);
$('undo').onclick=()=>{const index=item().current;if(index>0)action(()=>api('select',{id:currentId,version:index-1}),'已撤销到上一版');};
$('reset').onclick=()=>{if(editingLocked())return;invalidInputs.clear();for(const [key,value] of Object.entries(state.defaults))if(key!=='LocalMasks')changes[key]=value;queueEdit('WhiteBalance','As Shot');drawParameters();};
for(const viewport of document.querySelectorAll('.photo-viewport')) {
  let pointer;
  viewport.onpointerdown=event=>{
    if (!event.isPrimary || event.button !== 0) return;
    if (layout === 'wipe' && zoom === 'fit') return startWipe(event, true);
    pointer={id:event.pointerId,x:event.clientX,y:event.clientY,panX:pan.x,panY:pan.y,moved:false};
    if(zoom!=='fit'){viewport.setPointerCapture(event.pointerId);$('stage').classList.add('panning');}
  };
  viewport.onpointermove=event=>{
    if (event.pointerId === wipePointer) return dragWipe(event);
    if (!pointer || pointer.id !== event.pointerId || zoom === 'fit') return;
    const dx=event.clientX-pointer.x,dy=event.clientY-pointer.y;
    pointer.moved ||= Math.abs(dx)+Math.abs(dy)>3;
    pan={x:pointer.panX+dx,y:pointer.panY+dy};applyZoom();
  };
  viewport.onpointerup=event=>{
    if (event.pointerId === wipePointer) return finishWipe(event);
    if (pointer?.id === event.pointerId && !pointer.moved) setZoom(zoom==='fit'?'1':'fit');
    pointer=null;$('stage').classList.remove('panning');
  };
  for (const name of ['pointercancel','lostpointercapture']) viewport.addEventListener(name, event=>{
    finishWipe(event);pointer=null;$('stage').classList.remove('panning');
  });
}
new ResizeObserver(()=>requestAnimationFrame(applyZoom)).observe($('stage'));
window.addEventListener('resize',()=>{applyZoom();keepSelectedInStrip();});
window.addEventListener('beforeunload',event=>{if(dirty()||commitPromise){event.preventDefault();event.returnValue='';}});
document.addEventListener('keydown',event=>{
  if(['INPUT','TEXTAREA','SELECT'].includes(event.target.tagName)||document.querySelector('dialog[open]')||!state||busy)return;
  const key=event.key.toLowerCase();
  if(key==='arrowleft'||key==='arrowright'){event.preventDefault();nextPhoto(key==='arrowleft'?-1:1);}
  else if(key==='g')setModule('library');
  else if(key==='d'){setModule('develop');setLayout('single');}
  else if(key==='y'){setModule('develop');setLayout(layout==='single'?'side':'single');}
  else if(key==='tab' && event.shiftKey && (event.target===document.body || event.target===document.documentElement)){event.preventDefault();$('toggle-panels').click();}
  else if(key==='z') {if(event.ctrlKey||event.metaKey){event.preventDefault();$('undo').click();}else setZoom(zoom==='fit'?'1':'fit');}
  else if(key==='escape')setZoom('fit');
});
$('filmstrip').addEventListener('wheel',event=>{if(Math.abs(event.deltaY)>Math.abs(event.deltaX)){$('filmstrip').scrollLeft+=event.deltaY;event.preventDefault();}},{passive:false});
refresh(true).catch(error=>toast(error.message));
setInterval(()=>refresh().catch(()=>{}),4000);

