# syntax=docker/dockerfile:1
FROM aisfh5.com:9091/train/damo-yolo:20261126-v1

ENV YOLO_OFFLINE=true
COPY --from=weights rf-detr-large-2026.pth rf-detr-xxlarge.pth yolo26x.pt \
    yolo11x-cls.pt yolo26n-cls.pt yolo26x-cls.pt \
    yolo11n-pose.pt yolo11s-pose.pt yolo11m-pose.pt yolo11l-pose.pt yolo11x-pose.pt \
    /opt/pretrained-models/
COPY train.py /opt/training/train.py
COPY --from=training_compat training_muon.py training_dataset.py /opt/training/
RUN python3 -c 'from pathlib import Path; path = Path("/usr/local/lib/python3.10/dist-packages/ultralytics/optim/muon.py"); source = path.read_text(encoding="utf-8"); old = "u.view(len(u), -1)"; new = "u.reshape(len(u), -1)"; assert old in source or new in source; path.write_text(source.replace(old, new), encoding="utf-8")'
RUN --network=none python3 /opt/training/train.py --check-image

ENTRYPOINT ["python3", "-u", "/opt/training/train.py"]
CMD ["--help"]
