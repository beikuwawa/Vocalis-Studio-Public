"""Publish only the fresh target banks identified by the completed FMOD job."""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import uuid

from . import fmod
from .export_settings import resolve_export_root
from .project_access import project_write_scope
from .project_paths import project_record
from .project_relocation import internal_reference, resolve_project_path
from .storage import utc_now, write_json


def last_directory(project, category, language):
    receipt = fmod._packaging_record(project).get("bank_deliveries", {}).get(
        language if category == "air" else "land", {})
    path = receipt.get("directory")
    return str(resolve_project_path(project, path)) if path else ""


def _copy(source, destination, identity, cancelled):
    if fmod._identity(fmod._regular(source)) != identity:
        raise fmod.FmodError(f"本次构建的 Bank 已被更换：{source}")
    with source.open("rb") as incoming, destination.open("xb") as output:
        while True:
            if cancelled():
                raise InterruptedError("已取消 Bank 回存")
            data = incoming.read(1024 * 1024)
            if not data:
                break
            output.write(data)
    if fmod._identity(source) != identity or destination.stat().st_size != identity[0]:
        raise fmod.FmodError(f"回存期间 Bank 已变化：{source}")


def save_banks(project, config, settings, result, cancelled):
    if result.get("status") != "succeeded":
        return result
    air = config["category"] == "air"
    key = config["language"] if air else "land"
    outputs = [Path(p) for p in result["outputs"]]
    expected = fmod.AIRCRAFT_GUI_OUTPUTS if air else {
        bank + ext for bank in result["build_banks"] for ext in (".bank", ".assets.bank")}
    try:
        parent = resolve_export_root(project, settings) / "Bank" / key
        fmod._plain_directory_chain(parent)
        parent.mkdir(parents=True, exist_ok=True)
        batch = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
        folder = parent / batch
        with TemporaryDirectory(prefix=".partial-", dir=str(parent)) as temporary:
            staging = Path(temporary)
            published = []
            platforms = result["platform_outputs"]
            if not platforms or not fmod._platforms_have_bank_outputs(outputs, result["output_paths"], expected):
                raise fmod.FmodError("本次构建缺少所选平台的目标 Bank")
            for platform in platforms:
                name = platform["name"]
                if (Path(name).name != name or Path(name).is_reserved() or name in (".", "..")
                        or any(c in '<>:"/\\|?*' for c in name) or name.endswith((" ", "."))):
                    raise fmod.FmodError(f"平台名称不能用作回存目录：{name}")
                directory = staging / name
                directory.mkdir()
                for source in outputs:
                    if source.parent == Path(platform["output_path"]) and source.name.casefold() in expected:
                        destination = directory / source.name
                        _copy(source, destination, result["output_identities"][str(source)], cancelled)
                        published.append((folder / name / source.name))
            display = folder / platforms[0]["name"] if len(platforms) == 1 else folder
            receipt = {"directory": internal_reference(project, display), "finished_at": result["finished_at"],
                       "outputs": [internal_reference(project, p) for p in published],
                       "original_outputs": result["outputs"], "fmod_project": result["project_path"],
                       "version": result["version"], "log_path": internal_reference(project, result["log_path"])}
            mix = (result.get("rwr") or {}).get("air_mix")
            if mix:
                receipt.update(group_gains_db=mix["group_gains_db"], kill=mix["kill"])
            path = project_record(project, "packaging.json")
            with project_write_scope(project), fmod._lock(path):
                if cancelled():
                    raise InterruptedError("已取消 Bank 回存")
                record = fmod._packaging_record(project)
                record.setdefault("bank_deliveries", {})[key] = receipt
                record.update(association_revision=fmod._association(record)["revision"],
                              revision=record["revision"] + 1, updated_at=utc_now())
                staging.rename(folder)
                try:
                    write_json(path, record)
                except Exception:
                    folder.rename(staging)
                    raise
        result.update(bank_directory=str(display), saved_banks=[str(p) for p in published],
                      bank_receipt=receipt, bank_save_status="succeeded")
        result["message"] += f" Bank 已回存至 {display}"
    except (OSError, ValueError) as exc:
        result.update(build_status="succeeded", status="cancelled" if isinstance(exc, InterruptedError) else "failed",
                      bank_save_status="cancelled" if isinstance(exc, InterruptedError) else "failed",
                      message=f"FMOD 已构建；Bank 回存未完成：{exc}。原输出：" + "、".join(map(str, outputs)))
    return result
