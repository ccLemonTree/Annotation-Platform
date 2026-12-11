"""Standalone entry point for the unified training image."""
import argparse
from hashlib import sha256
from pathlib import Path


WEIGHTS = Path('/opt/pretrained-models')
DAMO_WEIGHTS = Path('/opt/weights')
MODELS = {
    'yolo26': 'yolo26x.pt',
    'yolo_classify': 'yolo26n-cls.pt',
    'rfdetr_large': 'rf-detr-large-2026.pth',
    'rfdetr_2xlarge': 'rf-detr-xxlarge.pth',
}
CLASSIFICATION_WEIGHTS = ('yolo26n-cls.pt', 'yolo26x-cls.pt', 'yolo11x-cls.pt')
POSE_WEIGHTS = tuple(f'yolo11{size}-pose.pt' for size in 'nsmlx')
YOLO_TASKS = {'yolo26': 'detect', 'yolo_classify': 'classify', 'yolo_pose': 'pose'}


def check_image():
    import torch
    import pycocotools.coco
    from damo.apis import Trainer
    import detection_trainers.damo_yolo
    from rfdetr import RFDETR, RFDETRLarge, RFDETR2XLarge
    from rfdetr.config import RFDETRLargeConfig
    from ultralytics import YOLO
    from ultralytics.optim.muon import muon_update

    grad = torch.arange(120, dtype=torch.float32).reshape(2, 3, 4, 5).contiguous(memory_format=torch.channels_last)
    assert not grad.is_contiguous()
    momentum = torch.zeros_like(grad)
    update, = muon_update([grad], [momentum], nesterov=False)
    assert update.shape == grad.shape and torch.isfinite(update).all()
    torch.testing.assert_close(momentum, grad * 0.05)
    assert callable(RFDETR._detect_num_classes_for_training)
    assert callable(RFDETRLarge.train) and callable(RFDETR2XLarge.train)
    assert Path(RFDETRLargeConfig().pretrain_weights).name == MODELS['rfdetr_large']
    print('Muon non-contiguous 4D: OK', flush=True)
    for filename in sorted({*MODELS.values(), *CLASSIFICATION_WEIGHTS, *POSE_WEIGHTS}):
        assert (WEIGHTS / filename).stat().st_size > 0, filename
    print(f'RF-DETR: {MODELS["rfdetr_large"]}, {MODELS["rfdetr_2xlarge"]}: OK', flush=True)
    for task, filenames in (
        ('detect', (MODELS['yolo26'],)),
        ('classify', CLASSIFICATION_WEIGHTS),
        ('pose', POSE_WEIGHTS),
    ):
        for filename in filenames:
            assert YOLO(str(WEIGHTS / filename)).task == task, filename
            print(f'{task}: {filename}: OK', flush=True)
    assert callable(Trainer)
    sums = (DAMO_WEIGHTS / 'SHA256SUMS').read_text(encoding='utf-8')
    expected = {line[66:]: line[:64] for line in sums.splitlines()}
    for size in detection_trainers.damo_yolo.DAMO_CONFIGS:
        name = f'damo-{size}.pth'
        data = (DAMO_WEIGHTS / name).read_bytes()
        assert data and sha256(data).hexdigest() == expected.get(name), name
        print(f'SHA-256: {name}: OK', flush=True)
    print('DAMO-YOLO imports and weights: OK', flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-image', action='store_true', help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest='kind')

    for kind, model in {**MODELS, 'yolo_pose': POSE_WEIGHTS[0]}.items():
        command = commands.add_parser(kind)
        command.add_argument('--data', required=True)
        command.add_argument('--model', default=model)
        command.add_argument('--epochs', type=int, default=300 if kind == 'yolo26' else 100)
        if kind.startswith('yolo'):
            classify = kind == 'yolo_classify'
            pose = kind == 'yolo_pose'
            command.add_argument('--project', default='./runs/' + YOLO_TASKS[kind])
            command.add_argument('--name', required=True)
            command.add_argument('--device', default='auto' if classify or pose else '0')
            command.add_argument('--batch', type=int, default=64 if classify else 16 if pose else 48)
            command.add_argument('--patience', type=int, default=20 if classify or pose else 15)
            command.add_argument('--seed', type=int, default=42)
            if classify or pose:
                command.add_argument('--imgsz', type=int, default=224 if classify else 640)
                command.add_argument('--workers', type=int, default=8)
                command.add_argument('--no-pretrained', dest='pretrained', action='store_false')
            if pose:
                command.add_argument('--save-period', type=int, default=10)
        else:
            xl = kind == 'rfdetr_2xlarge'
            command.add_argument('--output-dir', default='./runs/' + kind)
            command.add_argument('--batch-size', type=int, default=1 if xl else 4)
            command.add_argument('--grad-accum-steps', type=int, default=2 if xl else 4)
            command.add_argument('--lr', type=float, default=1e-4)
            command.add_argument('--devices', type=int, default=None)
            if xl:
                command.add_argument('--accept-platform-model-license', action='store_true', required=True)

    args = parser.parse_args(argv)
    if args.check_image:
        check_image()
        return
    if args.kind is None:
        parser.error('请选择训练器')
    options = vars(args)
    kind = options.pop('kind')
    options.pop('check_image')
    model_name = options.pop('model')
    if model_name in {*MODELS.values(), *CLASSIFICATION_WEIGHTS}:
        model_name = str(WEIGHTS / model_name)
    if kind == 'yolo_pose' and model_name in POSE_WEIGHTS:
        path = WEIGHTS / model_name
        if not path.is_file():
            parser.error(f'镜像未打包 {model_name}，请用 --model 指定服务器本地 Pose 权重')
        model_name = str(path)
    if kind.startswith('yolo'):
        from ultralytics import YOLO

        if kind == 'yolo_classify' and not all((Path(args.data) / split).is_dir() for split in ('train', 'val')):
            parser.error('分类数据目录必须包含 train/ 和 val/')
        if kind == 'yolo_pose':
            import yaml
            from training_dataset import pose_shape
            try:
                pose_shape(yaml.safe_load(Path(args.data).read_text(encoding='utf-8')))
            except (OSError, ValueError, yaml.YAMLError) as error:
                parser.error(str(error))
        model = YOLO(model_name)
        if model.task != YOLO_TASKS[kind]:
            parser.error('权重类型与所选训练任务不匹配')
        if kind in ('yolo_classify', 'yolo_pose'):
            from training_muon import enable_muon_compat

            device = args.device.strip()
            if device in ('', 'auto'):
                import torch

                device = ','.join(map(str, range(torch.cuda.device_count()))) or 'cpu'
            options['device'] = device
            used = len(device.split(','))
            if args.batch % used:
                parser.error(f'YOLO总batch必须能被实际使用的GPU数量（{used}）整除')
            enable_muon_compat()
        model.train(**options)
    else:
        from rfdetr import RFDETR, RFDETRLarge, RFDETR2XLarge

        dataset = options.pop('data')
        options['devices'] = options['devices'] or 'auto'
        init = {'pretrain_weights': model_name, 'num_classes': RFDETR._detect_num_classes_for_training(dataset)}
        if kind == 'rfdetr_2xlarge':
            init['accept_platform_model_license'] = options.pop('accept_platform_model_license')
        model_type = RFDETRLarge if kind == 'rfdetr_large' else RFDETR2XLarge
        model_type(**init).train(dataset_dir=dataset, **options)


if __name__ == '__main__':
    main()
