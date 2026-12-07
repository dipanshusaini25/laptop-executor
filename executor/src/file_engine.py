from __future__ import annotations
from platform_support import data_dir, IS_WINDOWS, IS_MAC

import fnmatch
import json
import os
import shutil
import time
import uuid

from pathlib import Path
from typing import Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field


router = APIRouter(
    prefix="/files",
    tags=["files"],
)


# ============================================================
# RUNTIME PATHS
# ============================================================

LOCAL_APP_DATA = Path(
    os.getenv(
        "LOCALAPPDATA",
        str(
            Path.home()
            / "AppData"
            / "Local"
        ),
    )
)

RUNTIME_ROOT = data_dir()

TRASH_ROOT = (
    RUNTIME_ROOT
    / "trash"
)

TRASH_ITEMS = (
    TRASH_ROOT
    / "items"
)

TRASH_MANIFESTS = (
    TRASH_ROOT
    / "manifests"
)

TRASH_ITEMS.mkdir(
    parents=True,
    exist_ok=True,
)

TRASH_MANIFESTS.mkdir(
    parents=True,
    exist_ok=True,
)


HEAVY_DIRECTORY_NAMES = {
    ".git",
    ".svn",
    ".hg",
    "node_modules",
    "venv",
    ".venv",
    "__pycache__",
    ".idea",
    ".gradle",
    ".m2",
    "AppData",
    "Windows",
    "Program Files",
    "Program Files (x86)",
    "ProgramData",
    "$Recycle.Bin",
    "System Volume Information",
}


IN_PROGRESS_DOWNLOAD_SUFFIXES = {
    ".crdownload",
    ".part",
    ".partial",
    ".download",
    ".tmp",
}


# ============================================================
# MODELS
# ============================================================

class FileInfoRequest(BaseModel):
    path: str


class SearchRequest(BaseModel):

    root: str

    query: str = Field(
        min_length=1,
        max_length=200,
    )

    kind: str = "any"

    extensions: list[str] = []

    max_depth: int = Field(
        default=4,
        ge=0,
        le=12,
    )

    max_results: int = Field(
        default=100,
        ge=1,
        le=500,
    )

    include_hidden: bool = False

    include_heavy: bool = False


class DirectoryRequest(BaseModel):
    path: str


class CopyMoveRequest(BaseModel):
    source: str
    destination: str


class RenameRequest(BaseModel):
    path: str
    new_name: str


class TrashRequest(BaseModel):
    path: str


class TrashListRequest(BaseModel):

    limit: int = Field(
        default=30,
        ge=1,
        le=200,
    )

    include_restored: bool = False


class RestoreRequest(BaseModel):

    trash_id: str

    destination: Optional[str] = None


class RecentDownloadsRequest(BaseModel):

    limit: int = Field(
        default=30,
        ge=1,
        le=100,
    )


# ============================================================
# HELPERS
# ============================================================

def _path(
    value: str
) -> Path:

    expanded = os.path.expandvars(
        value.strip()
    )

    if not expanded:
        raise ValueError(
            "Path cannot be empty."
        )

    return (
        Path(expanded)
        .expanduser()
        .resolve(
            strict=False
        )
    )


def _norm(
    path: Path
) -> str:

    return os.path.normcase(
        str(
            path.resolve(
                strict=False
            )
        )
    )


def _is_within(
    path: Path,
    parent: Path,
) -> bool:

    path_value = _norm(
        path
    )

    parent_value = _norm(
        parent
    )


    try:

        common = os.path.commonpath(
            [
                path_value,
                parent_value,
            ]
        )

    except ValueError:

        return False


    return (
        common
        ==
        parent_value
    )


def _is_volume_root(
    path: Path
) -> bool:

    resolved = path.resolve(
        strict=False
    )

    return (
        resolved.parent
        ==
        resolved
    )


def _is_hidden(
    path: Path
) -> bool:

    if path.name.startswith(
        "."
    ):

        return True


    try:

        attributes = getattr(
            path.stat(),
            "st_file_attributes",
            0,
        )

        return bool(
            attributes
            & 0x2
        )

    except Exception:

        return False


