"""Video frame sampling and overlay export for detection previews."""
import asyncio
import json
import logging
import shutil
import subprocess
import time
from tempfile import TemporaryDirectory
import weakref
from fractions import Fraction
from pathlib import Path

from fastapi import HTTPException
from PIL import Image, ImageDraw, ImageFont

MAX_VIDEO_SIZE = 4 * 1024**3
MAX_VIDEO_SECONDS = 3600
MAX_VIDEO_LONG_EDGE = 3840
MAX_VIDEO_SHORT_EDGE = 2160
_render_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()
# Single backend process. Only active jobs live here, completed files live in storage.
_jobs = {}


def cache_path(tenant_id, run_id, show_confidence=False) -> str:
    filename = 'rendered.mp4' if show_confidence else 'rendered-labels.mp4'
    return f'previews/{tenant_id}/{run_id}/{filename}'


def render_lock(run_id) -> asyncio.Lock:
    key = str(run_id)
    lock = _render_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _render_locks[key] = lock
    return lock


def frame_rate(interval):
    fraction = Fraction(str(interval)).limit_denominator(10000)
    return f'{fraction.denominator}/{fraction.numerator}'


def prepare(upload, directory, interval):
    source = Path(directory) / 'source'
    upload.seek(0)
    with source.open('wb') as target:
        shutil.copyfileobj(upload, target)
    try:
        result = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
            'stream=width,height:format=duration', '-of', 'json', str(source)], capture_output=True, check=True, timeout=30)
        metadata = json.loads(result.stdout)
        stream = metadata['streams'][0]
        width, height, duration = int(stream['width']), int(stream['height']), float(metadata['format']['duration'])
        if not 0 < duration <= MAX_VIDEO_SECONDS:
            raise HTTPException(400, f'视频时长须大于零且不超过 {MAX_VIDEO_SECONDS // 60} 分钟')
        if not 0 < min(width, height) <= MAX_VIDEO_SHORT_EDGE or max(width, height) > MAX_VIDEO_LONG_EDGE:
            raise HTTPException(400, f'视频分辨率不得超过 {MAX_VIDEO_LONG_EDGE}×{MAX_VIDEO_SHORT_EDGE}（支持竖屏）')
        if duration / interval > 5000:raise HTTPException(400,'采样帧超过5000张，请调大分析间隔')
        frames = Path(directory) / 'frames'
        frames.mkdir()
        subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-i', str(source), '-vf', f'fps={frame_rate(interval)}',
            '-frames:v', '5000', '-q:v', '3', str(frames / '%06d.jpg')], capture_output=True, check=True, timeout=2700)
        paths = sorted(frames.glob('*.jpg'))
        if not paths:raise ValueError('视频没有可分析的画面')
        return dict(width=width, height=height, duration=duration), paths
    except subprocess.TimeoutExpired:
        raise HTTPException(504, '视频解析或抽帧超时，请缩短视频后重试')
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError, TypeError):
        raise HTTPException(400, '视频无法解码，请检查文件格式或编码')


def progress_for(key):
    job = _jobs.get(key)
    if not job:
        return None
    state = job[1].copy()
    elapsed = time.monotonic() - state['started']
    result = dict(stage=state['stage'], elapsed=int(elapsed))
    if state['stage'] == 'drawing':
        result.update(done=state['done'], total=state['total'])
    elif state['stage'] == 'encoding':
        try:
            with state['report'].open('rb') as report:
                report.seek(max(0, report.seek(0, 2) - 4096))
                lines = report.read().split(b'\n')[:-1]
            stamp = next((line[12:] for line in reversed(lines) if line.startswith(b'out_time_us=')), b'0')
            total = state['duration']
            done = min(total, max(0, int(stamp) / 1_000_000))
            result.update(done=done, total=total)
            if done > 0:
                result['remaining'] = round((time.monotonic()-state['encoding_started']) * (total-done) / done)
        except (OSError, ValueError):
            pass
    return result


def start_render(storage, run_id, key, source_key, items, video, show_confidence):
    if key in _jobs:
        return _jobs[key][0]
    progress = dict(stage='queued', started=time.monotonic(), duration=video['duration'])

    async def generate():
        try:
            async with render_lock(run_id):
                if await storage.file_exists(key):
                    return
                progress.update(stage='preparing')
                with TemporaryDirectory() as directory:
                    source = await storage.get_file(source_key)
                    try:
                        with (Path(directory)/'source').open('wb') as target:
                            await asyncio.to_thread(shutil.copyfileobj, source, target)
                    finally:
                        source.close()
                    pending = asyncio.create_task(asyncio.to_thread(render, Path(directory)/'source',
                        items, video['interval'], directory, show_confidence, progress))
                    try:
                        output = await asyncio.shield(pending)
                    except asyncio.CancelledError:
                        await pending
                        raise
                    progress.update(stage='saving')
                    with Path(output).open('rb') as stream:
                        await storage.save_file(stream, key)
        except Exception as error:
            logging.getLogger(__name__).error('Video render failed for %s: %s', run_id, type(error).__name__)
            raise
        finally:
            _jobs.pop(key, None)

    task = asyncio.create_task(generate())
    _jobs[key] = task, progress
    task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
    return task


def render(source, items, interval, directory, show_confidence=False, progress=None):
    if progress is None:
        progress = {}
    progress.update(stage='drawing', done=0, total=len(items))
    overlays = Path(directory) / 'overlays'
    overlays.mkdir()
    width, height = items[0].width, items[0].height
    cjk_font = Path('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc')
    try:
        font = ImageFont.truetype(str(cjk_font) if cjk_font.exists() else 'DejaVuSans.ttf', max(14, width // 70))
    except OSError:
        font = ImageFont.load_default()
    for index, item in enumerate(items):
        picture = Image.new('RGBA', (width, height))
        draw = ImageDraw.Draw(picture)
        for box in item.predictions:
            x, y = box['x'], box['y']
            draw.rectangle((x, y, x + box['width'], y + box['height']), outline='#00e5a8', width=max(2, width // 500))
            label = box['label']
            if show_confidence and box.get('score') is not None:
                label += f" {box['score']:.1%}"
            draw.text((x, max(0, y - 20)), label, font=font, fill='white', stroke_width=2, stroke_fill='black')
        picture.save(overlays / f'{index + 1:06d}.png')
        progress['done'] = index + 1
    output = Path(directory) / 'result.mp4'
    report = Path(directory) / 'progress.txt'
    progress.update(stage='encoding', encoding_started=time.monotonic(), report=report)
    try:
        subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-y', '-progress', str(report), '-i', str(source), '-framerate', frame_rate(interval),
            '-i', str(overlays / '%06d.png'), '-filter_complex', '[0:v][1:v]overlay=0:0:shortest=0:eof_action=repeat[v]',
            '-map', '[v]', '-map', '0:a?', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac',
            '-movflags', '+faststart', str(output)], capture_output=True, check=True, timeout=3300)
    except (OSError, subprocess.SubprocessError):
        raise HTTPException(500, '视频绘制失败，请稍后重试')
    return output
