#!/usr/bin/env python3
"""Build a Minecraft resource pack from the canonical folder tree (stdlib only).

GitHub Actions checks drafts and produces versioned artifacts; its workflow safely fast-forwards main after a successful build.
"""
import argparse
import datetime
import hashlib
import io
import os
import json
import pathlib
import re
import subprocess
import sys
import zipfile

ROOT = pathlib.Path.cwd()
ZIP_NAME = "Over_The_Pages.zip"
FIXED_DATE = (2020, 1, 1, 0, 0, 0)
SKIP_ROOT = {ZIP_NAME, "version.json", "README.md", "LICENSE", "LICENSE.md", ".gitignore", ".gitattributes"}
SKIP_DIRS = {".git", ".github", ".otp-editor", "node_modules"}


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True, stderr=subprocess.PIPE).strip()


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def source_paths():
    files = []
    for path in ROOT.rglob("*"):
        rel = path.relative_to(ROOT)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if path.is_symlink():
            raise ValueError(f"Символическая ссылка запрещена: {rel.as_posix()}")
        if not path.is_file() or rel.as_posix() in SKIP_ROOT:
            continue
        if any(part.startswith(".") for part in rel.parts):
            continue
        files.append(path)
    return sorted(files, key=lambda p: p.relative_to(ROOT).as_posix())


def validate_sources():
    if not (ROOT / "pack.mcmeta").is_file() or not (ROOT / "assets").is_dir():
        raise ValueError("Нужны pack.mcmeta и папка assets/ в корне editor/draft")
    files = source_paths()
    if not any(path.relative_to(ROOT).as_posix().startswith("assets/") for path in files):
        raise ValueError("В assets/ нет файлов для сборки")
    names = set()
    for path in files:
        relative = path.relative_to(ROOT).as_posix()
        folded = relative.casefold()
        if folded in names:
            raise ValueError(f"Конфликт имён файлов без учёта регистра: {relative}")
        names.add(folded)
        if path.name == "pack.mcmeta" or path.suffix.lower() == ".json" or path.name.endswith(".mcmeta"):
            try:
                content = load_json(path)
            except (UnicodeError, json.JSONDecodeError) as error:
                raise ValueError(f"Некорректный JSON: {relative}: {error}") from error
            if relative == "pack.mcmeta" and (not isinstance(content, dict) or not isinstance(content.get("pack"), dict)):
                raise ValueError("pack.mcmeta должен содержать объект pack")
    if (ROOT / "pack.png").is_file():
        with (ROOT / "pack.png").open("rb") as icon:
            if icon.read(8) != b"\x89PNG\r\n\x1a\n":
                raise ValueError("pack.png не является PNG")
    return files


def version_tuple(version):
    if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError(f"Версия должна иметь формат X.Y.Z: {version}")
    return tuple(map(int, version.split(".")))


def base_version(require_new=True):
    try:
        main_manifest = json.loads(git("show", "origin/main:version.json"))
    except (subprocess.CalledProcessError, json.JSONDecodeError) as error:
        raise ValueError("В main отсутствует корректный version.json") from error
    draft_manifest = load_json(ROOT / "version.json")
    current = main_manifest.get("version")
    target = draft_manifest.get("version")
    if require_new and version_tuple(target) <= version_tuple(current):
        raise ValueError(f"Повышение версии обязательно вручную: draft={target}, main={current}")
    if version_tuple(target) < version_tuple(current):
        raise ValueError(f"Повышение версии обязательно вручную: draft={target}, main={current}")
    # The GitHub Actions release job authorizes --build only after a version-bump
    # commit, even if other collaborators edit draft after that triggering commit.
    return main_manifest, target


def build(preview=False):
    files = validate_sources()
    main_manifest, version = base_version(require_new=not preview)
    draft_manifest = load_json(ROOT / "version.json") if (ROOT / "version.json").exists() else main_manifest
    if not isinstance(draft_manifest, dict):
        raise ValueError("version.json должен быть JSON-объектом")
    fields = {**main_manifest, **draft_manifest}
    pack_url = f"https://raw.githubusercontent.com/OTPproject/resourcepack/main/{ZIP_NAME}"
    manifest = {
        "version": version,
        "display_name": fields.get("display_name", "§6OTP"),
        "description": fields.get("description", "§8v2.0.0"),
        "file_name": "Over_The_Pages",
        "pack_url": pack_url,
        "sha256": "",
        "changed_paths": []  # Empty means a full update; never publish an incomplete delta list.
    }
    # The internal version.json cannot contain its own ZIP SHA-256 without a hash cycle.
    internal_manifest = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
        for path in files:
            relative = path.relative_to(ROOT).as_posix()
            info = zipfile.ZipInfo(relative, FIXED_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o100644 << 16)
            archive.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
        info = zipfile.ZipInfo("version.json", FIXED_DATE)
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = (0o100644 << 16)
        archive.writestr(info, internal_manifest, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
    binary = buf.getvalue()
    if len(binary) > 90 * 1024 * 1024:
        raise ValueError("ZIP больше 90 МиБ: предел безопасной публикации через GitHub")
    zip_path = ROOT / ZIP_NAME
    zip_path.write_bytes(binary)
    sha = hashlib.sha256(binary).hexdigest()
    manifest["sha256"] = sha
    manifest_path = ROOT / "version.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if preview:
        run = os.environ.get("GITHUB_RUN_NUMBER", "")
        if not re.fullmatch(r"[1-9][0-9]{0,8}", run):
            raise ValueError("Для DEV-сборки нужен монотонный GITHUB_RUN_NUMBER")
        preview_manifest = {**manifest, "version": f"9999.0.{run}",
            "release_version": version, "source_sha": git("rev-parse", "HEAD"),
            "channel": "dev", "pack_url": "https://raw.githubusercontent.com/OTPproject/resourcepack/dev-preview/Over_The_Pages.zip"}
        (ROOT / "dev-preview-version.json").write_text(json.dumps(preview_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    build_info = {
        "source_sha": git("rev-parse", "HEAD"),
        "version": version,
        "zip_sha256": sha,
        "zip_blob_sha": git("hash-object", ZIP_NAME),
        "manifest_blob_sha": git("hash-object", "version.json"),
        "file_count": len(files) + 1,
        "zip_size": len(binary),
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat()
    }
    status_dir = ROOT / ".otp-editor"
    status_dir.mkdir(exist_ok=True)
    (status_dir / "build.json").write_text(json.dumps(build_info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"OTP pack: {version}, {len(files) + 1} files, ZIP {len(binary)} bytes, SHA-256 {sha}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Check draft resources or build an explicitly requested release")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true", help="Validate sources without creating ZIP or changing version")
    group.add_argument("--build", action="store_true", help="Build a release with a version higher than main")
    group.add_argument("--preview", action="store_true", help="Build a DEV candidate without publishing RELEASE")
    options = parser.parse_args()
    try:
        if options.check:
            files = validate_sources()
            print(f"Validated {len(files)} source files; ZIP and version.json untouched")
        else:
            build(preview=options.preview)
    except (ValueError, UnicodeError, OSError, json.JSONDecodeError, subprocess.CalledProcessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
