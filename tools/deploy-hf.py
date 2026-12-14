"""Publishes the FontLens backend to a Hugging Face Docker Space.

  python tools/deploy-hf.py fonts   # once: upload tools/.cache to a private dataset
  python tools/deploy-hf.py space   # create or update the Space from the files tracked in git

Sign in first with `hf auth login` (a token with write access)."""
from __future__ import annotations

import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path

from huggingface_hub import HfApi

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy" / "huggingface"
SHIP = ("backend/", "data/", "css/", "js/", "extension/", "index.html")


def tracked() -> list[str]:
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [f for f in out.splitlines() if f.startswith(SHIP) and not f.startswith("backend/tests/")]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["fonts", "space"])
    ap.add_argument("--space", default="fontlens")
    ap.add_argument("--fonts", default="fontlens-fonts")
    ap.add_argument("--public-url", default="https://fontlens-two.vercel.app")
    a = ap.parse_args()
    api = HfApi()
    user = api.whoami()["name"]
    fonts_repo, space_repo = f"{user}/{a.fonts}", f"{user}/{a.space}"

    if a.what == "fonts":
        api.create_repo(fonts_repo, repo_type="dataset", private=True, exist_ok=True)
        api.upload_folder(repo_id=fonts_repo, repo_type="dataset", folder_path=ROOT / "tools" / ".cache",
                          allow_patterns=["ttf/*", "extra/**"], commit_message="Font files")
        print(f"fonts: https://huggingface.co/datasets/{fonts_repo} (private)")
        return

    api.create_repo(space_repo, repo_type="space", space_sdk="docker", exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        for f in tracked():
            (stage / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / f, stage / f)
        (stage / "Dockerfile").write_text((DEPLOY / "Dockerfile").read_text(encoding="utf-8")
                                          .replace("__FONTS_REPO__", fonts_repo), encoding="utf-8")
        shutil.copy2(DEPLOY / "README.md", stage / "README.md")
        (stage / ".dockerignore").write_text("README.md\n", encoding="utf-8")
        api.upload_folder(repo_id=space_repo, repo_type="space", folder_path=stage,
                          delete_patterns=["backend/**", "data/**", "css/**", "js/**", "extension/**"],
                          commit_message="Deploy FontLens backend")
    api.add_space_variable(space_repo, "FL_PUBLIC_URL", a.public_url)
    host = f"{user}-{a.space}".lower().replace("_", "-")
    print(f"space: https://huggingface.co/spaces/{space_repo}\napi:   https://{host}.hf.space")


if __name__ == "__main__":
    main()
