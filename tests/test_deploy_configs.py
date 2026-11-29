from pathlib import Path
import re


ROOT = Path(__file__).resolve().parent.parent


def test_dockerfile_uses_uid_1000_port_7860_and_builds_seeds():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "useradd -m -u 1000 user" in dockerfile
    assert "USER user" in dockerfile
    assert "--port" in dockerfile and "7860" in dockerfile
    assert "build_seed_snapshots.py" in dockerfile


def test_keepalive_workflow_has_valid_24h_cron_and_endpoints():
    workflow = (ROOT / ".github" / "workflows" / "keepalive.yml").read_text(encoding="utf-8")
    assert 'cron: "0 3 * * *"' in workflow
    assert "/health" in workflow
    assert "/maintenance/cleanup" in workflow
    assert "X-Maintenance-Token" in workflow
    assert "secrets.BACKEND_URL" in workflow


def test_render_blueprint_uses_free_plan_and_prompts_for_supabase_credentials():
    blueprint = (ROOT / "render.yaml").read_text(encoding="utf-8")
    assert re.search(r"^\s*plan:\s*free\s*$", blueprint, flags=re.MULTILINE)
    assert "pip install -r requirements-backend.txt && python scripts/build_seed_snapshots.py" in blueprint
    assert "startCommand: python app.py" in blueprint
    assert "healthCheckPath: /health" in blueprint
    for key in ("SUPABASE_URL", "SUPABASE_SERVICE_KEY"):
        assert re.search(rf"- key: {key}\n\s+sync: false", blueprint)


def test_dockerignore_excludes_local_dev_and_large_dirs():
    content = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    lines = {line.strip() for line in content.splitlines() if line.strip() and not line.strip().startswith("#")}
    for expected in (".git", ".venv", "tests", "storage", "seed_storage"):
        assert expected in lines


def test_env_example_documents_all_required_variables():
    content = (ROOT / ".env.example").read_text(encoding="utf-8")
    for var_name in (
        "STORAGE_BACKEND",
        "SUPABASE_URL",
        "SUPABASE_SERVICE_KEY",
        "SUPABASE_BUCKET",
        "MAINTENANCE_TOKEN",
        "ALLOWED_ORIGINS",
        "API_URL",
    ):
        assert re.search(rf"^\s*{var_name}=", content, flags=re.MULTILINE)


def test_backend_entrypoint_uses_platform_port():
    entrypoint = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "0.0.0.0" in entrypoint
    assert 'os.getenv("PORT", "7860")' in entrypoint


def test_ensure_seed_snapshots_builds_only_when_missing(tmp_path):
    from app import SEED_COLLECTION_NAMES, SEED_FILES, ensure_seed_snapshots

    seed_data = tmp_path / "seed_data"
    seed_data.mkdir()
    seed_storage = tmp_path / "seed_storage"

    calls = []

    def fake_builder(seed_data_dir: str, output_dir: str):
        calls.append((seed_data_dir, output_dir))

    assert ensure_seed_snapshots(str(seed_data), str(seed_storage), builder=fake_builder) is True
    assert len(calls) == 1

    for name in SEED_COLLECTION_NAMES:
        target = seed_storage / name
        target.mkdir(parents=True, exist_ok=True)
        for filename in SEED_FILES:
            (target / filename).write_bytes(b"ok")

    assert ensure_seed_snapshots(str(seed_data), str(seed_storage), builder=fake_builder) is False
    assert len(calls) == 1
