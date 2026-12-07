# syntax=docker/dockerfile:1
FROM aisfh5.com:9091/ai/jashan_train:yolo-rfdetr

ENV YOLO_OFFLINE=true
COPY --from=weights rf-detr-large-2026.pth rf-detr-xxlarge.pth yolo26x.pt yolo11x-cls.pt yolo26n-cls.pt yolo26x-cls.pt /opt/pretrained-models/
COPY train.py /opt/training/train.py
COPY --from=training_compat training_muon.py /opt/training/training_muon.py
RUN python3 -c 'from pathlib import Path; path = Path("/usr/local/lib/python3.10/dist-packages/ultralytics/optim/muon.py"); source = path.read_text(encoding="utf-8"); old = "u.view(len(u), -1)"; new = "u.reshape(len(u), -1)"; assert old in source or new in source; path.write_text(source.replace(old, new), encoding="utf-8")'
RUN --network=none python3 /opt/training/train.py --check-image

ENTRYPOINT ["python3", "-u", "/opt/training/train.py"]
CMD ["--help"]