def _is_reparse_point(
    path: Path
) -> bool:

    try:

        attributes = getattr(
            path.stat(),
            "st_file_attributes",
            0,
        )

        return bool(
            attributes
            & 0x400
        )

    except Exception:

        return False


def _protected_exact_paths() -> set[str]:

    paths = {
        Path.home(),
        RUNTIME_ROOT,
        TRASH_ROOT,
    }

    if IS_WINDOWS:
        paths.update({Path(r"C:\ai-executor"), LOCAL_APP_DATA / "Programs" / "LaptopExecutor"})
    elif IS_MAC:
        paths.update({Path('/System'), Path('/Library'), Path('/Applications'),
                      Path.home()/'Library', Path.home()/'Applications'/'Laptop Executor.app'})


    for env_name in (
        "SystemRoot",
        "ProgramFiles",
        "ProgramFiles(x86)",
        "ProgramData",
    ):

        value = os.getenv(
            env_name
        )

        if value:
            paths.add(
                Path(value)
            )


    return {
        _norm(
            item
        )

        for item in paths
    }


def _guard_destructive_source(
    path: Path
):

    if _is_volume_root(
        path
    ):

        raise ValueError(
            "Operation blocked on a volume root."
        )


    if (
        _norm(path)
        in
        _protected_exact_paths()
    ):

        raise ValueError(
            "Operation blocked on a protected root."
        )


    if _is_within(
        path,
        TRASH_ROOT,
    ):

        raise ValueError(
            "Direct modification of Laptop Executor "
            "trash storage is blocked."
        )


def _guard_large_tree_root(
    path: Path
):

    if not path.is_dir():
        return


    if _is_volume_root(
        path
    ):

        raise ValueError(
            "Whole-volume directory operation blocked."
        )


    if (
        _norm(path)
        in
        _protected_exact_paths()
    ):

        raise ValueError(
            "Protected root directory operation blocked."
        )


def _metadata(
    path: Path
) -> dict:

    stat_result = path.stat()

    item_type = (
        "directory"
        if path.is_dir()
        else "file"
    )


    return {
        "name":
            path.name,

        "path":
            str(path),

        "type":
            item_type,

        "size":
            (
                stat_result.st_size
                if item_type == "file"
                else None
            ),

        "modified_at":
            stat_result.st_mtime,

        "created_at":
            stat_result.st_ctime,

        "hidden":
            _is_hidden(
                path
            ),

        "reparse_point":
            _is_reparse_point(
                path
            ),
    }


def _error(
    code: str,
    message: str,
    **extra,
) -> dict:

    result = {
        "ok": False,
        "code": code,
        "error": message,
    }

    result.update(
        extra
    )

    return result


