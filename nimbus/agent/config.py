import hashlib
import json
import os
from pathlib import Path

from hydra import compose, initialize_config_dir
from omegaconf import OmegaConf

ROOT = Path(__file__).resolve().parents[2]
PRESET = os.getenv("CONFIG", "baseline")
with initialize_config_dir(version_base=None, config_dir=str(ROOT / "conf")):
    cfg = compose(config_name="config", overrides=[f"preset={PRESET}"])
PROMPTS = {p.stem: p.read_text() for p in (ROOT / "prompts").glob("*.txt")}


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def versions():
    files = sorted((ROOT / "nimbus").rglob("*.py")) + [
        ROOT / "nimbus/storage/schema.sql",
        ROOT / "uv.lock",
    ]
    return {
        "preset": PRESET,
        "code": digest(b"".join(p.read_bytes() for p in files)),
        "config": digest(OmegaConf.to_yaml(cfg).encode()),
        "prompts": digest(json.dumps(PROMPTS, sort_keys=True).encode()),
        "corpus": digest((ROOT / cfg.data.corpus).read_bytes()),
        "chat": cfg.model.chat,
        "model_id": os.getenv("MODEL_ID", cfg.model.chat),
        "embedding": cfg.model.embedding,
        "revision": cfg.model.revision,
    }


VERSION = versions()
