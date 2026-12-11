import runpy
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from uuid import uuid4

import pytest

from schemas.training_run import TrainingCreate
from services.training_config import build_script, catalog, effective_config


@pytest.mark.parametrize('count,device,batch,expected', [
    (1, 'auto', 64, '0'),
    (7, 'auto', 63, '0,1,2,3,4,5,6'),
    (7, '', 63, '0,1,2,3,4,5,6'),
    (7, '0', 64, '0'),
    (7, '0,1', 64, '0,1'),
    (7, 'cpu', 64, 'cpu'),
])
def test_classification_uses_effective_device(count, device, batch, expected):
    assert catalog()['yolo_classify']['defaults']['device'] == 'auto'
    request = TrainingCreate(name='fixture', kind='yolo_classify', snapshot_id=uuid4(),
        gpu_uuids=[f'GPU-fixture-{i}' for i in range(count)], parameters={'device': device, 'batch': batch})
    config = effective_config(request)
    assert config['environment']['CUDA_VISIBLE_DEVICES'] == ','.join(map(str, range(count)))
    script = build_script(config)
    compile(script, '<training script>', 'exec')
    assert f'"device": "{expected}"' in script
    assert '    enable_muon_compat()' in script


def test_classification_default_batch_rejected_on_seven_gpus():
    with pytest.raises(ValueError, match='7.*整除'):
        TrainingCreate(name='fixture', kind='yolo_classify', snapshot_id=uuid4(),
            gpu_uuids=[f'GPU-fixture-{i}' for i in range(7)])


def muon_update(u, momentum):
    momentum.add_(u)
    return u.view(len(u), -1) if u.ndim > 2 else u


def test_muon_compat_patches_parent_and_ddp_worker(tmp_path, monkeypatch):
    import torch
    from services.training_muon import enable_muon_compat

    def generate_ddp_file(_trainer):
        path = tmp_path / 'ddp.py'
        path.write_text('', encoding='utf-8')
        return str(path)

    muon = ModuleType('ultralytics.optim.muon')
    muon.muon_update = muon_update
    dist = SimpleNamespace(generate_ddp_file=generate_ddp_file)
    monkeypatch.setitem(sys.modules, 'ultralytics', SimpleNamespace())
    monkeypatch.setitem(sys.modules, 'ultralytics.optim', SimpleNamespace(muon=muon))
    monkeypatch.setitem(sys.modules, 'ultralytics.optim.muon', muon)
    monkeypatch.setitem(sys.modules, 'ultralytics.utils', SimpleNamespace(dist=dist))
    grad = torch.arange(120).reshape(2, 3, 4, 5).contiguous(memory_format=torch.channels_last)
    momentum = torch.zeros_like(grad)
    assert not grad.is_contiguous()
    with pytest.raises(RuntimeError, match='view size'):
        muon_update(grad, momentum)

    enable_muon_compat()
    momentum.zero_()
    assert torch.equal(muon.muon_update(grad, momentum), grad.reshape(2, -1))
    assert torch.equal(momentum, grad)
    worker_file = dist.generate_ddp_file(None)
    muon.muon_update = muon_update
    runpy.run_path(worker_file, run_name='__main__')
    momentum.zero_()
    assert torch.equal(muon.muon_update(grad, momentum), grad.reshape(2, -1))
    assert torch.equal(momentum, grad)


@pytest.mark.parametrize('kind,filename,model_class', [
    ('yolo26', 'yolo26x.pt', 'YOLO'),
    ('yolo_pose', 'yolo11n-pose.pt', 'YOLO'),
    ('yolo_classify', 'yolo26n-cls.pt', 'YOLO'),
    ('rfdetr_large', 'rf-detr-large-2026.pth', 'RFDETRLarge'),
    ('rfdetr_2xlarge', 'rf-detr-xxlarge.pth', 'RFDETR2XLarge'),
])
def test_unified_image_and_weights(kind, filename, model_class):
    request = TrainingCreate(name='unified', kind=kind, snapshot_id=uuid4(), gpu_uuids=['GPU-fixture'])
    config = effective_config(request)
    path = '/opt/pretrained-models/' + filename
    assert config['image'] == catalog()[kind]['image'] == 'aisfh5.com:9091/ai/jashan_train:unified'
    assert config['model_path'] == catalog()[kind]['model_options'][0] == path
    assert config['image_model'] == path
    script = build_script(config)
    assert path in script and f'{model_class}(' in script


def test_custom_weights_are_still_host_paths():
    request = TrainingCreate(name='custom weights', kind='rfdetr_large', snapshot_id=uuid4(),
        gpu_uuids=['GPU-fixture'], model_path='/ai/chen/checkpoint.pth')
    config = effective_config(request)
    assert config['model_path'] == '/ai/chen/checkpoint.pth'
    assert not config.get('image_model')
    assert 'RFDETRLarge(' in build_script(config)


def test_all_pose_sizes_are_catalogued_as_image_weights():
    options = catalog()['yolo_pose']['model_options']
    assert options == [f'/opt/pretrained-models/yolo11{size}-pose.pt' for size in 'nsmlx']
    for path in options:
        request = TrainingCreate(name='pose', kind='yolo_pose', snapshot_id=uuid4(),
            gpu_uuids=['GPU-fixture'], model_path=path)
        assert effective_config(request)['image_model'] == path


@pytest.mark.parametrize('device,expected,flags,pretrained', [
    (None, '0,1', [], True),
    ('', '0,1', [], True),
    ('0', '0', [], True),
    ('0,1', '0,1', ['--no-pretrained'], False),
    ('cpu', 'cpu', [], True),
])
def test_standalone_classify_cli_passes_ultralytics_parameters(tmp_path, monkeypatch, device, expected, flags, pretrained):
    import torch

    class Yolo:
        task = 'classify'

        def __init__(self, model):
            assert Path(model) == Path('/opt/pretrained-models/yolo11x-cls.pt')

        def train(self, **kwargs):
            assert kwargs == dict(data=str(tmp_path), project='./runs/classify', name='fixture',
                imgsz=224, epochs=100, batch=64, workers=8, device=expected, seed=42, patience=20,
                pretrained=pretrained)

    for folder in ('train', 'val'):
        (tmp_path / folder).mkdir()
    monkeypatch.setitem(sys.modules, 'ultralytics', SimpleNamespace(YOLO=Yolo))
    monkeypatch.setitem(sys.modules, 'training_muon', SimpleNamespace(enable_muon_compat=lambda: None))
    monkeypatch.setattr(torch.cuda, 'device_count', lambda: 2)
    entry = Path(__file__).resolve().parents[3] / 'deploy/training/train.py'
    device_args = [] if device is None else ['--device', device]
    runpy.run_path(str(entry))['main']([
        'yolo_classify', '--data', str(tmp_path), '--name', 'fixture', '--model', 'yolo11x-cls.pt', *flags, *device_args,
    ])


def test_k8s_large_uses_image_weights_without_a_host_path():
    from services.k8s_training_executor import validate_config

    request = TrainingCreate(name='large', kind='rfdetr_large', snapshot_id=uuid4(),
        execution_backend='k8s', k8s={'nodes': ['node-a'], 'gpus_per_node': 1},
        output_root='/adb-ssd-mount/ai/chen/training/runs')
    config = effective_config(request)
    assert config['image_model'] == '/opt/pretrained-models/rf-detr-large-2026.pth'
    validate_config(config, str(uuid4()))
    assert "RFDETRLarge(" in build_script(config)
