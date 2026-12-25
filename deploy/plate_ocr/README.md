# 嘉善移动车牌识别试用

在处理工作流的「内置功能」中选「车牌识别（四角点 + OCR）」。输入车辆裁剪图。全景图先用车辆检测切图节点。建议先用 1 到 3 张图片进行样本试运行，核对号码、框和角点。

* 描述和向量项目按车牌逐行写入描述。检测项目需配置一个车牌类别（默认「车牌」），以及依次代表左上、右上、右下、左下的四个项目关键点。号码写入框描述。
* 有结果才写待审核标注。已有标注、已领取图片和未检出图片只保留步骤结果。待复核号码有明确候选前缀，人工应核对并改正后再通过。步骤结果 plates 保存检测框、角点、置信度、候选和复核原因。审核时以本批实际写入且仍是最新版的标注为准。
* 本次使用 gpu-deploy 的动态 YOLO26-Pose 和 v2/only_ppocr.py 的 640、960 两档推理，配套 vlm/transfer/PP-OCRv6_medium_rec_onnx 的 inference.onnx 和 inference.yml。禁止混用 v4 字典。现成检测权重仅供测试，生产使用前核验授权及真实点位效果。

## 167 推理端

临时目录为 /ai/chen/plate-ocr-1225。保留离线依赖 libs、v2、models 和 vlm，模型链接见下方。已存在容器时直接检查状态，停止后可用 docker start plate-ocr-v6-1225。仅在重建时运行下面的命令。

```sh
cd /ai/chen/plate-ocr-1225
ln -s yolo26s-plate-detect.onnx models/yolo26s-plate-detect-640.onnx
ln -s yolo26s-plate-detect.onnx models/yolo26s-plate-detect-960.onnx
ln -s ../vlm/transfer/PP-OCRv6_medium_rec_onnx/inference.onnx models/inference.onnx
ln -s ../vlm/transfer/PP-OCRv6_medium_rec_onnx/inference.yml models/inference.yml
docker run -d --name plate-ocr-v6-1225 --gpus '"device=0,1,2,3,4,5,6"' -p 127.0.0.1:18086:8080 --cpus 7 --memory 14g --read-only --tmpfs /tmp:rw,size=256m --cap-drop ALL --security-opt no-new-privileges -v "$PWD:/app:ro" -w /app -e PYTHONPATH=/app/libs:/app/v2 -e OPENCV_IO_MAX_IMAGE_PIXELS=40000000 -e OMP_NUM_THREADS=1 -e OPENBLAS_NUM_THREADS=1 --entrypoint python3 aisfh5.com:9091/triton-server/triton-server-nvidia:25.11-sam3-lpr -B -m uvicorn server:app --host 0.0.0.0 --port 8080 --no-access-log
curl -fsS http://127.0.0.1:18086/health
```

## 平台端

平台使用默认租户已启用的 167 服务器记录及其 133 跳板。SSH Manager 的隧道工具不自动继承 ProxyJump，因此先转发 133 到 167 SSH，再连接该转发访问 167 本机服务。两个本地端口 18085、18086 均仅绑定回环地址。凭据经标准输入传入，不写入工作流。

平台代码发布后，在后端工作目录运行检查。检查会临时使用这两个端口，转发服务运行时改用 curl。

```sh
cd /ai/chen/code/workspace/数据管理平台/backend/backend
../../backend-venv/bin/python -m scripts.plate_forward --check
install -m 644 ../../deploy/systemd/data-platform-plate-forward.service /etc/systemd/system/
systemctl daemon-reload
systemctl start data-platform-plate-forward
curl -fsS http://127.0.0.1:18086/health
```

移除试用时，先等车牌工作流结束，再停止 data-platform-plate-forward 和 167 的 plate-ocr-v6-1225。其他 Triton 服务不需要重启。
