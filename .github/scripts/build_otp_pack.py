#!/usr/bin/env python3
"""Build a Minecraft resource pack from the canonical folder tree (stdlib only).

GitHub Actions runs this on editor/draft. It never writes to main directly.
"""
import datetime
import hashlib
import io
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


def base_version():
    try:
        main_manifest = json.loads(git("show", "origin/main:version.json"))
    except (subprocess.CalledProcessError, json.JSONDecodeError) as error:
        raise ValueError("В main отсутствует корректный version.json") from error
    version = str(main_manifest.get("version", ""))
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", version)
    if not match:
        raise ValueError(f"Некорректная версия в main: {version}")
    return main_manifest, f"{match.group(1)}.{match.group(2)}.{int(match.group(3)) + 1}"


def build():
    pack_meta = ROOT / "pack.mcmeta"
    if not pack_meta.is_file() or not (ROOT / "assets").is_dir():
        raise ValueError("Нужны pack.mcmeta и папка assets/ в корне editor/draft")
    mcmeta = load_json(pack_meta)
    if not isinstance(mcmeta, dict) or not isinstance(mcmeta.get("pack"), dict):
        raise ValueError("pack.mcmeta должен содержать объект pack")
    files = source_paths()
    if not any(path.relative_to(ROOT).as_posix().startswith("assets/") for path in files):
        raise ValueError("В assets/ нет файлов для сборки")
    main_manifest, version = base_version()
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
    try:
        build()
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
