"""Build offline using a trusted Linux 3.12 backend and portable local packages."""

import argparse
import base64
import hashlib
import subprocess
import tempfile
from importlib.metadata import distribution
from pathlib import Path


def stage(name, root):
    dist = distribution(name)
    if "none-any" not in (dist.read_text("WHEEL") or ""):
        raise ValueError(f"Not a portable distribution: {name}")
    for file in dist.files or ():
        if not file.hash or file.suffix == ".pyc":
            continue
        target = (root / file).resolve()
        if not target.is_relative_to(root):
            raise ValueError("External distribution file")
        payload = file.read_binary()
        digest = hashlib.new(file.hash.mode, payload).digest()
        if base64.urlsafe_b64encode(digest).decode().rstrip("=") != file.hash.value:
            raise ValueError(f"RECORD mismatch: {file}")
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_bytes(payload)
    for file in dist.files or ():
        if file.name == "RECORD" and (root / file).resolve().is_relative_to(root):
            (root / file).write_bytes(file.read_binary())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", default="deepsearch-agents-backend:local")
    parser.add_argument("--tag", default="deepsearch-local-audit:dev")
    args = parser.parse_args()
    subprocess.run(
        ["docker", "image", "inspect", args.seed], stdout=subprocess.DEVNULL, check=True
    )
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        for name in ("loguru", "rank-bm25", "jieba"):
            stage(name, root)
        source = Path("Dockerfile").read_text(encoding="utf8")
        marker = "COPY pyproject.toml uv.lock ./"
        if marker not in source:
            raise ValueError("Dockerfile dependency stage changed")
        source = source.replace(
            marker,
            marker
            + """
RUN uv venv --offline /app/.venv
COPY --from=seed /app/.venv/lib/python3.12/site-packages/ \\
    /app/.venv/lib/python3.12/site-packages/
COPY --from=seed /app/.venv/bin/uvicorn /app/.venv/bin/uvicorn
RUN uv pip uninstall --offline loguru
COPY --from=portable / /app/.venv/lib/python3.12/site-packages/
ENV UV_OFFLINE=1
""",
        ).replace(
            "uv sync --frozen --no-install-project --no-dev",
            "uv sync --offline --frozen --no-install-project --no-dev && uv pip check",
        )
        source = source.replace("COPY --from=seed ", f"COPY --from={args.seed} ")
        subprocess.run(
            [
                "docker",
                "build",
                "--network=none",
                "--build-context",
                f"portable={root}",
                "-f",
                "-",
                "-t",
                args.tag,
                ".",
            ],
            input=source.encode(),
            check=True,
        )


if __name__ == "__main__":
    main()
