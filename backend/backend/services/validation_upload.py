"""Project-scoped staging for external detection validation data."""
import hashlib
import json
import os
import shutil
import tarfile
import tempfile
import time
import zipfile
from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from uuid import UUID, uuid4

import yaml
from fastapi import HTTPException
from PIL import Image

from config.settings import settings
from services.image_uploads import IMAGES, member_info, members, open_archive, safe_name


TTL = 7 * 24 * 60 * 60
IMAGE_FORMATS = {'JPEG': '.jpg', 'PNG': '.png', 'WEBP': '.webp', 'BMP': '.bmp'}


def project_directory(project):
    base = Path(settings.STORAGE_LOCAL_PATH).resolve()
    path = base / '.backups' / 'val-uploads' / str(int(project.tenant_id)) / str(UUID(str(project.id)))
    if path.resolve() != path:
        raise HTTPException(400, '验证集暂存路径无效')
    return path


def stage_archive(file, filename, project):
    name = (filename or '').lower()
    if not name.endswith(('.zip', '.tar', '.tar.gz')):
        raise HTTPException(422, '请选择 ZIP、TAR 或 TAR.GZ 验证集')
    schema = project.label_schema or {}
    labels, keypoints = schema.get('labels') or [], schema.get('keypoints') or []
    root = project_directory(project)
    root.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - TTL
    for candidate in root.iterdir():
        try:
            if not candidate.name.startswith('.pending-'):
                UUID(candidate.name)
            expired = candidate.is_dir() and candidate.resolve() == candidate and candidate.stat().st_mtime < cutoff
        except (ValueError, FileNotFoundError):
            continue
        if expired:
            shutil.rmtree(candidate, ignore_errors=True)
    upload_id = str(uuid4())
    try:
        file.seek(0, os.SEEK_END)
        if file.tell() > settings.MAX_ARCHIVE_UPLOAD_SIZE:
            raise HTTPException(413, '验证集压缩包超过上传大小限制')
        file.seek(0)
        digest = hashlib.file_digest(file, 'sha256').hexdigest()
        with tempfile.TemporaryDirectory(prefix='.pending-', dir=root) as temporary:
            workspace = Path(temporary)
            output = workspace / 'ready'
            output.mkdir()
            entries = read_entries(file, 'zip' if name.endswith('.zip') else 'tar', workspace)
            images = {}
            for path, extracted in entries.items():
                if path.suffix.lower() not in IMAGES:
                    continue
                with Image.open(extracted) as picture:
                    width, height = picture.size
                    image_format = picture.format
                    picture.verify()
                with Image.open(extracted) as picture:
                    picture.load()
                if image_format not in IMAGE_FORMATS:
                    raise ValueError(f'图片格式无效：{path}')
                with extracted.open('rb') as source:
                    content_hash = hashlib.file_digest(source, 'sha256').hexdigest()
                id = str(uuid4())
                saved = id + IMAGE_FORMATS[image_format]
                extracted.rename(output / saved)
                images[path] = dict(id=id, file=saved, original_name=path.name, format=image_format,
                                    width=width, height=height, content_hash=content_hash, boxes=[])
            if not images:
                raise ValueError('压缩包没有可用图片')
            coco = [p for p in entries if p.name == '_annotations.coco.json' or
                    ('annotations' in p.parts[:-1] and p.suffix == '.json')]
            if coco:
                mapping, pose = read_coco(entries, coco, images, labels, keypoints)
                format = 'coco'
            else:
                mapping, pose = read_yolo(entries, images, labels, keypoints)
                format = 'yolo_pose' if pose else 'yolo'
            counts = Counter(label for row in images.values() for label in {box['label'] for box in row['boxes']})
            summary = dict(validation_upload_id=upload_id, sha256=digest, format=format, image_count=len(images),
                           images_by_label=dict(counts), label_mapping=mapping, kpt_shape=[len(keypoints), 3] if pose else None)
            (output / 'upload.json').write_text(json.dumps(dict(summary=summary, keypoints=keypoints if pose else [],
                                                               images=list(images.values())), ensure_ascii=False), encoding='utf-8')
            output.rename(root / upload_id)
            return summary
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError, RuntimeError, OSError, EOFError,
            zipfile.BadZipFile, tarfile.TarError, yaml.YAMLError, Image.DecompressionBombError) as exc:
        raise HTTPException(422, f'验证集校验失败：{exc}' if isinstance(exc, ValueError) else '验证集压缩包或标注不可读') from None


def read_entries(file, kind, workspace):
    result, seen, total = {}, set(), 0
    with open_archive(file, kind) as archive:
        for index, entry in enumerate(members(archive, kind), 1):
            name, size, directory = member_info(entry, kind)
            total += size
            if size < 0 or index > settings.MAX_ARCHIVE_FILES or total > settings.MAX_ARCHIVE_EXPANDED_SIZE:
                raise ValueError('压缩包超过条目数量或展开大小限制')
            path = PurePosixPath(name)
            if directory:
                continue
            if path.as_posix().casefold() in seen:
                raise ValueError(f'重复文件路径：{path}')
            seen.add(path.as_posix().casefold())
            if path.suffix.lower() not in (*IMAGES, '.txt', '.yaml', '.yml', '.json'):
                continue
            if size > settings.MAX_UPLOAD_SIZE:
                raise ValueError(f'压缩包内文件超过大小限制：{path}')
            result[path] = workspace / str(index)
            with (archive.open(entry) if kind == 'zip' else archive.extractfile(entry)) as source:
                with result[path].open('wb') as target:
                    shutil.copyfileobj(source, target)
    return result


