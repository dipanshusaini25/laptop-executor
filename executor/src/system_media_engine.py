from __future__ import annotations

import os
import platform
import subprocess
import time

from pathlib import Path
from typing import Optional

import psutil

from fastapi import APIRouter
from pydantic import BaseModel, Field

# Load document/image readers only when the corresponding tool is called.


router = APIRouter(
    prefix="/system-media",
    tags=["system-media"],
)


# ============================================================
# MODELS
# ============================================================

class ProcessListRequest(BaseModel):

    query: Optional[str] = None

    max_results: int = Field(
        default=100,
        ge=1,
        le=500,
    )


class PIDRequest(BaseModel):

    pid: int = Field(
        ge=1,
    )


class ProcessLaunchRequest(BaseModel):

    executable: str

    args: list[str] = []

    cwd: Optional[str] = None


class ProcessTerminateRequest(BaseModel):

    pid: int = Field(
        ge=1,
    )

    expected_name: Optional[str] = None

    force: bool = False


class PathRequest(BaseModel):

    path: str


class PDFExtractRequest(BaseModel):

    path: str

    start_page: int = Field(
        default=1,
        ge=1,
    )

    max_pages: int = Field(
        default=10,
        ge=1,
        le=25,
    )

    max_chars: int = Field(
        default=30000,
        ge=100,
        le=60000,
    )


class DOCXExtractRequest(BaseModel):

    path: str

    max_chars: int = Field(
        default=30000,
        ge=100,
        le=60000,
    )


class XLSXPreviewRequest(BaseModel):

    path: str

    sheet: Optional[str] = None

    max_rows: int = Field(
        default=50,
        ge=1,
        le=200,
    )

    max_cols: int = Field(
        default=20,
        ge=1,
        le=50,
    )


class ImageTransformRequest(BaseModel):

    source: str

    destination: str

    width: Optional[int] = Field(
        default=None,
        ge=1,
        le=12000,
    )

    height: Optional[int] = Field(
        default=None,
        ge=1,
        le=12000,
    )

    keep_aspect: bool = True

    format: Optional[str] = None

    quality: int = Field(
        default=90,
        ge=20,
        le=95,
    )


# ============================================================
# HELPERS
# ============================================================

def _path(
    value: str
) -> Path:

    value = os.path.expandvars(
        str(value).strip()
    )

    if not value:

        raise ValueError(
            "Path cannot be empty."
        )


    return (
        Path(value)
        .expanduser()
        .resolve(
            strict=False
        )
    )


def _require_file(
    value: str
) -> Path:

    path = _path(
        value
    )


    if not path.exists():

        raise FileNotFoundError(
            f"File does not exist: {path}"
        )


    if not path.is_file():

        raise ValueError(
            f"Path is not a file: {path}"
        )


    return path


def _error(
    code,
    error,
    **extra,
):

    result = {
        "ok": False,
        "code": code,
        "error": str(error),
    }

    result.update(
        extra
    )

    return result


def _json_value(
    value
):

    if value is None:
        return None


    if isinstance(
        value,
        (
            str,
            int,
            float,
            bool,
        )
    ):

        return value


    if hasattr(
        value,
        "isoformat"
    ):

        try:
            return value.isoformat()
        except Exception:
            pass


    return str(
        value
    )


def _process_info(
    process: psutil.Process
):

    with process.oneshot():

        try:
            exe = process.exe()
        except Exception:
            exe = None


        try:
            username = process.username()
        except Exception:
            username = None


        try:
            status = process.status()
        except Exception:
            status = None


        try:
            create_time = process.create_time()
        except Exception:
            create_time = None


        try:
            memory = process.memory_info().rss
        except Exception:
            memory = None


        return {
            "pid":
                process.pid,

            "name":
                process.name(),

            "exe":
                exe,

            "username":
                username,

            "status":
                status,

            "created_at":
                create_time,

            "memory_rss":
                memory,
        }


