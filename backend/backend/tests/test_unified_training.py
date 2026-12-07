import runpy
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from schemas.training_run import TrainingCreate
from services.training_config import build_script, catalog, effective_config


@pytest.mark.parametrize('kind,filename,model_class', [
    ('yolo26', 'yolo26x.pt', 'YOLO'),
    ('yolo_classify', 'yolo26n-cls.pt', 'YOLO'),
    ('rfdetr_large', 'rf-detr-large-2026.pth', 'RFDETRLarge'),
    ('rfdetr_2xlarge', 'rf-detr-xxlarge.pth', 'RFDETR2XLarge'),
])
def test_unified_image_and_weights(kind, filename, model_class):
    request = TrainingCreate(name='unified', kind=kind, snapshot_id=uuid4(), gpu_uuids=['GPU-fixture'])
    config = effective_config(request)
    path = '/opt/pretrained-models/' + filename
    assert config['image'] == catalog()[kind]['image'] == 'aisfh5.com:9091/ai/jashan_train:yolo-rfdetr-cls'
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


@pytest.mark.parametrize('flags,pretrained', [([], True), (['--no-pretrained'], False)])
def test_standalone_classify_cli_passes_ultralytics_parameters(tmp_path, monkeypatch, flags, pretrained):
    class Yolo:
        task = 'classify'

        def __init__(self, model):
            assert Path(model) == Path('/opt/pretrained-models/yolo11x-cls.pt')

        def train(self, **kwargs):
            assert kwargs == dict(data=str(tmp_path), project='./runs/classify', name='fixture',
                imgsz=224, epochs=100, batch=64, workers=8, device='0', seed=42, patience=20,
                pretrained=pretrained)

    for folder in ('train', 'val'):
        (tmp_path / folder).mkdir()
    monkeypatch.setitem(sys.modules, 'ultralytics', SimpleNamespace(YOLO=Yolo))
    entry = Path(__file__).resolve().parents[3] / 'deploy/training/train.py'
    runpy.run_path(str(entry))['main']([
        'yolo_classify', '--data', str(tmp_path), '--name', 'fixture', '--model', 'yolo11x-cls.pt', *flags,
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