def normalized_points(values, names, dimensions, width, height):
    if len(values) != len(names) * dimensions:
        raise ValueError('关键点数量或维度与项目配置不一致')
    result = []
    for index, name in enumerate(names):
        row = values[index * dimensions:(index + 1) * dimensions]
        x, y = row[:2]
        visibility = row[2] if dimensions == 3 else 2
        if not (0 <= x <= width and 0 <= y <= height and visibility in (0, 1, 2)):
            raise ValueError('关键点坐标或可见性无效')
        result.append(dict(name=name, x=x if visibility else 0, y=y if visibility else 0, visibility=int(visibility)))
    return result


def category_mapping(names, labels):
    if len(set(names.values())) != len(names) or any(value not in labels for value in names.values()):
        raise ValueError('验证集类别必须按名称与项目类别匹配')
    return names


def read_yolo(entries, images, labels, keypoints):
    config_files = [value for path, value in entries.items() if path.name in ('data.yaml', 'data.yml')]
    classes_files = [value for path, value in entries.items() if path.name == 'classes.txt']
    if len(config_files) > 1 or (not config_files and len(classes_files) > 1):
        raise ValueError('验证集类别配置文件不唯一')
    config = yaml.safe_load(config_files[0].read_text(encoding='utf-8-sig')) if config_files else {}
    if not isinstance(config, dict):
        raise ValueError('data.yaml 格式无效')
    names = config.get('names')
    if names is None and classes_files:
        names = classes_files[0].read_text(encoding='utf-8-sig').splitlines()
    if isinstance(names, list):
        names = dict(enumerate(names))
    if names is not None:
        if not isinstance(names, dict) or not names:
            raise ValueError('YOLO 类别定义无效')
        if any(type(key) is not int and (not isinstance(key, str) or not key.isascii() or not key.isdecimal()) for key in names):
            raise ValueError('YOLO 类别编号无效')
        mapping = {int(key): value for key, value in names.items()}
        if sorted(mapping) != list(range(len(names))):
            raise ValueError('YOLO 类别必须从 0 开始连续编号')
    else:
        nc = config.get('nc', len(labels))
        if type(nc) is not int or not 0 < nc <= len(labels):
            raise ValueError('YOLO 类别数量与项目配置不兼容')
        mapping = dict(enumerate(labels[:nc]))
    if config.get('nc', len(mapping)) != len(mapping):
        raise ValueError('YOLO 类别数量与名称定义不一致')
    category_mapping(mapping, labels)
    shape = config.get('kpt_shape')
    manifests = [value for path, value in entries.items() if path.name == 'manifest.json']
    manifest = json.loads(manifests[0].read_text(encoding='utf-8-sig')) if len(manifests) == 1 else {}
    label_paths = {p for p in entries if p.suffix == '.txt' and 'labels' in p.parts[:-1]}
    matched = set()
    for path, row in images.items():
        parts = list(path.parts)
        if 'images' not in parts[:-1]:
            raise ValueError(f'YOLO 图片须位于 images 目录：{path}')
        parts[len(parts) - 1 - parts[::-1].index('images')] = 'labels'
        label_path = PurePosixPath(*parts).with_suffix('.txt')
        if label_path in matched:
            raise ValueError(f'多张图片共用同一标签路径：{label_path}')
        if label_path not in label_paths:
            continue
        matched.add(label_path)
        width, height = row['width'], row['height']
        for line in entries[label_path].read_text(encoding='utf-8-sig').splitlines():
            if not (values := line.split()):
                continue
            category = int(values[0])
            cx, cy, bw, bh, *points = map(float, values[1:])
            x, y = cx - bw / 2, cy - bh / 2
            eps = 1e-9
            if category not in mapping or not (0 < bw <= 1 and 0 < bh <= 1 and
                    x >= -eps and y >= -eps and x + bw <= 1 + eps and y + bh <= 1 + eps):
                raise ValueError(f'YOLO 类别或检测框坐标无效：{label_path}')
            if shape is None and points:
                if not keypoints or len(points) != 3 * len(keypoints):
                    raise ValueError('YOLO Pose 标签与项目关键点不一致')
                shape = [len(keypoints), 3]
            right, bottom = min(x + bw, 1) * width, min(y + bh, 1) * height
            x, y = max(0, x) * width, max(0, y) * height
            box = dict(label=mapping[category], x=x, y=y, width=right-x, height=bottom-y)
            if shape is not None:
                if not (isinstance(shape, list) and len(shape) == 2 and all(type(v) is int for v in shape)
                        and shape[0] == len(keypoints) > 0 and shape[1] in (2, 3)):
                    raise ValueError('YOLO Pose 的 kpt_shape 与项目关键点不一致')
                declared = config.get('kpt_names') or {}
                if isinstance(declared, dict):
                    declared = declared.get(category, declared.get(str(category)))
                kp_names = manifest.get('keypoints') or declared or keypoints
                if not isinstance(kp_names, list) or len(kp_names) != len(keypoints) or set(kp_names) != set(keypoints):
                    raise ValueError('YOLO Pose 的关键点名称与项目配置不一致')
                box['keypoints'] = normalized_points(points, kp_names, shape[1], 1, 1)
                for point in box['keypoints']:
                    point['x'] *= width
                    point['y'] *= height
            row['boxes'].append(box)
    if matched != label_paths or not matched:
        raise ValueError('YOLO 标签缺失或存在未对应图片的标签文件')
    if shape is not None and (not keypoints or shape not in ([len(keypoints), 2], [len(keypoints), 3])
                             or any('keypoints' not in box for row in images.values() for box in row['boxes'])):
        raise ValueError('YOLO Pose 标签与项目关键点不一致')
    return mapping, shape is not None


