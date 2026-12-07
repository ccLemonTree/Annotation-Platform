# 训练镜像

## YOLO 与 RF-DETR 统一镜像

`aisfh5.com:9091/ai/jashan_train:yolo-rfdetr-cls` 继承原 YOLO/RF-DETR 镜像的训练环境，使用 `/opt/pretrained-models/` 中的六个文件。

| 训练器 | 默认权重 | 其他内置权重 |
| --- | --- | --- |
| YOLO26 目标检测 | `yolo26x.pt` | |
| YOLO 图片分类 | `yolo26n-cls.pt` | `yolo26x-cls.pt`、`yolo11x-cls.pt` |
| RF-DETR Large | `rf-detr-large-2026.pth` | |
| RF-DETR 2XLarge | `rf-detr-xxlarge.pth` | |

RF-DETR Large 使用 `RFDETRLarge`，此前创建的 `rfdetr_medium` 任务仍使用 `RFDETRMedium` 和各自记录的权重及镜像。2XLarge 使用 `RFDETR2XLarge`，启动前需要确认 Platform Model License。[RF-DETR 模型文档](https://github.com/roboflow/rf-detr/blob/develop/docs/index.md)

### 在绍兴 A100 构建

在绍兴 A100 的项目根目录运行构建脚本。构建使用支持命名上下文的 Docker BuildKit，从 `weights` 上下文复制表中六个权重，从 `training_compat` 上下文复制分类训练的优化器补丁。

```sh
bash deploy/training/build-unified.sh /ai/chen/models
```

等效 Docker 命令如下。

```sh
docker build --build-context weights=/ai/chen/models \
  --build-context training_compat=backend/backend/services \
  -f deploy/training/Dockerfile \
  -t aisfh5.com:9091/ai/jashan_train:yolo-rfdetr-cls deploy/training
```

构建阶段会检查 RF-DETR 训练 API、Large 权重版本和权重文件，在 CPU 加载四个 YOLO 权重核对任务类型，并用非连续四维张量测试 Muon 更新。完成后可用 `docker run --rm aisfh5.com:9091/ai/jashan_train:yolo-rfdetr-cls --help` 查看入口。其他服务器使用实际的权重目录代替 `/ai/chen/models`。

### 训练入口

入口子命令为 `yolo26`、`yolo_classify`、`rfdetr_large` 和 `rfdetr_2xlarge`。各子命令提供 `--help`，也可通过 `--model` 传入挂载进容器的自定义权重路径。平台仍按冻结数据和运行环境生成对应的训练脚本。

分类数据目录含 `train/<类别名>/` 和 `val/<类别名>/`。以下示例将运行产物写在宿主机的 `/ai/chen/classify-runs`，两处宿主机目录需提前创建。

```sh
docker run --rm --gpus all --shm-size 16g \
  --mount type=bind,src=/ai/chen/classify-data,dst=/data,readonly \
  --mount type=bind,src=/ai/chen/classify-runs,dst=/output \
  aisfh5.com:9091/ai/jashan_train:yolo-rfdetr-cls \
  yolo_classify --data /data --project /output --name trial --model yolo26n-cls.pt
```

独立分类入口默认 `--project ./runs/classify`、`--imgsz 224`、`--epochs 100`、`--batch 64`、`--workers 8`、`--device auto`、`--seed 42`、`--patience 20`。`auto` 使用容器内全部可见 GPU，未分配 GPU 时使用 CPU。多卡训练时，总批次大小必须能被使用的 GPU 数量整除。加 `--no-pretrained` 将向 Ultralytics 传入 `pretrained=False`。

## YOLO11 与 DAMO-YOLO 检测训练镜像

创建 Docker 训练任务时选择 YOLO11 或 DAMO-YOLO，再在「模型尺寸」字段选择尺寸。YOLO11 支持 n、s、m、l、x，使用 YOLO 冻结包。DAMO-YOLO 支持 Ns、Nm、Nl、T、S、M、L，可直接选择 YOLO 或 COCO 冻结包。YOLO 标注在任务输出目录内转换为 COCO，原冻结包只读。基础权重路径留空时，训练器加载镜像里的对应权重。批次大小是所选 GPU 合计值，须能被 GPU 数整除。

## 构建

在构建上下文根目录保留本目录的两个 Dockerfile 和 `detection_trainers/`。将 [tinyvision/DAMO-YOLO 源码](https://github.com/tinyvision/DAMO-YOLO/tree/319572eef367340267ab6ab8ae253527a71d7c3a) 的 `damo/`、`configs/` 和 `LICENSE` 放到 `damo-yolo/source/`。按 `weight-sources.txt` 下载对应权重，分别放到 `yolo11/weights/` 和 `damo-yolo/weights/`。两目录各放置一份只含本系列权重文件名与 SHA-256 的 `SHA256SUMS`，构建时会校验。

```sh
docker build -f Dockerfile.yolo11 -t aisfh5.com:9091/train/yolo11:20261126-v1 .
docker build -f Dockerfile.damo-yolo -t aisfh5.com:9091/train/damo-yolo:20261126-v1 .
```

YOLO11 使用 [Ultralytics v8.3.0 检测权重](https://github.com/ultralytics/assets/releases/tag/v8.3.0)。DAMO-YOLO 的 Ns、Nm、Nl、T、S、M 使用 LibreYOLO 保存的 [上游 COCO 权重](https://huggingface.co/LibreYOLO)。L 使用 IISc AIM 的 Apache-2.0 [UVH-26 DAMO-YOLO-L 检测权重](https://huggingface.co/iisc-aim/UVH-26)。DAMO-YOLO 微调沿用上游加载逻辑，从权重初始化骨干与颈部，并按数据集类别初始化检测头。

## 平台配置

在「管理训练器 → 内置训练器」修改新任务的默认模型尺寸和训练参数。启动前确认所选 Docker 训练服务器已拉取镜像。
