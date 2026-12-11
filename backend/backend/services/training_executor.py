"""Fixed remote executor. Standard library only; never runs user shell text."""
import base64
import contextlib
import errno
import hashlib
import json
import os
from pathlib import Path,PurePosixPath
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile

SNAPSHOT_CACHE_ROOT=Path('/ai/chen/training/dataset-cache')
MAX_SNAPSHOT_GIB = 100
MAX_SNAPSHOT_BYTES = MAX_SNAPSHOT_GIB * 1024**3
MAX_SNAPSHOT_MEMBERS = 200000


def snapshot_entry(sha):
    if not isinstance(sha,str) or len(sha)!=64 or any(c not in '0123456789abcdef' for c in sha):
        raise ValueError('冻结包SHA256非法')
    root=SNAPSHOT_CACHE_ROOT;entry=root/sha
    if root.is_symlink() or entry.is_symlink():raise ValueError('冻结包缓存目录不能是链接')
    return entry


def verified_snapshot_config(path, sha, snapshot_id):
    receipts=(path/'run_config.json',path/'.dataset-ready',path/'dataset/manifest.json')
    if (path.resolve()!=path or (path/'dataset').is_symlink()
            or any(p.is_symlink() or not p.is_file() for p in receipts)):
        raise ValueError('历史冻结数据目录不完整或包含链接')
    if (path/'.dataset-ready').read_text()!=sha:
        raise ValueError('历史冻结数据摘要不匹配')
    config=json.loads((path/'run_config.json').read_text(encoding='utf-8'))
    if not snapshot_id or not isinstance(config,dict) or config.get('snapshot_id')!=snapshot_id:
        raise ValueError('历史冻结版本不匹配')
    return config


def cached_snapshot(payload,path,publish=False):
    sha=payload['snapshot_hash']
    entry=snapshot_entry(sha)
    entry.mkdir(parents=True,exist_ok=True,mode=0o700)
    archive=entry/'input.zip'
    with run_lock(entry):
        if archive.is_symlink():raise ValueError('冻结包缓存不能是链接')
        if archive.is_file() and archive.stat().st_size>MAX_SNAPSHOT_BYTES:
            raise ValueError(f'冻结包超过{MAX_SNAPSHOT_GIB}GiB缓存上限')
        if archive.is_file() and file_hash(archive)==sha:
            staged=path/'input.zip'
            if publish and staged.is_file() and not staged.is_symlink() and file_hash(staged)==sha:staged.unlink()
            return dict(hit=True,imported=False,path=str(archive))
        candidates=[str(path/'input.zip')] if publish else payload.get('legacy_archives',[])[:5]
        for name in candidates:
            source=Path(name)
            if source.is_symlink() or not source.is_file():continue
            # Publish only a complete, verified copy; parallel jobs never see the temporary file.
            with tempfile.TemporaryDirectory(prefix='.publish-',dir=entry) as temp:
                temporary=Path(temp)/'input.zip';digest=hashlib.sha256();size=0
                with source.open('rb') as inp,temporary.open('xb') as out:
                    for chunk in iter(lambda:inp.read(1024*1024),b''):
                        size+=len(chunk)
                        if size>MAX_SNAPSHOT_BYTES:raise ValueError(f'冻结包超过{MAX_SNAPSHOT_GIB}GiB缓存上限')
                        out.write(chunk);digest.update(chunk)
                if digest.hexdigest()!=sha:
                    if publish:raise ValueError('传输冻结包SHA256不匹配，禁止缓存或解包')
                    continue
                os.replace(temporary,archive)
            if publish:source.unlink()
            return dict(hit=True,imported=not publish,path=str(archive))
    if publish:raise ValueError('冻结包未上传且缓存未命中')
    return dict(hit=False,imported=False)


def docker_snapshot_directory(payload, path, publish=False):
    tenant=payload['snapshot_tenant']
    if type(tenant) is not int or tenant<1:raise ValueError('冻结数据所属租户非法')
    sha=payload['snapshot_hash']
    entry=snapshot_entry(sha)/('docker-'+str(tenant))
    pointer=entry/'.verified-run'
    dataset=entry/'dataset'
    if any(p.is_symlink() for p in (entry,pointer,dataset,entry/'.lock')):
        raise ValueError('共享数据目录不能包含链接')
    entry.mkdir(parents=True,exist_ok=True,mode=0o700)
    # Readers see only atomically published directories or verified-run records.
    with run_lock(entry) if publish else contextlib.nullcontext():
        if dataset.is_dir():return dataset
        registered=pointer.read_text(encoding='utf-8') if pointer.is_file() else None
        history=[registered] if registered else []
        history.extend(payload.get('legacy_runs',[]))
        for name in history:
            old=Path(name)
            try:
                config=verified_snapshot_config(old,sha,payload['config']['snapshot_id'])
                if (Path(config['output_root'])!=old.parent or config.get('execution_backend','docker')!='docker'
                        or (old/'owner.json').is_symlink()):
                    continue
                owner=json.loads((old/'owner.json').read_text())
                digest=hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest()
                if owner!=dict(run_id=old.name,config_hash=digest):continue
            except (OSError,RuntimeError,ValueError,KeyError):
                continue
            if name!=registered:
                with tempfile.TemporaryDirectory(prefix='.register-',dir=entry) as temp:
                    record=Path(temp)/pointer.name
                    record.write_text(name,encoding='utf-8')
                    os.replace(record,pointer)
            return old/'dataset'
        if not publish:return None
        archive=Path(cached_snapshot(payload,path,publish=True)['path'])
        with tempfile.TemporaryDirectory(prefix='.extract-',dir=entry) as temp:
            extracted=Path(temp)/'dataset'
            unpack_snapshot(archive,extracted,None)
            os.rename(extracted,dataset)
        return dataset


def docker(args,check=True,timeout=25):
    result=subprocess.run(['docker',*args],stdout=subprocess.PIPE,stderr=subprocess.PIPE,universal_newlines=True,timeout=timeout)
    if check and result.returncode:raise RuntimeError((result.stderr or result.stdout or 'Docker失败')[-2000:])
    return result


def container_name(run_id):
    from uuid import UUID
    return 'platform-train-'+str(UUID(run_id))


