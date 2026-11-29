import os
from pathlib import Path
import sys
from typing import Any, Callable, Tuple

import uvicorn

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.build_seed_snapshots import build_all_seeds  # noqa: E402

SEED_COLLECTION_NAMES = ("vietnam_tourism", "shopee_reviews")
SEED_FILES = ("index.pkl", "postings.bin")


def ensure_seed_snapshots(
    seed_data_dir: str,
    seed_storage_dir: str,
    builder: Callable[..., Any] = build_all_seeds,
) -> bool:
    """Dựng sẵn 2 bộ snapshot mẫu nếu chưa tồn tại đầy đủ trên đĩa."""
    seed_root = Path(seed_storage_dir)
    all_ready = all(
        (seed_root / name / filename).is_file()
        for name in SEED_COLLECTION_NAMES
        for filename in SEED_FILES
    )
    if all_ready:
        return False

    os.makedirs(seed_storage_dir, exist_ok=True)
    builder(seed_data_dir=seed_data_dir, output_dir=seed_storage_dir)
    return True


def prepare_environment() -> Tuple[str, str]:
    """Thiết lập thư mục tạm có quyền ghi cho UID 1000 và đảm bảo seed snapshots sẵn sàng."""
    storage_root = os.environ.setdefault("STORAGE_ROOT", "/tmp/tnkv_storage")
    seed_root = os.environ.setdefault("SEED_STORAGE_ROOT", "/tmp/tnkv_seed_storage")
    os.makedirs(storage_root, exist_ok=True)
    os.makedirs(seed_root, exist_ok=True)
    ensure_seed_snapshots(str(ROOT / "seed_data"), seed_root)
    return storage_root, seed_root


from main import app  # noqa: E402


if __name__ == "__main__":
    prepare_environment()
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "7860")))