def _atomic_json_write(
    path: Path,
    value: dict,
):

    temp = path.with_suffix(
        ".tmp"
    )

    temp.write_text(
        json.dumps(
            value,
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    temp.replace(
        path
    )


def _manifest_path(
    trash_id: str
) -> Path:

    if (
        not trash_id
        or
        len(trash_id) > 100
        or
        any(
            c not in
            "abcdefghijklmnopqrstuvwxyz"
            "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
            "0123456789-_"
            for c in trash_id
        )
    ):

        raise ValueError(
            "Invalid trash ID."
        )


    return (
        TRASH_MANIFESTS
        / f"{trash_id}.json"
    )


# ============================================================
# INFO
# ============================================================

@router.post("/info")
def file_info(
    req: FileInfoRequest
):

    try:

        path = _path(
            req.path
        )


        if not path.exists():

            return _error(
                "PATH_NOT_FOUND",
                "Path does not exist.",
                path=str(path),
            )


        return {
            "ok": True,
            **_metadata(
                path
            ),
        }


    except Exception as exc:

        return _error(
            "FILE_INFO_FAILED",
            str(exc),
        )


# ============================================================
# SEARCH
# ============================================================

@router.post("/search")
def search_files(
    req: SearchRequest
):

    try:

        root = _path(
            req.root
        )


        if not root.exists():

            return _error(
                "ROOT_NOT_FOUND",
                "Search root does not exist.",
                root=str(root),
            )


        if not root.is_dir():

            return _error(
                "ROOT_NOT_DIRECTORY",
                "Search root must be a directory.",
                root=str(root),
            )


        if _is_volume_root(
            root
        ):

            return _error(
                "SEARCH_SCOPE_TOO_BROAD",
                (
                    "Whole-volume search is blocked. "
                    "Choose a narrower folder."
                ),
                root=str(root),
            )


        query = req.query.strip()

        if not query:

            return _error(
                "EMPTY_QUERY",
                "Search query cannot be empty.",
            )


        kind = (
            req.kind
            .strip()
            .lower()
        )


        if kind not in {
            "any",
            "file",
            "directory",
        }:

            return _error(
                "INVALID_KIND",
                (
                    "kind must be any, "
                    "file, or directory."
                ),
            )


        extensions = set()


        for extension in req.extensions:

            extension = (
                extension
                .strip()
                .lower()
            )

            if not extension:
                continue

            if not extension.startswith(
                "."
            ):

                extension = (
                    "."
                    + extension
                )

            extensions.add(
                extension
            )


        query_lower = (
            query.lower()
        )

        wildcard = (
            "*"
            in query_lower
            or
            "?"
            in query_lower
        )


        results = []

        scanned = 0

        skipped = 0

        stack = [
            (
                root,
                0,
            )
        ]


        while stack:

            current, depth = (
                stack.pop()
            )


            try:

                entries = list(
                    os.scandir(
                        current
                    )
                )

            except (
                PermissionError,
                OSError,
            ):

                skipped += 1

                continue


            for entry in entries:

                scanned += 1


                try:

                    path = Path(
                        entry.path
                    )

                    name = entry.name

                    hidden = _is_hidden(
                        path
                    )


                    if (
                        hidden
                        and
                        not req.include_hidden
                    ):

                        continue


                    is_dir = entry.is_dir(
                        follow_symlinks=False
                    )

                    item_kind = (
                        "directory"
                        if is_dir
                        else "file"
                    )


                    name_lower = (
                        name.lower()
                    )


                    if wildcard:

                        matches = fnmatch.fnmatch(
                            name_lower,
                            query_lower,
                        )

                    else:

                        matches = (
                            query_lower
                            in
                            name_lower
                        )


                    extension_ok = True


                    if (
                        extensions
                        and
                        not is_dir
                    ):

                        extension_ok = (
                            path.suffix.lower()
                            in extensions
                        )


                    kind_ok = (
                        kind == "any"
                        or
                        kind == item_kind
                    )


                    if (
                        matches
                        and
                        kind_ok
                        and
                        extension_ok
                    ):

                        try:

                            results.append(
                                _metadata(
                                    path
                                )
                            )

                        except OSError:

                            skipped += 1


                        if (
                            len(results)
                            >= req.max_results
                        ):

                            return {
                                "ok": True,
                                "root": str(root),
                                "query": query,
                                "results": results,
                                "result_count":
                                    len(results),
                                "scanned_entries":
                                    scanned,
                                "skipped_entries":
                                    skipped,
                                "truncated":
                                    True,
                                "max_depth":
                                    req.max_depth,
                            }


                    if (
                        is_dir
                        and
                        depth
                        <
                        req.max_depth
                    ):

                        if _is_reparse_point(
                            path
                        ):

                            continue


                        if (
                            not req.include_heavy
                            and
                            name
                            in
                            HEAVY_DIRECTORY_NAMES
                        ):

                            continue


                        stack.append(
                            (
                                path,
                                depth + 1,
                            )
                        )


                except (
                    PermissionError,
                    OSError,
                ):

                    skipped += 1


        results.sort(

            key=lambda item: (

                0
                if (
                    item[
                        "name"
                    ].lower()
                    ==
                    query_lower
                )
                else 1,

                -float(
                    item.get(
                        "modified_at",
                        0
                    )
                ),
            )
        )


        return {
            "ok": True,
            "root": str(root),
            "query": query,
            "results": results,
            "result_count":
                len(results),
            "scanned_entries":
                scanned,
            "skipped_entries":
                skipped,
            "truncated":
                False,
            "max_depth":
                req.max_depth,
        }


    except Exception as exc:

        return _error(
            "SEARCH_FAILED",
            str(exc),
        )


# ============================================================
# CREATE DIRECTORY
# ============================================================

@router.post("/mkdir")
def create_directory(
    req: DirectoryRequest
):

    try:

        path = _path(
            req.path
        )


        if path.exists():

            if path.is_dir():

                return {
                    "ok": True,
                    "path": str(path),
                    "already_exists":
                        True,
                }


            return _error(
                "PATH_ALREADY_EXISTS",
                (
                    "A file already exists "
                    "at the requested path."
                ),
                path=str(path),
            )


        path.mkdir(
            parents=True,
            exist_ok=False,
        )


        return {
            "ok": True,
            "created": True,
            **_metadata(
                path
            ),
        }


    except Exception as exc:

        return _error(
            "CREATE_DIRECTORY_FAILED",
            str(exc),
        )


# ============================================================
# COPY
# ============================================================

@router.post("/copy")
def copy_path(
    req: CopyMoveRequest
):

    try:

        source = _path(
            req.source
        )

        destination = _path(
            req.destination
        )


        if not source.exists():

            return _error(
                "SOURCE_NOT_FOUND",
                "Source does not exist.",
                source=str(source),
            )


        if destination.exists():

            return _error(
                "DESTINATION_EXISTS",
                (
                    "Destination already exists. "
                    "Automatic overwrite is disabled."
                ),
                destination=str(destination),
            )


        _guard_large_tree_root(
            source
        )


        if (
            source.is_dir()
            and
            _is_within(
                destination,
                source,
            )
        ):

            return _error(
                "DESTINATION_INSIDE_SOURCE",
                (
                    "Cannot copy a directory "
                    "inside itself."
                ),
            )


        destination.parent.mkdir(
            parents=True,
            exist_ok=True,
        )


        if source.is_dir():

            shutil.copytree(
                source,
                destination,
                symlinks=True,
            )

        else:

            shutil.copy2(
                source,
                destination,
            )


        return {
            "ok": True,
            "source": str(source),
            "destination":
                str(destination),
            "copied": True,
            "result":
                _metadata(
                    destination
                ),
        }


    except Exception as exc:

        return _error(
            "COPY_FAILED",
            str(exc),
        )


# ============================================================
# MOVE
# ============================================================

@router.post("/move")
def move_path(
    req: CopyMoveRequest
):

    try:

        source = _path(
            req.source
        )

        destination = _path(
            req.destination
        )


        if not source.exists():

            return _error(
                "SOURCE_NOT_FOUND",
                "Source does not exist.",
                source=str(source),
            )


        _guard_destructive_source(
            source
        )

        _guard_large_tree_root(
            source
        )


        if destination.exists():

            return _error(
                "DESTINATION_EXISTS",
                (
                    "Destination already exists. "
                    "Automatic overwrite is disabled."
                ),
                destination=str(destination),
            )


        if (
            source.is_dir()
            and
            _is_within(
                destination,
                source,
            )
        ):

            return _error(
                "DESTINATION_INSIDE_SOURCE",
                (
                    "Cannot move a directory "
                    "inside itself."
                ),
            )


        destination.parent.mkdir(
            parents=True,
            exist_ok=True,
        )


        shutil.move(
            str(source),
            str(destination),
        )


        return {
            "ok": True,
            "source": str(source),
            "destination":
                str(destination),
            "moved": True,
            "result":
                _metadata(
                    destination
                ),
        }


    except Exception as exc:

        return _error(
            "MOVE_FAILED",
            str(exc),
        )


# ============================================================
# RENAME
# ============================================================

@router.post("/rename")
def rename_path(
    req: RenameRequest
):

    try:

        source = _path(
            req.path
        )


        if not source.exists():

            return _error(
                "PATH_NOT_FOUND",
                "Path does not exist.",
                path=str(source),
            )


        _guard_destructive_source(
            source
        )


        new_name = (
            req.new_name
            .strip()
        )


        if (
            not new_name
            or
            new_name in {
                ".",
                "..",
            }
            or
            "/"
            in new_name
            or
            "\\"
            in new_name
        ):

            return _error(
                "INVALID_NAME",
                (
                    "new_name must be a single "
                    "file or folder name."
                ),
            )


        destination = (
            source.parent
            / new_name
        ).resolve(
            strict=False
        )


        if destination.exists():

            return _error(
                "DESTINATION_EXISTS",
                (
                    "An item with the requested "
                    "new name already exists."
                ),
                destination=str(destination),
            )


        source.rename(
            destination
        )


        return {
            "ok": True,
            "old_path":
                str(source),
            "new_path":
                str(destination),
            "renamed": True,
            "result":
                _metadata(
                    destination
                ),
        }


    except Exception as exc:

        return _error(
            "RENAME_FAILED",
            str(exc),
        )


# ============================================================
# SAFE TRASH
# ============================================================

@router.post("/trash")
def trash_path(
    req: TrashRequest
):

    try:

        source = _path(
            req.path
        )


        if not source.exists():

            return _error(
                "PATH_NOT_FOUND",
                "Path does not exist.",
                path=str(source),
            )


        _guard_destructive_source(
            source
        )


        trash_id = (
            time.strftime(
                "%Y%m%d-%H%M%S"
            )
            +
            "-"
            +
            uuid.uuid4().hex[:10]
        )


        item_dir = (
            TRASH_ITEMS
            / trash_id
        )

        item_dir.mkdir(
            parents=True,
            exist_ok=False,
        )


        stored_path = (
            item_dir
            / source.name
        )


        manifest = {
            "trash_id":
                trash_id,

            "state":
                "PENDING",

            "original_path":
                str(source),

            "stored_path":
                str(stored_path),

            "trashed_at":
                time.time(),

            "type":
                (
                    "directory"
                    if source.is_dir()
                    else "file"
                ),
        }


        manifest_path = (
            _manifest_path(
                trash_id
            )
        )


        _atomic_json_write(
            manifest_path,
            manifest,
        )


        try:

            shutil.move(
                str(source),
                str(stored_path),
            )

        except Exception:

            try:

                manifest_path.unlink(
                    missing_ok=True
                )

                shutil.rmtree(
                    item_dir,
                    ignore_errors=True,
                )

            finally:

                raise


        manifest[
            "state"
        ] = "TRASHED"


        _atomic_json_write(
            manifest_path,
            manifest,
        )


        return {
            "ok": True,
            "trashed": True,
            "trash_id":
                trash_id,
            "original_path":
                str(source),
            "stored_path":
                str(stored_path),
            "recoverable":
                True,
        }


    except Exception as exc:

        return _error(
            "TRASH_FAILED",
            str(exc),
        )


# ============================================================
# LIST TRASH
# ============================================================

@router.post("/trash/list")
def list_trash(
    req: TrashListRequest
):

    try:

        items = []


        for manifest_path in (
            TRASH_MANIFESTS
            .glob(
                "*.json"
            )
        ):

            try:

                value = json.loads(
                    manifest_path.read_text(
                        encoding="utf-8"
                    )
                )


                if not isinstance(
                    value,
                    dict
                ):

                    continue


                if (
                    not
                    req.include_restored
                    and
                    value.get(
                        "state"
                    )
                    !=
                    "TRASHED"
                ):

                    continue


                stored = Path(
                    value.get(
                        "stored_path",
                        ""
                    )
                )


                value[
                    "stored_exists"
                ] = stored.exists()


                items.append(
                    value
                )


            except Exception:

                continue


        items.sort(

            key=lambda item:
                float(
                    item.get(
                        "trashed_at",
                        0
                    )
                ),

            reverse=True,
        )


        items = items[
            :req.limit
        ]


        return {
            "ok": True,
            "items": items,
            "count":
                len(items),
        }


    except Exception as exc:

        return _error(
            "LIST_TRASH_FAILED",
            str(exc),
        )


# ============================================================
# RESTORE
# ============================================================

@router.post("/trash/restore")
def restore_trash(
    req: RestoreRequest
):

    try:

        manifest_path = (
            _manifest_path(
                req.trash_id
            )
        )


        if not manifest_path.exists():

            return _error(
                "TRASH_ID_NOT_FOUND",
                "Trash item does not exist.",
            )


        manifest = json.loads(
            manifest_path.read_text(
                encoding="utf-8"
            )
        )


        if (
            manifest.get(
                "state"
            )
            !=
            "TRASHED"
        ):

            return _error(
                "TRASH_ITEM_NOT_RESTORABLE",
                (
                    "Trash item is not in "
                    "TRASHED state."
                ),
            )


        stored_path = _path(
            manifest[
                "stored_path"
            ]
        )


        if not stored_path.exists():

            return _error(
                "TRASH_DATA_MISSING",
                (
                    "Stored trash data "
                    "is missing."
                ),
            )


        destination = _path(

            req.destination

            or

            manifest[
                "original_path"
            ]
        )


        if destination.exists():

            return _error(
                "RESTORE_DESTINATION_EXISTS",
                (
                    "Restore destination already "
                    "exists. Automatic overwrite "
                    "is disabled."
                ),
                destination=
                    str(destination),
            )


        destination.parent.mkdir(
            parents=True,
            exist_ok=True,
        )


        shutil.move(
            str(stored_path),
            str(destination),
        )


        manifest[
            "state"
        ] = "RESTORED"

        manifest[
            "restored_at"
        ] = time.time()

        manifest[
            "restored_path"
        ] = str(
            destination
        )


        _atomic_json_write(
            manifest_path,
            manifest,
        )


        try:

            stored_path.parent.rmdir()

        except OSError:

            pass


        return {
            "ok": True,
            "restored": True,
            "trash_id":
                req.trash_id,
            "path":
                str(destination),
            "result":
                _metadata(
                    destination
                ),
        }


    except Exception as exc:

        return _error(
            "RESTORE_FAILED",
            str(exc),
        )


# ============================================================
# RECENT DOWNLOADS
# ============================================================

@router.post("/downloads/recent")
def recent_downloads(
    req: RecentDownloadsRequest
):

    try:

        user_profile = Path(
            os.getenv(
                "USERPROFILE",
                str(
                    Path.home()
                ),
            )
        )


        downloads = (
            user_profile
            / "Downloads"
        )


        if not downloads.exists():

            return _error(
                "DOWNLOADS_NOT_FOUND",
                (
                    "Downloads folder "
                    "was not found."
                ),
                path=str(downloads),
            )


        items = []


        for item in (
            downloads.iterdir()
        ):

            try:

                if not item.is_file():
                    continue


                metadata = (
                    _metadata(
                        item
                    )
                )


                suffix = (
                    item.suffix
                    .lower()
                )


                metadata[
                    "download_state"
                ] = (

                    "in_progress"

                    if suffix
                    in
                    IN_PROGRESS_DOWNLOAD_SUFFIXES

                    else

                    "complete"
                )


                items.append(
                    metadata
                )


            except OSError:

                continue


        items.sort(

            key=lambda item:
                float(
                    item.get(
                        "modified_at",
                        0
                    )
                ),

            reverse=True,
        )


        items = items[
            :req.limit
        ]


        return {
            "ok": True,
            "downloads_folder":
                str(downloads),
            "items":
                items,
            "count":
                len(items),
        }


    except Exception as exc:

        return _error(
            "RECENT_DOWNLOADS_FAILED",
            str(exc),
        )