def _protected_process_name(
    name: str
) -> bool:

    value = (
        name
        or ""
    ).lower()


    return value in {
        "laptoperexecutor.exe",
        "laptoperexecutorhost.exe",
        "laptoperexecutoragent.exe",

        # Actual current product names
        "laptopexecutor.exe",
        "laptopexecutorhost.exe",
    "laptopexecutorhost", "laptopexecutoragent", "laptopexecutor",
        "laptopexecutoragent.exe",
    }


# ============================================================
# SYSTEM
# ============================================================

@router.get("/system/info")
def system_info():

    try:

        vm = (
            psutil.virtual_memory()
        )


        return {
            "ok": True,

            "platform":
                platform.system(),

            "platform_release":
                platform.release(),

            "platform_version":
                platform.version(),

            "machine":
                platform.machine(),

            "processor":
                platform.processor(),

            "hostname":
                platform.node(),

            "cpu": {
                "logical":
                    psutil.cpu_count(
                        logical=True
                    ),

                "physical":
                    psutil.cpu_count(
                        logical=False
                    ),
            },

            "memory": {
                "total":
                    vm.total,

                "available":
                    vm.available,

                "used":
                    vm.used,

                "percent":
                    vm.percent,
            },

            "boot_time":
                psutil.boot_time(),
        }


    except Exception as exc:

        return _error(
            "SYSTEM_INFO_FAILED",
            exc,
        )


@router.get("/system/disks")
def disk_info():

    try:

        items = []


        for partition in (
            psutil.disk_partitions(
                all=False
            )
        ):

            try:

                usage = psutil.disk_usage(
                    partition.mountpoint
                )

            except Exception:
                continue


            items.append(
                {
                    "device":
                        partition.device,

                    "mountpoint":
                        partition.mountpoint,

                    "filesystem":
                        partition.fstype,

                    "total":
                        usage.total,

                    "used":
                        usage.used,

                    "free":
                        usage.free,

                    "percent":
                        usage.percent,
                }
            )


        return {
            "ok": True,
            "disks": items,
            "count":
                len(items),
        }


    except Exception as exc:

        return _error(
            "DISK_INFO_FAILED",
            exc,
        )


@router.get("/system/battery")
def battery_info():

    try:

        battery = (
            psutil.sensors_battery()
        )


        if battery is None:

            return {
                "ok": True,
                "battery_present": False,
            }


        return {
            "ok": True,

            "battery_present":
                True,

            "percent":
                battery.percent,

            "power_plugged":
                battery.power_plugged,

            "seconds_left":
                battery.secsleft,
        }


    except Exception as exc:

        return _error(
            "BATTERY_INFO_FAILED",
            exc,
        )


# ============================================================
# PROCESSES
# ============================================================

@router.post("/processes/list")
def process_list(
    req: ProcessListRequest
):

    try:

        query = (
            req.query
            .strip()
            .lower()

            if req.query

            else None
        )


        items = []


        for process in psutil.process_iter():

            try:

                item = _process_info(
                    process
                )


                if query:

                    searchable = (
                        (
                            item.get(
                                "name"
                            )
                            or ""
                        )
                        +
                        " "
                        +
                        (
                            item.get(
                                "exe"
                            )
                            or ""
                        )
                    ).lower()


                    if query not in searchable:
                        continue


                items.append(
                    item
                )


            except (
                psutil.NoSuchProcess,
                psutil.AccessDenied,
                psutil.ZombieProcess,
            ):

                continue


            if (
                len(items)
                >= req.max_results
            ):

                break


        return {
            "ok": True,

            "processes":
                items,

            "count":
                len(items),

            "query":
                req.query,
        }


    except Exception as exc:

        return _error(
            "PROCESS_LIST_FAILED",
            exc,
        )


@router.post("/processes/info")
def process_info(
    req: PIDRequest
):

    try:

        process = psutil.Process(
            req.pid
        )


        return {
            "ok": True,
            "process":
                _process_info(
                    process
                ),
        }


    except psutil.NoSuchProcess:

        return _error(
            "PROCESS_NOT_FOUND",
            f"PID {req.pid} does not exist.",
        )


    except Exception as exc:

        return _error(
            "PROCESS_INFO_FAILED",
            exc,
        )


