import argparse
from pathlib import Path
import shutil
from typing import Optional


DEFAULT_ROOT = Path(__file__).resolve().parent.parent


def _ignore_pycache(_src: str, names: list[str]) -> list[str]:
    return [name for name in names if name == "__pycache__" or name.endswith(".pyc")]


def export_hf_space(
    dest_dir: str,
    source_root: Optional[str] = None,
    overwrite_readme: bool = False,
) -> Path:
    """Đóng gói các tệp backend vào thư mục Space để đẩy lên Hugging Face (Gradio SDK)."""
    src = Path(source_root).resolve() if source_root else DEFAULT_ROOT
    dest = Path(dest_dir).resolve()
    dest.mkdir(parents=True, exist_ok=True)

    for rel_file in ("app.py", "main.py"):
        shutil.copy2(src / rel_file, dest / rel_file)

    shutil.copy2(src / "requirements-backend.txt", dest / "requirements.txt")

    for rel_dir in ("core", "routers", "seed_data"):
        target_dir = dest / rel_dir
        if target_dir.exists():
            shutil.rmtree(target_dir)
        shutil.copytree(src / rel_dir, target_dir, ignore=_ignore_pycache)

    scripts_dir = dest / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src / "scripts" / "build_seed_snapshots.py", scripts_dir / "build_seed_snapshots.py")

    dest_readme = dest / "README.md"
    if overwrite_readme or not dest_readme.exists():
        shutil.copy2(src / "docs" / "deploy" / "HF_SPACE_GRADIO_README.md", dest_readme)

    return dest


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Xuất gói mã nguồn backend TNKV-DB sang thư mục Hugging Face Space (Gradio SDK)."
    )
    parser.add_argument("--dest", required=True, help="Đường dẫn thư mục Space đích (ví dụ ../tnkv-db-space).")
    parser.add_argument(
        "--overwrite-readme",
        action="store_true",
        help="Ghi đè README.md ở thư mục đích bằng mẫu HF_SPACE_GRADIO_README.md.",
    )
    args = parser.parse_args()
    out = export_hf_space(args.dest, overwrite_readme=args.overwrite_readme)
    print(f"Đã đóng gói backend HF Space tại: {out}")


if __name__ == "__main__":
    main()
