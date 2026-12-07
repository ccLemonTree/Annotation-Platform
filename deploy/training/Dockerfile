# syntax=docker/dockerfile:1
FROM aisfh5.com:9091/ai/jashan_train:yolo-rfdetr

ENV YOLO_OFFLINE=true
COPY --from=weights rf-detr-large-2026.pth rf-detr-xxlarge.pth yolo26x.pt yolo11x-cls.pt yolo26n-cls.pt yolo26x-cls.pt /opt/pretrained-models/
COPY train.py /opt/training/train.py
RUN --network=none python3 /opt/training/train.py --check-image

ENTRYPOINT ["python3", "-u", "/opt/training/train.py"]
CMD ["--help"]
