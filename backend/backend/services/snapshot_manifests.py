"""Storage for immutable frozen-manifest JSON."""
import json
from io import BytesIO

from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool

from services.storage import get_storage


def manifest_summary(manifest):
    return dict(training=manifest.get('training'), version_label=manifest.get('version_label'),
                asset_count=len(manifest.get('assets', [])))


def selection_manifest(manifest):
    """Counts for training and validation selectors. Jobs still validate the full manifest."""
    approved_only = manifest.get('approved_only')
    counts = dict(train=0, val=0, test=0)
    summary = dict(counts=counts, invalid=0, pending=0, rejected=0, unknown=0)
    for asset in manifest.get('assets', []):
        split = asset.get('split')
        if split in counts:
            counts[split] += 1
        else:
            summary['invalid'] += 1
        status = asset.get('review_status', 'approved' if approved_only is True else None)
        if status in ('pending', 'rejected'):
            summary[status] += 1
        elif status != 'approved':
            summary['unknown'] += 1
    return dict(labels=manifest.get('labels', []), approved_only=approved_only, split_summary=summary)


async def write_manifest(manifest, path):
    raw = await run_in_threadpool(json.dumps, manifest, ensure_ascii=False, separators=(',', ':'))
    with BytesIO(raw.encode('utf-8')) as stream:
        await get_storage().save_file(stream, path)


async def read_manifest(path, legacy=None):
    if path:
        try:
            with await get_storage().get_file(path) as stream:
                legacy = await run_in_threadpool(json.load, stream)
        except (OSError, ValueError):
            raise HTTPException(503, '读取冻结清单文件失败') from None
    if not isinstance(legacy, dict):
        raise HTTPException(503, '冻结清单缺失或格式无效')
    return legacy