def container_state(run_id):
    name=container_name(run_id)
    found=docker(['ps','-a','--filter','name=^/'+name+'$','--format','{{.ID}}']).stdout.strip()
    if not found:return None
    info=json.loads(docker(['inspect',name]).stdout)[0]
    if info.get('Config',{}).get('Labels',{}).get('platform.training.id')!=run_id:
        raise RuntimeError('同名容器不是本平台任务，禁止操作')
    return info


def file_hash(path):
    digest=hashlib.sha256()
    with open(path,'rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):digest.update(chunk)
    return digest.hexdigest()


def safe_child(root,name):
    if not isinstance(name,str) or '\\' in name or PurePosixPath(name).is_absolute() or '..' in name.split('/'):
        raise ValueError('冻结包路径非法')
    path=root.joinpath(name)
    try:path.resolve().relative_to(root.resolve())
    except ValueError:raise ValueError('冻结包路径越界') from None
    return path


def unpack_snapshot(archive,destination,kind):
    destination=Path(destination)
    if destination.exists():raise ValueError('数据目录已经存在，禁止覆盖')
    with zipfile.ZipFile(archive) as source:
        members=source.infolist()
        if len(members)>MAX_SNAPSHOT_MEMBERS or sum(row.file_size for row in members)>MAX_SNAPSHOT_BYTES:
            raise ValueError(f'冻结包超出{MAX_SNAPSHOT_MEMBERS}项/{MAX_SNAPSHOT_GIB}GiB限制')
        seen=set()
        for row in members:
            safe_child(destination,row.filename)
            if stat.S_ISLNK(row.external_attr>>16) or row.filename in seen:raise ValueError('冻结包不允许链接或重复路径')
            seen.add(row.filename)
        destination.mkdir()
        for row in members:
            path=safe_child(destination,row.filename)
            if row.is_dir():path.mkdir(parents=True,exist_ok=True)
            else:
                path.parent.mkdir(parents=True,exist_ok=True)
                with source.open(row) as inp,path.open('xb') as out:shutil.copyfileobj(inp,out,1024*1024)
    manifest=json.loads((destination/'manifest.json').read_text(encoding='utf-8'))
    if kind is None:
        kind = {'classification':'yolo_classify','yolo':'yolo26','yolo_pose':'yolo_pose'}.get(manifest.get('format'),
            'swift_sft' if 'training' in manifest else 'rfdetr_medium')
    if kind=='yolo_classify':
        if manifest.get('format')!='classification' or manifest.get('task_type')!='classification':
            raise ValueError('冻结包不是分类训练格式')
        for asset in manifest['assets']:
            if file_hash(safe_child(destination,asset['image']))!=asset['content_hash']:raise ValueError('冻结包图片哈希不匹配')
        return
    if kind in ('swift_sft','wemm'):
        training=manifest.get('training',{})
        if training.get('samples',0)<1 or training.get('format') not in ('swift_sft','infonce','contrastive','online_contrastive','cosine_similarity'):
            raise ValueError('冻结包缺少训练格式或有效样本')
        for asset in manifest['assets']:
            if file_hash(safe_child(destination,asset['image']))!=asset['content_hash']:raise ValueError('冻结包图片哈希不匹配')
        dataset=destination/'train.jsonl'
        rows=[json.loads(line) for line in dataset.read_text(encoding='utf-8').splitlines() if line.strip()]
        if len(rows)!=training['samples']:raise ValueError('冻结包训练样本数不匹配')
        for row in rows:
            for key in ('images','positive_images','negative_images'):
                groups=[row.get(key,[])] if key=='images' else row.get(key,[])
                for group in groups:
                    for index,name in enumerate(group):
                        path=safe_child(destination,name)
                        if not path.is_file():raise ValueError('冻结包引用图片不存在')
                        group[index]='/output/dataset/'+path.relative_to(destination).as_posix()
        dataset.write_text(''.join(json.dumps(row,ensure_ascii=False)+'\n' for row in rows),encoding='utf-8')
        return
    for asset in manifest['assets']:
        if file_hash(safe_child(destination,asset['image_path']))!=asset['content_hash']:raise ValueError('冻结包图片哈希不匹配')
    splits={a['split'] for a in manifest['assets']}
    if not {'train','val'}<=splits or splits-{'train','val','test'}:raise ValueError('冻结包缺少明确train/val划分')
    if kind in ('yolo26','yolo11','yolo_pose'):
        metadata={}
        if kind=='yolo_pose':
            points=manifest.get('keypoints')
            if manifest.get('format')!='yolo_pose' or not points or manifest.get('kpt_shape')!=[len(points),3]:
                raise ValueError('Pose 冻结包的关键点配置无效')
            metadata=dict(kpt_shape=manifest['kpt_shape'],kpt_names=dict.fromkeys(range(len(manifest['labels'])),points))
        (destination/'data.yaml').write_text(json.dumps(dict(path='/output/dataset',names=manifest['labels'],
            train='images/train',val='images/val',test='images/test' if 'test' in splits else [],**metadata),ensure_ascii=False),encoding='utf-8')
        return
    root=destination/'rfdetr';root.mkdir()
    for split in sorted(splits):
        target=root/('valid' if split=='val' else split);target.mkdir()
        assets=[a for a in manifest['assets'] if a['split']==split]
        if manifest['format']=='yolo':
            (target/'images').mkdir();(target/'labels').mkdir()
            for asset in assets:
                original=safe_child(destination,asset['image_path'])
                os.link(original,target/'images'/original.name)
                shutil.copyfile(destination/'labels'/split/(original.stem+'.txt'),target/'labels'/(original.stem+'.txt'))
        else:
            document=json.loads((destination/'annotations'/('instances_'+split+'.json')).read_text())
            categories={item['id']:index for index,item in enumerate(document['categories'])}
            for category in document['categories']:category['id']=categories[category['id']]
            for annotation in document['annotations']:annotation['category_id']=categories[annotation['category_id']]
            for image in document['images']:
                original=safe_child(destination,image['file_name']);os.link(original,target/original.name)
                image['file_name']=original.name
            (target/'_annotations.coco.json').write_text(json.dumps(document,ensure_ascii=False))
    if manifest['format']=='yolo':
        (root/'data.yaml').write_text(json.dumps(dict(names=manifest['labels'],nc=len(manifest['labels']),
            train='train/images',val='valid/images',test='test/images' if 'test' in splits else []),ensure_ascii=False))


def dataset_metadata(config,code):
    source=Path(config['dataset_path'])
    folder=source if source.is_dir() else source.parent
    mounts={str(folder):dict(source=str(folder),target=str(folder),read_only=True)}
    for mount in config.get('mounts',[]):mounts[mount['target']]=dict(mount,read_only=True)
    args=['run','--rm','--pull=never','--network','none','--entrypoint','python3']
    for mount in mounts.values():args+=['--mount','type=bind,src='+mount['source']+',dst='+mount['target']+',readonly']
    program=code+'\nimport sys\nprint(json.dumps(inspect_server_detection(sys.argv[1],sys.argv[2]),ensure_ascii=False))\n'
    args+=[config['image'],'-c',program,str(source),config['kind']]
    info=json.loads(docker(args,timeout=90).stdout)
    if config['kind']=='yolo26' and info['format']!='yolo':raise ValueError('YOLO需要YOLO格式数据')
    selected=config.get('selected_labels')
    if selected is not None and set(selected)-set(info['labels']):raise ValueError('选择的训练标签在数据源中不存在')
    return info


def writable_output(root):
    ancestor=root
    while not ancestor.exists() and ancestor.parent!=ancestor:ancestor=ancestor.parent
    return ancestor.is_dir() and os.access(ancestor,os.W_OK)


def lightly_metadata(config,code):
    weights=Path(config['model_path'])
    args=['run','--rm','--pull=never','--network','none','--entrypoint','python3',
        '--mount','type=bind,src='+str(weights.parent)+',dst='+str(weights.parent)+',readonly',
        config['image'],'-c',code+'\nimport sys\nprint(json.dumps(inspect_lightly_model(sys.argv[1])))\n',str(weights)]
    return json.loads(docker(args,timeout=120).stdout)


def cpu_export(config):
    return config.get('kind')=='model_export' and config.get('output',{}).get('format')=='onnx'


def precheck(payload):
    config=payload['config'];checks=[]
    def add(name,ok,detail):checks.append(dict(name=name,ok=bool(ok),detail=detail))
    image=docker(['image','inspect',config['image']],check=False)
    add('镜像',image.returncode==0,'已存在，不自动拉取' if image.returncode==0 else '镜像尚未就绪，请等待拉取完成')
    digest=None
    if image.returncode==0:digest=json.loads(image.stdout)[0]['Id']
    gpus=[]
    if cpu_export(config):add('执行设备',True,'CPU导出ONNX，不检查、不预留、不挂载GPU')
    else:
        shared=config.get('kind')=='model_export' and config['output']['format']=='tensorrt'
        gpu=subprocess.run(['nvidia-smi','--query-gpu=index,uuid,name,memory.free,mig.mode.current','--format=csv,noheader,nounits'],stdout=subprocess.PIPE,stderr=subprocess.PIPE,universal_newlines=True,timeout=10)
        if gpu.returncode:raise RuntimeError('GPU状态读取失败')
        for line in gpu.stdout.strip().splitlines():
            index,uuid,name,free,mig=[part.strip() for part in line.split(',')]
            gpus.append(dict(index=int(index),uuid=uuid,name=name,free_mib=float(free),mig_mode=mig))
        busy=set()
        if not shared:
            processes=subprocess.run(['nvidia-smi','--query-compute-apps=gpu_uuid,pid','--format=csv,noheader,nounits'],stdout=subprocess.PIPE,stderr=subprocess.PIPE,universal_newlines=True,timeout=10)
            if processes.returncode:raise RuntimeError('GPU进程状态未知，不能分配')
            busy={line.split(',')[0].strip() for line in processes.stdout.splitlines() if line.strip()}
        for uuid in config['gpu_uuids']:
            physical=next((g for g in gpus if g['uuid']==uuid),None)
            available=physical and physical['mig_mode'] in ('Disabled','N/A','[N/A]','Not Supported','[Not Supported]') and (physical['free_mib']>0 if shared else uuid not in busy)
            if shared:
                detail='允许共享；剩余显存 '+str(physical['free_mib'])+' MiB，构建仍可能因显存不足失败' if available else 'GPU不存在、无剩余显存或MIG启用/未知，不能构建'
            else:detail='存在且无计算进程' if available else 'GPU不存在、已有计算任务或MIG启用/未知，禁止分配或抢占'
            add('GPU '+uuid,available,detail)
    root=Path(config['output_root'])
    add('输出根目录',writable_output(root),'已有目录需可写；不存在时在可写父目录下自动创建：'+str(root))
    pending=payload.get('pending_onnx',False) and config['kind']=='model_export' and config['output']['format']=='tensorrt'
    pending_checkpoint=payload.get('pending_checkpoint',False) and cpu_export(config)
    pending_merge=payload.get('pending_merge',False) and config['kind']=='model_merge'
    if pending:
        if image.returncode==0:
            code='from pathlib import Path; assert Path("/usr/src/tensorrt/bin/trtexec").is_file(), "缺少trtexec"'
            result=docker(['run','--rm','--pull=never','--network','none','--entrypoint','python3',digest,'-c',code],check=False,timeout=120)
            add('TensorRT构建依赖',result.returncode==0,'trtexec已就绪；目标服务器无需Python onnx包' if result.returncode==0 else (result.stderr or result.stdout)[-2000:])
        add('ONNX输入',True,'所选服务器完成ONNX导出后自动传输并校验，不要求目标服务器已有检查点')
    elif pending_checkpoint:
        add('检查点输入',True,'启动时从训练服务器传输权重，随后复核导出依赖')
    elif pending_merge:
        add('合并输入',True,'启动时从模型仓库准备基础模型和 LoRA，随后复核')
    elif config['kind'] in ('model_export','model_merge'):
        for key in ('model_path','adapter_path'):
            value=config.get(key)
            if value:
                path=Path(value)
                add('来源 '+key,path.exists() and path.resolve()==path,'来源须存在且不能通过符号链接越界：'+value)
        if image.returncode==0 and payload.get('output_code') and all(c['ok'] for c in checks if c['name'].startswith('来源 ')):
            args=['run','--rm','--pull=never','--network','none','--entrypoint','python3']
            if cpu_export(config):args+=['--env','CUDA_VISIBLE_DEVICES=','--env','NVIDIA_VISIBLE_DEVICES=void']
            for key in ('model_path','adapter_path'):
                value=config.get(key)
                if value:
                    path=Path(value);path=path if path.is_dir() else path.parent
                    args+=['--mount','type=bind,src='+str(path)+',dst='+str(path)+',readonly']
            program=payload['output_code']+'\nprint(json.dumps(check(json.loads(sys.argv[1]))))\n'
            try:
                result=docker([*args,digest,'-c',program,json.dumps(config)],timeout=120)
                add('导出依赖与来源',True,json.loads(result.stdout.strip().splitlines()[-1]))
            except (ValueError,RuntimeError,subprocess.TimeoutExpired) as error:add('导出依赖与来源',False,str(error))
    elif config.get('snapshot_id'):
        add('冻结包缓存目录',writable_output(SNAPSHOT_CACHE_ROOT),'需可写：'+str(SNAPSHOT_CACHE_ROOT))
        add('冻结包',True,'按SHA256校验并复用服务器缓存；未命中才上传，各任务独立解包，不重新导出')
    else:
        path=Path(config['dataset_path'])
        if config['kind'] in ('swift_sft','wemm'):add('训练数据',path.is_file(),'Swift填写JSONL：'+str(path))
        elif payload.get('dataset_code') and image.returncode==0:
            try:
                info=dataset_metadata(config,payload['dataset_code'])
                add('训练数据与类别',True,json.dumps(info,ensure_ascii=False))
            except (ValueError,RuntimeError) as error:add('训练数据与类别',False,str(error))
        else:
            ok=path.is_file() if config['kind'] in ('yolo26','yolo_pose') else path.is_dir() and (
                (path/'train/_annotations.coco.json').is_file() or (path/'data.yaml').is_file() and (path/'train/images').is_dir())
            add('训练数据',ok,'镜像就绪后读取数据划分和标签：'+str(path))
    if config['model_path'] and not (pending or pending_checkpoint or pending_merge or
            payload.get('pending_base') and config['kind'] in ('swift_sft','wemm')):
        weights=Path(config['model_path'])
        if config.get('image_model')==config['model_path']:
            if image.returncode==0:
                try:
                    docker(['run','--rm','--pull=never','--network','none','--entrypoint','python3',digest,
                        '-c','from pathlib import Path; import sys; assert Path(sys.argv[1]).is_file()',str(weights)],timeout=90)
                    add('镜像内置权重',True,str(weights))
                except (RuntimeError,subprocess.TimeoutExpired):
                    add('镜像内置权重',False,'镜像缺少权重文件：'+str(weights))
        elif config['kind'] in ('custom','yolo11','damo_yolo'):
            add('基础权重',(weights.is_file() or config['kind']=='custom' and weights.is_dir()) and weights.resolve()==weights,
                '基础权重文件或模型目录须存在，且不能经过符号链接：'+config['model_path'])
        else:
            add('基础权重',weights.is_dir() if config['kind'] in ('swift_sft','wemm','model_merge') else weights.is_file(),
                'Swift需要模型目录，检测模型需要权重文件：'+config['model_path'])
    if config['kind']=='dinov3_vits16_ltdetr' and image.returncode==0:
        try:
            if not payload.get('dataset_code'):raise ValueError('缺少DINOv3预检查适配代码')
            info=lightly_metadata({**config,'image':digest},payload['dataset_code'])
            add('Lightly依赖与检测权重',True,json.dumps(info,ensure_ascii=False))
        except (ValueError,RuntimeError,subprocess.TimeoutExpired) as error:
            add('Lightly依赖与检测权重',False,str(error))
    if (config['kind']=='custom' or payload.get('bundled_module')) and image.returncode==0:
        module=payload.get('bundled_module') or config['trainer']['module']
        format=config.get('trainer',{}).get('dataset_format','yolo')
        code=('from importlib.util import find_spec; import sys; '
              'assert sys.version_info >= (3, 9), "需要 Python 3.9 或更新版本"; '
              'assert find_spec(sys.argv[1]), "训练模块未安装"; '
              'assert sys.argv[2] not in ("yolo", "coco") or find_spec("yaml"), "缺少 PyYAML"')
        try:
            docker(['run','--rm','--pull=never','--network','none','--entrypoint','python3',
                    digest,'-I','-c',code,module,format],timeout=90)
            add('训练模块',True,module)
        except (RuntimeError,subprocess.TimeoutExpired) as error:
            add('训练模块',False,str(error))
    if config['kind']=='rfdetr_2xlarge':
        add('2XLarge许可证',config['accept_platform_model_license'],'需要管理员明确确认Platform Model License')
        if not config['model_path']:add('2XLarge默认权重',False,'请填写服务器已有2XLarge权重；平台不下载默认权重')
    val=config['parameters'].get('val_dataset')
    if val:add('验证数据',Path(val).is_file(),'验证JSONL须存在：'+val)
    for mount in config['mounts']:add('挂载 '+mount['source'],Path(mount['source']).exists(),'挂载源必须已存在')
    return dict(ok=all(c['ok'] for c in checks),checks=checks,gpus=gpus,image_digest=digest)


def run_directory(payload):
    run_id=payload['run_id'];container_name(run_id)
    root=Path(payload['config']['output_root'])
    if not writable_output(root):raise ValueError('输出目录或其父目录不可写')
    root.mkdir(parents=True,exist_ok=True)
    path=root/run_id
    config_hash=hashlib.sha256(json.dumps(payload['config'],sort_keys=True).encode()).hexdigest()
    path.mkdir(exist_ok=True)
    if path.is_symlink():raise ValueError('任务目录不能是符号链接')
    marker=path/'owner.json'
    value=dict(run_id=run_id,config_hash=config_hash)
    try:
        with marker.open('x') as out:json.dump(value,out)
    except FileExistsError:
        if json.loads(marker.read_text())!=value:raise ValueError('任务目录已被其他配置占用，禁止覆盖')
    if marker.is_symlink():raise ValueError('任务标记不能是链接')
    return path,config_hash


@contextlib.contextmanager
def run_lock(path):
    import fcntl
    with (path/'.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        yield


@contextlib.contextmanager
def unpack_lock(path):
    import fcntl
    fd=os.open(path/'.unpack.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            yield None
        else:
            yield fd
    finally:
        # The child inherits the locked file description until it exits.
        os.close(fd)


def write_unpack_result(path,record,state,error=None):
    with tempfile.TemporaryDirectory(prefix='.unpack-',dir=path) as temporary:
        file=Path(temporary)/'result'
        file.write_text(json.dumps({**record,'state':state,'error':error},ensure_ascii=False),encoding='utf-8')
        os.replace(file,path/'.unpack-result.json')


def unpack_request(path,config_hash,payload):
    if (path/'.canceled').exists():return dict(state='canceled')
    sha=payload['snapshot_hash']
    if not isinstance(sha,str) or len(sha)!=64 or any(c not in '0123456789abcdef' for c in sha):
        raise ValueError('冻结包SHA256非法')
    if not payload['config'].get('snapshot_id'):raise ValueError('任务未指定冻结版本')
    record=dict(config_hash=config_hash,snapshot_hash=sha)
    with unpack_lock(path) as fd:
        if fd is None:return dict(state='running')
        if (path/'.canceled').exists():return dict(state='canceled')
        for name in ('.shared-dataset-ready','.dataset-ready'):
            marker=path/name
            if marker.is_symlink():raise ValueError('冻结包标记不能是链接')
            if marker.is_file():
                if marker.read_text()!=sha:raise ValueError('冻结包版本不一致')
                if name=='.dataset-ready' and (not (path/'dataset').is_dir() or (path/'dataset').is_symlink()):
                    raise ValueError('已校验的冻结数据目录缺失或无效')
                return dict(state='ready')
        result=path/'.unpack-result.json'
        if result.is_symlink():raise ValueError('解包结果不能是链接')
        if result.is_file():
            value=json.loads(result.read_text(encoding='utf-8'))
            if not isinstance(value,dict) or any(value.get(key)!=expected for key,expected in record.items()):
                raise ValueError('解包结果与任务冻结版本不匹配')
            return dict(state='failed',error=value.get('error') or '远端解包进程已结束，缺少数据校验回执')
        if (path/'dataset').exists() or (path/'dataset').is_symlink():
            return dict(state='failed',error='已有未校验的解包目录，需要核对后重试')
        if payload['action']=='unpack_status':return dict(state='pending')

        source=globals().get('PLATFORM_SOURCE') or Path(__file__).read_bytes()
        code=base64.b64encode(source).decode('ascii')
        data=base64.b64encode(json.dumps(dict(payload,action='unpack')).encode()).decode('ascii')
        command='import base64;PLATFORM_SOURCE=base64.b64decode(%r);exec(PLATFORM_SOURCE)' % code
        write_unpack_result(path,record,'running')
        try:
            subprocess.Popen([sys.executable,'-c',command,data,'background-unpack'],stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True,pass_fds=(fd,))
        except OSError as error:
            write_unpack_result(path,record,'failed',str(error)[-2000:])
            return dict(state='failed',error=str(error)[-2000:])
        return dict(state='running')


def run_unpack_worker(payload):
    path,config_hash=run_directory(payload)
    record=dict(config_hash=config_hash,snapshot_hash=payload['snapshot_hash'])
    try:execute(payload,background_unpack=True)
    except Exception as error:
        write_unpack_result(path,record,'failed',str(error)[-2000:])
    else:
        write_unpack_result(path,record,'ready')


def artifacts(path):
    files=[];truncated=False
    if path.exists():
        for root,dirs,names in os.walk(path,followlinks=False):
            dirs[:]=[d for d in dirs if not (Path(root)/d).is_symlink()]
            for name in names:
                file=Path(root)/name
                if file.is_symlink():continue
                if len(files)>=500:truncated=True;break
                files.append(dict(path=str(file.relative_to(path)),bytes=file.stat().st_size,
                    role='weights' if file.suffix in ('.pt','.pth','.safetensors','.ckpt','.bin','.onnx','.engine') else 'file'))
            if truncated:break
    return dict(files=files,truncated=truncated)


def artifact_file(root,name):
    if not isinstance(name,str) or not name or len(name)>1000 or '\\' in name or PurePosixPath(name).is_absolute() or any(p in ('','.', '..') for p in name.split('/')):
        raise ValueError('产物路径非法')
    path=root/name
    if root.resolve()!=root or path.resolve()!=path or not path.is_file():raise ValueError('产物不存在或包含符号链接')
    return path


def model_directory(root,entry):
    artifact_file(root,entry)
    if not root.is_dir() or any((Path(parent)/name).is_symlink() for parent,dirs,names in os.walk(root) for name in dirs+names):
        raise ValueError('模型目录包含符号链接')
    files=artifacts(root)
    if files['truncated']:raise ValueError('模型目录超过500个文件')
    rows=[]
    for item in sorted(files['files'],key=lambda row:row['path']):
        file=artifact_file(root,item['path'])
        rows.append(dict(path=item['path'],bytes=item['bytes'],sha256=file_hash(file)))
    if not any(row['bytes'] and row['path'].endswith(('.safetensors','.bin')) for row in rows):
        raise ValueError('模型目录缺少权重')
    return rows


def merge_cache(payload,path):
    config=payload['config'];kind=payload['input_kind'];rows=payload['files']
    digest=payload['digest']
    if (kind not in ('base','adapter') or len(digest)!=64 or any(c not in '0123456789abcdef' for c in digest)
            or not rows or len(rows)>500):raise ValueError('模型缓存清单无效')
    root=Path(payload.get('model_cache_root', '/ai/chen/training/model-input-cache'))/str(int(payload['tenant_id']))
    target=root/digest
    destination=Path(config['model_path' if kind=='base' else 'adapter_path'])
    if root.resolve()!=root or target.is_symlink():raise ValueError('模型缓存路径包含链接')
    if config['kind'] not in ('model_merge','swift_sft','wemm') or destination!=path/kind:
        raise ValueError('模型缓存路径与任务配置不匹配')
    root.mkdir(parents=True,exist_ok=True)
    if (root/'.lock').is_symlink():raise ValueError('模型缓存锁路径包含链接')
    def matches(directory):
        try:
            return directory.is_dir() and directory.resolve()==directory and not any(
                (Path(parent)/name).is_symlink() for parent,dirs,names in os.walk(directory) for name in dirs+names
            ) and {item['path'] for item in artifacts(directory)['files']}=={row['path'] for row in rows} and all(
                artifact_file(directory,row['path']).stat().st_size==row['bytes'] and
                file_hash(directory/row['path'])==row['sha256'] for row in rows)
        except ValueError:return False
    if (path/'.canceled').exists():raise ValueError('任务已取消')
    def attach():
        if not destination.exists():
            with tempfile.TemporaryDirectory(prefix='.input-',dir=path) as temp:
                link=Path(temp)/'model'
                def reuse(source,target):
                    try:os.link(source,target)
                    except OSError as error:
                        if error.errno!=errno.EXDEV:raise
                        shutil.copy2(source,target)
                shutil.copytree(target,link,copy_function=reuse)
                link.replace(destination)
        if not matches(destination):raise ValueError('任务输入目录校验失败')
        return dict(hit=True,path=str(destination))
    with run_lock(root):
        if matches(target):
            if payload['action']=='merge_cache_publish':artifact_file(path,kind+'.zip').unlink()
            return attach()
        if payload['action']=='merge_cache_probe':
            if target.exists():raise ValueError('已有模型缓存校验失败，请清理损坏目录后重试')
            return dict(hit=False,upload_path=str(path/(kind+'.zip')))
        archive=artifact_file(path,kind+'.zip')
        if target.exists():raise ValueError('已有模型缓存校验失败，请清理损坏目录后重试')
        if shutil.disk_usage(root).free<sum(row['bytes'] for row in rows):raise ValueError('模型缓存磁盘空间不足')
        with tempfile.TemporaryDirectory(prefix='.model-',dir=root) as temp,zipfile.ZipFile(archive) as source:
            directory=Path(temp)/'model';directory.mkdir()
            names=[row['path'] for row in rows]
            if sorted(source.namelist())!=sorted(names) or len(set(names))!=len(names):
                raise ValueError('模型传输包文件与清单不符')
            for row in rows:
                member=source.getinfo(row['path'])
                if member.file_size!=row['bytes'] or member.is_dir() or stat.S_ISLNK(member.external_attr>>16):
                    raise ValueError('模型传输包文件无效')
                file=safe_child(directory,row['path']);file.parent.mkdir(parents=True,exist_ok=True)
                with source.open(member) as inp,file.open('xb') as out:shutil.copyfileobj(inp,out,1024**2)
            if not matches(directory):raise ValueError('模型传输包 SHA256 校验失败')
            directory.replace(target)
        archive.unlink()
        return attach()


def repository_metadata(root,name,verify=True):
    file=artifact_file(root,name);suffix=file.suffix.lower()
    if suffix in ('.pt','.pth'):
        return dict(format='pt',gpu_model='',tensorrt_version='',entry_file=name,
            files=[dict(path=name,bytes=file.stat().st_size,sha256=file_hash(file))])
    merged=name=='merged/config.json'
    if suffix not in ('.onnx','.engine','.plan') and not merged:raise ValueError('请选择模型文件')
    manifest_file=artifact_file(root,'result.json')
    if manifest_file.stat().st_size>8*1024**2:raise ValueError('模型导出清单过大')
    manifest=json.loads(manifest_file.read_text())
    if manifest.get('format') not in (('merge',) if merged else ('onnx','tensorrt')):raise ValueError('需要平台标准导出的result.json清单')
    rows=manifest.get('files',[])
    if not rows or len(rows)>500 or len({r['path'] for r in rows})!=len(rows):raise ValueError('模型导出清单无效')
    if name not in {r['path'] for r in rows}:raise ValueError('主文件未列入模型导出清单')
    onnx=suffix=='.onnx'
    selected=[r for r in rows if r['path'].startswith('merged/')] if merged else (
        [r for r in rows if PurePosixPath(r['path']).suffix.lower() not in ('.engine','.plan')] if onnx else
        [r for r in rows if r['path'] in (name,'classes.json')])
    for row in selected:
        path=artifact_file(root,row['path'])
        if not isinstance(row['bytes'],int) or row['bytes']<0 or (row['bytes']==0 and (not merged or row['path']==name)) or path.stat().st_size!=row['bytes'] or verify and file_hash(path)!=row['sha256']:
            raise ValueError('导出文件与清单不匹配，不能入库')
    if merged:
        if not any(PurePosixPath(row['path']).suffix in ('.bin','.safetensors') and row['bytes']>0 for row in selected):
            raise ValueError('合并模型缺少权重文件')
        return dict(format='huggingface',entry_file=name,files=selected,gpu_model='',tensorrt_version='',batch_profile='')
    gpu=manifest.get('gpu_name','') if not onnx else ''
    version=(manifest.get('versions',{}).get('tensorrt_runtime') or manifest.get('versions',{}).get('tensorrt','')) if not onnx else ''
    if not onnx and (manifest['format']!='tensorrt' or not gpu or not version):raise ValueError('TensorRT导出缺少GPU型号或运行时版本')
    options=manifest.get('options',{});batch=''
    if not onnx and options.get('dynamic_batch') is True and all(key in options for key in ('min_batch','opt_batch','max_batch')):
        batch='dynamic:'+':'.join(str(options[key]) for key in ('min_batch','opt_batch','max_batch'))
    elif not onnx and options.get('dynamic_batch') is False and 'batch' in options:batch='fixed:'+str(options['batch'])
    onnx_input={}
    if onnx:
        details=manifest.get('onnx') or {}
        dynamic=options.get('dynamic_batch')
        dimensions=[details.get('height'),details.get('width')]
        if dynamic is False:dimensions.append(options.get('batch'))
        if isinstance(details.get('input_name'),str) and isinstance(dynamic,bool) and all(type(d) is int and d>0 for d in dimensions):
            onnx_input=dict(name=details['input_name'],shape=['N' if dynamic else options['batch'],3,*dimensions[:2]])
    return dict(format='onnx' if onnx else 'tensorrt',entry_file=name,
        files=[{key:row[key] for key in ('path','bytes','sha256')} for row in selected],gpu_model=gpu,tensorrt_version=version,batch_profile=batch,
        **({'onnx_input':onnx_input} if onnx_input else {}))


def pack_onnx(root,archive):
    manifest=json.loads(artifact_file(root,'result.json').read_text())
    files=manifest['files']
    onnx=[row['path'] for row in files if row['path'].endswith('.onnx')]
    if len(onnx)!=1 or PurePosixPath(onnx[0]).parent!=PurePosixPath('.'):
        raise ValueError('来源须包含唯一的根目录ONNX文件')
    if not files or len(files)>500 or sum(row['bytes'] for row in files)>40*1024**3:
        raise ValueError('ONNX产物超过500项/40GiB传输上限')
    entries=[]
    with zipfile.ZipFile(archive,'w',compression=zipfile.ZIP_STORED) as out:
        for row in files:
            file=artifact_file(root,row['path'])
            if file.stat().st_size!=row['bytes'] or file_hash(file)!=row['sha256']:
                raise ValueError('ONNX产物校验失败，禁止传输')
            name='model.onnx' if row['path']==onnx[0] else row['path']
            if name=='bundle.json' or (name=='model.onnx' and row['path']!=onnx[0]):raise ValueError('ONNX传输文件名冲突')
            entries.append(dict(path=name,bytes=row['bytes'],sha256=row['sha256']))
            out.write(file,name)
        out.writestr('bundle.json',json.dumps(dict(files=entries,onnx=manifest['onnx'])))


def unpack_onnx(archive,destination):
    # Reuse the owned task input after a backend restart only if every byte still matches.
    with zipfile.ZipFile(archive) as source:
        members=source.infolist()
        if len(members)>501 or sum(row.file_size for row in members)>40*1024**3:raise ValueError('ONNX包超出传输上限')
        names=[row.filename for row in members]
        if len(set(names))!=len(names):raise ValueError('ONNX包有重复路径')
        if source.getinfo('bundle.json').file_size>1024**2:raise ValueError('ONNX包清单过大')
        for row in members:
            safe_child(destination,row.filename)
            if row.is_dir() or stat.S_ISLNK(row.external_attr>>16):raise ValueError('ONNX包不允许目录项或符号链接')
        manifest=json.loads(source.read('bundle.json'))
        expected={row['path']:row for row in manifest['files']}
        if 'model.onnx' not in expected or set(names)!=set(expected)|{'bundle.json'}:raise ValueError('ONNX清单不完整')
        for name,row in expected.items():
            info=source.getinfo(name)
            if info.file_size!=row['bytes']:raise ValueError('ONNX文件大小校验失败')
            digest=hashlib.sha256()
            with source.open(name) as inp:
                for chunk in iter(lambda:inp.read(1024**2),b''):digest.update(chunk)
            if digest.hexdigest()!=row['sha256']:raise ValueError('ONNX文件哈希校验失败')
        destination.mkdir(parents=True,exist_ok=True)
        if destination.resolve()!=destination:raise ValueError('ONNX输入目录不能包含符号链接')
        for name,row in expected.items():
            target=safe_child(destination,name)
            if target.exists():
                if not target.is_file() or target.is_symlink() or file_hash(target)!=row['sha256']:raise ValueError('已有ONNX输入不匹配，禁止覆盖')
            else:
                target.parent.mkdir(parents=True,exist_ok=True)
                with source.open(name) as inp,target.open('xb') as out:shutil.copyfileobj(inp,out,1024**2)
        marker=destination/'bundle.json';content=json.dumps(manifest)
        if marker.exists():
            if marker.is_symlink() or marker.read_text()!=content:raise ValueError('已有ONNX清单不匹配')
        else:marker.write_text(content)


def execute(payload,*,background_unpack=False):
    action=payload['action'];config=payload['config'];run_id=payload['run_id']
    if action=='dataset':return dataset_metadata(config,payload['dataset_code'])
    if action=='precheck':return precheck(payload)
    if action=='status':
        info=container_state(run_id)
        if info is None:return dict(status='missing')
        state=info['State'];status=state['Status']
        if status in ('running','restarting','paused'):return dict(status='running',container_id=info['Id'])
        if status=='created':return dict(status='created',container_id=info['Id'])
        if status in ('exited','dead'):
            output=Path(config['output_root'])/run_id
            result=artifacts(output/config['output_subdir'])
            success=state['ExitCode']==0 and any(f['role']=='weights' for f in result['files'])
            if config['kind'] in ('model_export','model_merge'):
                manifest=output/config['output_subdir']/'result.json'
                success=success and manifest.is_file() and not manifest.is_symlink()
            canceled=(output/'.canceled').exists()
            return dict(status='canceled' if canceled else ('completed' if success else 'failed'),exit_code=state['ExitCode'],
                oom_killed=state.get('OOMKilled',False),artifacts=result,
                error='' if success or canceled else ('导出/合并失败或缺少完整产物清单，请查看日志' if config['kind'] in ('model_export','model_merge') else '训练失败或未找到权重产物，请查看日志'))
        return dict(status='unknown',error='Docker状态需要核对：'+status)
    if action=='logs':
        if container_state(run_id) is None:return dict(text='容器尚未创建。')
        response=subprocess.run(['docker','logs','--tail','200',container_name(run_id)],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=15)
        if response.returncode:raise RuntimeError('训练日志读取失败')
        return dict(text=response.stdout.decode('utf-8',errors='replace')[-160000:])
    if action=='artifacts':return artifacts(Path(config['output_root'])/run_id/config['output_subdir'])
    if action=='artifact':
        file=artifact_file(Path(config['output_root'])/run_id/config['output_subdir'],payload['path'])
        return dict(path=str(file),bytes=file.stat().st_size,sha256=file_hash(file))
    if action=='repository_metadata':
        return repository_metadata(Path(config['output_root'])/run_id/config['output_subdir'],payload['path'],payload.get('verify',True))
    if action=='model_directory':
        directory=Path(config['model_path']) if payload['input_kind']=='base' else Path(config['output_root'])/run_id/config['output_subdir']
        if payload['input_kind']=='adapter' and payload['path']:
            directory=safe_child(directory,payload['path'])
        entry=payload.get('entry','config.json' if payload['input_kind']=='base' else 'adapter_config.json')
        if entry not in ('config.json','adapter_config.json'):raise ValueError('模型入口无效')
        return dict(path=str(directory),files=model_directory(directory,entry))
    if action=='base_model_file':
        file=artifact_file(Path(config['model_path']),payload['path'])
        return dict(path=str(file),bytes=file.stat().st_size,sha256=file_hash(file))
    path,config_hash=run_directory(payload)
    if action in ('unpack_begin','unpack_status'):
        return unpack_request(path,config_hash,payload)
    with contextlib.nullcontext() if background_unpack else run_lock(path):
        if action in ('merge_cache_probe','merge_cache_publish'):
            return merge_cache(dict(payload,model_cache_root='/ai/chen/training/model-input-cache'),path)
        if action=='receive_checkpoint':
            target=Path(config['model_path'])
            if (not cpu_export(config) or target.parent!=path or target.name not in ('checkpoint.pt','checkpoint.pth')
                    or (path/'.canceled').exists()):
                raise ValueError('检查点接收路径无效或任务已取消')
            partial=target.with_suffix(target.suffix+'.part')
            if (partial.is_symlink() or not partial.is_file() or partial.stat().st_size!=payload['size']
                    or file_hash(partial)!=payload['sha256']):
                raise ValueError('检查点传输大小或 SHA256 校验失败')
            partial.replace(target)
            return dict(ok=True)
        if action=='pack_onnx':
            archive=path/'onnx.zip'
            if archive.is_symlink():raise ValueError('ONNX包不能是符号链接')
            pack_onnx(path/config['output_subdir'],archive)
            return dict(path=str(archive),bytes=archive.stat().st_size,sha256=file_hash(archive))
        if action=='receive_onnx':
            archive=path/'input.zip'
            if archive.is_symlink() or file_hash(archive)!=payload['sha256']:raise ValueError('ONNX传输包校验失败')
            unpack_onnx(archive,path/'onnx')
            return dict(ok=True)
        if action=='stage':
            for name,content in [('run_config.json',json.dumps(config,ensure_ascii=False,indent=2)),('train.py',payload['script'])]:
                target=path/name
                if target.exists():
                    if target.is_symlink() or target.read_text()!=content:raise ValueError('已存在任务文件不匹配，禁止覆盖')
                else:target.write_text(content)
            return dict(directory=str(path))
        if action in ('snapshot_directory','snapshot_cache'):
            if (path/'.canceled').exists():raise ValueError('任务已取消，停止准备冻结包')
            if 'snapshot_tenant' in payload and docker_snapshot_directory(payload,path) is not None:
                return dict(hit=True,shared_ready=True)
            if action=='snapshot_directory':return dict(hit=False)
            return cached_snapshot(payload,path)
        if action=='unpack':
            if (path/'.canceled').exists():raise ValueError('任务已取消，停止解包')
            if 'snapshot_tenant' in payload:
                marker=path/'.shared-dataset-ready'
                if marker.is_symlink() or marker.exists() and marker.read_text()!=payload['snapshot_hash']:
                    raise ValueError('共享冻结包版本不一致')
                docker_snapshot_directory(payload,path,publish=True)
                if not marker.exists():
                    with tempfile.TemporaryDirectory(prefix='.ready-',dir=path) as temp:
                        record=Path(temp)/marker.name
                        record.write_text(payload['snapshot_hash'])
                        os.replace(record,marker)
                return dict(ok=True)
            archive=Path(cached_snapshot(payload,path,publish=True)['path'])
            dataset=path/'dataset'
            if not (path/'.dataset-ready').exists():
                kind=config['kind']
                if kind=='custom':
                    format=config['trainer']['dataset_format']
                    kind={'yolo':'yolo26','coco':'rfdetr_medium'}.get(format,'swift_sft')
                unpack_snapshot(archive,dataset,kind)
                (path/'.dataset-ready').write_text(payload['snapshot_hash'])
            elif (path/'.dataset-ready').read_text()!=payload['snapshot_hash']:raise ValueError('冻结包版本不一致')
            return dict(ok=True)
        if action=='stop':
            (path/'.canceled').touch()
            info=container_state(run_id)
            if info and info['State']['Status'] in ('running','restarting','paused'):
                docker(['stop','--time','15',container_name(run_id)],timeout=22)
                if container_state(run_id)['State']['Running']:raise RuntimeError('容器仍在运行，保留GPU占用')
            return dict(status='canceled')
        if action!='start':raise ValueError('不支持的训练操作')
        if (path/'.canceled').exists():return dict(status='canceled')
        info=container_state(run_id)
        if info:
            if info['State']['Status']=='created':docker(['start',container_name(run_id)])
            return dict(status='running' if info['State']['Status'] in ('created','running','restarting') else 'unknown')
        checked=precheck(payload)
        if not checked['ok']:return dict(status='blocked',inspection=checked)
        shared=None
        if config.get('snapshot_id'):
            marker=path/'.shared-dataset-ready'
            if marker.exists() or marker.is_symlink():
                if marker.is_symlink() or marker.read_text()!=payload.get('snapshot_hash'):
                    raise ValueError('共享冻结包版本不一致')
                shared=docker_snapshot_directory(payload,path)
                if shared is None:raise ValueError('共享冻结数据目录不存在')
            elif not (path/'.dataset-ready').exists():raise ValueError('冻结数据尚未验证')
        mounts={'/output':dict(source=str(path),target='/output',read_only=False)}
        for name in ('dataset_path','model_path','adapter_path'):
            value=config.get(name)
            if name=='model_path' and value==config.get('image_model'):continue
            if value and (not config.get('snapshot_id') or name in ('model_path','adapter_path')):
                source=Path(value)
                if config['kind'] not in ('custom','yolo11','damo_yolo') and not source.is_dir():source=source.parent
                mounts[str(source)]=dict(source=str(source),target=str(source),read_only=True)
        val=config['parameters'].get('val_dataset')
        if val:mounts[str(Path(val).parent)]=dict(source=str(Path(val).parent),target=str(Path(val).parent),read_only=True)
        for mount in config['mounts']:mounts[mount['target']]=mount
        if shared is not None:
            mounts['/output/dataset']=dict(source=str(shared),target='/output/dataset',read_only=True)
        args=['create','--pull=never','--name',container_name(run_id),'--label','platform.training.id='+run_id,
            '--label','platform.training.config='+config_hash,
            '--shm-size',str(config['shm_size_gb'])+'g','--network','none','--workdir','/output','--entrypoint','python3']
        if not cpu_export(config):args+=['--gpus','"device='+','.join(config['gpu_uuids'])+'"']
        for mount in mounts.values():
            args+=['--mount','type=bind,src='+mount['source']+',dst='+mount['target']+(',readonly' if mount['read_only'] else '')]
        environment=dict(config['environment'])
        if cpu_export(config):environment.update(CUDA_VISIBLE_DEVICES='',NVIDIA_VISIBLE_DEVICES='void')
        for key,value in environment.items():args+=['--env',key+'='+value]
        args+=[checked['image_digest'],'-u','/output/train.py']
        docker(args);docker(['start',container_name(run_id)])
        return dict(status='running',image_digest=checked['image_digest'])


if __name__=='__main__':
    try:
        request=json.loads(base64.b64decode(sys.argv[1]))
        if sys.argv[2:]==['background-unpack'] and request['action']=='unpack':
            run_unpack_worker(request)
        else:
            print(json.dumps(dict(success=True,result=execute(request)),ensure_ascii=False))
    except Exception as error:
        print(json.dumps(dict(success=False,error=str(error)[-2000:]),ensure_ascii=False))
        sys.exit(1)
