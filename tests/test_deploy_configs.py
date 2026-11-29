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


def test_hf_space_readme_has_required_yaml_frontmatter():
    content = (ROOT / "docs" / "deploy" / "HF_SPACE_README.md").read_text(encoding="utf-8")
    assert re.search(r"sdk:\s*docker", content)
    assert re.search(r"app_port:\s*7860", content)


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
