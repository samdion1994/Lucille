"""Persistent dataset layouts, keyed by their source and copybook inputs."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import stat
import tempfile
from pathlib import Path
from typing import Any

from lucille.core import preprocessors
from lucille.core.build_fingerprint import build_fingerprint
from lucille.workspace.floorplan.scan_data import ScanData

logger = logging.getLogger(__name__)
FORMAT = "dataset-layouts-2"


def _hash_file(digest: Any, path: Path) -> None:
    if not stat.S_ISREG(path.lstat().st_mode):
        raise OSError(f"not a regular file: {path}")
    digest.update(os.fsencode(str(path)))
    digest.update(b"\0")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, "rb") as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise OSError(f"not a regular file: {path}")
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    digest.update(b"\0")


def _has_symlink(path: Path, home: Path) -> bool:
    try:
        relative = path.relative_to(home)
    except ValueError:
        return True
    current = home
    for part in relative.parts:
        current /= part
        if current.is_symlink():
            return True
    return False


def _has_path_symlink(path: Path) -> bool:
    return any(part.is_symlink() for part in (path, *path.parents))


def _root_path(home: Path, name: str) -> Path | None:
    relative = Path(name)
    if relative.is_absolute() or ".." in relative.parts:
        return None
    path = home / relative
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(home) or _has_symlink(path, home):
        return None
    return path


def _walk_error(exc: OSError) -> None:
    raise exc


def _copybook_paths(home: Path, directories: set[str], digest: Any) -> set[Path] | None:
    paths: set[Path] = set()
    for directory in sorted(directories):
        folder = _root_path(home, directory)
        if folder is None or not folder.is_dir():
            return None
        for current, dirs, files in os.walk(
            folder, followlinks=False, onerror=_walk_error
        ):
            dirs.sort()
            files.sort()
            if ".lucille" in dirs:
                return None
            entries = [(b"d", name) for name in dirs] + [(b"f", name) for name in files]
            for kind, name in sorted(entries):
                path = Path(current) / name
                if path.is_symlink():
                    return None
                digest.update(kind + os.fsencode(name) + b"\0")
            digest.update(b"directory\0" + os.fsencode(current) + b"\0")
            paths.update(Path(current) / name for name in files)
    return paths


def _config_paths(folders: set[Path]) -> set[Path]:
    configs: set[Path] = set()
    for folder in folders:
        current = folder
        while True:
            for name in ("lucille.toml", "pyproject.toml"):
                config = current / name
                try:
                    info = config.lstat()
                except FileNotFoundError:
                    continue
                if stat.S_ISLNK(info.st_mode):
                    raise OSError(f"configuration is a symbolic link: {config}")
                if stat.S_ISREG(info.st_mode):
                    configs.add(config)
            parent = current.parent
            if parent == current:
                break
            current = parent
    return configs


def _preprocessor_symlinked(folder: Path) -> bool:
    from lucille.core.config import ConfigError, find_config, read_config

    # modules_for takes a file path; probe a child to use this folder's config.
    probe = folder / "__layout_cache_probe__"
    if any(_has_path_symlink(module) for module in preprocessors.modules_for(probe)):
        return True
    try:
        config = find_config(folder)
        if config is None:
            return False
        table = read_config(config).table("preprocess")
    except ConfigError:
        return False
    dependencies = (table or {}).get("dependencies")
    if not isinstance(dependencies, list):
        return False
    return any(
        _has_path_symlink(Path(os.path.abspath(config.parent / name)))
        for name in dependencies
        if isinstance(name, str) and name
    )


def _cache_file(path: Path, *, create_parent: bool = False) -> Path | None:
    if path.is_symlink() or path.parent.is_symlink():
        return None
    try:
        parent = path.parent.resolve(strict=False)
        if create_parent:
            parent.mkdir(parents=True, exist_ok=True)
        parent = parent.resolve(strict=True)
    except OSError:
        return None
    cache_file = parent / path.name
    if path.is_symlink() or path.parent.is_symlink() or cache_file.is_symlink():
        return None
    return cache_file


def _object_shape(
    value: Any, required: set[str], optional: set[str] | None = None
) -> bool:
    allowed = required | (optional or set())
    return (
        isinstance(value, dict) and required <= value.keys() and value.keys() <= allowed
    )


def _nonnegative_int(value: Any) -> bool:
    return type(value) is int and value >= 0


def _string_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _valid_field(value: Any) -> bool:
    required = {"n", "q", "lv", "off", "len", "cat"}
    optional = {"pic", "use", "sub", "filler"}
    if not _object_shape(value, required, optional):
        return False
    if not all(isinstance(value[name], str) for name in ("n", "q", "cat")):
        return False
    if not all(_nonnegative_int(value[name]) for name in ("lv", "off", "len")):
        return False
    if any(
        name in value and not isinstance(value[name], str) for name in ("pic", "use")
    ):
        return False
    if "sub" in value and not (
        isinstance(value["sub"], list)
        and all(_nonnegative_int(item) for item in value["sub"])
    ):
        return False
    return "filler" not in value or isinstance(value["filler"], bool)


def _valid_view(value: Any) -> bool:
    required = {"name", "redefines", "offset", "length", "fields", "more"}
    return (
        _object_shape(value, required)
        and isinstance(value["name"], str)
        and (value["redefines"] is None or isinstance(value["redefines"], str))
        and _nonnegative_int(value["offset"])
        and _nonnegative_int(value["length"])
        and _nonnegative_int(value["more"])
        and isinstance(value["fields"], list)
        and all(_valid_field(field) for field in value["fields"])
    )


def _valid_record(value: Any) -> bool:
    required = {"name", "length", "views", "redefines", "moreViews", "caveats"}
    if not _object_shape(value, required):
        return False
    views = value["views"]
    return (
        isinstance(value["name"], str)
        and _nonnegative_int(value["length"])
        and isinstance(views, list)
        and bool(views)
        and all(_valid_view(view) for view in views)
        and _nonnegative_int(value["redefines"])
        and value["redefines"] == len(views) - 1
        and _nonnegative_int(value["moreViews"])
        and _string_list(value["caveats"])
    )


def _valid_layout(value: Any, identity: tuple[str, str, str]) -> bool:
    required = {
        "program",
        "fd",
        "dd",
        "dirs",
        "source",
        "records",
        "sample",
        "command",
        "notes",
    }
    if not _object_shape(value, required):
        return False
    if tuple(value[name] for name in ("program", "fd", "dd")) != identity:
        return False
    source = value["source"]
    source_required = {"path", "line", "text", "more"}
    if not _object_shape(source, source_required, {"member"}):
        return False
    if not all(isinstance(source[name], str) for name in ("path", "text")):
        return False
    if "member" in source and not isinstance(source["member"], str):
        return False
    if not _nonnegative_int(source["line"]) or not _nonnegative_int(source["more"]):
        return False
    records = value["records"]
    sample = value["sample"]
    return (
        _string_list(value["dirs"])
        and isinstance(records, list)
        and bool(records)
        and all(_valid_record(record) for record in records)
        and _object_shape(sample, {"record", "csv"})
        and isinstance(sample["record"], str)
        and sample["record"] in {record["name"] for record in records}
        and isinstance(sample["csv"], str)
        and bool(sample["csv"])
        and isinstance(value["command"], str)
        and _string_list(value["notes"])
    )


def _valid_entries(entries: dict[str, Any]) -> bool:
    for key, layout in entries.items():
        try:
            parts = json.loads(key)
        except (TypeError, ValueError):
            return False
        if (
            not isinstance(parts, list)
            or len(parts) != 3
            or not all(isinstance(part, str) for part in parts)
            or json.dumps(parts, separators=(",", ":")) != key
        ):
            return False
        if layout is not None and not _valid_layout(layout, tuple(parts)):
            return False
    return True


def fingerprint(scan: ScanData, root: Path, directories: set[str]) -> str | None:
    """Hash inputs that can affect a layout; decline unsafe or opaque inputs."""
    digest = hashlib.sha256()
    try:
        home = root.resolve(strict=True)
        if not home.is_dir():
            return None
        digest.update(f"{FORMAT}\0{build_fingerprint()}\0{home}".encode())
        paths: set[Path] = set()
        for file in scan.files:
            path = _root_path(home, file.path)
            if path is None or not path.is_file():
                return None
            digest.update(
                json.dumps([file.id, file.path, file.name, file.kind]).encode()
            )
            paths.add(path)
        includes = sorted(
            (link.source_id, link.target_id if link.target_id is not None else -1)
            for link in scan.links
            if link.type == "includes"
        )
        digest.update(json.dumps(includes).encode())
        copybooks = _copybook_paths(home, directories, digest)
        if copybooks is None:
            return None
        paths.update(copybooks)

        folders = {path.parent for path in paths}
        configs = _config_paths(folders)
        for folder in sorted(folders):
            if not preprocessors.cache_safe(folder) or _preprocessor_symlinked(folder):
                return None
            digest.update(os.fsencode(str(folder)))
            digest.update(preprocessors.fingerprint(folder).encode())
        for config in sorted(configs):
            _hash_file(digest, config)
        for path in sorted(paths):
            if _has_symlink(path, home):
                return None
            _hash_file(digest, path)
    except (OSError, ValueError, TypeError) as exc:
        logger.warning("dataset layout cache disabled: %s", exc)
        return None
    return digest.hexdigest()


def load(path: Path, key: str) -> dict[str, Any]:
    cache_file = _cache_file(path)
    if cache_file is None or not cache_file.is_file():
        return {}
    try:
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("key") == key:
            entries = data.get("layouts")
            if isinstance(entries, dict) and _valid_entries(entries):
                return entries
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        logger.warning("dataset layout cache could not be read: %s", exc)
    return {}


def save(path: Path, key: str, layouts: dict[str, Any]) -> None:
    if path.is_symlink() or path.parent.is_symlink():
        logger.warning("dataset layout cache is a symbolic link; not writing it")
        return
    name: str | None = None
    descriptor: int | None = None
    try:
        payload = json.dumps(
            {"key": key, "layouts": layouts}, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        cache_file = _cache_file(path, create_parent=True)
        if cache_file is None:
            logger.warning("dataset layout cache is a symbolic link; not writing it")
            return
        descriptor, name = tempfile.mkstemp(prefix=".layouts-", dir=cache_file.parent)
        with os.fdopen(descriptor, "wb") as target:
            descriptor = None
            target.write(payload)
            target.flush()
            os.fsync(target.fileno())
        os.replace(name, cache_file)
    except (OSError, TypeError, ValueError) as exc:
        logger.warning("dataset layout cache could not be written: %s", exc)
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if name is not None:
            try:
                Path(name).unlink(missing_ok=True)
            except OSError as exc:
                logger.debug("could not remove temporary dataset layout cache: %s", exc)
