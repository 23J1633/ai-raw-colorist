"""CLI entrypoint. The launcher's working directory remains the RAW search root."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

SCRIPT_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_ROOT))


def parser():
    root = argparse.ArgumentParser(description='AI RAW 调色、实际渲染复核、网页预览和长期滤镜')
    commands = root.add_subparsers(dest='command', required=True)
    prepare = commands.add_parser('prepare', help='为 RAW、JPG 或 PNG 准备原始预览')
    prepare.add_argument('inputs', nargs='*')
    prepare.add_argument('--output')
    prepare.add_argument('--keep-work', action='store_true', help='仅在明确要求保留中间文件时启用')
    prepare.add_argument('--prompt', default='')
    prepare.add_argument('--reference', action='append', default=[])
    prepare.add_argument('--video', help='视频链接、分享文案或本地视频路径')
    prepare.add_argument('--cookies', help='明确指定的 Netscape cookies 文件')
    prepare.add_argument('--no-asr', action='store_true')
    prepare.add_argument('--recursive', action='store_true')
    prepare.add_argument('--edge', type=int, default=1800, help='预览长边；0 表示完整分辨率')
    prepare.add_argument('--filter', help='准备后立即渲染指定滤镜')
    prepare.add_argument('--style', help='指定风格，先由独立联网 agent 搜索公开参数')
    prepare.add_argument('--research', help='导入独立风格调研 agent 的 JSON')
    prepare.add_argument('--threshold', type=float, default=85)
    def reviewer_options(cmd):
        cmd.add_argument('--review-model', help='指定独立评审模型')
        cmd.add_argument('--review-effort', choices=['low', 'medium', 'high', 'xhigh', 'max', 'ultra'])
    def iteration_options(cmd):
        cmd.add_argument('--max-rounds', type=int, help='每张照片在当前编辑周期内的独立评审上限，默认 8')
        cmd.add_argument('--stall-rounds', type=int, help='连续多少轮未刷新最高分时停止，默认 3')
    reviewer_options(prepare)
    iteration_options(prepare)
    for name in ['add', 'render', 'review-packet', 'review', 'assess', 'best-report', 'target', 'seed-style', 'finalize', 'compact', 'track-scratch', 'preview', 'workbench-link', 'serve', 'run', 'status', 'select']:
        command = commands.add_parser(name)
        command.add_argument('--job', required=True)
        if name in ['render', 'review-packet', 'review', 'assess', 'best-report', 'select']:
            command.add_argument('--id', required=True, help='照片 ID 或唯一文件名')
        if name == 'add':
            command.add_argument('inputs', nargs='*', help='扫描文件或目录，只追加新发现的 RAW')
            command.add_argument('--recursive', action='store_true')
        elif name == 'track-scratch':
            command.add_argument('files', nargs='+', help='本次创建的文件，相对于任务的 scratch 目录')
        elif name == 'render':
            command.add_argument('--params', required=True, help='JSON 参数文件')
            command.add_argument('--patch', action='store_true', help='仅修改给定参数，保留其余当前设置')
            command.add_argument('--edge', type=int)
            command.add_argument('--reason', default='')
            command.add_argument('--reopen', action='store_true', help='应用户要求对指定定稿开始一次新的手动修改')
        elif name == 'review':
            command.add_argument('--packet', required=True)
            command.add_argument('--report', required=True, help='独立评审 agent 的完整 JSON 报告')
            command.add_argument('--reviewer', required=True, help='本次独立 agent 的标识')
            reviewer_options(command)
        elif name == 'assess':
            command.add_argument('--critic-config', help='指定无历史的独立视觉 API，默认使用本机 Codex')
        elif name == 'seed-style':
            command.add_argument('--style')
            command.add_argument('--research')
            command.add_argument('--id', action='append', help='可重复，用于混合题材的同风格照片')
            command.add_argument('--restyle', action='store_true', help='用户指定新风格时只对点名照片开启新一轮，保留旧版和评语')
        elif name == 'target':
            command.add_argument('--threshold', type=float)
            reviewer_options(command)
            iteration_options(command)
        elif name == 'select':
            command.add_argument('--version', type=int, required=True)
        elif name in ['finalize', 'run']:
            command.add_argument('--sidecars', action='store_true', help=argparse.SUPPRESS)
            command.add_argument('--no-browser', action='store_true')
            command.add_argument('--best-available', action='store_true', help='按用户要求交付已用完轮次的最高分定稿')
            if name == 'finalize':
                command.add_argument('--id', action='append', help='只交付点名的照片，可重复')
                command.add_argument('--ready', action='store_true', help='只写出当前已经达标的照片；其余照片继续保留在任务中')
            if name == 'run':
                command.add_argument('--config', help='AIxmpGenerator config.json 或兼容模型配置')
                command.add_argument('--critic-config', help='单独指定评审 API 配置')
                command.add_argument('--local', action='store_true', help='调色与盲评使用本机已登录的 Codex')
                command.add_argument('--max-rounds', type=int, help='每张照片本次执行最多评审的次数，仍受任务周期上限约束')
                command.add_argument('--threshold', type=float, help='覆盖任务保存的百分制目标')
                reviewer_options(command)
                command.add_argument('--workers', type=int, default=1, help='并行处理不同照片')
                command.add_argument('--id', action='append')
        elif name == 'preview':
            command.add_argument('--no-browser', action='store_true')
            command.add_argument('--stop', action='store_true')
        elif name == 'serve':
            command.add_argument('--port', type=int, default=0)
            command.add_argument('--fallback-port', action='store_true', help=argparse.SUPPRESS)
    commands.add_parser('schema', help='打印渲染器实际支持的参数')
    media = commands.add_parser('media', help='独立解析视频教程并保存帧、字幕和语音转写')
    media.add_argument('source')
    media.add_argument('--output', required=True)
    media.add_argument('--cookies')
    media.add_argument('--no-asr', action='store_true')
    media.add_argument('--interval', type=float, default=4)
    media.add_argument('--limit', type=int, default=120)
    frames = commands.add_parser('frames', help='针对教程关键时点补充抽帧')
    frames.add_argument('video')
    frames.add_argument('--output', required=True)
    frames.add_argument('--at', nargs='+', type=float, required=True)
    presets = commands.add_parser('filters')
    sub = presets.add_subparsers(dest='filter_command', required=True)
    sub.add_parser('list')
    for name in ['save', 'apply']:
        command = sub.add_parser(name)
        command.add_argument('--job', required=True)
        command.add_argument('--id', required=name == 'save')
        if name == 'save':
            command.add_argument('--name', required=True)
            command.add_argument('--description', default='')
        else:
            command.add_argument('--filter', required=True)
            command.add_argument('--no-browser', action='store_true')
            command.add_argument('--reopen', action='store_true', help='只对 --id 指定的单张定稿重新调色')
    return root


def output(value):
    print(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), flush=True)


def style_evidence(style, path):
    from colorist_core import research
    if path:
        report = research.load_research(path)
    elif not style or not style.strip():
        raise ValueError('请指定 --style 或独立调研的 --research JSON。')
    else:
        from colorist_core.isolated import run_agent
        report = research.validate_research(run_agent(research.research_prompt(style), web=True))
    if style and style.strip() != report['style'].strip():
        raise ValueError('调研报告中的风格与 --style 不符。')
    return report


def main(args):
    from colorist_core import jobs
    from colorist_core.common import discover, inside, job_location, read_json, source_folders
    from colorist_core.preview import launch
    from colorist_core.retention import finish

    def completed(**options):
        result = finish(args.job, **options)
        bench = result['workbench']
        target = bench['shortcuts'][0] if bench.get('mode') == 'final' else args.job
        return {**result, 'preview': launch(target, not args.no_browser)}
    if args.command == 'schema':
        from colorist_core.xmp import schema
        output(schema())
    elif args.command == 'prepare':
        if args.edge < 0:
            raise ValueError('--edge 不能为负数。')
        tutorial = None
        raws = discover(args.inputs, args.recursive)
        roots = source_folders(args.inputs)
        folder = job_location(args.output, raws, roots=roots, keep_work=args.keep_work)
        if (folder / 'job.json').exists():
            raise ValueError('任务目录已存在，使用 seed-style 或 run 继续。')
        if args.filter and (args.style or args.research):
            raise ValueError('固定滤镜和公开配方是两种首版来源，请选择其中之一。')
        evidence = style_evidence(args.style, args.research) if (args.style or args.research) else None
        folder, job = jobs.prepare(raws, folder, args.prompt, args.reference, False, args.edge, tutorial,
                                   args.threshold, args.review_model, args.review_effort,
                                   jobs.DEFAULT_MAX_ROUNDS if args.max_rounds is None else args.max_rounds,
                                   jobs.DEFAULT_STALL_ROUNDS if args.stall_rounds is None else args.stall_rounds,
                                   roots=roots, keep_work=args.keep_work)
        if args.video:
            from colorist_core.media import prepare_tutorial
            tutorial = prepare_tutorial(args.video, folder / 'tutorial', args.cookies, not args.no_asr)
            with jobs.lock(folder):
                job = jobs.load_job(folder)
                job['tutorial'] = tutorial
                jobs.save_job(folder, job)
        if evidence:
            jobs.start_style(folder, evidence)
        if args.filter:
            preset = jobs.get_filter(args.filter)
            for item in job['items']:
                jobs.apply_filter(folder, item['id'], preset)
            launch(folder)
        output({'job': str(folder.resolve()), 'items': [{'id': i['id'], 'name': i['name'], 'original': str(inside(folder, i['original']))} for i in job['items']],
                'tutorial': str(Path(folder) / 'tutorial/tutorial.json') if tutorial else None})
    elif args.command == 'workbench-link':
        if Path(args.job).is_file():
            output(finish(args.job)['workbench'])
        else:
            from colorist_core.workspace import ensure_entries
            output(ensure_entries(args.job))
    elif args.command == 'compact':
        output(finish(args.job, compact_only=True))
    elif args.command == 'track-scratch':
        from colorist_core.retention import track_scratch
        track_scratch(args.job, args.files)
        output({'tracked': len(args.files)})
    elif args.command == 'add':
        output({'added': jobs.add_raws(args.job, args.inputs, args.recursive)})
    elif args.command == 'seed-style':
        evidence = style_evidence(args.style, args.research)
        output({'recipe': jobs.start_style(args.job, evidence, args.id, restyle=args.restyle), 'style': evidence['style']})
    elif args.command == 'target':
        job = jobs.set_review_policy(args.job, args.threshold, args.review_model, args.review_effort, args.max_rounds, args.stall_rounds)
        output({key: job.get(key) for key in ['target_score', 'review_model', 'review_effort', 'max_rounds', 'stall_rounds']})
    elif args.command == 'render':
        if args.edge is not None and args.edge < 0:
            raise ValueError('--edge 不能为负数。')
        result = jobs.render_version(args.job, args.id, read_json(args.params), args.patch, args.edge, args.reason,
                                     explicit_edit=args.reopen)
        output({**result, 'view_image': str(inside(args.job, result['image']))})
    elif args.command == 'review-packet':
        output(jobs.review_packet(args.job, args.id))
    elif args.command == 'review':
        output(jobs.record_review(args.job, args.id, args.packet, read_json(args.report),
                                  args.reviewer, args.review_model, args.review_effort))
    elif args.command == 'assess':
        from colorist_core.ai import assess_current, config_from
        output(assess_current(args.job, args.id, config_from(args.critic_config) if args.critic_config else None))
    elif args.command == 'select':
        output(jobs.select_version(args.job, args.id, args.version))
    elif args.command == 'best-report':
        output(jobs.best_report(args.job, args.id))
    elif args.command == 'status':
        job = jobs.load_job(args.job)
        output({'job': str(Path(args.job).resolve()), 'status': job['status'], 'target_score': job['target_score'],
                'max_rounds': job['max_rounds'], 'stall_rounds': job['stall_rounds'], 'items': [
            {'id': item['id'], 'name': item['name'], 'status': item['status'], 'current': item['current'],
             'reviewed_rounds': item['reviewed_rounds'], 'pending_version': item['pending_version'], 'iteration_stop': item['iteration_stop'],
             'delivery_kind': 'image' if item.get('source_backup') else 'xmp',
             'accepted_version': item['accepted_version'], 'best_review_version': item['best_review_version'],
             'original': str(inside(args.job, item['original'])),
             'candidate': ({**item['versions'][item['current']], 'view_image': str(inside(args.job, item['versions'][item['current']]['image']))}
                           if item['current'] is not None else None)} for item in job['items']]})
    elif args.command == 'finalize':
        output(completed(ready_only=args.ready, identifiers=args.id, best_available=args.best_available))
    elif args.command == 'preview':
        if args.stop:
            if Path(args.job).is_file():
                from colorist_core.final_gallery import stop
                stop(Path(args.job))
                output({'stopped': True})
                return 0
            import requests
            state = read_json(Path(args.job) / 'server.json')
            requests.post(state['url'] + '/api/stop', json={}, headers={'X-Colorist-Token': state['token']}, timeout=5).raise_for_status()
            output({'stopped': True})
        else:
            output({'url': launch(args.job, not args.no_browser)})
    elif args.command == 'serve':
        from colorist_core.preview import serve
        serve(args.job, args.port, fallback_port=args.fallback_port)
    elif args.command == 'run':
        from colorist_core.ai import config_from, run_loop, LocalEditor, VisionClient
        local = args.local or not (args.config or os.getenv('COLORIST_API_KEY') or os.getenv('OPENAI_API_KEY'))
        edit_config = None if local else config_from(args.config)
        critic_config = config_from(args.critic_config) if args.critic_config else edit_config
        client = LocalEditor() if local else VisionClient(edit_config)
        if any(value is not None for value in (args.threshold, args.review_model, args.review_effort)):
            jobs.set_review_policy(args.job, args.threshold, args.review_model, args.review_effort)
        results = run_loop(args.job, client, args.max_rounds, identifiers=args.id,
                           critic_config=critic_config, workers=args.workers)
        job = jobs.load_job(args.job)
        selected = [jobs.get_item(job, key) for key in args.id] if args.id else job['items']
        eligible = {'accepted','iteration_stopped'} if args.best_available else {'accepted'}
        if all(item['status'] in eligible for item in selected):
            output({'results': results, **completed(identifiers=args.id, best_available=args.best_available)})
        else:
            status = 'iteration_stopped' if all(item['status'] in {'accepted', 'iteration_stopped'} for item in selected) else 'needs_review'
            from colorist_core.workspace import ensure_entries
            output({'results': results, 'status': status, 'workbench': ensure_entries(args.job), 'preview': launch(args.job, not args.no_browser)})
            return 3
    elif args.command in ['media', 'frames']:
        from colorist_core.media import prepare_tutorial, extract_frames
        if args.command == 'media':
            result = prepare_tutorial(args.source, job_location(args.output), args.cookies, not args.no_asr, args.interval, args.limit)
        else:
            result = extract_frames(Path(args.video).resolve(), job_location(args.output), at=args.at)
        output(result)
    elif args.command == 'filters':
        if args.filter_command == 'list':
            output(jobs.filter_list())
        elif args.filter_command == 'save':
            output(jobs.save_filter(args.job, args.id, args.name, args.description))
        else:
            preset = jobs.get_filter(args.filter)
            job = jobs.load_job(args.job)
            if args.reopen and not args.id:
                raise ValueError('重新修改已定稿照片需要 --id 指定单张照片。')
            items = [jobs.get_item(job, args.id)] if args.id else job['items']
            items = [item for item in items if item['status'] != 'accepted' or args.reopen]
            applied, skipped = 0, []
            for item in items:
                try:
                    jobs.apply_filter(args.job, item['id'], preset, explicit_edit=args.reopen)
                except jobs.IterationBlocked as error:
                    if args.id:
                        raise
                    skipped.append({'name': item['name'], 'reason': str(error)})
                else:
                    applied += 1
            output({'applied': applied, 'skipped': skipped, 'preview': launch(args.job, not args.no_browser)})
    return 0


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    arguments = parser().parse_args()
    from bootstrap import ensure
    executable = ensure()
    if Path(sys.prefix).resolve() != executable.parent.parent.resolve():
        raise SystemExit(subprocess.call([str(executable), str(Path(__file__).resolve()), *sys.argv[1:]]))
    try:
        raise SystemExit(main(arguments))
    except (Exception, KeyboardInterrupt) as error:
        output({'error': str(error) or '操作已中止，已写出的版本仍然保留。', 'type': type(error).__name__})
        raise SystemExit(2)
