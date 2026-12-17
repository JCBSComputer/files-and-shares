"""Create a COSMIC Store import file for this checkout's signed repository."""

import base64
from pathlib import Path


def main():
    project = Path(__file__).resolve().parents[1]
    repo = project / "flatpak-repo"
    key = Path(__file__).with_name("files-and-shares.gpg")
    if not (repo / "summary").is_file():
        raise SystemExit("The bundled Flatpak repository is missing.")
    output = project / "dist/files-and-shares.flatpakrepo"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        "[Flatpak Repo]\nTitle=Files & Shares\n"
        f"Url={repo.as_uri()}/\n"
        f"GPGKey={base64.b64encode(key.read_bytes()).decode()}\n",
        encoding="utf-8",
    )
    print(output)


if __name__ == "__main__":
    main()
