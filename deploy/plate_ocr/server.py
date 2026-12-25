"""Run inside the offline gpu-deploy package, with v2 on PYTHONPATH."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

import cv2
import numpy as np
import onnxruntime as ort
from fastapi import FastAPI, HTTPException, Request

import only_ppocr as pipeline

cv2.setNumThreads(1)
devices = asyncio.Queue()
pool = ThreadPoolExecutor(max_workers=7)


def session(path, device):
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    options.log_severity_level = 3
    provider = ('CUDAExecutionProvider', dict(device_id=device, cudnn_conv_algo_search='HEURISTIC'))
    model = ort.InferenceSession(path, options, providers=[provider])
    if model.get_providers()[0] != provider[0]:
        raise RuntimeError('CUDA unavailable')
    model.disable_fallback()
    return model


def infer(model, raw):
    image = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise HTTPException(422, 'Invalid image')
    result = model.process(image)
    plates = []
    for p in result['plates']:
        candidates = list(dict.fromkeys([p['plate'], *p['candidate_texts']]))
        plates.append(dict(box=p['box'], corners=pipeline.order_kpts(p['kpts']).tolist(),
                           status=p['status'], review_reason=p['review_reason'],
                           plate=p['plate'] if p['status'] == 'accepted' else '',
                           candidate_texts=[t for t in candidates if t][:8],
                           confidence=p['confidence'], det_conf=p['det_conf'], plate_type=p['plate_type']))
    return dict(plates=plates, width=image.shape[1], height=image.shape[0])


@asynccontextmanager
async def lifespan(app):
    import torch  # load the image's matching CUDA and cuDNN libraries before ORT
    if torch.cuda.device_count() != 7:
        raise RuntimeError('Expected 7 GPUs')
    pipeline.make_session = session
    for gpu in range(7):
        model = pipeline.PlateGPU('models', device=gpu, recognizer=('inference.onnx', 'inference.yml'))
        devices.put_nowait((gpu, model))
    yield
    pool.shutdown()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get('/health')
def health():
    return dict(model='YOLO26-Pose + PP-OCRv6_medium_rec', gpus=7, free=devices.qsize())


@app.post('/recognize')
async def recognize(request: Request):
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 32 * 1024**2:
            raise HTTPException(413, 'Image too large')
        raw.extend(chunk)
    if not raw:
        raise HTTPException(422, 'Empty image')
    gpu, model = await asyncio.wait_for(devices.get(), timeout=30)
    future = asyncio.get_running_loop().run_in_executor(pool, infer, model, raw)
    future.add_done_callback(lambda _: devices.put_nowait((gpu, model)))
    return dict(await asyncio.shield(future), gpu=gpu)
