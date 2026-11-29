import gzip
from pathlib import Path
import shutil


def compress_file(src: Path, dst: Path) -> None:
    """Nén một tệp nguồn bằng gzip (mức 9) tới đường dẫn đích."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    with src.open("rb") as f_in, gzip.open(dst, "wb", compresslevel=9) as f_out:
        shutil.copyfileobj(f_in, f_out)
    print(f"Đã nén {src.name}: {src.stat().st_size:,} B -> {dst.stat().st_size:,} B")


if __name__ == "__main__":
    root = Path(__file__).resolve().parent.parent
    compress_file(
        root / "tests" / "data" / "train_vietnam_tourism.json",
        root / "seed_data" / "train_vietnam_tourism.json.gz",
    )
    compress_file(
        root / "tests" / "data" / "shopee_reviews_dataset.jsonl",
        root / "seed_data" / "shopee_reviews_dataset.jsonl.gz",
    )