def read_coco(entries, documents, images, labels, keypoints):
    mapping, seen, pose = {}, set(), False
    basenames = defaultdict(list)
    for path in images:
        basenames[path.name].append(path)
    for file in documents:
        data = json.loads(entries[file].read_text(encoding='utf-8-sig'))
        categories = {c['id']: c for c in data['categories']}
        current = category_mapping({key: row['name'] for key, row in categories.items()}, labels)
        if len(categories) != len(data['categories']) or any(type(key) is not int for key in current):
            raise ValueError('COCO 类别编号无效或重复')
        if any(key in mapping and mapping[key] != name for key, name in current.items()):
            raise ValueError('COCO 各标注文件的类别编号不一致')
        mapping.update(current)
        indexed = {}
        for image in data['images']:
            if type(image['id']) is not int:
                raise ValueError('COCO 图片编号无效')
            name = PurePosixPath(safe_name(image['file_name']))
            candidates = (file.parent / name, name, file.parent.parent / name)
            path = next((candidate for candidate in candidates if candidate in images), None)
            if path is None and name.parent == PurePosixPath('.'):
                matches = basenames[name.name]
                path = matches[0] if len(matches) == 1 else None
            if path is None or path in seen or image['id'] in indexed:
                raise ValueError(f'COCO 图片缺失或重复：{name}')
            seen.add(path)
            row = indexed[image['id']] = images[path]
            if (row['width'], row['height']) != (image['width'], image['height']):
                raise ValueError(f'COCO 标注尺寸与图片不一致：{name}')
        for ann in data['annotations']:
            if type(ann['image_id']) is not int or type(ann['category_id']) is not int:
                raise ValueError('COCO 标注的图片或类别编号无效')
            row = indexed[ann['image_id']]
            values=ann['bbox']
            if len(values)!=4 or any(type(value) not in (int,float) for value in values):
                raise ValueError('COCO 检测框坐标无效')
            x, y, width, height = values
            if not (0 <= x < x+width <= row['width'] and 0 <= y < y+height <= row['height']):
                raise ValueError('COCO 检测框坐标无效')
            category = categories[ann['category_id']]
            box = dict(label=category['name'], x=x, y=y, width=width, height=height)
            if 'keypoints' in ann:
                names = category.get('keypoints', keypoints)
                if not keypoints or len(names) != len(keypoints) or set(names) != set(keypoints):
                    raise ValueError('COCO 的关键点名称与项目配置不一致')
                box['keypoints'] = normalized_points(list(map(float, ann['keypoints'])), names, 3, row['width'], row['height'])
                pose = True
            row['boxes'].append(box)
    if seen != images.keys():
        raise ValueError('COCO 标注未覆盖压缩包中的全部图片')
    return mapping, pose


class UploadedAnnotation(SimpleNamespace):
    def status_for(self, _task):
        return 'approved'


def load_upload(project, upload_id, format):
    try:
        root = project_directory(project) / str(UUID(str(upload_id)))
        if root.resolve() != root or root.stat().st_mtime < time.time() - TTL:
            raise FileNotFoundError
        data = json.loads((root / 'upload.json').read_text(encoding='utf-8'))
        os.utime(root)
    except (ValueError, FileNotFoundError):
        raise HTTPException(404, '验证集上传记录不存在或已过期，请重新上传') from None
    schema = project.label_schema or {}
    if set(data['summary']['label_mapping'].values()) - set(schema.get('labels') or []):
        raise HTTPException(422, '项目类别已更新，请重新上传验证集')
    if format == 'yolo_pose' and (not data['keypoints'] or data['keypoints'] != (schema.get('keypoints') or [])):
        raise HTTPException(422, '请上传与当前项目关键点匹配的 Pose 验证集')
    rows = []
    for row in data['images']:
        asset = SimpleNamespace(**{key: value for key, value in row.items() if key not in ('boxes', 'file')},
                                validation_file=root / row['file'], source_type='uploaded')
        rows.append((asset, UploadedAnnotation(id=None, version=1, annotation_data={'boxes': row['boxes']})))
    return data['summary'], rows
