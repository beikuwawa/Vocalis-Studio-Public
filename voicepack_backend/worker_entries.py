"""Application-owned entry points executed by the selected Python interpreter."""
from pathlib import Path


WORKER_MODULES = ("worker", "devices", "launcher", "inference", "verify_weights",
                  "local_gsv_probe", "speaker_similarity", "desk_asr_worker")


def worker_script(name):
    backend = Path(__file__).resolve().parent
    if __file__.endswith(".pyc"):
        return backend.parent / "workers" / (name + ".py")
    return backend / (name + ".py")