@router.post("/processes/launch")
def process_launch(
    req: ProcessLaunchRequest
):

    try:

        executable = (
            req.executable.strip()
        )


        if not executable:

            return _error(
                "EXECUTABLE_REQUIRED",
                "Executable cannot be empty.",
            )


        cwd = None


        if req.cwd:

            cwd_path = _path(
                req.cwd
            )


            if not cwd_path.exists():

                return _error(
                    "CWD_NOT_FOUND",
                    (
                        "Requested working "
                        "directory does not exist."
                    ),
                )


            cwd = str(
                cwd_path
            )


        # No shell=True.
        # Arguments are passed directly to the executable.
        proc = subprocess.Popen(

            [
                executable,
                *[
                    str(arg)
                    for arg in req.args
                ],
            ],

            cwd=cwd,

            stdin=subprocess.DEVNULL,

            stdout=subprocess.DEVNULL,

            stderr=subprocess.DEVNULL,
        )


        return {
            "ok": True,

            "started":
                True,

            "pid":
                proc.pid,

            "executable":
                executable,

            "args_count":
                len(req.args),
        }


    except Exception as exc:

        return _error(
            "PROCESS_LAUNCH_FAILED",
            exc,
        )


@router.post("/processes/terminate")
def process_terminate(
    req: ProcessTerminateRequest
):

    try:

        if req.pid in {
            0,
            4,
            os.getpid(),
        }:

            return _error(
                "PROTECTED_PROCESS",
                "Termination of this process is blocked.",
            )


        process = psutil.Process(
            req.pid
        )


        name = (
            process.name()
            or ""
        )


        if _protected_process_name(
            name
        ):

            return _error(
                "PROTECTED_EXECUTOR_PROCESS",
                (
                    "Laptop Executor processes "
                    "cannot be terminated through "
                    "this action."
                ),
            )


        if req.expected_name:

            if (
                name.lower()
                !=
                req.expected_name.lower()
            ):

                return _error(
                    "PROCESS_IDENTITY_MISMATCH",
                    (
                        f"PID {req.pid} is '{name}', "
                        f"not '{req.expected_name}'."
                    ),
                )


        before = {
            "pid":
                req.pid,

            "name":
                name,
        }


        process.terminate()


        try:

            process.wait(
                timeout=3
            )

            terminated = True


        except psutil.TimeoutExpired:

            terminated = False


            if req.force:

                process.kill()

                process.wait(
                    timeout=3
                )

                terminated = True


        return {
            "ok":
                terminated,

            "terminated":
                terminated,

            "force_used":
                bool(
                    req.force
                ),

            "process_before":
                before,

            "error":
                (
                    None
                    if terminated
                    else
                    (
                        "Process did not exit after "
                        "the graceful terminate request."
                    )
                ),
        }


    except psutil.NoSuchProcess:

        return {
            "ok": True,
            "already_exited": True,
            "pid": req.pid,
        }


    except Exception as exc:

        return _error(
            "PROCESS_TERMINATE_FAILED",
            exc,
        )


# ============================================================
# DOCUMENT METADATA
# ============================================================

@router.post("/documents/info")
def document_info(
    req: PathRequest
):

    try:

        path = _require_file(
            req.path
        )

        stat = path.stat()


        return {
            "ok": True,

            "name":
                path.name,

            "path":
                str(path),

            "extension":
                path.suffix.lower(),

            "size":
                stat.st_size,

            "created_at":
                stat.st_ctime,

            "modified_at":
                stat.st_mtime,
        }


    except Exception as exc:

        return _error(
            "DOCUMENT_INFO_FAILED",
            exc,
        )


# ============================================================
# PDF
# ============================================================

