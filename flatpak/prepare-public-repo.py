"""Copy a signed build into a fresh directory for HTTPS hosting."""

import argparse
import configparser
from pathlib import Path
import shutil
from urllib.parse import urlsplit


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("build", type=Path, help="Output of build-local.sh")
    parser.add_argument("destination", type=Path, help="New directory for public files")
    parser.add_argument("repo_url", help="HTTPS URL ending in /flatpak-repo/")
    args = parser.parse_args()
    url = urlsplit(args.repo_url)
    if url.scheme != "https" or not url.netloc or not url.path.endswith("/flatpak-repo/"):
        parser.error("repo_url must be an HTTPS URL ending in /flatpak-repo/")
    if args.destination.exists():
        parser.error("destination must not already exist")
    config = configparser.ConfigParser(interpolation=None)
    config.read(args.build / "files-and-shares.flatpakrepo")
    key = config["Flatpak Repo"]["GPGKey"]
    args.destination.mkdir(parents=True)
    shutil.copytree(
        args.build / "repo", args.destination / "flatpak-repo",
        ignore=shutil.ignore_patterns(".lock", "tmp", "state", "extensions"),
    )
    (args.destination / "files-and-shares.flatpakrepo").write_text(
        "[Flatpak Repo]\nTitle=Files & Shares\n"
        f"Url={args.repo_url}\nGPGKey={key}\n"
    )


if __name__ == "__main__":
    main()
