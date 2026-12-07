"""Support older Ultralytics MuSGD implementations in YOLO classification."""
import inspect
from pathlib import Path


def patch_muon_update():
    import inspect
    from importlib import import_module

    try:
        muon = import_module('ultralytics.optim.muon')
    except ModuleNotFoundError as error:
        if error.name not in ('ultralytics.optim', 'ultralytics.optim.muon'):
            raise
        return False
    old = 'u.view(len(u), -1)'
    original = muon.muon_update
    filename = '<training muon_update>'
    if original.__code__.co_filename == filename:
        return False
    source = inspect.getsource(original)
    if old not in source:
        return False
    patched = {}
    exec(compile(source.replace(old, 'u.reshape(len(u), -1)'), filename, 'exec'), vars(muon), patched)
    muon.muon_update = patched['muon_update']
    return True


def enable_muon_compat():
    if not patch_muon_update():
        return
    from ultralytics.utils import dist

    generate_ddp_file = dist.generate_ddp_file
    # Ultralytics launches workers from a fresh script that imports the optimizer again.
    bootstrap = inspect.getsource(patch_muon_update) + '\npatch_muon_update()\n'

    def generate_patched_ddp_file(trainer):
        filename = generate_ddp_file(trainer)
        path = Path(filename)
        path.write_text(bootstrap + path.read_text(encoding='utf-8'), encoding='utf-8')
        return filename

    dist.generate_ddp_file = generate_patched_ddp_file