@router.post("/documents/pdf/extract")
def pdf_extract(
    req: PDFExtractRequest
):

    try:

        from pypdf import PdfReader

        path = _require_file(
            req.path
        )


        if path.suffix.lower() != ".pdf":

            return _error(
                "NOT_PDF",
                "File does not have a .pdf extension.",
            )


        reader = PdfReader(
            str(path)
        )


        if reader.is_encrypted:

            try:

                result = reader.decrypt(
                    ""
                )

            except Exception:

                result = 0


            if not result:

                return _error(
                    "PDF_ENCRYPTED",
                    (
                        "PDF is encrypted and cannot "
                        "be extracted without a password."
                    ),
                )


        total_pages = len(
            reader.pages
        )


        start_index = (
            req.start_page
            - 1
        )


        if start_index >= total_pages:

            return _error(
                "PAGE_OUT_OF_RANGE",
                (
                    f"PDF contains {total_pages} "
                    "pages."
                ),
            )


        end_index = min(

            total_pages,

            start_index
            +
            req.max_pages,
        )


        pages = []

        chars = 0


        for index in range(
            start_index,
            end_index,
        ):

            text = (
                reader.pages[
                    index
                ].extract_text()
                or ""
            )


            remaining = (
                req.max_chars
                -
                chars
            )


            if remaining <= 0:
                break


            text = text[
                :remaining
            ]


            pages.append(
                {
                    "page":
                        index + 1,

                    "text":
                        text,
                }
            )


            chars += len(
                text
            )


        return {
            "ok": True,

            "path":
                str(path),

            "total_pages":
                total_pages,

            "pages":
                pages,

            "returned_pages":
                len(pages),

            "characters":
                chars,

            "truncated":
                (
                    chars
                    >=
                    req.max_chars
                ),
        }


    except Exception as exc:

        return _error(
            "PDF_EXTRACT_FAILED",
            exc,
        )


# ============================================================
# DOCX
# ============================================================

@router.post("/documents/docx/extract")
def docx_extract(
    req: DOCXExtractRequest
):

    try:

        from docx import Document

        path = _require_file(
            req.path
        )


        if path.suffix.lower() != ".docx":

            return _error(
                "NOT_DOCX",
                "File does not have a .docx extension.",
            )


        doc = Document(
            str(path)
        )


        chunks = []


        for paragraph in (
            doc.paragraphs
        ):

            text = (
                paragraph.text
                or ""
            ).strip()


            if text:

                chunks.append(
                    text
                )


        for table in doc.tables:

            for row in table.rows:

                values = [

                    (
                        cell.text
                        or ""
                    ).strip()

                    for cell in row.cells
                ]


                chunks.append(
                    " | ".join(
                        values
                    )
                )


        text = "\n".join(
            chunks
        )


        truncated = (
            len(text)
            >
            req.max_chars
        )


        text = text[
            :req.max_chars
        ]


        return {
            "ok": True,

            "path":
                str(path),

            "text":
                text,

            "characters":
                len(text),

            "paragraphs":
                len(doc.paragraphs),

            "tables":
                len(doc.tables),

            "truncated":
                truncated,
        }


    except Exception as exc:

        return _error(
            "DOCX_EXTRACT_FAILED",
            exc,
        )


# ============================================================
# XLSX
# ============================================================

@router.post("/documents/xlsx/preview")
def xlsx_preview(
    req: XLSXPreviewRequest
):

    workbook = None


    try:

        from openpyxl import load_workbook

        path = _require_file(
            req.path
        )


        if path.suffix.lower() not in {
            ".xlsx",
            ".xlsm",
        }:

            return _error(
                "NOT_XLSX",
                (
                    "Only .xlsx and .xlsm "
                    "files are supported."
                ),
            )


        workbook = load_workbook(

            filename=str(path),

            read_only=True,

            data_only=True,
        )


        sheet_names = (
            workbook.sheetnames
        )


        if req.sheet:

            if req.sheet not in sheet_names:

                return _error(
                    "SHEET_NOT_FOUND",
                    (
                        f"Sheet '{req.sheet}' "
                        "does not exist."
                    ),

                    sheets=
                        sheet_names,
                )


            sheet = workbook[
                req.sheet
            ]


        else:

            sheet = workbook[
                sheet_names[0]
            ]


        rows = []


        for row_index, row in enumerate(

            sheet.iter_rows(
                max_col=req.max_cols
            ),

            start=1,
        ):

            if row_index > req.max_rows:
                break


            rows.append(
                [
                    _json_value(
                        cell.value
                    )

                    for cell in row
                ]
            )


        return {
            "ok": True,

            "path":
                str(path),

            "sheet":
                sheet.title,

            "sheets":
                sheet_names,

            "rows":
                rows,

            "returned_rows":
                len(rows),

            "max_rows":
                req.max_rows,

            "max_cols":
                req.max_cols,
        }


    except Exception as exc:

        return _error(
            "XLSX_PREVIEW_FAILED",
            exc,
        )


    finally:

        if workbook is not None:

            try:
                workbook.close()
            except Exception:
                pass


# ============================================================
# IMAGE
# ============================================================

@router.post("/images/info")
def image_info(
    req: PathRequest
):

    try:

        from PIL import Image

        path = _require_file(
            req.path
        )


        with Image.open(
            path
        ) as image:

            return {
                "ok": True,

                "path":
                    str(path),

                "format":
                    image.format,

                "width":
                    image.width,

                "height":
                    image.height,

                "mode":
                    image.mode,

                "frames":
                    getattr(
                        image,
                        "n_frames",
                        1
                    ),
            }


    except Exception as exc:

        return _error(
            "IMAGE_INFO_FAILED",
            exc,
        )


@router.post("/images/transform")
def image_transform(
    req: ImageTransformRequest
):

    try:

        from PIL import Image, ImageOps

        source = _require_file(
            req.source
        )

        destination = _path(
            req.destination
        )


        if destination.exists():

            return _error(
                "DESTINATION_EXISTS",
                (
                    "Destination already exists. "
                    "Automatic overwrite is disabled."
                ),
            )


        destination.parent.mkdir(
            parents=True,
            exist_ok=True,
        )


        with Image.open(
            source
        ) as source_image:

            image = (
                ImageOps.exif_transpose(
                    source_image
                )
                .copy()
            )


        original_size = (
            image.width,
            image.height,
        )


        if (
            req.width is not None
            or
            req.height is not None
        ):

            if req.keep_aspect:

                if (
                    req.width is not None
                    and
                    req.height is not None
                ):

                    image.thumbnail(
                        (
                            req.width,
                            req.height,
                        ),
                        Image.Resampling.LANCZOS,
                    )


                elif req.width is not None:

                    ratio = (
                        req.width
                        /
                        image.width
                    )


                    new_height = max(
                        1,
                        round(
                            image.height
                            *
                            ratio
                        ),
                    )


                    image = image.resize(
                        (
                            req.width,
                            new_height,
                        ),
                        Image.Resampling.LANCZOS,
                    )


                else:

                    ratio = (
                        req.height
                        /
                        image.height
                    )


                    new_width = max(
                        1,
                        round(
                            image.width
                            *
                            ratio
                        ),
                    )


                    image = image.resize(
                        (
                            new_width,
                            req.height,
                        ),
                        Image.Resampling.LANCZOS,
                    )


            else:

                width = (
                    req.width
                    or
                    image.width
                )

                height = (
                    req.height
                    or
                    image.height
                )


                image = image.resize(
                    (
                        width,
                        height,
                    ),
                    Image.Resampling.LANCZOS,
                )


        output_format = (
            req.format
            .strip()
            .upper()

            if req.format

            else None
        )


        if output_format == "JPG":
            output_format = "JPEG"


        if (
            output_format
            in {
                "JPEG",
                "JPG",
            }
            or
            destination.suffix.lower()
            in {
                ".jpg",
                ".jpeg",
            }
        ):

            if image.mode not in {
                "RGB",
                "L",
            }:

                image = image.convert(
                    "RGB"
                )


        save_kwargs = {}


        effective_format = (
            output_format
            or
            None
        )


        if (
            effective_format == "JPEG"
            or
            destination.suffix.lower()
            in {
                ".jpg",
                ".jpeg",
            }
        ):

            save_kwargs[
                "quality"
            ] = req.quality


        image.save(

            destination,

            format=effective_format,

            **save_kwargs,
        )


        return {
            "ok": True,

            "source":
                str(source),

            "destination":
                str(destination),

            "original": {
                "width":
                    original_size[0],

                "height":
                    original_size[1],
            },

            "result": {
                "width":
                    image.width,

                "height":
                    image.height,
            },
        }


    except Exception as exc:

        return _error(
            "IMAGE_TRANSFORM_FAILED",
            exc,
        )
